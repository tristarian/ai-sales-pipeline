"""Screens: the parts that need no database."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from ai_sales_pipeline.web import auth, queries
from tests.web_helpers import token
from ai_sales_pipeline.web.app import create_app, safe_next
from ai_sales_pipeline.web.render import proposal_html
from ai_sales_pipeline.web.settings import ConfigError, Settings

DSN = "postgresql://nobody@127.0.0.1:1/none"  # never connected to: these tests stop before any query


def settings(**kw) -> Settings:
    base = dict(database_url=DSN, secret_key="k" * 40, admin_password="pw-for-tests-123", cookie_secure=False)
    base.update(kw)
    return Settings(**base)


def test_app_refuses_to_start_without_a_signing_secret():
    with pytest.raises(ConfigError, match="ASP_SECRET_KEY is not set"):
        create_app(settings(secret_key=""))


def test_app_refuses_a_short_secret_and_a_missing_database_url():
    with pytest.raises(ConfigError, match="too short"):
        create_app(settings(secret_key="short"))
    with pytest.raises(ConfigError, match="ASP_DATABASE_URL"):
        create_app(settings(database_url=""))


def test_settings_from_env_reads_the_names_the_docs_give(monkeypatch):
    for k, v in {"ASP_DATABASE_URL": DSN, "ASP_SECRET_KEY": "s" * 40, "ASP_ADMIN_PASSWORD": "p", "ASP_COOKIE_SECURE": "0",
                 "ASP_SPEND_LOG": "/var/spend.jsonl", "ASP_SPEND_BUDGET_USD": "10"}.items():
        monkeypatch.setenv(k, v)
    s = Settings.from_env()
    assert (s.cookie_secure, s.spend_budget_usd, str(s.spend_log)) == (False, 10.0, "/var/spend.jsonl")
    monkeypatch.setenv("ASP_SPEND_BUDGET_USD", "ten")
    with pytest.raises(ConfigError):
        Settings.from_env()


@pytest.mark.parametrize("path", ["/board", "/deals", "/proposals", "/sequences", "/tasks", "/admin", "/"])
def test_no_session_redirects_to_login(path):
    client = TestClient(create_app(settings()), follow_redirects=False)
    r = client.get(path)
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login") or r.headers["location"] == "/board"
    if path != "/":
        assert r.headers["location"].startswith("/login")


def test_a_post_without_a_csrf_token_is_refused_before_anything_else():
    client = TestClient(create_app(settings()), follow_redirects=False)
    for path in ("/login", "/logout", "/deals", "/deals/00000000-0000-0000-0000-000000000000/stage",
                 "/proposals/00000000-0000-0000-0000-000000000000/approve",
                 "/sequences/steps/00000000-0000-0000-0000-000000000000/approve"):
        r = client.post(path, data={"login": "admin", "password": "pw-for-tests-123", "stage": "won"})
        assert r.status_code == 403, path


def test_a_post_with_a_wrong_csrf_token_is_refused():
    client = TestClient(create_app(settings()), follow_redirects=False)
    page = client.get("/login")
    assert page.status_code == 200
    r = client.post("/login", data={"login": "admin", "password": "pw-for-tests-123", "csrf_token": "not-the-token"})
    assert r.status_code == 403


def test_session_cookie_is_signed_http_only_and_marked_secure_by_default():
    client = TestClient(create_app(settings(cookie_secure=True)), base_url="https://testserver")
    cookie = client.get("/login").headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie


def test_pages_carry_security_headers():
    r = TestClient(create_app(settings())).get("/login")
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "script-src" not in csp  # scripts only from this site: no inline script is allowed


@pytest.mark.parametrize("value,expected", [("/deals/1", "/deals/1"), ("//evil.example", "/board"), ("https://evil.example", "/board"),
                                            ("/\\evil", "/board"), (None, "/board"), ("", "/board")])
def test_safe_next_only_allows_paths_on_this_site(value, expected):
    assert safe_next(value) == expected


def test_passwords_are_hashed_and_wrong_ones_fail():
    h = auth.hash_password("a-long-enough-password")
    assert h.startswith("$argon2") and "a-long-enough-password" not in h
    assert auth.verify_password(h, "a-long-enough-password")
    assert not auth.verify_password(h, "another-password")
    assert not auth.verify_password("not a hash", "x")
    assert auth.admin_hash("plain").startswith("$argon2") and auth.admin_hash(h) == h and auth.admin_hash(None) is None


def test_throttle_counts_the_attempt_before_the_check_returns_and_forgives_a_success():
    t = auth.LoginThrottle(account_limit=3, ip_limit=10, window_seconds=60, delay_seconds=30, global_threshold=100)
    assert [t.admit("1.1.1.1", "a") for _ in range(4)] == [True, True, True, False]  # the 4th is over the account limit
    assert t.admit("2.2.2.2", "a")  # the same account from another address is not locked
    t.forgive("2.2.2.2", "a")
    assert t.admit("2.2.2.2", "a")


def test_throttle_over_the_account_limit_lets_one_attempt_through_after_the_delay():
    t = auth.LoginThrottle(account_limit=2, ip_limit=10, window_seconds=60, delay_seconds=0.2)
    assert t.admit("1.1.1.1", "a") and t.admit("1.1.1.1", "a") and not t.admit("1.1.1.1", "a")
    import time

    time.sleep(0.25)
    assert t.admit("1.1.1.1", "a")      # a short delay later, one try (a right password signs in)
    assert not t.admit("1.1.1.1", "a")  # and only one


def test_throttle_ip_limit_is_hard_and_separate_from_the_account_limit():
    t = auth.LoginThrottle(account_limit=100, ip_limit=3, window_seconds=60, delay_seconds=0)
    assert [t.admit("9.9.9.9", f"user{i}") for i in range(5)] == [True, True, True, False, False]
    assert t.admit("8.8.8.8", "user0")


def test_many_addresses_guessing_one_account_are_slowed_past_the_global_threshold():
    t = auth.LoginThrottle(account_limit=5, ip_limit=50, window_seconds=60, delay_seconds=30,
                           global_threshold=4, global_base_delay=30, global_max_delay=60)
    got = [t.admit(f"198.51.100.{i}", "victim") for i in range(7)]  # a different address every time
    assert got == [True, True, True, True, False, False, False]
    assert t.admit("198.51.100.99", "someone-else")  # other accounts are not slowed


def test_the_delay_grows_but_is_capped_and_a_later_try_still_gets_through():
    import time

    t = auth.LoginThrottle(account_limit=5, ip_limit=50, window_seconds=60, delay_seconds=30,
                           global_threshold=2, global_base_delay=0.1, global_max_delay=0.4)
    assert t.admit("1.1.1.1", "a") and t.admit("1.1.1.2", "a") and not t.admit("1.1.1.3", "a")
    time.sleep(0.12)
    assert t.admit("1.1.1.3", "a")        # waited the first delay: one try is let through (a right password signs in)
    time.sleep(0.12)
    assert not t.admit("1.1.1.4", "a")    # the next delay is longer (0.2s)
    time.sleep(0.12)
    assert t.admit("1.1.1.4", "a")
    for _ in range(3):
        time.sleep(0.42)                   # the cap: never more than 0.4s however many guesses came before
        assert t.admit("1.1.1.5", "a")


def test_a_success_forgives_its_own_attempt_in_the_global_count_too():
    t = auth.LoginThrottle(global_threshold=2, global_base_delay=30)
    assert t.admit("1.1.1.1", "a")
    t.forgive("1.1.1.1", "a")
    assert t.admit("1.1.1.2", "a") and t.admit("1.1.1.3", "a") is True


def test_ipv6_addresses_in_one_slash_64_share_a_key_and_ipv4_is_unchanged():
    t = auth.LoginThrottle(account_limit=100, ip_limit=2, window_seconds=60, delay_seconds=0)
    assert t.admit("2001:db8:1:2::1", "a")
    assert t.admit("2001:db8:1:2:ffff:ffff:ffff:ffff", "b")
    assert not t.admit("2001:db8:1:2:abcd::9", "c")      # same /64: the same address as far as the limit goes
    assert t.admit("2001:db8:1:3::1", "a")               # the next /64 is a different network
    assert auth.throttle_address("2001:db8:1:2:ffff::1") == auth.throttle_address("2001:0db8:0001:0002::7")
    assert auth.throttle_address("203.0.113.9") == "203.0.113.9" and auth.throttle_address("unknown") == "unknown"


def test_client_ip_trusts_forwarding_headers_only_when_a_proxy_is_configured():
    assert auth.client_ip("10.0.0.5", "6.6.6.6, 7.7.7.7", trusted_proxy=False) == "10.0.0.5"
    assert auth.client_ip("10.0.0.5", "6.6.6.6, 7.7.7.7", trusted_proxy=True) == "7.7.7.7"  # the address the proxy itself saw
    assert auth.client_ip("10.0.0.5", None, trusted_proxy=True) == "10.0.0.5"
    assert auth.client_ip(None, None, trusted_proxy=False) == "unknown"


def test_trusted_proxy_is_off_by_default_and_read_from_the_environment(monkeypatch):
    assert Settings(database_url=DSN, secret_key="k" * 40).trusted_proxy is False
    monkeypatch.setenv("ASP_TRUSTED_PROXY", "1")
    assert Settings.from_env().trusted_proxy is True


def test_credential_fingerprint_changes_with_the_credential_and_the_secret():
    a = auth.fingerprint("secret-1", "hash-1")
    assert a == auth.fingerprint("secret-1", "hash-1") and a != auth.fingerprint("secret-1", "hash-2") and a != auth.fingerprint("secret-2", "hash-1")
    assert len(a) <= 32 and "hash-1" not in a


def test_initials():
    assert [auth.initials(n) for n in ("Maya Chen", "Priya", "", "anne-marie lee")] == ["MC", "P", "?", "AM"]


def test_proposal_html_marks_flags_and_escapes_everything_else():
    html = str(proposal_html("## Price\n\nPhase one is [[UNVERIFIED: $48,000]] and <script>x()</script> **bold** [[MISSING: start date]].\n\n- one\n- two\n"))
    assert '<span class="m-u">[[UNVERIFIED: $48,000]]</span>' in html
    assert '<span class="m-m">[[MISSING: start date]]</span>' in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<b>bold</b>" in html and "<h4>Price</h4>" in html and "<ul><li>one</li><li>two</li></ul>" in html


def test_money_dates_and_stage_names():
    assert queries.money(54500) == "$54,500" and queries.money(12.5) == "$12.50" and queries.money(900, "EUR") == "EUR 900"
    assert queries.stage_label("lead") == "New" and queries.stage_label("negotiation") == "Negotiation"
    today = date(2026, 12, 8)
    assert queries.when(datetime(2026, 12, 8, 9, 42), today) == "Today, 09:42"
    assert queries.when(datetime(2026, 12, 5, 16, 10), today) == "Dec 5, 16:10"
    assert queries.short_date(datetime(2026, 12, 8, 1, 0), today) == "Today" and queries.short_date(date(2026, 12, 3)) == "Dec 3"


def test_fact_text_reads_each_stored_shape():
    assert queries.fact_text("budget", {"amount": 48000, "currency": "USD"}) == "$48,000"
    assert queries.fact_text("dates", {"kickoff": "2027-02-01", "deadline": "2027-06-30"}) == "Kickoff February 1, 2027, deadline June 30, 2027"
    assert queries.fact_text("decision_makers", [{"name": "Dana", "title": "COO"}, {"name": "Rob", "title": None}]) == "Dana (COO), Rob"
    assert queries.fact_text("deliverables", ["a", "b"]) == "a, b" and queries.fact_text("scope", "x") == "x"


def test_spend_this_month_reads_only_this_months_rows(tmp_path):
    log = tmp_path / "spend.jsonl"
    log.write_text('{"ts":"2026-12-02T09:00:00Z","cost_usd":1.5}\n{"ts":"2026-11-30T09:00:00Z","cost_usd":9}\n\nnot json\n'
                   '{"ts":"2026-12-07T09:00:00Z","cost_usd":0.25}\n', encoding="utf-8")
    assert queries.spend_this_month(log, datetime(2026, 12, 8)) == {"total": 1.75}
    assert queries.spend_this_month(tmp_path / "missing.jsonl", datetime(2026, 12, 8)) is None
    assert queries.spend_this_month(None, datetime(2026, 12, 8)) is None


def test_icons_are_inline_svg_and_an_unknown_name_falls_back_to_a_circle():
    from ai_sales_pipeline.web.icons import icon

    assert str(icon("mail")).startswith("<svg") and "lucide-mail" in str(icon("mail")) and "<rect" in str(icon("mail"))
    assert "lucide-circle" in str(icon("no-such-icon"))


def test_pages_load_no_third_party_script():
    html = TestClient(create_app(settings())).get("/login").text
    assert "unpkg" not in html and "<script" not in html  # the sign-in page needs none


def test_ipv4_mapped_and_nat64_addresses_count_as_the_ipv4_address_they_carry():
    assert auth.throttle_address("::ffff:203.0.113.5") == "203.0.113.5"
    assert auth.throttle_address("64:ff9b::203.0.113.7") == "203.0.113.7"
    t = auth.LoginThrottle(account_limit=100, ip_limit=1, window_seconds=60, delay_seconds=0)
    assert t.admit("::ffff:203.0.113.5", "a")
    assert t.admit("::ffff:203.0.113.6", "a")        # a different IPv4 address: its own key, not one shared /64
    assert not t.admit("203.0.113.5", "a")           # the same address in plain form is the same key


def test_an_address_that_already_signed_in_is_not_slowed_by_a_spray_from_elsewhere():
    t = auth.LoginThrottle(account_limit=5, ip_limit=50, window_seconds=60, delay_seconds=30,
                           global_threshold=3, global_base_delay=30, global_max_delay=60)
    assert t.admit("192.0.2.10", "owner")
    t.forgive("192.0.2.10", "owner")                 # a successful sign-in from the owner's address
    sprayed = [t.admit(f"198.51.100.{i}", "owner") for i in range(8)]
    assert sprayed[:3] == [True, True, True] and not any(sprayed[3:])   # the spray is slowed
    assert t.admit("192.0.2.10", "owner")            # the owner's known address is not
    assert not t.admit("192.0.2.77", "owner")        # an address that never signed in is
