"""Calendar: read meetings from an ICS feed (or, behind a flag, the Google Calendar API) and log each as a meeting
activity on the contact and deal it belongs to.

A meeting is logged when one of its attendees (or its organizer) is a contact in the CRM; meetings with nobody we know
are counted and left out. The same event is logged once. A feed that is down, answers with an error, or is not a
calendar is reported in the result and in the activity log, and nothing is written. One event that cannot be read is
skipped and counted; the rest are kept. Recurring events are logged as their first occurrence only (rules are not expanded).

The Google path is OFF unless ``ASP_GOOGLE_CALENDAR_ENABLED`` is set; when off, no request is made.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from httpx._decoders import TextDecoder  # the same decoder httpx's own Response.text uses
import psycopg

from . import FollowupError

MAX_FEED_BYTES = 5_000_000


class CalendarError(FollowupError):
    """The feed could not be fetched or is not a calendar."""


class GoogleCalendarDisabled(CalendarError):
    """The Google Calendar flag is off."""


@dataclass(frozen=True)
class Event:
    uid: str
    starts_at: datetime
    ends_at: datetime | None = None
    summary: str = ""
    location: str = ""
    organizer: str = ""
    attendees: list[str] = field(default_factory=list)
    recurring: bool = False


@dataclass(frozen=True)
class Feed:
    events: list[Event]
    skipped: list[str]


@dataclass(frozen=True)
class SyncResult:
    ok: bool
    created: int = 0
    unmatched: int = 0
    skipped: int = 0
    error: str | None = None


# ---------------------------------------------------------------------- ICS
def _unfold(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _unescape(v: str) -> str:
    return v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def _split(line: str) -> tuple[str, dict[str, str], str]:
    head, _, value = line.partition(":")
    name, *params = head.split(";")
    return name.upper(), {k.upper(): v.strip('"') for k, _, v in (p.partition("=") for p in params)}, value


def _when(value: str, params: dict[str, str]) -> datetime:
    value = value.strip()
    if params.get("VALUE") == "DATE" or len(value) == 8:
        d = datetime.strptime(value, "%Y%m%d")
        return d.replace(tzinfo=UTC)
    if value.endswith("Z"):
        return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    naive = datetime.strptime(value, "%Y%m%dT%H%M%S")
    tz = params.get("TZID")
    if tz:
        try:
            return naive.replace(tzinfo=ZoneInfo(tz)).astimezone(UTC)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown time zone {tz}") from exc
    return naive.replace(tzinfo=UTC)  # floating time is read as UTC


def _email(value: str) -> str:
    v = value.strip()
    if v.lower().startswith("mailto:"):
        v = v[7:]
    return v.lower()


def parse_ics(text: str) -> Feed:
    if "\x00" in text:
        raise CalendarError("the feed is not a calendar (binary data)")
    lines = _unfold(text.strip())
    if not lines or lines[0].strip().upper() != "BEGIN:VCALENDAR" or lines[-1].strip().upper() != "END:VCALENDAR":
        raise CalendarError("the feed is not a calendar (no VCALENDAR block)")
    events: list[Event] = []
    skipped: list[str] = []
    cur: list[str] | None = None
    for line in lines:
        up = line.strip().upper()
        if up == "BEGIN:VEVENT":
            cur = []
        elif up == "END:VEVENT" and cur is not None:
            try:
                ev = _event(cur)
            except ValueError as exc:
                skipped.append(str(exc))
            else:
                if ev is not None:
                    events.append(ev)
            cur = None
        elif cur is not None:
            cur.append(line)
    if cur is not None:
        raise CalendarError("the feed is cut off in the middle of an event")
    return Feed(events, skipped)


def _event(lines: list[str]) -> Event | None:
    props: dict[str, tuple[dict[str, str], str]] = {}
    attendees: list[str] = []
    for line in lines:
        if ":" not in line:
            continue
        name, params, value = _split(line)
        if name == "ATTENDEE":
            attendees.append(_email(value))
        else:
            props.setdefault(name, (params, value))
    uid = props.get("UID", ({}, ""))[1].strip()
    if not uid or "DTSTART" not in props:
        raise ValueError("event without a uid or a start")
    if props.get("STATUS", ({}, ""))[1].strip().upper() == "CANCELLED":
        raise ValueError(f"event {uid} is cancelled")
    starts = _when(props["DTSTART"][1], props["DTSTART"][0])
    ends = _when(props["DTEND"][1], props["DTEND"][0]) if "DTEND" in props else None
    return Event(uid=uid, starts_at=starts, ends_at=ends, summary=_unescape(props.get("SUMMARY", ({}, ""))[1]).strip(),
                 location=_unescape(props.get("LOCATION", ({}, ""))[1]).strip(),
                 organizer=_email(props.get("ORGANIZER", ({}, ""))[1]), attendees=sorted(set(a for a in attendees if a)),
                 recurring="RRULE" in props)


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or "the feed host"
    except ValueError:
        return "the feed host"


def fetch_ics(url: str, *, transport: httpx.BaseTransport | None = None, timeout: float = 15.0) -> str:
    try:
        with httpx.Client(transport=transport, timeout=timeout, follow_redirects=True) as client:
            with client.stream("GET", url) as resp:
                if resp.status_code != 200:
                    raise CalendarError(f"the calendar feed answered {resp.status_code}")
                # The cap is a resource ceiling, not a post-mortem: stop reading the moment the
                # accumulated bytes pass MAX_FEED_BYTES, instead of buffering the whole feed and
                # then refusing it.
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > MAX_FEED_BYTES:
                        raise CalendarError("the calendar feed is larger than 5 MB")
                encoding = resp.encoding or "utf-8"
    except httpx.HTTPError as exc:
        # never str(exc): it can carry the full URL, and a private feed URL holds a secret token
        raise CalendarError(f"could not fetch the calendar feed from {_host(url)}: {type(exc).__name__}") from None
    # Decode exactly the way httpx's Response.text does — the same TextDecoder over the declared
    # charset with a utf-8 fallback — applied to the bytes already capped above.
    decoder = TextDecoder(encoding=encoding)
    return "".join([decoder.decode(bytes(buf)), decoder.flush()])


# ------------------------------------------------------------------- Google
@dataclass(frozen=True)
class GoogleConfig:
    enabled: bool = False
    token: str = ""
    calendar_id: str = "primary"

    @classmethod
    def from_env(cls) -> "GoogleConfig":
        return cls(enabled=os.environ.get("ASP_GOOGLE_CALENDAR_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"},
                   token=os.environ.get("ASP_GOOGLE_CALENDAR_TOKEN", ""), calendar_id=os.environ.get("ASP_GOOGLE_CALENDAR_ID", "primary"))


def _g_when(node: dict[str, Any]) -> datetime:
    if "dateTime" in node:
        return datetime.fromisoformat(node["dateTime"].replace("Z", "+00:00")).astimezone(UTC)
    return datetime.strptime(node["date"], "%Y-%m-%d").replace(tzinfo=UTC)


def fetch_google_events(cfg: GoogleConfig, *, transport: httpx.BaseTransport | None = None, now: datetime | None = None,
                        timeout: float = 15.0) -> list[Event]:
    if not cfg.enabled:
        raise GoogleCalendarDisabled("the Google Calendar flag is disabled (set ASP_GOOGLE_CALENDAR_ENABLED to turn it on)")
    if not cfg.token:
        raise CalendarError("Google Calendar is enabled but no access token is set (ASP_GOOGLE_CALENDAR_TOKEN)")
    since = (now or datetime.now(UTC)) - timedelta(days=30)
    try:
        with httpx.Client(transport=transport, timeout=timeout) as client:
            resp = client.get(f"https://www.googleapis.com/calendar/v3/calendars/{cfg.calendar_id}/events",
                              params={"singleEvents": "true", "orderBy": "startTime", "timeMin": since.isoformat(), "maxResults": "250"},
                              headers={"Authorization": f"Bearer {cfg.token}"})
    except httpx.HTTPError as exc:
        raise CalendarError(f"could not reach the Google Calendar API: {type(exc).__name__}") from None
    if resp.status_code != 200:
        raise CalendarError(f"the Google Calendar API answered {resp.status_code}")
    try:
        items = resp.json().get("items", [])
    except ValueError as exc:
        raise CalendarError("the Google Calendar API answered with something that is not JSON") from exc
    events: list[Event] = []
    for it in items:
        if not isinstance(it, dict) or it.get("status") == "cancelled" or "id" not in it or "start" not in it:
            continue
        try:
            events.append(Event(uid=str(it["id"]), starts_at=_g_when(it["start"]), ends_at=_g_when(it["end"]) if "end" in it else None,
                                summary=it.get("summary", ""), location=it.get("location", ""),
                                organizer=(it.get("organizer") or {}).get("email", "").lower(),
                                attendees=sorted({a["email"].lower() for a in it.get("attendees", []) if a.get("email")})))
        except (ValueError, KeyError):
            continue
    return events


# ------------------------------------------------------------------- syncing
def _log_failure(conn: psycopg.Connection, source: str, error: str) -> None:
    conn.execute("insert into activities (kind, entity_type, actor, summary, detail) values ('workflow', 'meeting', 'calendar', %s, %s::jsonb)",
                 (f"Calendar sync failed: {error}", json.dumps({"source": source, "error": error})))


def _store(conn: psycopg.Connection, source: str, events: list[Event], skipped: int) -> SyncResult:
    created = unmatched = 0
    with conn.transaction():
        for ev in events:
            emails = [e for e in {*ev.attendees, ev.organizer} if e]
            contact = conn.execute("select id from contacts where lower(email) = any(%s) order by created_at, id limit 1", (emails,)).fetchone()
            if contact is None:
                unmatched += 1
                continue
            deal = conn.execute("select id from deals where primary_contact_id = %s and stage not in ('won', 'lost') "
                                "order by created_at desc, id limit 1", (contact[0],)).fetchone()
            row = conn.execute(
                "insert into calendar_events (source, uid, starts_at, ends_at, summary, location, organizer, attendees, contact_id, deal_id) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s,%s) on conflict (source, uid, starts_at) do nothing returning id",
                (source, ev.uid, ev.starts_at, ev.ends_at, ev.summary, ev.location, ev.organizer, json.dumps(ev.attendees),
                 contact[0], deal[0] if deal else None)).fetchone()
            if row is None:
                continue
            act = conn.execute(
                "insert into activities (kind, entity_type, entity_id, deal_id, contact_id, actor, summary, detail, occurred_at) "
                "values ('meeting', 'meeting', %s, %s, %s, 'calendar', %s, %s::jsonb, %s) returning id",
                (row[0], deal[0] if deal else None, contact[0], f"Meeting: {ev.summary or '(no title)'}",
                 json.dumps({"source": source, "uid": ev.uid, "ends_at": ev.ends_at, "location": ev.location, "attendees": ev.attendees,
                             "recurring": ev.recurring}, default=str), ev.starts_at)).fetchone()
            conn.execute("update calendar_events set activity_id = %s where id = %s", (act[0], row[0]))
            created += 1
    return SyncResult(True, created=created, unmatched=unmatched, skipped=skipped)


def _ics_source(url: str) -> str:
    """A feed URL is often a secret link, so the stored source is a short hash of it, never the URL."""
    return "ics:" + hashlib.sha256(url.encode()).hexdigest()[:12]


def sync_ics(conn: psycopg.Connection, url: str, *, transport: httpx.BaseTransport | None = None) -> SyncResult:
    try:
        feed = parse_ics(fetch_ics(url, transport=transport))
    except CalendarError as exc:
        _log_failure(conn, _ics_source(url), str(exc))
        return SyncResult(False, error=str(exc))
    return _store(conn, _ics_source(url), feed.events, len(feed.skipped))


def sync_google(conn: psycopg.Connection, cfg: GoogleConfig, *, transport: httpx.BaseTransport | None = None) -> SyncResult:
    try:
        events = fetch_google_events(cfg, transport=transport)
    except GoogleCalendarDisabled as exc:
        return SyncResult(False, error=str(exc))  # off by choice: not a failure worth logging
    except CalendarError as exc:
        _log_failure(conn, f"google:{cfg.calendar_id}", str(exc))
        return SyncResult(False, error=str(exc))
    return _store(conn, f"google:{cfg.calendar_id}", events, 0)
