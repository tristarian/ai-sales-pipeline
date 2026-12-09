"""Configuration read from the environment. The app refuses to start without a signing secret."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MIN_SECRET_CHARS = 32


class ConfigError(RuntimeError):
    """The app is not configured well enough to start."""


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str
    secret_key: str
    admin_password: str | None = None  # plain text or an argon2 hash; None turns the shared admin sign-in off
    admin_login: str = "admin"
    admin_name: str = "Administrator"
    cookie_secure: bool = True
    session_hours: int = 8
    spend_log: Path | None = None
    spend_budget_usd: float | None = None
    timezone: str = "UTC"
    trusted_proxy: bool = False  # believe X-Forwarded-For (the last entry) only behind a proxy you run
    login_delay_seconds: float = 3.0
    login_account_limit: int = 5
    login_ip_limit: int = 20
    login_global_threshold: int = 12
    login_global_base_delay_seconds: float = 2.0
    login_global_max_delay_seconds: float = 60.0

    @classmethod
    def from_env(cls) -> "Settings":
        budget = os.environ.get("ASP_SPEND_BUDGET_USD", "").strip()
        try:
            budget_val = float(budget) if budget else None
        except ValueError as exc:
            raise ConfigError("ASP_SPEND_BUDGET_USD must be a number") from exc
        log = os.environ.get("ASP_SPEND_LOG", "").strip()
        return cls(
            database_url=os.environ.get("ASP_DATABASE_URL", ""),
            secret_key=os.environ.get("ASP_SECRET_KEY", ""),
            admin_password=os.environ.get("ASP_ADMIN_PASSWORD") or None,
            admin_login=os.environ.get("ASP_ADMIN_LOGIN", "admin").strip().lower() or "admin",
            admin_name=os.environ.get("ASP_ADMIN_NAME", "Administrator").strip() or "Administrator",
            cookie_secure=_flag("ASP_COOKIE_SECURE", True),
            spend_log=Path(log) if log else None,
            spend_budget_usd=budget_val,
            trusted_proxy=_flag("ASP_TRUSTED_PROXY", False),
            timezone=os.environ.get("ASP_TIMEZONE", "UTC").strip() or "UTC",
        )

    def validate(self) -> None:
        if not self.secret_key:
            raise ConfigError("ASP_SECRET_KEY is not set: refusing to start without a signing secret")
        if len(self.secret_key) < MIN_SECRET_CHARS:
            raise ConfigError(f"ASP_SECRET_KEY is too short: use at least {MIN_SECRET_CHARS} characters")
        if not self.database_url:
            raise ConfigError("ASP_DATABASE_URL is not set")
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ConfigError(f"ASP_TIMEZONE {self.timezone!r} is not a known time zone") from exc
