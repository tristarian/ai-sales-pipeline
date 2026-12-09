"""Follow-ups against a real Postgres, a local SMTP catcher and a local IMAP server: sequences, approval, stop on
reply, stop on stage change, SMTP down, tasks and reminders, calendar sync, and the rules held by the database."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx
import psycopg
import pytest

from ai_sales_pipeline.followups import FollowupError, calendar as cal, sequences as seq, tasks
from ai_sales_pipeline.followups.mail import ImapConfig, ImapReplyChecker, SmtpConfig, SmtpSender
from ai_sales_pipeline.proposals import review_queue as rq
from tests.conftest import connect_as
from tests.mailservers import ImapServer, ScriptedTransport, SmtpCatcher, closed_port

T0 = datetime(2027, 3, 1, 9, 0, tzinfo=UTC)


@pytest.fixture()
def conn(dsn):
    with connect_as(dsn, None) as c:
        c.execute("truncate sequence_steps, sequences, calendar_events, tasks, proposals, activities, deals, contacts, organizations cascade")
        yield c


@pytest.fixture()
def smtp():
    c = SmtpCatcher().start()
    yield c
    c.stop()


@pytest.fixture()
def imap():
    s = ImapServer().start()
    yield s
    s.stop()


def sender_for(catcher):
    return SmtpSender(SmtpConfig(host="127.0.0.1", port=catcher.port, starttls=False, sender="sales@example.com", timeout=3))


def checker_for(srv):
    return ImapReplyChecker(ImapConfig(host="127.0.0.1", port=srv.port, username="sales", password="pw", ssl=False, timeout=3))


def world(conn, *, stage="proposal", email="bo@example.com"):
    org = conn.execute("insert into organizations (name) values (gen_random_uuid()::text || ' Acme Ltd') returning id").fetchone()[0]
    contact = conn.execute("insert into contacts (organization_id, full_name, email) values (%s,'Bo Lee',%s) returning id",
                           (org, email)).fetchone()[0]
    deal = conn.execute("insert into deals (organization_id, primary_contact_id, title, stage, owner) "
                        "values (%s,%s,'Portal for Acme',%s,'owner-a') returning id", (org, contact, stage)).fetchone()[0]
    return org, contact, deal


def started(conn, deal, contact, *, approve=True, now=T0):
    sid = seq.start_sequence(conn, name="Proposal follow-up", contact_id=contact, deal_id=deal, started_by="owner-a", now=now)
    if approve:
        seq.approve_sequence(conn, sid, "owner-a")
    return sid


def status(conn, sid):
    return conn.execute("select status, stop_reason, paused_reason from sequences where id=%s", (sid,)).fetchone()


def steps(conn, sid):
    return conn.execute("select position, day_offset, status, attempts, last_error from sequence_steps where sequence_id=%s order by position", (sid,)).fetchall()


def activities(conn, **where):
    clause = " and ".join(f"{k}=%s" for k in where) or "true"
    return conn.execute(f"select kind, summary, detail from activities where {clause} order by occurred_at, id", tuple(where.values())).fetchall()


# ------------------------------------------------------------ starting a sequence
def test_start_creates_three_pending_steps_on_days_0_3_7_and_logs(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact, approve=False)
    rows = conn.execute("select day_offset, status, due_at, to_email from sequence_steps where sequence_id=%s order by position", (sid,)).fetchall()
    assert [r[0] for r in rows] == [0, 3, 7] and {r[1] for r in rows} == {"pending"}
    assert [r[2] for r in rows] == [T0, T0 + timedelta(days=3), T0 + timedelta(days=7)]
    assert {r[3] for r in rows} == {"bo@example.com"}
    assert status(conn, sid)[0] == "active"
    assert any("Sequence started" in a[1] for a in activities(conn, deal_id=deal))


def test_start_refuses_a_contact_without_email_a_closed_deal_and_a_second_live_sequence(conn):
    _, c_no_email, d1 = world(conn, email=None)
    with pytest.raises(FollowupError, match="email"):
        seq.start_sequence(conn, name="x", contact_id=c_no_email, deal_id=d1, started_by="o", now=T0)
    _, c2, d2 = world(conn, stage="won")
    with pytest.raises(FollowupError, match="closed"):
        seq.start_sequence(conn, name="x", contact_id=c2, deal_id=d2, started_by="o", now=T0)
    _, c3, d3 = world(conn)
    started(conn, d3, c3, approve=False)
    with pytest.raises(FollowupError, match="already"):
        seq.start_sequence(conn, name="again", contact_id=c3, deal_id=d3, started_by="o", now=T0)


# ----------------------------------------------------------------- sending
def test_due_approved_steps_are_sent_one_per_day_and_the_sequence_completes(conn, smtp):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    s = sender_for(smtp)
    r = seq.send_due(conn, s, now=T0)
    assert [x.outcome for x in r] == ["sent"] and len(smtp.messages) == 1
    assert smtp.messages[0]["to"] == ["bo@example.com"] and "Portal for Acme" in smtp.messages[0]["msg"]["Subject"]
    assert seq.send_due(conn, s, now=T0 + timedelta(days=1)) == []  # day 3 is not due yet
    assert [x.outcome for x in seq.send_due(conn, s, now=T0 + timedelta(days=3))] == ["sent"]
    assert [x.outcome for x in seq.send_due(conn, s, now=T0 + timedelta(days=7))] == ["sent"]
    assert len(smtp.messages) == 3 and status(conn, sid)[0] == "completed"
    # threading: the later mail replies to the first
    assert smtp.messages[1]["msg"]["In-Reply-To"] == smtp.messages[0]["msg"]["Message-ID"]
    sent = [a for a in activities(conn, deal_id=deal, kind="email")]
    assert len(sent) == 3 and all(a[2]["direction"] == "outbound" for a in sent)


def test_a_late_tick_sends_only_the_next_step_not_all_overdue_at_once(conn, smtp):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    s = sender_for(smtp)
    seq.send_due(conn, s, now=T0 + timedelta(days=10))
    assert len(smtp.messages) == 1
    seq.send_due(conn, s, now=T0 + timedelta(days=10, hours=1))
    assert len(smtp.messages) == 2


def test_nothing_is_sent_without_an_approved_step(conn, smtp):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact, approve=False)
    r = seq.send_due(conn, sender_for(smtp), now=T0)
    assert [x.outcome for x in r] == ["awaiting_approval"] and smtp.messages == []
    assert steps(conn, sid)[0][2] == "pending"
    seq.send_due(conn, sender_for(smtp), now=T0 + timedelta(minutes=1))
    waiting = [a for a in activities(conn, deal_id=deal) if "awaiting approval" in a[1].lower()]
    assert len(waiting) == 1  # logged once, not on every tick


def test_the_database_refuses_a_send_that_skips_approval(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact, approve=False)
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update sequence_steps set status='sent', message_id='<x@example.com>', sent_at=now() where sequence_id=%s and position=1", (sid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update sequence_steps set status='approved' where sequence_id=%s and position=1", (sid,))  # no approver
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("insert into sequence_steps (sequence_id, position, day_offset, to_email, subject, body, status, due_at) "
                     "values (%s, 9, 0, 'a@example.com', 's', 'b', 'sent', now())", (sid,))


def test_an_approved_step_cannot_be_edited_and_a_pending_one_can(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact, approve=False)
    first, second = [r[0] for r in conn.execute("select id from sequence_steps where sequence_id=%s order by position limit 2", (sid,)).fetchall()]
    seq.edit_step(conn, second, "New subject", "New body", "owner-a")
    assert conn.execute("select subject from sequence_steps where id=%s", (second,)).fetchone()[0] == "New subject"
    seq.approve_step(conn, first, "owner-a")
    with pytest.raises(FollowupError):
        seq.edit_step(conn, first, "Sneaky", "Sneaky", "owner-a")
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update sequence_steps set body='Sneaky' where id=%s", (first,))


def test_approve_needs_an_approver_name(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact, approve=False)
    with pytest.raises(FollowupError, match="approver"):
        seq.approve_sequence(conn, sid, "  ")


# ------------------------------------------------------- SMTP down: pause, never skip
def test_smtp_down_fails_the_send_pauses_the_sequence_logs_and_opens_a_task(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    dead = SmtpSender(SmtpConfig(host="127.0.0.1", port=closed_port(), starttls=False, sender="sales@example.com", timeout=2))
    r = seq.send_due(conn, dead, now=T0)
    assert [x.outcome for x in r] == ["failed"]
    st, _, paused = status(conn, sid)
    assert st == "paused" and "send failed" in paused
    rows = steps(conn, sid)
    assert rows[0][2] == "approved" and rows[0][3] == 1 and rows[0][4]  # still approved, one attempt, error kept
    assert [x[2] for x in rows[1:]] == ["approved", "approved"]  # nothing was skipped
    assert any("send failed" in a[1].lower() for a in activities(conn, deal_id=deal))
    assert conn.execute("select count(*) from tasks where sequence_id=%s and status='open'", (sid,)).fetchone()[0] == 1
    # a paused sequence sends nothing, even later
    assert seq.send_due(conn, dead, now=T0 + timedelta(days=5)) == []


def test_resume_after_the_server_is_back_sends_the_same_step(conn, smtp):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    dead = SmtpSender(SmtpConfig(host="127.0.0.1", port=closed_port(), starttls=False, sender="sales@example.com", timeout=2))
    seq.send_due(conn, dead, now=T0)
    seq.resume_sequence(conn, sid, "owner-a")
    assert status(conn, sid)[0] == "active"
    r = seq.send_due(conn, sender_for(smtp), now=T0 + timedelta(hours=1))
    assert [x.outcome for x in r] == ["sent"] and len(smtp.messages) == 1
    assert steps(conn, sid)[0][2] == "sent"


# -------------------------------------------------------- a reply stops the sequence
def test_a_reply_to_our_mail_stops_the_sequence_and_creates_a_task(conn, smtp, imap):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    seq.send_due(conn, sender_for(smtp), now=T0)
    mid = smtp.messages[0]["msg"]["Message-ID"]
    imap.deliver((f"From: Bo Lee <bo@example.com>\r\nTo: sales@example.com\r\nSubject: Re: x\r\nMessage-ID: <r1@example.com>\r\n"
                  f"In-Reply-To: {mid}\r\n\r\nLet's talk Thursday.\r\n").encode())
    res = seq.tick(conn, sender_for(smtp), checker_for(imap), now=T0 + timedelta(days=3))
    assert res.replies_matched == 1 and res.reply_check_error is None
    st, reason, _ = status(conn, sid)
    assert st == "stopped" and "reply" in reason
    assert len(smtp.messages) == 1  # the day-3 mail was NOT sent although it was due
    assert [r[2] for r in steps(conn, sid)] == ["sent", "cancelled", "cancelled"]
    inbound = [a for a in activities(conn, deal_id=deal, kind="email") if a[2]["direction"] == "inbound"]
    assert len(inbound) == 1
    assert conn.execute("select count(*) from tasks where deal_id=%s and status='open'", (deal,)).fetchone()[0] == 1


def test_a_reply_from_the_contact_without_a_threading_header_still_stops_it(conn, smtp, imap):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    seq.send_due(conn, sender_for(smtp), now=T0)
    imap.deliver(b"From: bo@example.com\r\nTo: sales@example.com\r\nSubject: New thread\r\nMessage-ID: <r2@example.com>\r\n\r\nHi\r\n")
    seq.tick(conn, sender_for(smtp), checker_for(imap), now=T0 + timedelta(days=1))
    assert status(conn, sid)[0] == "stopped"


def test_the_same_reply_is_recorded_once_and_unrelated_mail_is_left_alone(conn, smtp, imap):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    seq.send_due(conn, sender_for(smtp), now=T0)
    imap.deliver(b"From: someone@example.net\r\nSubject: Newsletter\r\nMessage-ID: <n1@example.net>\r\n\r\nbuy\r\n")
    r1 = seq.tick(conn, sender_for(smtp), checker_for(imap), now=T0 + timedelta(hours=1))
    assert r1.replies_matched == 0 and status(conn, sid)[0] == "active"
    imap.deliver(b"From: bo@example.com\r\nSubject: Re\r\nMessage-ID: <r3@example.com>\r\n\r\nyes\r\n")
    seq.tick(conn, sender_for(smtp), checker_for(imap), now=T0 + timedelta(hours=2))
    seq.tick(conn, sender_for(smtp), checker_for(imap), now=T0 + timedelta(hours=3))
    assert len([a for a in activities(conn, deal_id=deal, kind="email") if a[2]["direction"] == "inbound"]) == 1


def test_an_out_of_office_reply_does_not_stop_the_sequence(conn, smtp, imap):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    seq.send_due(conn, sender_for(smtp), now=T0)
    imap.deliver(b"From: bo@example.com\r\nSubject: Automatic reply\r\nAuto-Submitted: auto-replied\r\nMessage-ID: <a1@example.com>\r\n\r\nAway\r\n")
    res = seq.tick(conn, sender_for(smtp), checker_for(imap), now=T0 + timedelta(days=3))
    assert status(conn, sid)[0] == "active" and res.replies_matched == 0
    assert len(smtp.messages) == 2  # day 3 still went out


def test_imap_down_sends_nothing_that_tick_and_says_so(conn, smtp):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    dead = ImapReplyChecker(ImapConfig(host="127.0.0.1", port=closed_port(), username="a", password="b", ssl=False, timeout=2))
    res = seq.tick(conn, sender_for(smtp), dead, now=T0)
    assert res.reply_check_error and smtp.messages == [] and res.sent == 0
    assert status(conn, sid)[0] == "active"
    assert any("reply check failed" in a[1].lower() for a in activities(conn))


# ------------------------------------------------------ a stage change stops it
def test_a_stage_change_stops_the_sequence_and_cancels_its_steps(conn, smtp):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    seq.send_due(conn, sender_for(smtp), now=T0)
    conn.execute("update deals set stage='negotiation' where id=%s", (deal,))
    st, reason, _ = status(conn, sid)
    assert st == "stopped" and "stage" in reason and "proposal" in reason and "negotiation" in reason
    assert [r[2] for r in steps(conn, sid)] == ["sent", "cancelled", "cancelled"]
    assert seq.send_due(conn, sender_for(smtp), now=T0 + timedelta(days=9)) == []
    assert len(smtp.messages) == 1


def test_a_paused_sequence_is_also_stopped_by_a_stage_change(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    seq.pause_sequence(conn, sid, "owner-a", "holiday")
    conn.execute("update deals set stage='lost' where id=%s", (deal,))
    assert status(conn, sid)[0] == "stopped"


def test_other_deal_changes_do_not_stop_it(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    conn.execute("update deals set value=9000 where id=%s", (deal,))
    assert status(conn, sid)[0] == "active"


def test_the_database_refuses_to_send_from_a_stopped_sequence(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    conn.execute("update deals set stage='won' where id=%s", (deal,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update sequence_steps set status='sent', message_id='<x@example.com>' where sequence_id=%s and position=1", (sid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("update sequences set status='active' where id=%s", (sid,))  # a stopped sequence stays stopped


def test_manual_stop_is_logged(conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    seq.stop_sequence(conn, sid, "owner-a", "client asked us to wait")
    assert status(conn, sid)[:2] == ("stopped", "client asked us to wait")
    assert any("stopped" in a[1].lower() for a in activities(conn, deal_id=deal))


# --------------------------------------------------------- proposal gate
def _approved_proposal(conn, deal, approve=True):
    pid = conn.execute("insert into proposals (deal_id, title, status, body) values (%s,'Proposal','draft','Scope: a portal.') returning id", (deal,)).fetchone()[0]
    if approve:
        rq.approve(conn, pid, "reviewer-a")
    return pid


def test_a_step_carrying_a_proposal_waits_until_it_is_approved_and_then_marks_it_sent(conn, smtp):
    _, contact, deal = world(conn)
    pid = _approved_proposal(conn, deal, approve=False)
    sid = seq.start_sequence(conn, name="Send proposal", contact_id=contact, deal_id=deal, started_by="owner-a", now=T0, proposal_id=pid)
    seq.approve_sequence(conn, sid, "owner-a")
    assert [x.outcome for x in seq.send_due(conn, sender_for(smtp), now=T0)] == ["blocked"] and smtp.messages == []
    rq.approve(conn, pid, "reviewer-a")
    assert [x.outcome for x in seq.send_due(conn, sender_for(smtp), now=T0 + timedelta(minutes=5))] == ["sent"]
    msg = smtp.messages[0]["msg"]
    assert any(p.get_filename() and p.get_filename().endswith(".pdf") for p in msg.walk())
    assert conn.execute("select status, sent_at is not null from proposals where id=%s", (pid,)).fetchone() == ("sent", True)


# ------------------------------------------------------------ tasks and reminders
def test_tasks_are_created_completed_and_logged(conn):
    _, contact, deal = world(conn)
    t = tasks.create_task(conn, title="Call Bo", actor="owner-a", due_date=date(2027, 3, 2), deal_id=deal, contact_id=contact, assignee="owner-a")
    assert [x["title"] for x in tasks.open_tasks(conn, due_by=date(2027, 3, 2))] == ["Call Bo"]
    assert tasks.open_tasks(conn, due_by=date(2027, 3, 1)) == []
    tasks.complete_task(conn, t, "owner-a")
    assert tasks.open_tasks(conn) == []
    assert conn.execute("select status, completed_at is not null from tasks where id=%s", (t,)).fetchone() == ("done", True)
    summaries = [a[1] for a in activities(conn, deal_id=deal)]
    assert any("Task created" in s for s in summaries) and any("Task completed" in s for s in summaries)


def test_a_reminder_fires_once_when_due_and_not_for_a_done_task(conn):
    _, contact, deal = world(conn)
    t1 = tasks.create_task(conn, title="Send the revised quote", actor="o", deal_id=deal, remind_at=T0 + timedelta(hours=2))
    t2 = tasks.create_task(conn, title="Done already", actor="o", deal_id=deal, remind_at=T0 + timedelta(hours=1))
    tasks.complete_task(conn, t2, "o")
    assert tasks.due_reminders(conn, now=T0) == []
    fired = tasks.due_reminders(conn, now=T0 + timedelta(hours=3))
    assert [f["title"] for f in fired] == ["Send the revised quote"]
    assert tasks.due_reminders(conn, now=T0 + timedelta(hours=4)) == []
    assert any("Reminder" in a[1] for a in activities(conn, deal_id=deal))


def test_tick_returns_the_reminders_that_came_due(conn, smtp, imap):
    _, contact, deal = world(conn)
    tasks.create_task(conn, title="Ping legal", actor="o", deal_id=deal, remind_at=T0)
    res = seq.tick(conn, sender_for(smtp), checker_for(imap), now=T0 + timedelta(minutes=1))
    assert [r["title"] for r in res.reminders] == ["Ping legal"]


# --------------------------------------------------------------- calendar
FEED = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:m1@example.com
DTSTART:20270301T140000Z
DTEND:20270301T150000Z
SUMMARY:Scope review
ATTENDEE:mailto:bo@example.com
END:VEVENT
BEGIN:VEVENT
UID:m2@example.com
DTSTART:20270302T140000Z
SUMMARY:Dentist
ATTENDEE:mailto:nobody@example.org
END:VEVENT
END:VCALENDAR
"""


def _feed_transport(text, status_code=200):
    return ScriptedTransport(lambda r: httpx.Response(status_code, text=text))


def test_sync_logs_a_meeting_activity_for_a_known_contact_once(conn):
    _, contact, deal = world(conn)
    r1 = cal.sync_ics(conn, "http://feed.example.com/a.ics", transport=_feed_transport(FEED))
    assert r1.ok and r1.created == 1 and r1.unmatched == 1
    meetings = conn.execute("select kind, summary, deal_id, contact_id, occurred_at from activities where kind='meeting'").fetchall()
    assert len(meetings) == 1 and meetings[0][2:4] == (deal, contact)
    assert "Scope review" in meetings[0][1] and meetings[0][4] == datetime(2027, 3, 1, 14, 0, tzinfo=UTC)
    r2 = cal.sync_ics(conn, "http://feed.example.com/a.ics", transport=_feed_transport(FEED))
    assert r2.ok and r2.created == 0
    assert conn.execute("select count(*) from activities where kind='meeting'").fetchone()[0] == 1


def test_sync_with_the_feed_down_or_malformed_changes_nothing_and_reports(conn):
    world(conn)
    def boom(request):
        raise httpx.ConnectError("refused")
    down = cal.sync_ics(conn, "http://feed.example.com/a.ics", transport=ScriptedTransport(boom))
    assert not down.ok and "could not fetch" in down.error
    bad = cal.sync_ics(conn, "http://feed.example.com/a.ics", transport=_feed_transport("<html>login</html>"))
    assert not bad.ok and "calendar" in bad.error.lower()
    err = cal.sync_ics(conn, "http://feed.example.com/a.ics", transport=_feed_transport("", 503))
    assert not err.ok and "503" in err.error
    assert conn.execute("select count(*) from activities where kind='meeting'").fetchone()[0] == 0
    assert conn.execute("select count(*) from calendar_events").fetchone()[0] == 0
    assert any("calendar sync failed" in a[1].lower() for a in activities(conn))


def test_one_bad_event_in_a_feed_does_not_lose_the_good_ones(conn):
    world(conn)
    feed = FEED.replace("END:VCALENDAR", "BEGIN:VEVENT\nSUMMARY:no uid\nEND:VEVENT\nEND:VCALENDAR")
    r = cal.sync_ics(conn, "http://feed.example.com/a.ics", transport=_feed_transport(feed))
    assert r.ok and r.created == 1 and r.skipped == 1


def test_google_sync_with_the_flag_off_makes_no_http_call_and_changes_nothing(conn, monkeypatch):
    world(conn)
    for k in ("ASP_GOOGLE_CALENDAR_ENABLED", "ASP_GOOGLE_CALENDAR_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    calls = []
    def spy(request):
        calls.append(request)
        return httpx.Response(200, json={"items": []})
    r = cal.sync_google(conn, cal.GoogleConfig.from_env(), transport=ScriptedTransport(spy))
    assert not r.ok and "disabled" in r.error.lower() and calls == []
    assert conn.execute("select count(*) from calendar_events").fetchone()[0] == 0


def test_google_sync_with_the_flag_on_logs_the_meeting(conn):
    _, contact, deal = world(conn)
    def handler(request):
        return httpx.Response(200, json={"items": [{"id": "g1", "summary": "Review", "start": {"dateTime": "2027-03-04T09:00:00Z"},
                                                    "attendees": [{"email": "bo@example.com"}]}]})
    r = cal.sync_google(conn, cal.GoogleConfig(enabled=True, token="t", calendar_id="primary"), transport=ScriptedTransport(handler))
    assert r.ok and r.created == 1
    assert conn.execute("select deal_id from activities where kind='meeting'").fetchone()[0] == deal


# --------------------------------------------------------------- RLS
def test_readonly_agent_cannot_write_followup_tables_and_member_cannot_delete(dsn, conn):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact, approve=False)
    with connect_as(dsn, "agent_readonly") as ro:
        assert ro.execute("select count(*) from sequence_steps").fetchone()[0] == 3
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ro.execute("update sequence_steps set subject='x'")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ro.execute("insert into calendar_events (source, uid, starts_at) values ('s','u',now())")
    with connect_as(dsn, "member") as m:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            m.execute("delete from sequence_steps")


@pytest.mark.parametrize("bad", ["a@example.com, victim@example.org", "Bo Lee <bo@example.com>", "bo@example.com\nBcc: x@example.org"])
def test_start_refuses_a_contact_email_that_could_add_recipients_or_headers(conn, bad):
    _, contact, deal = world(conn, email=bad)
    with pytest.raises(FollowupError, match="email"):
        seq.start_sequence(conn, name="x", contact_id=contact, deal_id=deal, started_by="o", now=T0)
    assert conn.execute("select count(*) from sequences").fetchone()[0] == 0


def test_a_stored_bad_recipient_is_never_sent_and_pauses_the_sequence(conn, smtp):
    _, contact, deal = world(conn)
    sid = started(conn, deal, contact)
    conn.execute("alter table sequence_steps disable trigger sequence_steps_guard_trg")
    conn.execute("update sequence_steps set to_email = 'a@example.com, victim@example.org' where sequence_id = %s", (sid,))
    conn.execute("alter table sequence_steps enable trigger sequence_steps_guard_trg")
    r = seq.send_due(conn, sender_for(smtp), now=T0)
    assert [x.outcome for x in r] == ["failed"] and smtp.messages == []
    assert status(conn, sid)[0] == "paused"


def test_a_failed_sync_leaves_no_feed_secret_in_the_result_or_the_activity_log(conn):
    world(conn)
    url = "https://calendar.example.com/private/SECRETTOKEN123/basic.ics?key=SECRETTOKEN123"

    def boom(request):
        raise httpx.ConnectError(f"cannot connect to {request.url}")
    res = cal.sync_ics(conn, url, transport=ScriptedTransport(boom))
    assert not res.ok and "SECRETTOKEN123" not in res.error
    dump = conn.execute("select string_agg(summary || detail::text || coalesce(actor,''), ' ') from activities").fetchone()[0]
    assert "calendar sync failed" in dump.lower() and "SECRETTOKEN123" not in dump
    assert conn.execute("select count(*) from calendar_events").fetchone()[0] == 0
