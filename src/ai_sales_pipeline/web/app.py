"""The web application: sign-in, CSRF, roles, and the five screens plus their small neighbours (deal list, tasks)."""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import psycopg
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from ..followups import FollowupError, sequences
from ..followups.mail import ImapConfig, SmtpConfig
from ..followups.calendar import GoogleConfig
from ..proposals import ProposalError, review_queue
from ..proposals.export import export_proposal
from ..workflows import default_registry
from ..workflows.engine import emit_pending_stage_changes
from ..workflows.registry import Registry
from . import auth, queries
from .db import connection, one, rows
from .icons import icon
from .render import proposal_html
from .settings import Settings

HERE = Path(__file__).parent
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
NAV = (("board", "Board", "layout-dashboard", "/board"), ("deals", "Deals", "briefcase", "/deals"),
       ("proposals", "Proposals", "file-text", "/proposals"), ("sequences", "Sequences", "mail", "/sequences"),
       ("tasks", "Tasks", "check-square", "/tasks"), ("admin", "Admin", "settings", "/admin"))
EXPORT_TYPES = {"pdf": "application/pdf",
                "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


class LoginRequired(Exception):
    pass


UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def need_uuid(value: str) -> str:
    if not UUID.fullmatch(value or ""):
        raise HTTPException(404, "not found")
    return value


def safe_next(value: str | None) -> str:
    """Only a path on this site is a valid place to go after signing in."""
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value and "\n" not in value:
        return value
    return "/board"


def create_app(settings: Settings | None = None, registry: Registry | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.validate()
    registry = registry or default_registry()
    admin_hash = auth.admin_hash(settings.admin_password)
    throttle = auth.LoginThrottle(settings.login_account_limit, settings.login_ip_limit, delay_seconds=settings.login_delay_seconds,
                                 global_threshold=settings.login_global_threshold, global_base_delay=settings.login_global_base_delay_seconds,
                                 global_max_delay=settings.login_global_max_delay_seconds)
    tz = ZoneInfo(settings.timezone)

    # ------------------------------------------------------------ csrf
    async def csrf_guard(request: Request) -> None:
        if request.method in SAFE_METHODS:
            return
        expected = request.session.get("csrf")
        sent = request.headers.get("x-csrf-token")
        if not sent:
            form = await request.form()
            value = form.get("csrf_token")
            sent = value if isinstance(value, str) else None
        if not auth.tokens_match(expected, sent):
            raise HTTPException(403, "CSRF token missing or wrong")

    app = FastAPI(title="Pipeline", docs_url=None, redoc_url=None, openapi_url=None, dependencies=[Depends(csrf_guard)])
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="asp_session",
                       max_age=settings.session_hours * 3600, same_site="lax", https_only=settings.cookie_secure)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.state.settings = settings
    app.state.registry = registry

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("Cache-Control", "no-store")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src https://fonts.gstatic.com; img-src 'self' data:; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        return resp

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired):
        if request.headers.get("hx-request"):
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(target, safe='/')}" if request.method == "GET" else "/login", status_code=303)

    # ------------------------------------------------------------ helpers
    def csrf_token(request: Request) -> str:
        if not request.session.get("csrf"):
            request.session["csrf"] = auth.new_csrf_token()
        return request.session["csrf"]

    def lookup_account(*, email: str | None = None, account_id: str | None = None) -> dict[str, Any] | None:
        """Accounts live in a table only the admin role can read, so the lookup runs as admin."""
        with connection(settings.database_url, "admin", "sign-in", settings.timezone) as conn:
            if account_id is not None:
                return one(conn.execute("select id, email, full_name, role, password_hash from users where id::text = %s and active", (account_id,)))
            return one(conn.execute("select id, email, full_name, role, password_hash from users where email = %s and active", (email,)))

    def current_user(request: Request) -> auth.User:
        uid = request.session.get("uid")
        if not uid:
            raise LoginRequired()
        if uid == auth.BUILTIN_ADMIN_ID:
            # the shared admin session lasts only while that password is set and unchanged
            if not admin_hash or not auth.tokens_match(request.session.get("fp"), auth.fingerprint(settings.secret_key, settings.admin_password or "")):
                request.session.clear()
                raise LoginRequired()
            return auth.User(uid, settings.admin_name, settings.admin_login, "admin")
        acct = lookup_account(account_id=str(uid)) if UUID.fullmatch(str(uid)) else None
        if acct is None or not auth.tokens_match(request.session.get("fp"), auth.fingerprint(settings.secret_key, acct["password_hash"])):
            request.session.clear()
            raise LoginRequired()
        return auth.User(str(acct["id"]), acct["full_name"], acct["email"], acct["role"])

    def admin_user(user: auth.User = Depends(current_user)) -> auth.User:
        if not user.is_admin:
            raise HTTPException(403, "Admin only")
        return user

    def db(user: auth.User):
        return connection(settings.database_url, user.role, user.name, settings.timezone)

    def today() -> Any:
        return datetime.now(tz).date()

    def page(request: Request, name: str, user: auth.User | None, *, status: int = 200, **ctx: Any) -> HTMLResponse:
        ctx.update(request=request, user=user, csrf=csrf_token(request), nav=NAV, today=today(), q=ctx.get("q", ""),
                   stage_label=queries.stage_label, money=queries.money, when=queries.when, short_date=queries.short_date,
                   initials=auth.initials, icon=icon)
        return templates.TemplateResponse(request, name, ctx, status_code=status)

    # ------------------------------------------------------------ sign in
    @app.get("/", include_in_schema=False)
    def root():
        return RedirectResponse("/board", status_code=303)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str = "/board"):
        return page(request, "login.html", None, title="Sign in", next=safe_next(next), error=None)

    @app.post("/login")
    def login(request: Request, login: str = Form(""), password: str = Form(""), next: str = Form("/board")):
        ident = login.strip().lower()
        ip = auth.client_ip(request.client.host if request.client else None, request.headers.get("x-forwarded-for"),
                            trusted_proxy=settings.trusted_proxy)
        if not throttle.admit(ip, ident):  # counted now, before the slow password check
            return page(request, "login.html", None, status=429, title="Sign in", next=safe_next(next),
                        error="Too many attempts. Wait a few seconds and try again.")
        who: auth.User | None = None
        fp = ""
        if admin_hash and ident == settings.admin_login:
            if auth.verify_password(admin_hash, password):
                who = auth.User(auth.BUILTIN_ADMIN_ID, settings.admin_name, settings.admin_login, "admin")
                fp = auth.fingerprint(settings.secret_key, settings.admin_password or "")
        else:
            acct = lookup_account(email=ident)
            if acct is None:
                auth.verify_unknown(password)
            elif auth.verify_password(acct["password_hash"], password):
                who = auth.User(str(acct["id"]), acct["full_name"], acct["email"], acct["role"])
                fp = auth.fingerprint(settings.secret_key, acct["password_hash"])
        if who is None:
            return page(request, "login.html", None, status=401, title="Sign in", next=safe_next(next),
                        error="That email or password is not right.")
        throttle.forgive(ip, ident)
        request.session.clear()  # a new session on sign-in, with a new CSRF token
        request.session["uid"] = who.id
        request.session["fp"] = fp
        request.session["csrf"] = auth.new_csrf_token()
        return RedirectResponse(safe_next(next), status_code=303)

    @app.post("/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/login", status_code=303)

    # ------------------------------------------------------------ board
    def board_response(request: Request, user: auth.User, *, partial: bool, status: int = 200, error: str | None = None):
        with db(user) as conn:
            cols = queries.board(conn)
        return page(request, "_board.html" if partial else "board.html", user, status=status, title="Board", active="board",
                    columns=cols, stages=queries.STAGES, error=error)

    @app.get("/board", response_class=HTMLResponse)
    def board(request: Request, user: auth.User = Depends(current_user)):
        return board_response(request, user, partial=False)

    @app.post("/deals/{deal_id}/stage", response_class=HTMLResponse)
    def move_deal(request: Request, deal_id: str, stage: str = Form(...), user: auth.User = Depends(current_user)):
        """A drag between columns lands here. The stage is updated with plain SQL, so the database triggers (stop the
        deal's sequences, log the stage change) fire as they always do; the stage-change events are then queued, which
        is what starts the won-deal workflows (invoice draft, onboarding)."""
        if stage not in queries.STAGES:
            raise HTTPException(422, f"unknown stage {stage!r}")
        need_uuid(deal_id)
        with db(user) as conn:
            row = conn.execute("select stage from deals where id = %s for update", (deal_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "deal not found")
            if row[0] != stage:
                since = conn.execute("select clock_timestamp() - interval '1 second'").fetchone()[0]
                conn.execute("update deals set stage = %s where id = %s", (stage, deal_id))
                emit_pending_stage_changes(conn, registry, since=since)
        return board_response(request, user, partial=True)

    # ------------------------------------------------------------ deals
    @app.get("/deals", response_class=HTMLResponse)
    def deals(request: Request, q: str = "", user: auth.User = Depends(current_user)):
        with db(user) as conn:
            items = queries.deal_list(conn, q)
        return page(request, "deals.html", user, title="Deals", active="deals", deals=items, q=q)

    @app.get("/deals/new", response_class=HTMLResponse)
    def new_deal_form(request: Request, user: auth.User = Depends(current_user)):
        return page(request, "deal_new.html", user, title="New deal", active="deals", error=None, form={})

    @app.post("/deals")
    def create_deal(request: Request, organization: str = Form(""), title: str = Form(""), value: str = Form("0"),
                    user: auth.User = Depends(current_user)):
        org, ttl = organization.strip(), title.strip()
        try:
            amount = Decimal(value.strip() or "0")
            if amount < 0 or not amount.is_finite():
                raise InvalidOperation
        except InvalidOperation:
            amount = None
        error = None if (org and ttl and amount is not None) else "Enter an organization, a title and a value of zero or more."
        if error:
            return page(request, "deal_new.html", user, status=422, title="New deal", active="deals", error=error,
                        form={"organization": org, "title": ttl, "value": value})
        with db(user) as conn:
            org_id = conn.execute("insert into organizations (name) values (%s) on conflict (name) do update set name = excluded.name "
                                  "returning id", (org,)).fetchone()[0]
            deal_id = conn.execute("insert into deals (organization_id, title, value, owner) values (%s,%s,%s,%s) returning id",
                                   (org_id, ttl, amount, user.name)).fetchone()[0]
        return RedirectResponse(f"/deals/{deal_id}", status_code=303)

    @app.get("/deals/{deal_id}", response_class=HTMLResponse)
    def deal_page(request: Request, deal_id: str, user: auth.User = Depends(current_user)):
        need_uuid(deal_id)
        with db(user) as conn:
            d = queries.deal(conn, deal_id)
            if d is None:
                raise HTTPException(404, "deal not found")
            acts, facts = queries.activities(conn, deal_id), queries.facts(conn, deal_id)
            questions, docs = queries.open_questions(conn, deal_id), queries.documents(conn, deal_id)
        return page(request, "deal.html", user, title="Deal", active="deals", d=d, activities=acts, facts=facts,
                    questions=questions, docs=docs, doc_kind=queries.DOC_KIND)

    # ------------------------------------------------------------ proposals
    def proposals_response(request: Request, user: auth.User, selected: str | None, *, status: int = 200, error: str | None = None):
        with db(user) as conn:
            items = queries.proposal_rows(conn)
        for p in items:
            p["flag_count"] = review_queue.open_flags(p["body"])
            p["template_label"] = queries.template_label(p["template"])
        chosen = next((p for p in items if str(p["id"]) == selected), None) or (items[0] if items else None)
        if chosen:
            chosen["html"] = proposal_html(chosen["body"])
        return page(request, "proposals.html", user, status=status, title="Proposal review", active="proposals", proposals=items,
                    p=chosen, error=error)

    @app.get("/proposals", response_class=HTMLResponse)
    def proposals(request: Request, id: str | None = None, user: auth.User = Depends(current_user)):
        return proposals_response(request, user, id)

    @app.post("/proposals/{proposal_id}/approve")
    def approve_proposal(request: Request, proposal_id: str, acknowledge: str = Form(""), user: auth.User = Depends(current_user)):
        need_uuid(proposal_id)
        try:
            with db(user) as conn:
                review_queue.approve(conn, proposal_id, user.name, acknowledge_flags=acknowledge in ("1", "on", "true"))
        except ProposalError as exc:
            return proposals_response(request, user, proposal_id, status=409, error=str(exc))
        return RedirectResponse(f"/proposals?id={proposal_id}", status_code=303)

    @app.post("/proposals/{proposal_id}/reject")
    def reject_proposal(request: Request, proposal_id: str, note: str = Form(""), user: auth.User = Depends(current_user)):
        need_uuid(proposal_id)
        try:
            with db(user) as conn:
                review_queue.reject(conn, proposal_id, user.name, note.strip() or None)
        except ProposalError as exc:
            return proposals_response(request, user, proposal_id, status=409, error=str(exc))
        return RedirectResponse(f"/proposals?id={proposal_id}", status_code=303)

    @app.get("/proposals/{proposal_id}/export/{fmt}")
    def export(proposal_id: str, fmt: str, user: auth.User = Depends(current_user)):
        need_uuid(proposal_id)
        if fmt not in EXPORT_TYPES:
            raise HTTPException(404, "unknown export format")
        try:
            with db(user) as conn:
                data = export_proposal(conn, proposal_id, fmt)
        except ProposalError as exc:
            raise HTTPException(409, str(exc)) from exc
        return Response(data, media_type=EXPORT_TYPES[fmt],
                        headers={"Content-Disposition": f'attachment; filename="proposal-{proposal_id}.{fmt}"'})

    # ------------------------------------------------------------ sequences
    def sequences_response(request: Request, user: auth.User, open_id: str | None, *, status: int = 200, error: str | None = None):
        with db(user) as conn:
            seqs = queries.sequence_list(conn)
        if open_id is None:
            first = next((s for s in seqs if any(x["status"] == "pending" for x in s["steps"])), seqs[0] if seqs else None)
            open_id = str(first["id"]) if first else ""
        return page(request, "sequences.html", user, status=status, title="Sequences", active="sequences", seqs=seqs, open_id=open_id,
                    step_pill=queries.STEP_PILL, seq_pill=queries.SEQ_PILL, error=error)

    @app.get("/sequences", response_class=HTMLResponse)
    def sequences_page(request: Request, open: str | None = None, user: auth.User = Depends(current_user)):
        return sequences_response(request, user, open)

    @app.post("/sequences/steps/{step_id}/approve")
    def approve_step(request: Request, step_id: str, user: auth.User = Depends(current_user)):
        need_uuid(step_id)
        try:
            with db(user) as conn:
                seq_id = conn.execute("select sequence_id from sequence_steps where id = %s", (step_id,)).fetchone()
                sequences.approve_step(conn, step_id, user.name)
        except FollowupError as exc:
            return sequences_response(request, user, None, status=409, error=str(exc))
        return RedirectResponse(f"/sequences?open={seq_id[0]}" if seq_id else "/sequences", status_code=303)

    # ------------------------------------------------------------ tasks
    @app.get("/tasks", response_class=HTMLResponse)
    def tasks(request: Request, user: auth.User = Depends(current_user)):
        with db(user) as conn:
            items = queries.open_tasks(conn)
        return page(request, "tasks.html", user, title="Tasks", active="tasks", tasks=items)

    # ------------------------------------------------------------ admin
    @app.get("/admin", response_class=HTMLResponse)
    def admin(request: Request, user: auth.User = Depends(admin_user)):
        with db(user) as conn:
            people = queries.users(conn)
            runs = queries.last_runs(conn)
            ics = queries.has_ics_feed(conn)
        flows = []
        for name in registry.registered():
            wf = registry.get(name)
            run = runs.get(name)
            pill = queries.RUN_PILL.get(run["status"], ("neutral", run["status"])) if run else ("neutral", "No runs yet")
            flows.append({"name": name, "trigger": wf.trigger_label or wf.trigger.event, "last": queries.when(run["at"].astimezone(tz), today()) if run else "Never",
                          "pill": pill})
        now = datetime.now(tz)
        spent = queries.spend_this_month(settings.spend_log, now)
        spend = None
        if spent is not None:
            budget = settings.spend_budget_usd
            pct = min(100.0, spent["total"] / budget * 100) if budget else None
            spend = {"total": spent["total"], "budget": budget, "pct": pct,
                     "remaining": max(0.0, budget - spent["total"]) if budget else None}
        smtp, imap, google = SmtpConfig.from_env(), ImapConfig.from_env(), GoogleConfig.from_env()
        conns = [
            {"icon": "mail", "name": "SMTP", "detail": f"{smtp.host}:{smtp.port}" if smtp else "Outgoing mail", "on": smtp is not None},
            {"icon": "inbox", "name": "IMAP", "detail": f"{imap.host}:{imap.port}" if imap else "Incoming mail", "on": imap is not None},
            {"icon": "calendar", "name": "Calendar",
             "detail": ("Google Calendar" if google.enabled else "Calendar feed (ICS)"), "on": google.enabled or ics},
        ]
        return page(request, "admin.html", user, title="Admin", active="admin", people=people, flows=flows, spend=spend, conns=conns)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        if request.headers.get("hx-target") == "board":  # the drag handler asks for a board, not a page
            return Response(str(exc.detail), status_code=exc.status_code, media_type="text/plain")
        try:
            user = current_user(request) if request.session.get("uid") else None
        except LoginRequired:
            user = None
        return page(request, "error.html", user, status=exc.status_code, title="Error", active="", code=exc.status_code, message=str(exc.detail))

    return app


def secret_key() -> str:
    """A fresh secret for a first run: ``python -c 'from ai_sales_pipeline.web.app import secret_key; print(secret_key())'``."""
    return secrets.token_urlsafe(48)
