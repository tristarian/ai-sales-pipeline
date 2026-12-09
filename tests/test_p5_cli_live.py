"""The two command-line tools of P5, against a real Postgres and a local SMTP catcher."""

from __future__ import annotations

import pytest

from ai_sales_pipeline import outbox_cli
from ai_sales_pipeline.billing import cli as invoices_cli
from tests.conftest import connect_as
from tests.mailservers import SmtpCatcher
from tests.p5_helpers import drain, win, world


@pytest.fixture()
def conn(dsn):
    with connect_as(dsn, None) as c:
        c.execute("truncate outbound_messages, onboardings, invoices, invoice_counters, proposal_line_items, tasks, "
                  "proposals, workflow_runs, activities, deals, contacts, organizations cascade")
        yield c


def test_the_tools_need_a_database_url(monkeypatch, capsys):
    monkeypatch.delenv("ASP_DATABASE_URL", raising=False)
    assert invoices_cli.main(["queue"]) == 2 and outbox_cli.main(["list"]) == 2
    assert "ASP_DATABASE_URL" in capsys.readouterr().err


def test_review_export_email_approve_send_through_the_tools(conn, dsn, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("ASP_DATABASE_URL", dsn)
    w = world(conn)
    win(conn, w["deal"])
    drain(conn, dsn)
    inv = conn.execute("select id from invoices").fetchone()[0]
    assert invoices_cli.main(["queue"]) == 0 and "draft" in capsys.readouterr().out
    out = tmp_path / "i.pdf"
    assert invoices_cli.main(["export", str(inv), "--out", str(out)]) == 1      # not approved: no file
    assert "approved" in capsys.readouterr().err and not out.exists()
    assert invoices_cli.main(["approve", str(inv), "--reviewer", "rev"]) == 0
    assert invoices_cli.main(["export", str(inv), "--out", str(out)]) == 0 and out.read_bytes().startswith(b"%PDF")
    assert invoices_cli.main(["email", str(inv), "--by", "rev"]) == 0
    mid = conn.execute("select id from outbound_messages where kind='invoice'").fetchone()[0]
    smtp = SmtpCatcher().start()
    try:
        monkeypatch.setenv("ASP_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("ASP_SMTP_PORT", str(smtp.port))
        monkeypatch.setenv("ASP_SMTP_STARTTLS", "0")
        monkeypatch.setenv("ASP_SMTP_FROM", "billing@example.com")
        assert outbox_cli.main(["send"]) == 0 and smtp.messages == []           # pending: nothing goes
        assert outbox_cli.main(["approve", str(mid), "--by", "rev"]) == 0
        assert outbox_cli.main(["send"]) == 0 and len(smtp.messages) == 1
    finally:
        smtp.stop()
    assert "sent: 1" in capsys.readouterr().out
    monkeypatch.delenv("ASP_SMTP_HOST")
    assert outbox_cli.main(["send"]) == 2
