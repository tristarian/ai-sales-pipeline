"""Passwords, sessions and CSRF.

Passwords are stored and compared as argon2 hashes. The shared admin password comes from the environment; it is
hashed once at start (or taken as it is when it already is an argon2 hash) and every attempt is checked with the
hash verifier, never with ``==``. A session is a signed cookie (Starlette's SessionMiddleware, itsdangerous); it holds
the account id and the CSRF token, nothing else.
"""

from __future__ import annotations

import hashlib
import ipaddress
import hmac
import secrets
import threading
import time
from dataclasses import dataclass

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()
# A real hash of a random string: unknown accounts are checked against it so the time does not tell them apart.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))
BUILTIN_ADMIN_ID = "builtin-admin"


def hash_password(password: str) -> str:
    if not password:
        raise ValueError("a password cannot be empty")
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def verify_unknown(password: str) -> None:
    verify_password(_DUMMY_HASH, password)


def admin_hash(configured: str | None) -> str | None:
    """The hash the shared admin password is checked against."""
    if not configured:
        return None
    return configured if configured.startswith("$argon2") else _hasher.hash(configured)


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def tokens_match(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


def initials(name: str) -> str:
    parts = [p for p in name.replace("-", " ").split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


@dataclass(frozen=True)
class User:
    id: str
    name: str
    email: str
    role: str  # admin | member

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def initials(self) -> str:
        return initials(self.name)


class LoginThrottle:
    """Limit sign-in attempts. The attempt is counted when it is admitted, under one lock, before any password is
    checked, so attempts made at the same moment cannot all slip past the limit; a success is forgiven afterwards.

    Two separate limits: one per client address (hard), and one per account *and* address, so a stranger guessing
    someone's login cannot lock that person out from their own address. Over the account limit one attempt is let
    through each ``delay_seconds``: a right password signs in after a short wait, and guessing stays slow.

    Third, a count per account across every address: past ``global_threshold`` recent attempts each further one must wait
    longer than the last (``global_base_delay`` doubling, capped at ``global_max_delay``). There is no lockout, so the real
    owner still gets in, only slower, and a crowd of addresses cannot out-guess the cap. IPv6 addresses count by /64."""

    def __init__(self, account_limit: int = 5, ip_limit: int = 20, window_seconds: int = 300, delay_seconds: float = 3.0,
                 global_threshold: int = 12, global_base_delay: float = 2.0, global_max_delay: float = 60.0):
        self.account_limit = account_limit
        self.ip_limit = ip_limit
        self.window = window_seconds
        self.delay = delay_seconds
        self.global_threshold = global_threshold
        self.global_base_delay = global_base_delay
        self.global_max_delay = global_max_delay
        self._lock = threading.Lock()
        self._hits: dict[str, list[float]] = {}
        self._known: dict[str, float] = {}  # account|address -> when it last signed in; such an address skips the global delay

    def _recent(self, key: str, now: float) -> list[float]:
        fresh = [t for t in self._hits.get(key, []) if t > now - self.window]
        if fresh:
            self._hits[key] = fresh
        else:
            self._hits.pop(key, None)
        return fresh

    @staticmethod
    def _keys(ip: str, account: str) -> tuple[str, str, str]:
        addr = throttle_address(ip)
        return f"ip:{addr}", f"acct:{account}|{addr}", f"all:{account}"

    def admit(self, ip: str, account: str) -> bool:
        ip_key, acct_key, all_key = self._keys(ip, account)
        with self._lock:
            now = time.monotonic()
            ip_hits, acct_hits, all_hits = self._recent(ip_key, now), self._recent(acct_key, now), self._recent(all_key, now)
            if len(ip_hits) >= self.ip_limit:
                return False
            if len(acct_hits) >= self.account_limit and now - acct_hits[-1] < self.delay:
                return False
            if len(all_hits) >= self.global_threshold and not self._is_known(acct_key, now):
                wait = min(self.global_base_delay * 2 ** (len(all_hits) - self.global_threshold), self.global_max_delay)
                if now - all_hits[-1] < wait:
                    return False
            for key in (ip_key, acct_key, all_key):
                self._hits.setdefault(key, []).append(now)
            return True

    KNOWN_SECONDS = 30 * 86400

    def _is_known(self, acct_key: str, now: float) -> bool:
        at = self._known.get(acct_key)
        if at is not None and now - at > self.KNOWN_SECONDS:
            del self._known[acct_key]
            return False
        return at is not None

    def forgive(self, ip: str, account: str) -> None:
        """A successful sign-in: its attempt is not held against anyone, and this address is remembered for the account."""
        with self._lock:
            self._known[self._keys(ip, account)[1]] = time.monotonic()
            for key in self._keys(ip, account):
                if self._hits.get(key):
                    self._hits[key].pop()
                    if not self._hits[key]:
                        del self._hits[key]


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def throttle_address(ip: str) -> str:
    """The key an address counts under: IPv4 as it is, IPv6 as its /64 (one customer holds a whole /64)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 6:
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        if addr in _NAT64:  # 64:ff9b::/96 carries an IPv4 address in its last 32 bits
            return str(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def client_ip(peer: str | None, forwarded_for: str | None, *, trusted_proxy: bool) -> str:
    """The caller's address. A forwarding header is believed only when a trusted proxy is configured, and then only the
    last entry (the one our own proxy wrote); the rest are whatever the caller sent."""
    if trusted_proxy and forwarded_for:
        last = forwarded_for.split(",")[-1].strip()
        if last:
            return last
    return peer or "unknown"


def fingerprint(secret_key: str, credential: str) -> str:
    """A short value that changes when the credential does; stored in the session and checked on every request."""
    return hmac.new(secret_key.encode(), b"credential:" + credential.encode(), hashlib.sha256).hexdigest()[:24]
