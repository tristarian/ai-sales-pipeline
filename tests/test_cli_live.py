from __future__ import annotations

import psycopg
import pytest

from ai_sales_pipeline import cli
from ai_sales_pipeline.model import StubModel
from tests.conftest import connect_as


def test_migrate_main_needs_a_database_url(monkeypatch, capsys):
    monkeypatch.delenv("ASP_DATABASE_URL", raising=False)
    with pytest.raises(SystemExit) as e:
        cli.migrate_main([])
    assert e.value.code == 2
    assert "ASP_DATABASE_URL" in capsys.readouterr().err


def test_migrate_then_worker_once_processes_the_queue(dsn, monkeypatch, capsys):
    monkeypatch.setenv("ASP_DATABASE_URL", dsn)
    assert cli.migrate_main([]) == 0  # already migrated by the fixture: nothing to apply
    assert "up to date" in capsys.readouterr().out
    with connect_as(dsn, None) as c:
        c.execute("truncate workflow_runs, tasks, activities cascade")
        org = c.execute("insert into organizations (name) values ('Cli Org') returning id").fetchone()[0]
        did = c.execute("insert into deals (organization_id, title, owner) values (%s,'T','o') returning id", (org,)).fetchone()[0]
        c.execute("update deals set stage='qualified' where id=%s", (did,))
    assert cli.worker_main(["--once"], model=StubModel(["Send intro"])) == 0
    # the sample workflow plus the two P5 workflows, which record "not a win" for this stage change
    assert "succeeded=3" in capsys.readouterr().out
    with psycopg.connect(dsn) as c:
        assert c.execute("select count(*) from tasks").fetchone()[0] == 1
