"""The two mail edges: SMTP out, IMAP in. Both raise :class:`MailError` for anything that goes wrong (server down,
bad login, refused recipient); callers record that, they never treat it as success."""

from __future__ import annotations

import imaplib
import os
import smtplib
import ssl
from dataclasses import dataclass
from email import message_from_bytes
from email.message import EmailMessage
from email.policy import default as default_policy
from email.utils import getaddresses, parseaddr
import re


class MailError(RuntimeError):
    """The mail server could not be reached, refused the login, or refused the message."""


_BARE_ADDRESS = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+$")


def parse_single_address(value: str | None) -> str:
    """Accept exactly one bare address: no list, no display name, no line breaks. Returns it lower-cased.
    Raises FollowupError otherwise."""
    from . import FollowupError
    raw = value or ""
    if any(c in raw for c in "\r\n\x00"):
        raise FollowupError("an email address cannot contain a line break")
    v = raw.strip()
    if not v or any(c in v for c in "\r\n\x00,;<>\" ") or len(v) > 254:
        raise FollowupError(f"not a single bare email address: {v[:60]!r}")
    parsed = getaddresses([v])
    if len(parsed) != 1 or parsed[0][0] or parsed[0][1] != v or not _BARE_ADDRESS.match(v):
        raise FollowupError(f"not a single bare email address: {v[:60]!r}")
    return v.lower()


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    return default if raw is None else raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    sender: str
    port: int = 587
    username: str | None = None
    password: str | None = None
    starttls: bool = True
    timeout: float = 15.0

    @classmethod
    def from_env(cls) -> "SmtpConfig | None":
        host = os.environ.get("ASP_SMTP_HOST", "")
        if not host:
            return None
        return cls(host=host, port=int(os.environ.get("ASP_SMTP_PORT", "587")),
                   username=os.environ.get("ASP_SMTP_USERNAME") or None, password=os.environ.get("ASP_SMTP_PASSWORD") or None,
                   starttls=_flag("ASP_SMTP_STARTTLS", True), sender=os.environ.get("ASP_SMTP_FROM", ""))


class SmtpSender:
    def __init__(self, config: SmtpConfig):
        if not config.sender:
            raise MailError("no sender address configured (ASP_SMTP_FROM)")
        self.config = config

    @property
    def domain(self) -> str:
        return self.config.sender.rpartition("@")[2] or "localhost"

    def send(self, *, to: str, subject: str, body: str, message_id: str, in_reply_to: str | None = None,
             attachments: list[tuple[str, str, bytes]] = ()) -> None:
        """Send one message. ``attachments`` is ``(filename, mime type, bytes)``."""
        from . import FollowupError
        try:
            to = parse_single_address(to)
        except FollowupError as exc:
            raise MailError(str(exc)) from exc
        if any(c in subject for c in "\r\n"):
            raise MailError("the subject contains a line break")
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"], msg["Message-ID"] = self.config.sender, to, subject, message_id
        if in_reply_to:
            msg["In-Reply-To"] = msg["References"] = in_reply_to
        msg.set_content(body)
        for filename, mime, data in attachments:
            maintype, _, subtype = mime.partition("/")
            msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
        c = self.config
        try:
            with smtplib.SMTP(c.host, c.port, timeout=c.timeout) as smtp:
                if c.starttls:
                    smtp.starttls(context=ssl.create_default_context())
                if c.username:
                    smtp.login(c.username, c.password or "")
                smtp.send_message(msg, to_addrs=[to])
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError(f"SMTP {c.host}:{c.port}: {exc}") from exc


@dataclass(frozen=True)
class ImapConfig:
    host: str
    username: str
    password: str
    port: int = 993
    ssl: bool = True
    folder: str = "INBOX"
    timeout: float = 15.0

    @classmethod
    def from_env(cls) -> "ImapConfig | None":
        host = os.environ.get("ASP_IMAP_HOST", "")
        if not host:
            return None
        return cls(host=host, port=int(os.environ.get("ASP_IMAP_PORT", "993")), username=os.environ.get("ASP_IMAP_USERNAME", ""),
                   password=os.environ.get("ASP_IMAP_PASSWORD", ""), ssl=_flag("ASP_IMAP_SSL", True),
                   folder=os.environ.get("ASP_IMAP_FOLDER", "INBOX"))


@dataclass(frozen=True)
class InboundMessage:
    uid: str
    message_id: str
    from_addr: str
    subject: str
    in_reply_to: str
    references: tuple[str, ...]
    automatic: bool

    @property
    def thread_ids(self) -> set[str]:
        return {*self.references, self.in_reply_to} - {""}


_AUTO_SUBJECTS = ("automatic reply", "auto-reply", "autoreply", "out of office", "undeliverable", "delivery status notification",
                  "mail delivery failed")


def _is_automatic(msg) -> bool:
    if (msg.get("Auto-Submitted") or "no").strip().lower() != "no":
        return True
    if msg.get("X-Autoreply") or msg.get("X-Autorespond") or (msg.get("Precedence") or "").strip().lower() in {"bulk", "auto_reply", "junk"}:
        return True
    sender = parseaddr(msg.get("From", ""))[1].lower()
    if sender.startswith(("mailer-daemon@", "postmaster@")):
        return True
    return (msg.get("Subject") or "").strip().lower().startswith(_AUTO_SUBJECTS)


def parse_inbound(uid: str, raw: bytes) -> InboundMessage:
    msg = message_from_bytes(raw, policy=default_policy)
    refs = tuple(t for t in (msg.get("References") or "").split() if t)
    return InboundMessage(
        uid=uid, message_id=(msg.get("Message-ID") or "").strip(), from_addr=parseaddr(str(msg.get("From", "")))[1].lower(),
        subject=str(msg.get("Subject") or ""), in_reply_to=(msg.get("In-Reply-To") or "").strip(), references=refs,
        automatic=_is_automatic(msg))


class ImapReplyChecker:
    """Polls a mailbox for unseen messages. ``fetch_unseen`` leaves them unseen; ``mark_seen`` is called for the ones
    that were matched to a contact, so mail that is not ours stays where a person will read it."""

    def __init__(self, config: ImapConfig):
        self.config = config

    def _connect(self) -> imaplib.IMAP4:
        c = self.config
        try:
            if c.ssl:
                conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(c.host, c.port, timeout=c.timeout, ssl_context=ssl.create_default_context())
            else:
                conn = imaplib.IMAP4(c.host, c.port, timeout=c.timeout)
            conn.login(c.username, c.password)
            typ, _ = conn.select(c.folder)
            if typ != "OK":
                raise MailError(f"IMAP {c.host}: cannot open folder {c.folder}")
            return conn
        except (imaplib.IMAP4.error, OSError, ssl.SSLError) as exc:
            raise MailError(f"IMAP {c.host}:{c.port}: {exc}") from exc

    def fetch_unseen(self) -> list[InboundMessage]:
        conn = self._connect()
        try:
            typ, data = conn.uid("SEARCH", None, "UNSEEN")
            if typ != "OK":
                raise MailError("IMAP search failed")
            out: list[InboundMessage] = []
            for uid in (data[0] or b"").split():
                typ, parts = conn.uid("FETCH", uid, "(BODY.PEEK[])")
                if typ != "OK":
                    raise MailError(f"IMAP fetch of {uid.decode()} failed")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if raw:
                    out.append(parse_inbound(uid.decode(), raw))
            return out
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailError(f"IMAP {self.config.host}: {exc}") from exc
        finally:
            _quiet_logout(conn)

    def mark_seen(self, messages: list[InboundMessage]) -> None:
        if not messages:
            return
        conn = self._connect()
        try:
            for m in messages:
                conn.uid("STORE", m.uid, "+FLAGS", "(\\Seen)")
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailError(f"IMAP {self.config.host}: {exc}") from exc
        finally:
            _quiet_logout(conn)


def _quiet_logout(conn: imaplib.IMAP4) -> None:
    try:
        conn.logout()
    except Exception:  # noqa: BLE001 - closing a connection that already failed
        pass
