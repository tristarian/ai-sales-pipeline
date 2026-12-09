"""Load a written dataset into Postgres. Ids are derived from the dataset ids (uuid5), so a re-load is a no-op."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import psycopg

from .readback import extract_text

NAMESPACE = uuid.UUID("5f0c2a6e-8d0b-4b8e-9d57-6b1f6f9d2a11")


def uid(external_id: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, external_id)


def load_dataset(dsn: str, out: Path | str, actor: str = "seed-loader") -> dict[str, int]:
    out = Path(out)
    world = json.loads((out / "dataset.json").read_text(encoding="utf-8"))
    with psycopg.connect(dsn) as conn:
        conn.execute("select set_config('app.actor', %s, false)", (actor,))
        for o in world["organizations"]:
            conn.execute(
                "insert into organizations (id, name, domain, industry, size_band, city, country) "
                "values (%s,%s,%s,%s,%s,%s,%s) on conflict (id) do nothing",
                (uid(o["id"]), o["name"], o["domain"], o["industry"], o["size_band"], o["city"], o["country"]))
        for c in world["contacts"]:
            conn.execute(
                "insert into contacts (id, organization_id, full_name, email, phone, title, seniority, source) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (id) do nothing",
                (uid(c["id"]), uid(c["organization_id"]), c["full_name"], c["email"], c["phone"], c["title"],
                 c["seniority"], c["source"]))
        for d in world["deals"]:
            conn.execute(
                "insert into deals (id, organization_id, primary_contact_id, title, stage, value, currency, owner, "
                "expected_close, created_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (id) do nothing",
                (uid(d["id"]), uid(d["organization_id"]), uid(d["primary_contact_id"]), d["title"], d["stage"],
                 d["value"], d["currency"], d["owner"], d["expected_close"], d["created_at"]))
        for doc in world["documents"]:
            content = extract_text(out / doc["filename"])
            conn.execute(
                "insert into documents (id, deal_id, organization_id, kind, format, title, filename, content, content_sha256) "
                "values (%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict (id) do nothing",
                (uid(doc["id"]), uid(doc["deal_id"]), uid(doc["organization_id"]), doc["kind"], doc["format"],
                 doc["title"], doc["filename"], content, hashlib.sha256(content.encode()).hexdigest()))
    return {k: len(world[k]) for k in ("organizations", "contacts", "deals", "documents")}
