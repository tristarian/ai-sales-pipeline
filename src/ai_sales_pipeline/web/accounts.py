"""Create and update accounts. Only the admin role may write the users table, so this runs as admin."""

from __future__ import annotations

import psycopg

from . import auth

MIN_PASSWORD_CHARS = 10


def upsert_user(dsn: str, *, email: str, name: str, role: str, password: str) -> None:
    email = email.strip().lower()
    if not email or "@" not in email:
        raise ValueError("an account needs an email address")
    if not name.strip():
        raise ValueError("an account needs a name")
    if role not in ("admin", "member"):
        raise ValueError("role must be admin or member")
    if len(password) < MIN_PASSWORD_CHARS:
        raise ValueError(f"the password must be at least {MIN_PASSWORD_CHARS} characters")
    hashed = auth.hash_password(password)
    with psycopg.connect(dsn) as conn:
        conn.execute("set role admin")
        conn.execute(
            "insert into users (email, full_name, role, password_hash) values (%s,%s,%s,%s) "
            "on conflict (email) do update set full_name = excluded.full_name, role = excluded.role, "
            "password_hash = excluded.password_hash, active = true",
            (email, name.strip(), role, hashed))
