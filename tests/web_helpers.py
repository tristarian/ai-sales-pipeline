"""Shared builders for the screens tests: an app on a scratch database, signed-in clients, rows to look at."""

from __future__ import annotations

import re

import psycopg
from fastapi.testclient import TestClient

from ai_sales_pipeline.web.accounts import upsert_user
from ai_sales_pipeline.web.app import create_app
from ai_sales_pipeline.web.settings import Settings

SECRET = "x" * 48
ADMIN_PW = "correct-horse-battery"
MEMBER_PW = "member-password-1"
CSRF_RX = re.compile(r'name="csrf_token" value="([^"]+)"')


def settings_for(dsn: str, **kw) -> Settings:
    base = dict(database_url=dsn, secret_key=SECRET, admin_password=ADMIN_PW, cookie_secure=False)
    base.update(kw)
    return Settings(**base)


def make_accounts(dsn: str) -> None:
    upsert_user(dsn, email="maya.chen@example.com", name="Maya Chen", role="admin", password=ADMIN_PW)
    upsert_user(dsn, email="daniel.okafor@example.com", name="Daniel Okafor", role="member", password=MEMBER_PW)


def token(html: str) -> str:
    m = CSRF_RX.search(html)
    assert m, "no csrf token on the page"
    return m.group(1)


def signed_in(app, email: str, password: str) -> tuple[TestClient, str]:
    """A client with a session for ``email``, and the CSRF token of that session."""
    client = TestClient(app, follow_redirects=False)
    page = client.get("/login")
    assert page.status_code == 200
    resp = client.post("/login", data={"login": email, "password": password, "csrf_token": token(page.text)})
    assert resp.status_code == 303, resp.text
    return client, token(client.get("/board").text)


def one_deal(conn: psycopg.Connection, *, stage="negotiation", org="Acme Ltd", title="Portal for Acme", value=12000, owner="Maya Chen"):
    org_id = conn.execute("insert into organizations (name) values (%s) on conflict (name) do update set name = excluded.name returning id",
                          (org,)).fetchone()[0]
    return conn.execute("insert into deals (organization_id, title, stage, value, owner) values (%s,%s,%s,%s,%s) returning id",
                        (org_id, title, stage, value, owner)).fetchone()[0]


def draft_proposal(conn: psycopg.Connection, deal_id, body: str, title="Proposal: Portal") -> str:
    return conn.execute("insert into proposals (deal_id, title, body, template, created_by) values (%s,%s,%s,'standard','test') returning id",
                        (deal_id, title, body)).fetchone()[0]
