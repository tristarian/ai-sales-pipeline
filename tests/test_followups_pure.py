"""Follow-ups without a database: templates, the mail edges (SMTP, IMAP), ICS parsing, the Google flag."""

from __future__ import annotations

import httpx
import pytest

from ai_sales_pipeline.followups import FollowupError
from ai_sales_pipeline.followups import calendar as cal
from ai_sales_pipeline.followups.mail import (ImapConfig, ImapReplyChecker, MailError, SmtpConfig, SmtpSender)
from ai_sales_pipeline.followups.templates import DEFAULT_SEQUENCE, render_step
from tests.mailservers import ImapServer, ScriptedTransport, SmtpCatcher, closed_port

CTX = {"contact": {"full_name": "Bo Lee", "first_name": "Bo", "email": "bo@example.com"},
       "organization": {"name": "Acme Ltd"}, "deal": {"title": "Portal for Acme"}, "sender": "owner-a"}


# ------------------------------------------------------------------ templates
def test_default_sequence_is_day_0_3_7_and_renders():
    assert [s["day"] for s in DEFAULT_SEQUENCE] == [0, 3, 7]
    for s in DEFAULT_SEQUENCE:
        subject, body = render_step(s, CTX)
        assert "Portal for Acme" in subject or "Bo" in body
        assert "{{" not in subject + body


def test_template_with_an_unknown_field_is_refused_not_blanked():
    with pytest.raises(FollowupError, match="unknown"):
        render_step({"day": 0, "subject": "Hi {{ contact.nickname }}", "body": "x"}, CTX)


def test_template_cannot_reach_python_internals_or_inject_headers():
    with pytest.raises(FollowupError):
        render_step({"day": 0, "subject": "x", "body": "{{ ''.__class__.__mro__ }}"}, CTX)
    with pytest.raises(FollowupError, match="line break"):
        render_step({"day": 0, "subject": "Hi\r\nBcc: evil@example.com", "body": "x"}, CTX)


# ----------------------------------------------------------------------- SMTP
def test_sender_delivers_to_the_catcher():
    catcher = SmtpCatcher().start()
    try:
        s = SmtpSender(SmtpConfig(host="127.0.0.1", port=catcher.port, starttls=False, sender="sales@example.com"))
        s.send(to="bo@example.com", subject="Hello", body="Body text", message_id="<m1@example.com>")
        assert len(catcher.messages) == 1
        m = catcher.messages[0]
        assert m["to"] == ["bo@example.com"] and m["msg"]["Message-ID"] == "<m1@example.com>"
        assert m["msg"]["Subject"] == "Hello"
    finally:
        catcher.stop()


def test_sender_with_smtp_down_raises_mail_error():
    s = SmtpSender(SmtpConfig(host="127.0.0.1", port=closed_port(), starttls=False, sender="sales@example.com", timeout=2))
    with pytest.raises(MailError):
        s.send(to="bo@example.com", subject="x", body="y", message_id="<m@example.com>")


# ----------------------------------------------------------------------- IMAP
def _reply(frm="bo@example.com", in_reply_to="<m1@example.com>", extra="") -> bytes:
    return (f"From: Bo Lee <{frm}>\r\nTo: sales@example.com\r\nSubject: Re: Hello\r\nMessage-ID: <r-{in_reply_to[1:5]}@example.com>\r\n"
            f"In-Reply-To: {in_reply_to}\r\n{extra}\r\nThanks, yes.\r\n").encode()


def test_imap_checker_reads_unseen_and_marks_seen():
    srv = ImapServer().start()
    try:
        srv.deliver(_reply())
        chk = ImapReplyChecker(ImapConfig(host="127.0.0.1", port=srv.port, username="sales", password="pw", ssl=False))
        got = chk.fetch_unseen()
        assert len(got) == 1 and got[0].from_addr == "bo@example.com" and got[0].in_reply_to == "<m1@example.com>"
        assert not got[0].automatic
        chk.mark_seen(got)
        assert chk.fetch_unseen() == []
    finally:
        srv.stop()


def test_imap_checker_recognises_an_out_of_office_reply():
    srv = ImapServer().start()
    try:
        srv.deliver(_reply(extra="Auto-Submitted: auto-replied\r\n"))
        chk = ImapReplyChecker(ImapConfig(host="127.0.0.1", port=srv.port, username="sales", password="pw", ssl=False))
        assert chk.fetch_unseen()[0].automatic
    finally:
        srv.stop()


def test_imap_down_and_bad_login_raise_mail_error():
    with pytest.raises(MailError):
        ImapReplyChecker(ImapConfig(host="127.0.0.1", port=closed_port(), username="a", password="b", ssl=False, timeout=2)).fetch_unseen()
    srv = ImapServer().start()
    try:
        with pytest.raises(MailError):
            ImapReplyChecker(ImapConfig(host="127.0.0.1", port=srv.port, username="sales", password="wrong", ssl=False)).fetch_unseen()
    finally:
        srv.stop()


# ------------------------------------------------------------------------ ICS
ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//example//EN
BEGIN:VEVENT
UID:evt-1@example.com
DTSTART:20270301T140000Z
DTEND:20270301T150000Z
SUMMARY:Kickoff call\\, scope review
LOCATION:Video call
ORGANIZER;CN=Owner:mailto:owner@example.com
ATTENDEE;CN=Bo Lee;PARTSTAT=ACCEPTED:mailto:Bo@Example.com
END:VEVENT
BEGIN:VEVENT
UID:evt-2@example.com
DTSTART;TZID=Europe/Berlin:20270302T100000
SUMMARY:A long
 folded line
ATTENDEE:mailto:bo@example.com
END:VEVENT
BEGIN:VEVENT
UID:evt-3@example.com
DTSTART;VALUE=DATE:20270303
SUMMARY:All day
STATUS:CANCELLED
END:VEVENT
BEGIN:VEVENT
SUMMARY:No uid or start
END:VEVENT
END:VCALENDAR
"""


def test_parse_ics_reads_events_unfolds_lines_and_skips_the_unusable():
    feed = cal.parse_ics(ICS)
    uids = [e.uid for e in feed.events]
    assert uids == ["evt-1@example.com", "evt-2@example.com"]
    e1, e2 = feed.events
    assert e1.starts_at.isoformat() == "2027-03-01T14:00:00+00:00"
    assert e1.summary == "Kickoff call, scope review" and "bo@example.com" in e1.attendees
    assert e1.organizer == "owner@example.com"
    assert e2.starts_at.isoformat() == "2027-03-02T09:00:00+00:00"  # Berlin is UTC+1 in March
    assert e2.summary == "A longfolded line"
    assert len(feed.skipped) == 2  # the cancelled event and the one with no uid/start


@pytest.mark.parametrize("text", ["", "<html>not a calendar</html>", "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\n", "\x00\x01garbage"])
def test_malformed_feed_is_an_error_not_a_crash(text):
    with pytest.raises(cal.CalendarError):
        cal.parse_ics(text)


def test_fetch_ics_feed_down_or_error_status_is_a_calendar_error():
    def boom(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(cal.CalendarError, match="could not fetch"):
        cal.fetch_ics("http://feed.example.com/a.ics", transport=ScriptedTransport(boom))
    with pytest.raises(cal.CalendarError, match="500"):
        cal.fetch_ics("http://feed.example.com/a.ics", transport=ScriptedTransport(lambda r: httpx.Response(500)))
    ok = cal.fetch_ics("http://feed.example.com/a.ics", transport=ScriptedTransport(lambda r: httpx.Response(200, text=ICS)))
    assert ok.startswith("BEGIN:VCALENDAR")


def test_fetch_ics_stops_reading_a_huge_feed_at_the_cap():
    """MAX_FEED_BYTES is a resource cap, not a post-mortem: a huge feed must stop being READ at
    roughly the cap, not be buffered whole and rejected afterwards. The handler serves 50 MB in
    64 KB chunks and counts the bytes the client actually pulled; the reader must stop at
    MAX_FEED_BYTES plus at most one chunk of slack."""
    served = 0
    chunk = b"A" * 65536

    def body():
        nonlocal served
        for _ in range(50 * 1024 * 1024 // len(chunk)):
            served += len(chunk)
            yield chunk

    def handler(request):
        return httpx.Response(200, content=body(), headers={"content-type": "text/calendar"})

    with pytest.raises(cal.CalendarError, match="larger than 5 MB"):
        cal.fetch_ics("http://feed.example.com/huge.ics", transport=ScriptedTransport(handler))
    assert served <= cal.MAX_FEED_BYTES + len(chunk), (
        f"the reader pulled {served} bytes before stopping: the cap is applied after full buffering")


# --------------------------------------------------------------- Google flag
def test_google_calendar_is_off_by_default_and_makes_no_calls(monkeypatch):
    for k in ("ASP_GOOGLE_CALENDAR_ENABLED", "ASP_GOOGLE_CALENDAR_TOKEN", "ASP_GOOGLE_CALENDAR_ID"):
        monkeypatch.delenv(k, raising=False)
    calls: list = []

    def spy(request):
        calls.append(request)
        return httpx.Response(200, json={"items": []})

    cfg = cal.GoogleConfig.from_env()
    assert cfg.enabled is False
    with pytest.raises(cal.GoogleCalendarDisabled):
        cal.fetch_google_events(cfg, transport=ScriptedTransport(spy))
    assert calls == []


def test_google_calendar_when_flag_on_maps_events(monkeypatch):
    seen: list = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"items": [
            {"id": "g1", "summary": "Review", "start": {"dateTime": "2027-03-04T09:00:00+01:00"},
             "end": {"dateTime": "2027-03-04T10:00:00+01:00"}, "organizer": {"email": "owner@example.com"},
             "attendees": [{"email": "Bo@example.com"}]},
            {"id": "g2", "status": "cancelled", "start": {"date": "2027-03-05"}},
        ]})

    cfg = cal.GoogleConfig(enabled=True, token="t", calendar_id="primary")
    events = cal.fetch_google_events(cfg, transport=ScriptedTransport(handler))
    assert len(seen) == 1 and seen[0].headers["authorization"] == "Bearer t"
    assert [e.uid for e in events] == ["g1"] and events[0].attendees == ["bo@example.com"]
    assert events[0].starts_at.isoformat() == "2027-03-04T08:00:00+00:00"


def test_google_calendar_error_status_is_a_calendar_error():
    cfg = cal.GoogleConfig(enabled=True, token="t", calendar_id="primary")
    with pytest.raises(cal.CalendarError, match="401"):
        cal.fetch_google_events(cfg, transport=ScriptedTransport(lambda r: httpx.Response(401)))


# ------------------------------------------------- recipient and URL hygiene
@pytest.mark.parametrize("bad", ["a@example.com, victim@example.org", "Bo Lee <bo@example.com>", "bo@example.com\nBcc: x@example.org",
                                 "bo@example.com\r\n", "a@example.com;b@example.org", "", "no-at-sign", "bo@@example.com", "bo @example.com"])
def test_only_one_bare_address_is_accepted(bad):
    from ai_sales_pipeline.followups.mail import parse_single_address
    with pytest.raises(FollowupError):
        parse_single_address(bad)


def test_one_bare_address_is_accepted_and_normalised():
    from ai_sales_pipeline.followups.mail import parse_single_address
    assert parse_single_address(" Bo@Example.com ") == "bo@example.com"


def test_sender_refuses_a_multi_recipient_to_and_sends_with_an_explicit_envelope():
    catcher = SmtpCatcher().start()
    try:
        s = SmtpSender(SmtpConfig(host="127.0.0.1", port=catcher.port, starttls=False, sender="sales@example.com"))
        with pytest.raises(MailError):
            s.send(to="a@example.com, victim@example.org", subject="x", body="y", message_id="<m@example.com>")
        assert catcher.messages == []
        s.send(to="bo@example.com", subject="x", body="y", message_id="<m2@example.com>")
        assert catcher.messages[0]["to"] == ["bo@example.com"]
    finally:
        catcher.stop()


def test_a_failed_fetch_error_never_carries_the_feed_url():
    url = "https://calendar.example.com/private/SECRETTOKEN123/basic.ics"

    def boom(request):
        raise httpx.ConnectError(f"cannot connect to {request.url}")
    with pytest.raises(cal.CalendarError) as ei:
        cal.fetch_ics(url, transport=ScriptedTransport(boom))
    assert "SECRETTOKEN123" not in str(ei.value) and "private" not in str(ei.value)
    assert "calendar.example.com" in str(ei.value) and "ConnectError" in str(ei.value)
