"""The seeded dataset: counts, determinism, rendered formats, and the ground-truth contract
(every claimed fact is in the document text; every missing field is really absent)."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import psycopg
import pytest

from ai_sales_pipeline.seed.facts import parse_date, parse_money
from ai_sales_pipeline.seed.generator import FIELDS, SEED, generate
from ai_sales_pipeline.seed.readback import extract_text
from ai_sales_pipeline.seed.render import write_dataset
from ai_sales_pipeline.seed.stats import summarize

MONEY = re.compile(r"[$£€]\s?\d|\b(USD|GBP|EUR|CAD)\b|\d\s?[kK]\b")
YEAR = re.compile(r"\b20\d\d\b")
STAGES = ["lead", "qualified", "proposal", "negotiation", "won", "lost"]


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v)


@pytest.fixture(scope="module")
def ds():
    return generate(seed=SEED)


@pytest.fixture(scope="module")
def out(ds, tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("seed")
    write_dataset(ds, path)
    return path


@pytest.fixture(scope="module")
def texts(ds, out):
    return {d["id"]: norm(extract_text(out / d["filename"])) for d in ds.documents}


# ---------------------------------------------------------------- shape

def test_counts_and_stage_spread(ds):
    assert len(ds.contacts) == 400
    assert len(ds.deals) == 120
    assert len(ds.documents) == 300
    stages = Counter(d["stage"] for d in ds.deals)
    assert set(stages) == set(STAGES) and min(stages.values()) >= 8
    assert 60 <= len(ds.organizations) <= 110


def test_references_are_consistent(ds):
    orgs = {o["id"] for o in ds.organizations}
    contacts = {c["id"]: c for c in ds.contacts}
    deals = {d["id"]: d for d in ds.deals}
    assert all(c["organization_id"] in orgs for c in ds.contacts)
    assert all(d["organization_id"] in orgs for d in ds.deals)
    assert all(contacts[d["primary_contact_id"]]["organization_id"] == d["organization_id"] for d in ds.deals)
    assert all(doc["deal_id"] in deals for doc in ds.documents)
    assert {doc["deal_id"] for doc in ds.documents} == set(deals)  # every deal has a document
    assert len({c["full_name"] for c in ds.contacts}) == 400
    assert len({c["email"] for c in ds.contacts}) == 400
    assert all(c["email"].endswith(".example.com") for c in ds.contacts)


def test_formats_and_kinds_are_mixed(ds):
    fmt = Counter(d["format"] for d in ds.documents)
    kind = Counter(d["kind"] for d in ds.documents)
    assert set(fmt) == {"pdf", "docx", "txt"} and min(fmt.values()) >= 40
    assert set(kind) == {"rfp_brief", "email", "meeting_note"} and min(kind.values()) >= 60
    assert len({d["title"] for d in ds.documents}) >= 100  # not one template


def test_same_seed_same_world_different_seed_different_world(ds):
    again = generate(seed=SEED)
    assert again.ground_truth == ds.ground_truth
    assert [d["text"] for d in again.documents] == [d["text"] for d in ds.documents]
    assert again.contacts == ds.contacts and again.deals == ds.deals
    other = generate(seed=SEED + 1)
    assert other.ground_truth != ds.ground_truth


def test_small_scale_is_supported():
    small = generate(seed=3, n_contacts=40, n_deals=12, n_documents=30)
    assert (len(small.contacts), len(small.deals), len(small.documents)) == (40, 12, 30)


# ---------------------------------------------------------------- files

def test_files_are_written_with_the_right_extension(ds, out):
    for d in ds.documents:
        p = out / d["filename"]
        assert p.exists() and p.suffix == f".{d['format']}" and p.stat().st_size > 80
    assert (out / "dataset.json").exists() and (out / "ground_truth.json").exists()


def test_pdf_starts_with_pdf_magic_and_docx_is_a_zip(ds, out):
    for d in ds.documents:
        head = (out / d["filename"]).read_bytes()[:4]
        if d["format"] == "pdf":
            assert head == b"%PDF"
        elif d["format"] == "docx":
            assert head[:2] == b"PK"


def test_dataset_json_carries_no_ground_truth(out):
    data = json.loads((out / "dataset.json").read_text())
    banned = {"facts", "missing", "evidence", "ground_truth", "truth", "scope", "budget",
              "deliverables", "constraints", "decision_makers", "text", "blocks"}

    def keys(o):
        if isinstance(o, dict):
            for k, v in o.items():
                yield k
                yield from keys(v)
        elif isinstance(o, list):
            for v in o:
                yield from keys(v)

    assert not (set(keys(data)) & banned)


# ---------------------------------------------------------------- ground truth contract

def test_every_claimed_fact_is_present_in_the_rendered_document_text(ds, texts):
    checked = 0
    for doc_id, gt in ds.ground_truth["documents"].items():
        for field, fact in gt["facts"].items():
            for s in strings(fact["evidence"]):
                assert norm(s) in texts[doc_id], (doc_id, field, s)
                checked += 1
    assert checked > 1500


def test_evidence_parses_back_to_the_stated_value(ds):
    n = 0
    for gt in ds.ground_truth["documents"].values():
        b = gt["facts"].get("budget")
        if b:
            amount, cur = parse_money(b["evidence"])
            assert (amount, cur) == (b["value"]["amount"], b["value"]["currency"])
            n += 1
        d = gt["facts"].get("dates")
        if d:
            for role, iso in d["value"].items():
                assert parse_date(d["evidence"][role]).isoformat() == iso
    assert n > 60


def test_claims_agree_with_the_deal_level_truth(ds):
    deals = ds.ground_truth["deals"]
    for gt in ds.ground_truth["documents"].values():
        truth = deals[gt["deal_id"]]
        for field, fact in gt["facts"].items():
            v, t = fact["value"], truth[field]
            assert t is not None, (gt["deal_id"], field)  # a withheld field is never claimed
            if field in ("deliverables", "constraints"):
                assert set(v) <= set(t)
            elif field == "dates":
                assert all(t[k] == x for k, x in v.items())
            elif field == "decision_makers":
                assert all(x in t for x in v)
            else:
                assert v == t


def test_fields_partition_into_facts_and_missing(ds):
    for gt in ds.ground_truth["documents"].values():
        assert set(gt["facts"]) | set(gt["missing"]) == set(FIELDS)
        assert not set(gt["facts"]) & set(gt["missing"])
        assert gt["facts"], "every document holds at least one fact"


def test_missing_fields_are_really_absent_from_the_text(ds, texts):
    deals = ds.ground_truth["deals"]
    for doc_id, gt in ds.ground_truth["documents"].items():
        text, truth = texts[doc_id], deals[gt["deal_id"]]
        for field in gt["missing"]:
            if field == "budget":
                assert not MONEY.search(text), (doc_id, "budget leaked")
            elif field == "dates":
                assert not YEAR.search(text), (doc_id, "dates leaked")
            elif truth[field] is None:
                continue
            else:
                for s in strings(truth[field]):
                    assert norm(s) not in text, (doc_id, field, s)


def test_missing_rate_is_substantial_and_every_field_varies(ds):
    s = summarize(ds)
    assert 0.25 <= s["missing_field_rate"] <= 0.60, s["missing_field_rate"]
    for f in FIELDS:
        assert 0.05 < s["missing_rate_by_field"][f] < 0.95, (f, s["missing_rate_by_field"][f])
    assert s["deals_with_withheld_fields"] >= 15
    assert s["documents"] == {"rfp_brief": s["documents"]["rfp_brief"], "email": s["documents"]["email"],
                              "meeting_note": s["documents"]["meeting_note"]}


def test_withheld_deal_fields_are_null_and_listed_as_missing(ds):
    deals = ds.ground_truth["deals"]
    docs_by_deal: dict[str, list] = {}
    for gt in ds.ground_truth["documents"].values():
        docs_by_deal.setdefault(gt["deal_id"], []).append(gt)
    for deal_id, truth in deals.items():
        revealed = {f for gt in docs_by_deal[deal_id] for f in gt["facts"]}
        assert set(truth["missing"]) == set(FIELDS) - revealed
        for f in FIELDS:
            if truth[f] is None:
                assert f in truth["missing"]


def test_decision_makers_are_real_senior_contacts_of_the_deal_organisation(ds):
    contacts = {c["full_name"]: c for c in ds.contacts}
    deals = {d["id"]: d for d in ds.deals}
    n = 0
    for truth_id, truth in ds.ground_truth["deals"].items():
        for dm in truth["decision_makers"] or []:
            c = contacts[dm["name"]]
            assert c["organization_id"] == deals[truth_id]["organization_id"]
            assert c["seniority"] == "senior" and c["title"] == dm["title"]
            n += 1
    assert n > 100


def test_documents_are_messy_in_the_ways_real_ones_are(ds):
    typo_docs = sum(1 for g in ds.ground_truth["documents"].values() if g["noise"]["typos"] > 0)
    clean_docs = len(ds.documents) - typo_docs
    assert typo_docs >= 100 and clean_docs >= 30
    styles = {g["noise"]["style"] for g in ds.ground_truth["documents"].values()}
    assert len(styles) >= 8
    money_forms = {re.sub(r"\d", "9", g["facts"]["budget"]["evidence"])
                   for g in ds.ground_truth["documents"].values() if "budget" in g["facts"]}
    assert len(money_forms) >= 6
    date_forms = {re.sub(r"\d", "9", e) for g in ds.ground_truth["documents"].values()
                  if "dates" in g["facts"] for e in g["facts"]["dates"]["evidence"].values()}
    assert len(date_forms) >= 3
    assert len({g["deal_scope_kind"] for g in ds.ground_truth["documents"].values()}) >= 12


def test_summary_reports_counts(ds):
    s = summarize(ds)
    assert s["contacts"] == 400 and s["deals"] == 120 and sum(s["documents"].values()) == 300
    assert sum(s["formats"].values()) == 300 and set(s["stages"]) == set(STAGES)


# ---------------------------------------------------------------- loader and CLI

def test_loader_inserts_everything_and_the_activity_log_follows(dsn, ds, out):
    from ai_sales_pipeline.seed.load import load_dataset

    counts = load_dataset(dsn, out)
    assert counts == {"organizations": len(ds.organizations), "contacts": 400, "deals": 120, "documents": 300}
    with psycopg.connect(dsn) as c:
        assert c.execute("select count(*) from deals").fetchone()[0] == 120
        assert c.execute("select count(*) from activities where entity_type='deal'").fetchone()[0] == 120
        assert c.execute("select count(*) from activities where entity_type='contact'").fetchone()[0] == 400
        assert c.execute("select count(distinct deal_id) from documents").fetchone()[0] == 120
        txt = c.execute("select content from documents where format='txt' limit 1").fetchone()[0]
        assert len(txt) > 100
        assert c.execute("select count(*) from documents where length(content) < 50").fetchone()[0] == 0
    assert load_dataset(dsn, out) == counts  # re-load is idempotent
    with psycopg.connect(dsn) as c:
        assert c.execute("select count(*) from deals").fetchone()[0] == 120


def test_cli_writes_the_dataset_and_prints_stats(tmp_path, capsys):
    from ai_sales_pipeline.seed.cli import main

    assert main(["--out", str(tmp_path / "o"), "--contacts", "40", "--deals", "12", "--documents", "30"]) == 0
    printed = capsys.readouterr().out
    assert "contacts: 40" in printed and "missing-field rate" in printed
    assert len(list((tmp_path / "o" / "documents").iterdir())) == 30
