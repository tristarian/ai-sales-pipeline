"""Local mail servers for the tests: an SMTP catcher (aiosmtpd) and a small IMAP server speaking just enough of the
protocol for ``imaplib``. Nothing here leaves the machine."""

from __future__ import annotations

import socket
import socketserver
import threading
from email import message_from_bytes

import httpx
from aiosmtpd.controller import Controller


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def closed_port() -> int:
    """A port nothing listens on (bound and released)."""
    return free_port()


class _Collect:
    def __init__(self) -> None:
        self.messages: list = []

    async def handle_DATA(self, server, session, envelope):  # noqa: N802 (aiosmtpd API)
        msg = message_from_bytes(envelope.content)
        self.messages.append({"from": envelope.mail_from, "to": list(envelope.rcpt_tos), "msg": msg,
                              "raw": envelope.content})
        return "250 OK"


class SmtpCatcher:
    def __init__(self) -> None:
        self.handler = _Collect()
        self.port = free_port()
        self._controller = Controller(self.handler, hostname="127.0.0.1", port=self.port)

    @property
    def messages(self) -> list:
        return self.handler.messages

    def start(self) -> "SmtpCatcher":
        self._controller.start()
        return self

    def stop(self) -> None:
        self._controller.stop()


class _ImapHandler(socketserver.StreamRequestHandler):
    def _send(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")
        self.wfile.flush()

    def handle(self) -> None:
        box: "ImapServer" = self.server.box  # type: ignore[attr-defined]
        self._send("* OK test imap ready")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            parts = raw.decode().strip().split(" ")
            tag, cmd, rest = parts[0], parts[1].upper() if len(parts) > 1 else "", parts[2:]
            if cmd == "CAPABILITY":
                self._send("* CAPABILITY IMAP4rev1")
                self._send(f"{tag} OK done")
            elif cmd == "LOGIN":
                if rest[0].strip('"') == box.user and rest[1].strip('"') == box.password:
                    self._send(f"{tag} OK logged in")
                else:
                    self._send(f"{tag} NO bad credentials")
            elif cmd == "SELECT":
                self._send(f"* {len(box.mail)} EXISTS")
                self._send(f"{tag} OK [READ-WRITE] selected")
            elif cmd == "UID" and rest[0].upper() == "SEARCH":
                want_unseen = "UNSEEN" in [r.upper() for r in rest]
                uids = [str(m["uid"]) for m in box.mail if not (want_unseen and m["seen"])]
                self._send("* SEARCH " + " ".join(uids))
                self._send(f"{tag} OK done")
            elif cmd == "UID" and rest[0].upper() == "FETCH":
                uid = int(rest[1])
                m = next(m for m in box.mail if m["uid"] == uid)
                data = m["raw"]
                self.wfile.write(f"* {box.mail.index(m) + 1} FETCH (UID {uid} BODY[] {{{len(data)}}}\r\n".encode() + data + b")\r\n")
                self.wfile.flush()
                self._send(f"{tag} OK done")
            elif cmd == "UID" and rest[0].upper() == "STORE":
                uid = int(rest[1])
                for m in box.mail:
                    if m["uid"] == uid:
                        m["seen"] = True
                self._send(f"* 1 FETCH (UID {uid} FLAGS (\\Seen))")
                self._send(f"{tag} OK done")
            elif cmd == "NOOP":
                self._send(f"{tag} OK done")
            elif cmd == "LOGOUT":
                self._send("* BYE")
                self._send(f"{tag} OK bye")
                return
            else:
                self._send(f"{tag} BAD unknown {cmd}")


class ImapServer:
    def __init__(self, user: str = "sales", password: str = "pw") -> None:
        self.user, self.password = user, password
        self.mail: list[dict] = []
        self.port = free_port()
        self._srv = socketserver.ThreadingTCPServer(("127.0.0.1", self.port), _ImapHandler)
        self._srv.daemon_threads = True
        self._srv.box = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def deliver(self, raw: bytes) -> int:
        uid = len(self.mail) + 1
        self.mail.append({"uid": uid, "raw": raw, "seen": False})
        return uid

    def start(self) -> "ImapServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()


class ScriptedTransport(httpx.BaseTransport):
    """An httpx transport that answers every request by calling ``handler(request)``; no network is touched."""

    def __init__(self, handler) -> None:
        self.handler = handler

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        return self.handler(request)
