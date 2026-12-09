"""Screens against a real Postgres: every page, the roles, CSRF, the review queue, the board drag, the sequence step."""

from __future__ import annotations

import psycopg
import pytest
from fastapi.testclient import TestClient

from ai_sales_pipeline.db import migrate
from ai_sales_pipeline.followups.sequences import start_sequence
from ai_sales_pipeline.web.app import create_app
from ai_sales_pipeline.web.sample import load_sample
from ai_sales_pipeline.workflows.runner import Runner
from ai_sales_pipeline.model import StubModel
from ai_sales_pipeline.workflows.engine import emit_pending_stage_changes
from tests import p5_helpers
from tests.web_helpers import (ADMIN_PW, MEMBER_PW, draft_proposal, make_accounts, one_deal, settings_for, signed_in, token)

ADMIN = "maya.chen@example.com"
MEMBER = "daniel.okafor@example.com"
FLAGGED = "## Price\n\nPhase one is [[UNVERIFIED: $48,000]] starting [[MISSING: start date]].\n"
CLEAN = "## Price\n\nPhase one is a fixed fee.\n"


@pytest.fixture(scope="module")
def conn(dsn):
    make_accounts(dsn)
    with psycopg.connect(dsn, autocommit=True) as c:
        yield c


@pytest.fixture(scope="module")
def app(dsn, conn):
    # the two P5 workflows only: neither needs a model, so a drag to Won can be run to the end
    return create_app(settings_for(dsn), registry=p5_helpers.registry())


@pytest.fixture()
def admin(app):
    return signed_in(app, ADMIN, ADMIN_PW)


@pytest.fixture()
def member(app):
    return signed_in(app, MEMBER, MEMBER_PW)


def status_of(conn, table, row_id):
    return conn.execute(f"select status from {table} where id = %s", (row_id,)).fetchone()[0]


# ----------------------------------------------------------------- sign in
def test_wrong_password_and_unknown_account_are_refused_the_same_way(app):
    client = TestClient(app, follow_redirects=False)
    t = token(client.get("/login").text)
    a = client.post("/login", data={"login": ADMIN, "password": "nope", "csrf_token": t})
    b = client.post("/login", data={"login": "nobody@example.com", "password": "nope", "csrf_token": t})
    assert a.status_code == b.status_code == 401
    assert "not right" in a.text and "not right" in b.text
    assert client.get("/board").status_code == 303


def test_the_shared_admin_sign_in_is_off_when_no_admin_password_is_configured(dsn, conn):
    client = TestClient(create_app(settings_for(dsn, admin_password=None)), follow_redirects=False)
    r = client.post("/login", data={"login": "admin", "password": "whatever", "csrf_token": token(client.get("/login").text)})
    assert r.status_code == 401


def test_the_shared_admin_password_signs_in_as_admin(app):
    client, _ = signed_in(app, "admin", ADMIN_PW)
    page = client.get("/admin")
    assert page.status_code == 200 and "Administrator" in page.text


def test_repeated_failures_lock_the_account_for_this_address_but_a_right_password_gets_in_after_a_short_delay(dsn, conn):
    import time

    client = TestClient(create_app(settings_for(dsn, login_delay_seconds=0.4)), follow_redirects=False)
    t = token(client.get("/login").text)
    codes = [client.post("/login", data={"login": ADMIN, "password": "bad", "csrf_token": t}).status_code for _ in range(6)]
    assert codes[:5] == [401] * 5 and codes[5] == 429
    assert client.post("/login", data={"login": ADMIN, "password": ADMIN_PW, "csrf_token": t}).status_code == 429  # too soon
    time.sleep(0.5)
    assert client.post("/login", data={"login": ADMIN, "password": ADMIN_PW, "csrf_token": t}).status_code == 303


def test_guessing_a_login_from_one_address_does_not_lock_the_real_user_out_elsewhere(dsn, conn):
    app = create_app(settings_for(dsn, login_delay_seconds=30))
    attacker = TestClient(app, follow_redirects=False, client=("203.0.113.9", 5000))
    t = token(attacker.get("/login").text)
    for _ in range(8):
        attacker.post("/login", data={"login": ADMIN, "password": "bad", "csrf_token": t})
    owner = TestClient(app, follow_redirects=False, client=("198.51.100.7", 5000))
    t2 = token(owner.get("/login").text)
    assert owner.post("/login", data={"login": ADMIN, "password": ADMIN_PW, "csrf_token": t2}).status_code == 303


def test_guesses_spread_over_many_addresses_slow_down_but_a_right_password_still_signs_in(dsn, conn):
    import time

    app = create_app(settings_for(dsn, login_global_threshold=3, login_global_base_delay_seconds=0.4, login_global_max_delay_seconds=0.4,
                                  login_delay_seconds=30))
    def post(ip, pw):
        c = TestClient(app, follow_redirects=False, client=(ip, 5000))
        return c.post("/login", data={"login": ADMIN, "password": pw, "csrf_token": token(c.get("/login").text)}).status_code
    assert [post(f"203.0.113.{i}", "bad") for i in range(3)] == [401, 401, 401]
    assert post("203.0.113.40", ADMIN_PW) == 429      # many addresses were guessing this account: even a right password waits
    time.sleep(0.5)
    assert post("203.0.113.41", ADMIN_PW) == 303      # and gets in after the short delay


def test_a_spoofed_forwarding_header_is_ignored_unless_a_proxy_is_trusted(dsn, conn):
    app = create_app(settings_for(dsn, login_delay_seconds=30))
    c = TestClient(app, follow_redirects=False, client=("203.0.113.9", 5000))
    t = token(c.get("/login").text)
    codes = [c.post("/login", data={"login": ADMIN, "password": "bad", "csrf_token": t}, headers={"X-Forwarded-For": f"10.1.1.{i}"}).status_code
             for i in range(7)]
    assert codes[5] == 429 and codes[6] == 429  # a new "address" in the header every time does not reset the count


def test_concurrent_wrong_guesses_are_counted_before_they_are_checked(dsn, conn, monkeypatch):
    """Twenty guesses at once: no more than the limit may reach the (slow) password check."""
    import threading
    import time

    from ai_sales_pipeline.web import auth

    checked = []
    real = auth.verify_password

    def slow(stored, pw):
        checked.append(pw)
        time.sleep(0.15)
        return real(stored, pw)

    monkeypatch.setattr(auth, "verify_password", slow)
    app = create_app(settings_for(dsn, login_delay_seconds=30))
    page = TestClient(app).get("/login")
    results, lock = [], threading.Lock()

    def attempt():
        c = TestClient(app, follow_redirects=False, client=("203.0.113.50", 5000))
        t = token(c.get("/login").text)
        r = c.post("/login", data={"login": MEMBER, "password": "wrong-guess", "csrf_token": t})
        with lock:
            results.append(r.status_code)

    del page
    checked.clear()
    threads = [threading.Thread(target=attempt) for _ in range(20)]
    [th.start() for th in threads]
    [th.join() for th in threads]
    assert len(results) == 20 and 0 < len(checked) <= 5, (len(checked), sorted(results))
    assert results.count(401) <= 5 and results.count(429) >= 15


def test_a_session_for_the_shared_admin_dies_when_the_password_is_unset_or_changed(app, dsn, conn):
    client, _ = signed_in(app, "admin", ADMIN_PW)
    assert client.get("/admin").status_code == 200
    for cfg in (dict(admin_password=None), dict(admin_password="a-different-admin-password")):
        other = TestClient(create_app(settings_for(dsn, **cfg)), follow_redirects=False)
        other.cookies.update(client.cookies)
        assert other.get("/admin").status_code == 303, cfg
    same = TestClient(create_app(settings_for(dsn)), follow_redirects=False)
    same.cookies.update(client.cookies)
    assert same.get("/admin").status_code == 200


def test_a_member_session_dies_when_that_members_password_changes(app, dsn, conn):
    from ai_sales_pipeline.web.accounts import upsert_user

    upsert_user(dsn, email="temp.person@example.com", name="Temp Person", role="member", password="first-password-1")
    client, _ = signed_in(app, "temp.person@example.com", "first-password-1")
    assert client.get("/board").status_code == 200
    upsert_user(dsn, email="temp.person@example.com", name="Temp Person", role="member", password="second-password-2")
    assert client.get("/board").status_code == 303


def test_signing_in_starts_a_new_session_and_logout_ends_it(app):
    client = TestClient(app, follow_redirects=False)
    before = token(client.get("/login").text)
    r = client.post("/login", data={"login": ADMIN, "password": ADMIN_PW, "csrf_token": before, "next": "/proposals"})
    assert r.status_code == 303 and r.headers["location"] == "/proposals"
    after = token(client.get("/board").text)
    assert after != before
    assert client.post("/logout", data={"csrf_token": after}).status_code == 303
    assert client.get("/board").status_code == 303


def test_a_removed_account_loses_its_session(app, dsn, conn):
    client, _ = signed_in(app, MEMBER, MEMBER_PW)
    assert client.get("/board").status_code == 200
    conn.execute("set role admin")
    conn.execute("update users set active = false where email = %s", (MEMBER,))
    conn.execute("reset role")
    try:
        assert client.get("/board").status_code == 303
    finally:
        conn.execute("update users set active = true where email = %s", (MEMBER,))


# --------------------------------------------------------------- every page
def test_every_page_renders_for_an_admin(admin, conn):
    client, _ = admin
    deal = one_deal(conn, org="Render Org", title="Render deal")
    draft_proposal(conn, deal, FLAGGED)
    for path, needle in [("/board", "Render Org"), ("/deals", "Render Org"), (f"/deals/{deal}", "Render deal"),
                         ("/proposals", "Proposal review"), ("/sequences", "Active sequences"), ("/tasks", "Task"),
                         ("/admin", "Workflow registry"), ("/deals/new", "Create deal")]:
        r = client.get(path)
        assert r.status_code == 200, path
        assert needle in r.text, path
        assert "Maya Chen" in r.text  # the signed-in person is shown in the sidebar


def test_the_board_shows_the_six_columns_with_new_for_lead(admin, conn):
    client, _ = admin
    one_deal(conn, stage="lead", org="Lead Org", title="Lead deal", value=1500)
    html = client.get("/board").text
    for label in ("New", "Qualified", "Proposal", "Negotiation", "Won", "Lost"):
        assert f"<b>{label}</b>" in html
    assert "Lead Org" in html and "$1,500" in html and "lead</b>" not in html


def test_unknown_deal_and_malformed_ids_are_404(admin):
    client, _ = admin
    assert client.get("/deals/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.get("/deals/not-a-uuid").status_code == 404


def test_new_deal_creates_a_lead_owned_by_the_signed_in_person(member, conn):
    client, csrf = member
    r = client.post("/deals", data={"organization": "Created Org", "title": "Created deal", "value": "2500", "csrf_token": csrf})
    assert r.status_code == 303
    row = conn.execute("select stage, owner, value from deals where title = 'Created deal'").fetchone()
    assert row == ("lead", "Daniel Okafor", 2500)
    bad = client.post("/deals", data={"organization": "", "title": "x", "value": "-1", "csrf_token": csrf})
    assert bad.status_code == 422


def test_search_finds_deals_by_organization_title_and_document(admin, conn):
    client, _ = admin
    d = one_deal(conn, org="Searchable Co", title="Unique widget")
    conn.execute("insert into documents (deal_id, kind, format, title, filename, content) values (%s,'other','txt','Zebra memo','zebra.txt','x')", (d,))
    for q in ("Searchable", "widget", "zebra"):
        assert "Searchable Co" in client.get("/deals", params={"q": q}).text
    assert "No deals match" in client.get("/deals", params={"q": "zzzz-nothing"}).text


# ------------------------------------------------------------------- roles
def test_a_member_is_refused_the_admin_page_and_does_not_see_its_link(member):
    client, _ = member
    r = client.get("/admin")
    assert r.status_code == 403
    assert "Workflow registry" not in r.text
    board = client.get("/board").text
    assert 'href="/admin"' not in board and "Member" in board


def test_the_users_table_hides_every_hash_from_members_and_pages(admin, member, conn, dsn):
    assert "$argon2" not in admin[0].get("/admin").text
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("set role member")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select password_hash from users")
        c.execute("reset role")
        c.execute("set role agent_readonly")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select 1 from users")
    forced = conn.execute("select relrowsecurity, relforcerowsecurity from pg_class where relname = 'users'").fetchone()
    assert forced == (True, True)


def test_the_web_roles_are_the_database_roles(member, conn, dsn):
    """A member cannot delete: the board's database role is the member role, so the missing delete policy applies."""
    d = one_deal(conn, org="Role Org", title="Role deal")
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("set role member")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("delete from deals where id = %s", (d,))


# -------------------------------------------------------------------- csrf
def test_every_post_needs_the_csrf_token_and_changes_nothing_without_it(admin, conn):
    client, csrf = admin
    deal = one_deal(conn, stage="qualified", org="Csrf Org", title="Csrf deal")
    prop = draft_proposal(conn, deal, CLEAN)
    sid = start_sequence(conn, name="s", contact_id=p5_helpers.world(conn, proposal=None)["contact"], started_by="t")
    step = conn.execute("select id from sequence_steps where sequence_id = %s order by position", (sid,)).fetchone()[0]
    for path, data in [(f"/deals/{deal}/stage", {"stage": "won"}), (f"/proposals/{prop}/approve", {"acknowledge": "1"}),
                       (f"/proposals/{prop}/reject", {}), (f"/sequences/steps/{step}/approve", {}), ("/deals", {"organization": "x", "title": "y"})]:
        assert client.post(path, data=data).status_code == 403, path
        assert client.post(path, data=data, headers={"X-CSRF-Token": "wrong"}).status_code == 403, path
    assert conn.execute("select stage from deals where id = %s", (deal,)).fetchone()[0] == "qualified"
    assert status_of(conn, "proposals", prop) == "draft" and status_of(conn, "sequence_steps", step) == "pending"


def test_the_csrf_token_may_come_in_the_header_as_htmx_sends_it(admin, conn):
    client, csrf = admin
    deal = one_deal(conn, stage="lead", org="Header Org", title="Header deal")
    r = client.post(f"/deals/{deal}/stage", data={"stage": "qualified"}, headers={"X-CSRF-Token": csrf, "HX-Request": "true"})
    assert r.status_code == 200
    assert conn.execute("select stage from deals where id = %s", (deal,)).fetchone()[0] == "qualified"


# --------------------------------------------------------- the review queue
def test_the_approve_button_is_disabled_while_flags_are_open_and_the_server_agrees(admin, conn):
    client, csrf = admin
    deal = one_deal(conn, org="Flag Org", title="Flag deal")
    prop = draft_proposal(conn, deal, FLAGGED)
    page = client.get(f"/proposals?id={prop}").text
    approve_btn = page.split('id="approve"')[1].split(">")[0]
    assert "disabled" in approve_btn
    assert 'name="acknowledge"' in page and "2 flags in this draft" in page and "Review each flag before approving" in page
    assert 'class="m-u"' in page and 'class="m-m"' in page
    # the server refuses it too, with the reason, and nothing changes
    r = client.post(f"/proposals/{prop}/approve", data={"csrf_token": csrf})
    assert r.status_code == 409 and "flag" in r.text
    assert status_of(conn, "proposals", prop) == "draft"
    # acknowledged: it goes through, and the reviewer is the signed-in person
    r = client.post(f"/proposals/{prop}/approve", data={"csrf_token": csrf, "acknowledge": "1"})
    assert r.status_code == 303
    assert conn.execute("select status, reviewed_by, flags_acknowledged from proposals where id = %s", (prop,)).fetchone() == ("approved", "Maya Chen", True)


def test_a_draft_without_flags_can_be_approved_straight_away(admin, conn):
    client, csrf = admin
    prop = draft_proposal(conn, one_deal(conn, org="Clean Org", title="Clean deal"), CLEAN)
    page = client.get(f"/proposals?id={prop}").text
    assert "disabled" not in page.split('id="approve"')[1].split(">")[0]
    assert client.post(f"/proposals/{prop}/approve", data={"csrf_token": csrf}).status_code == 303
    assert status_of(conn, "proposals", prop) == "approved"


def test_export_is_refused_before_approval_and_works_after(admin, conn):
    client, csrf = admin
    prop = draft_proposal(conn, one_deal(conn, org="Export Org", title="Export deal"), CLEAN)
    page = client.get(f"/proposals?id={prop}").text
    assert "Approve first" in page and f"/proposals/{prop}/export/pdf" not in page
    assert client.get(f"/proposals/{prop}/export/pdf").status_code == 409
    assert client.get(f"/proposals/{prop}/export/docx").status_code == 409
    client.post(f"/proposals/{prop}/approve", data={"csrf_token": csrf})
    pdf = client.get(f"/proposals/{prop}/export/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF") and "attachment" in pdf.headers["content-disposition"]
    docx = client.get(f"/proposals/{prop}/export/docx")
    assert docx.status_code == 200 and docx.content.startswith(b"PK")
    assert f"/proposals/{prop}/export/pdf" in client.get(f"/proposals?id={prop}").text
    assert client.get(f"/proposals/{prop}/export/exe").status_code == 404
    assert client.get("/proposals/not-a-uuid/export/pdf").status_code == 404


def test_reject_records_the_reviewer_and_ends_the_draft(member, conn):
    client, csrf = member
    prop = draft_proposal(conn, one_deal(conn, org="Reject Org", title="Reject deal"), FLAGGED)
    assert client.post(f"/proposals/{prop}/reject", data={"csrf_token": csrf, "note": "too vague"}).status_code == 303
    assert conn.execute("select status, reviewed_by, review_note from proposals where id = %s", (prop,)).fetchone() == ("rejected", "Daniel Okafor", "too vague")
    assert client.post(f"/proposals/{prop}/approve", data={"csrf_token": csrf, "acknowledge": "1"}).status_code == 409
    assert client.get(f"/proposals/{prop}/export/pdf").status_code == 409


def test_flagged_text_cannot_inject_markup(admin, conn):
    client, _ = admin
    prop = draft_proposal(conn, one_deal(conn, org="Xss Org", title="Xss deal"), "## <img src=x onerror=alert(1)>\n\n<script>alert(1)</script>\n")
    page = client.get(f"/proposals?id={prop}").text
    assert "<script>alert(1)</script>" not in page and "<img src=x" not in page and "&lt;script&gt;" in page


# ------------------------------------------------------------- the board drag
def test_a_drag_to_won_stops_the_sequence_and_queues_the_won_deal_workflows(admin, conn, dsn):
    client, csrf = admin
    w = p5_helpers.world(conn, stage="negotiation")
    sid = start_sequence(conn, name="follow-up", contact_id=w["contact"], deal_id=w["deal"], started_by="t")
    assert conn.execute("select status from sequences where id = %s", (sid,)).fetchone()[0] == "active"
    r = client.post(f"/deals/{w['deal']}/stage", data={"stage": "won"}, headers={"X-CSRF-Token": csrf, "HX-Request": "true"})
    assert r.status_code == 200 and 'id="board"' in r.text
    assert conn.execute("select stage from deals where id = %s", (w["deal"],)).fetchone()[0] == "won"
    # the P4 trigger stopped the sequence and cancelled its steps
    assert conn.execute("select status, stop_reason from sequences where id = %s", (sid,)).fetchone() == ("stopped", "deal stage changed from negotiation to won")
    assert {s for (s,) in conn.execute("select status from sequence_steps where sequence_id = %s", (sid,))} == {"cancelled"}
    # the stage change was logged under the signed-in person's name
    assert conn.execute("select actor from activities where deal_id = %s and kind = 'stage_change'", (w["deal"],)).fetchone()[0] == "Maya Chen"
    # the P5 workflows were queued by this request: one run each
    queued = {r[0] for r in conn.execute("select workflow from workflow_runs where status = 'queued' and payload ->> 'deal_id' = %s", (str(w["deal"]),))}
    assert queued == {"invoice_generation", "client_onboarding"}
    # and they run, as they do for any other won deal: onboarding tasks exist and an invoice draft is waiting for review
    Runner(dsn, p5_helpers.registry(), StubModel([])).run_until_empty()
    assert conn.execute("select count(*) from tasks where deal_id = %s", (w["deal"],)).fetchone()[0] > 0
    assert conn.execute("select count(*) from invoices where deal_id = %s", (w["deal"],)).fetchone()[0] == 1


def test_dragging_a_card_onto_its_own_column_changes_nothing(admin, conn):
    client, csrf = admin
    d = one_deal(conn, stage="qualified", org="Same Org", title="Same deal")
    before = conn.execute("select count(*) from activities where deal_id = %s", (d,)).fetchone()[0]
    assert client.post(f"/deals/{d}/stage", data={"stage": "qualified"}, headers={"X-CSRF-Token": csrf}).status_code == 200
    assert conn.execute("select count(*) from activities where deal_id = %s", (d,)).fetchone()[0] == before


def test_a_member_can_drag_and_a_bad_stage_or_deal_is_refused(member, conn):
    client, csrf = member
    d = one_deal(conn, stage="lead", org="Member Org", title="Member deal")
    assert client.post(f"/deals/{d}/stage", data={"stage": "proposal"}, headers={"X-CSRF-Token": csrf}).status_code == 200
    assert conn.execute("select stage from deals where id = %s", (d,)).fetchone()[0] == "proposal"
    assert client.post(f"/deals/{d}/stage", data={"stage": "archived"}, headers={"X-CSRF-Token": csrf}).status_code == 422
    assert client.post("/deals/00000000-0000-0000-0000-000000000000/stage", data={"stage": "won"}, headers={"X-CSRF-Token": csrf}).status_code == 404
    assert conn.execute("select stage from deals where id = %s", (d,)).fetchone()[0] == "proposal"


def test_dragging_back_out_of_won_goes_through_the_same_code_path(admin, conn):
    client, csrf = admin
    w = p5_helpers.world(conn, stage="won")
    r = client.post(f"/deals/{w['deal']}/stage", data={"stage": "negotiation"}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    assert conn.execute("select count(*) from workflow_runs where payload ->> 'deal_id' = %s and payload ->> 'to_stage' = 'negotiation'",
                        (str(w["deal"]),)).fetchone()[0] == 2  # both listeners record it (as skipped runs once they run)


# ------------------------------------------------------------ sequences
def _sequence(conn, org="Seq Org"):
    w = p5_helpers.world(conn, proposal=None, stage="proposal")
    sid = start_sequence(conn, name="Seq", contact_id=w["contact"], deal_id=w["deal"], started_by="t")
    return sid, [r[0] for r in conn.execute("select id from sequence_steps where sequence_id = %s order by position", (sid,))]


def test_the_sequence_page_lists_steps_and_approving_one_works(admin, conn):
    client, csrf = admin
    sid, steps = _sequence(conn)
    page = client.get(f"/sequences?open={sid}").text
    assert "Pending approval" in page and "Approve step" in page and "Step 1 of 3" in page and "No send scheduled" in page
    r = client.post(f"/sequences/steps/{steps[0]}/approve", data={"csrf_token": csrf})
    assert r.status_code == 303 and r.headers["location"] == f"/sequences?open={sid}"
    assert conn.execute("select status, approved_by from sequence_steps where id = %s", (steps[0],)).fetchone() == ("approved", "Maya Chen")
    page = client.get(r.headers["location"]).text
    assert "Scheduled" in page and "Next send" in page
    again = client.post(f"/sequences/steps/{steps[0]}/approve", data={"csrf_token": csrf})
    assert again.status_code == 409 and "pending" in again.text


def test_a_stopped_sequence_shows_why_and_offers_no_approve_button(admin, conn):
    client, _ = admin
    sid, steps = _sequence(conn)
    conn.execute("update sequences set status = 'stopped', stop_reason = 'contact replied 2 Dec' where id = %s", (sid,))
    page = client.get(f"/sequences?open={sid}").text
    assert "Stopped: contact replied 2 Dec" in page and "Approve step" not in page and "No send scheduled" in page
    step = steps[0]
    assert client.post(f"/sequences/steps/{step}/approve", data={"csrf_token": client.get("/board").text and token(client.get("/board").text)}).status_code == 409


def test_a_member_can_approve_a_step(member, conn):
    client, csrf = member
    _, steps = _sequence(conn)
    assert client.post(f"/sequences/steps/{steps[1]}/approve", data={"csrf_token": csrf}).status_code == 303
    assert conn.execute("select approved_by from sequence_steps where id = %s", (steps[1],)).fetchone()[0] == "Daniel Okafor"


# ---------------------------------------------------------------- the admin page
def test_admin_says_not_configured_when_there_is_no_spend_log_or_connection(dsn, conn, monkeypatch):
    for k in ("ASP_SMTP_HOST", "ASP_IMAP_HOST", "ASP_GOOGLE_CALENDAR_ENABLED"):
        monkeypatch.delenv(k, raising=False)
    client, _ = signed_in(create_app(settings_for(dsn)), ADMIN, ADMIN_PW)
    html = client.get("/admin").text
    assert "Model spend this month" in html and html.count("Not configured") == 4  # spend, SMTP, IMAP, calendar
    assert "Configured</span>" not in html.replace("Not configured</span>", "")


def test_admin_reads_the_real_spend_log_and_connection_settings(dsn, conn, tmp_path, monkeypatch):
    from datetime import UTC, datetime

    stamp = datetime.now(UTC).strftime("%Y-%m")
    log = tmp_path / "spend.jsonl"
    log.write_text(f'{{"ts":"{stamp}-02T09:00:00Z","cost_usd":3.0}}\n{{"ts":"{stamp}-03T09:00:00Z","cost_usd":0.84}}\n{{"ts":"2001-01-01T00:00:00Z","cost_usd":50}}\n')
    monkeypatch.setenv("ASP_SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("ASP_SMTP_PORT", "587")
    monkeypatch.setenv("ASP_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("ASP_IMAP_PASSWORD", "never-shown-secret")
    monkeypatch.setenv("ASP_SMTP_PASSWORD", "never-shown-secret-2")
    app = create_app(settings_for(dsn, spend_log=log, spend_budget_usd=10.0))
    html = signed_in(app, ADMIN, ADMIN_PW)[0].get("/admin").text
    assert "$3.84" in html and "of $10.00 budget" in html and "38% used" in html and "$6.16 remaining" in html
    assert "smtp.example.com:587" in html and "imap.example.com:993" in html
    assert "never-shown-secret" not in html
    assert html.count("Not configured") == 1  # only the calendar


def test_admin_lists_accounts_and_the_registry_with_its_last_runs(admin, conn):
    client, _ = admin
    conn.execute("insert into workflow_runs (workflow, trigger_event, trigger_key, status, finished_at) values ('invoice_generation','deal.stage_changed','admin-test','awaiting_review', now())")
    html = client.get("/admin").text
    assert "Daniel Okafor" in html and "daniel.okafor@example.com" in html and ">Member<" in html and ">Admin<" in html
    assert "invoice_generation" in html and "client_onboarding" in html and "Deal moves to Won" in html and "Awaiting review" in html


# ------------------------------------------------------------ the sample dataset
def test_the_sample_dataset_loads_once_and_every_page_reads_it(dsn):
    import uuid
    from tests.conftest import scratch_dsn
    name = f"asp_sample_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(f'create database "{name}"')
    try:
        sdsn = scratch_dsn(dsn, name)
        migrate(sdsn)
        counts = load_sample(sdsn, password="sample-password-1", spend_log=None)
        assert counts["deals"] == 14 and counts["proposals"] == 6 and counts["sequences"] == 5 and counts["users"] == 4
        assert load_sample(sdsn, password="sample-password-1") == {}
        client, _ = signed_in(create_app(settings_for(sdsn)), "maya.chen@example.com", "sample-password-1")
        board = client.get("/board").text
        for needle in ("$54,500", "$115,000", "$120,000", "$160,000", "$151,500", "$35,000", "Cedarline Foods", "33 days in stage", "1 day in stage"):
            assert needle in board, needle
        assert board.count('title="Open questions"') == 3
        with psycopg.connect(sdsn) as c:
            kestrel = c.execute("select id from deals where title = 'Field reporting platform'").fetchone()[0]
        deal = client.get(f"/deals/{kestrel}").text
        for needle in ("Email received", "Document uploaded", "Stage change", "Phase one budget: $48,000 to $60,000", "3 open", "Kickoff notes.docx", "rfp-brief-v2.pdf"):
            assert needle in deal, needle
        props = client.get("/proposals").text
        assert "Draft" in props and "Approved" in props and "Sent" in props and "Rejected" in props and "2 flags in this draft" in props
        seqs = client.get("/sequences").text
        assert "Step 2 of 3" in seqs and "Pending approval" in seqs and "Stopped: contact replied" in seqs and "5 sequences" in seqs
    finally:
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f'drop database if exists "{name}" with (force)')
