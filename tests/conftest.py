"""Shared fixtures. Live Postgres tests are gated on ASP_TEST_DATABASE_URL;
without it they skip WITH the reason named, never silently."""

from __future__ import annotations

import os

import psycopg
import pytest

from ai_sales_pipeline.db import migrate


def scratch_dsn(database_url: str, db_name: str) -> str:
    """Swap the database name in a postgresql:// URL, keeping userinfo, host and query."""
    scheme, rest = database_url.split("://", 1)
    userinfo, at, hostpart = rest.rpartition("@")
    host, _, dbandquery = hostpart.partition("/")
    _, qmark, query = dbandquery.partition("?")
    prefix = f"{scheme}://{userinfo}{at}" if at else f"{scheme}://"
    suffix = f"?{query}" if query else ""
    return f"{prefix}{host}/{db_name}{suffix}"


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("ASP_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("ASP_TEST_DATABASE_URL not set: live Postgres tests skipped")
    return url


@pytest.fixture(scope="module")
def dsn(database_url, request):
    """A freshly migrated scratch database, dropped after the module."""
    name = f"asp_{request.module.__name__.rsplit('.', 1)[-1]}_{os.getpid()}"[:60]
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')
        conn.execute(f'create database "{name}"')
    url = scratch_dsn(database_url, name)
    migrate(url)
    yield url
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')


def connect_as(dsn: str, role: str | None) -> psycopg.Connection:
    conn = psycopg.connect(dsn, autocommit=True)
    if role:
        conn.execute(f"set role {role}")
    return conn
