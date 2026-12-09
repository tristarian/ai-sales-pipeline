"""Schema, activity log and RLS proofs against a real Postgres."""

from __future__ import annotations

import uuid

import psycopg
import pytest

from ai_sales_pipeline.db import migrate
from tests.conftest import connect_as

TABLES = [
    "organizations", "contacts", "deals", "activities", "documents", "sequence_steps", "calendar_events",
    "proposals", "sequences", "tasks", "workflow_runs",
    "document_extractions", "extracted_fields", "deal_facts",
    "proposal_line_items", "invoices", "invoice_counters", "onboardings", "outbound_messages",
]
STAGES = ["lead", "qualified", "proposal", "negotiation", "won", "lost"]


def _org(conn, name=None):
    return conn.execute(
        "insert into organizations (name) values (%s) returning id", (name or f"Org {uuid.uuid4()}",)
    ).fetchone()[0]


def _deal(conn, org_id, stage="lead", value=1000):
    return conn.execute(
        "insert into deals (organization_id, title, stage, value, owner) values (%s,%s,%s,%s,%s) returning id",
        (org_id, "Website rebuild", stage, value, "owner-a"),
    ).fetchone()[0]


def test_all_tables_exist_and_migrate_is_idempotent(dsn):
    with psycopg.connect(dsn) as conn:
        have = {r[0] for r in conn.execute(
            "select table_name from information_schema.tables where table_schema='public'")}
    assert set(TABLES) <= have
    assert migrate(dsn) == []  # second run applies nothing


def test_every_table_has_rls_enabled_and_forced(dsn):
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "select relname, relrowsecurity, relforcerowsecurity from pg_class "
            "where relname = any(%s) and relkind='r'", (TABLES,)).fetchall()
    assert {r[0] for r in rows} == set(TABLES)
    assert all(r[1] and r[2] for r in rows), rows


def test_bad_stage_and_negative_value_refused_by_the_database(dsn):
    with connect_as(dsn, None) as conn:
        org = _org(conn)
        with pytest.raises(psycopg.errors.CheckViolation):
            _deal(conn, org, stage="almost-won")
        with pytest.raises(psycopg.errors.CheckViolation):
            _deal(conn, org, value=-5)
        for stage in STAGES:
            _deal(conn, org, stage=stage)


def test_contact_and_deal_writes_log_activities(dsn):
    with connect_as(dsn, None) as conn:
        org = _org(conn)
        cid = conn.execute(
            "insert into contacts (organization_id, full_name, email) values (%s,'Ada Park','ada@example.com') returning id",
            (org,)).fetchone()[0]
        did = _deal(conn, org)
        conn.execute("update contacts set title='CTO' where id=%s", (cid,))
        rows = conn.execute(
            "select kind, entity_type, summary from activities where contact_id=%s order by occurred_at, id", (cid,)
        ).fetchall()
        assert [r[0] for r in rows] == ["record_change", "record_change"]
        assert all(r[1] == "contact" for r in rows)
        assert "title" in rows[1][2]
        created = conn.execute(
            "select kind, entity_type from activities where deal_id=%s", (did,)).fetchall()
        assert created == [("record_change", "deal")]


def test_stage_change_is_logged_with_from_and_to(dsn):
    with connect_as(dsn, None) as conn:
        did = _deal(conn, _org(conn))
        conn.execute("update deals set stage='qualified' where id=%s", (did,))
        row = conn.execute(
            "select kind, detail from activities where deal_id=%s and kind='stage_change'", (did,)).fetchone()
        assert row[0] == "stage_change"
        assert row[1]["from"] == "lead" and row[1]["to"] == "qualified"
        # value change is a record_change, not a stage_change
        conn.execute("update deals set value=2500 where id=%s", (did,))
        n = conn.execute("select count(*) from activities where deal_id=%s and kind='stage_change'", (did,)).fetchone()[0]
        assert n == 1
        last = conn.execute(
            "select kind, detail from activities where deal_id=%s order by occurred_at desc, id desc limit 1", (did,)).fetchone()
        assert last[0] == "record_change" and "value" in last[1]["changed"]


def test_noop_update_logs_nothing(dsn):
    with connect_as(dsn, None) as conn:
        did = _deal(conn, _org(conn))
        before = conn.execute("select count(*) from activities where deal_id=%s", (did,)).fetchone()[0]
        conn.execute("update deals set stage=stage where id=%s", (did,))
        after = conn.execute("select count(*) from activities where deal_id=%s", (did,)).fetchone()[0]
        assert before == after


def test_actor_is_recorded_from_the_session_setting(dsn):
    with connect_as(dsn, None) as conn:
        conn.execute("select set_config('app.actor', 'sam@example.com', false)")
        did = _deal(conn, _org(conn))
        actor = conn.execute("select actor from activities where deal_id=%s", (did,)).fetchone()[0]
        assert actor == "sam@example.com"


def test_deleting_a_deal_keeps_its_history(dsn):
    with connect_as(dsn, None) as conn:
        did = _deal(conn, _org(conn))
        conn.execute("delete from deals where id=%s", (did,))
        rows = conn.execute(
            "select summary from activities where entity_type='deal' and entity_id=%s order by occurred_at, id",
            (did,)).fetchall()
        assert len(rows) == 2 and "deleted" in rows[1][0].lower()


# ------------------------------------------------------------------ RLS

@pytest.mark.parametrize("table", TABLES)
def test_agent_readonly_can_read_every_table(dsn, table):
    with connect_as(dsn, "agent_readonly") as conn:
        conn.execute(f"select count(*) from {table}").fetchone()


def test_agent_readonly_cannot_write(dsn):
    with connect_as(dsn, None) as su:
        org = _org(su)
        did = _deal(su, org)
    with connect_as(dsn, "agent_readonly") as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("insert into organizations (name) values ('x')")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("update deals set stage='won' where id=%s", (did,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("delete from deals where id=%s", (did,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("insert into tasks (title) values ('t')")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("insert into workflow_runs (workflow, trigger_event) values ('w','e')")
    with connect_as(dsn, None) as su:
        assert su.execute("select stage from deals where id=%s", (did,)).fetchone()[0] == "lead"


def test_agent_readonly_has_no_write_policy_even_if_a_grant_were_added(dsn):
    with connect_as(dsn, None) as su:
        for table in TABLES:
            su.execute(f"grant insert, update, delete on {table} to agent_readonly")
        try:
            org = _org(su)
            did = _deal(su, org)
            with connect_as(dsn, "agent_readonly") as conn:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute("insert into organizations (name) values ('y')")  # policy refuses (row security)
                assert conn.execute("update deals set stage='won' where id=%s", (did,)).rowcount == 0
                assert conn.execute("delete from deals where id=%s", (did,)).rowcount == 0
        finally:
            for table in TABLES:
                su.execute(f"revoke insert, update, delete on {table} from agent_readonly")


def test_member_writes_and_the_trigger_logs_it(dsn):
    with connect_as(dsn, "member") as conn:
        org = _org(conn)
        did = _deal(conn, org)
        conn.execute("update deals set stage='proposal' where id=%s", (did,))
        kinds = [r[0] for r in conn.execute(
            "select kind from activities where deal_id=%s order by occurred_at, id", (did,))]
        assert kinds == ["record_change", "stage_change"]
        conn.execute("insert into activities (kind, entity_type, deal_id, summary) values ('note','deal',%s,'called them')", (did,))


def test_member_cannot_delete_business_rows_or_rewrite_the_log(dsn):
    with connect_as(dsn, "member") as conn:
        did = _deal(conn, _org(conn))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("delete from deals where id=%s", (did,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("update activities set summary='edited' where deal_id=%s", (did,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("delete from activities where deal_id=%s", (did,))


def test_admin_can_do_everything(dsn):
    with connect_as(dsn, "admin") as conn:
        did = _deal(conn, _org(conn))
        conn.execute("delete from deals where id=%s", (did,))


# ------------------------------------------------------------------ accounts (P6)

def test_users_is_admin_only_with_rls_forced(dsn):
    with connect_as(dsn, None) as su:
        assert su.execute("select relrowsecurity, relforcerowsecurity from pg_class where relname='users'").fetchone() == (True, True)
    with connect_as(dsn, "admin") as conn:
        conn.execute("insert into users (email, full_name, role, password_hash) values ('a@example.com','A','member','$argon2id$x')")
        assert conn.execute("select count(*) from users").fetchone()[0] >= 1
    for role in ("member", "agent_readonly"):
        with connect_as(dsn, role) as conn:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("select count(*) from users")


def test_users_refuses_a_plain_text_password_and_a_duplicate_email(dsn):
    with connect_as(dsn, "admin") as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute("insert into users (email, full_name, role, password_hash) values ('b@example.com','B','member','plain')")
        conn.execute("insert into users (email, full_name, role, password_hash) values ('c@example.com','C','member','$argon2id$x')")
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("insert into users (email, full_name, role, password_hash) values ('c@example.com','C2','admin','$argon2id$y')")
