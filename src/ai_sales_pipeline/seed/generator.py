"""Seeded generator: organisations, contacts, deals, and documents with a ground-truth file.

Everything comes from one ``random.Random(seed)``; the same seed gives the same world.

Ground-truth contract (checked by tests):
  * every string in a document's ``facts[..]["evidence"]`` appears verbatim in the rendered text;
  * a field listed in a document's ``missing`` is really absent from that text;
  * a deal field that is ``None`` in the deal-level truth was withheld by the client and is never claimed;
  * typos land only in prose outside the evidence strings.
"""

from __future__ import annotations

import hashlib
import random
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from . import content as C
from .facts import DATE_STYLES, format_date, format_money
from .render import blocks_to_text

SEED = 20261208
FIELDS = ["scope", "deliverables", "budget", "dates", "decision_makers", "constraints"]
TODAY = date(2026, 12, 1)
STAGES = ["lead", "qualified", "proposal", "negotiation", "won", "lost"]
STAGE_SHARE = [24, 24, 22, 16, 20, 14]
WITHHELD_RATE = {"scope": 0.0, "deliverables": 0.08, "budget": 0.20, "dates": 0.10, "decision_makers": 0.12, "constraints": 0.10}
PRESENT_RATE = {
    "rfp_brief": {"scope": 0.98, "deliverables": 0.88, "budget": 0.75, "dates": 0.88, "decision_makers": 0.70, "constraints": 0.70},
    "email": {"scope": 0.78, "deliverables": 0.45, "budget": 0.45, "dates": 0.58, "decision_makers": 0.45, "constraints": 0.38},
    "meeting_note": {"scope": 0.70, "deliverables": 0.58, "budget": 0.50, "dates": 0.58, "decision_makers": 0.65, "constraints": 0.55},
}
KIND_WEIGHTS = {"rfp_brief": 0.18, "email": 0.42, "meeting_note": 0.40}
FORMAT_WEIGHTS = {
    "rfp_brief": {"pdf": 0.55, "docx": 0.35, "txt": 0.10},
    "email": {"txt": 0.60, "pdf": 0.25, "docx": 0.15},
    "meeting_note": {"docx": 0.50, "txt": 0.40, "pdf": 0.10},
}

_OPEN, _CLOSE = "\x01", "\x02"


def K(text: str) -> str:
    """Protect a fact string from typo noise."""
    return f"{_OPEN}{text}{_CLOSE}"


@dataclass
class Dataset:
    seed: int
    organizations: list[dict[str, Any]] = field(default_factory=list)
    contacts: list[dict[str, Any]] = field(default_factory=list)
    deals: list[dict[str, Any]] = field(default_factory=list)
    documents: list[dict[str, Any]] = field(default_factory=list)
    ground_truth: dict[str, Any] = field(default_factory=dict)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _weighted(rng: random.Random, weights: dict[str, float]) -> str:
    return rng.choices(list(weights), weights=list(weights.values()))[0]


# ------------------------------------------------------------------ world

def _stage_list(rng: random.Random, n: int) -> list[str]:
    total = sum(STAGE_SHARE)
    counts = [max(1, round(n * s / total)) for s in STAGE_SHARE]
    counts[0] += n - sum(counts)
    stages = [s for s, c in zip(STAGES, counts) for _ in range(c)]
    rng.shuffle(stages)
    return stages


def _make_orgs(rng: random.Random, n_orgs: int) -> list[dict[str, Any]]:
    combos = [(a, b) for a in C.ORG_A for b in C.ORG_B]
    rng.shuffle(combos)
    orgs = []
    for i, (a, (b, industry)) in enumerate(combos[:n_orgs], start=1):
        city, country, currency = rng.choice(C.PLACES)
        name = f"{a} {b}"
        orgs.append({
            "id": f"ORG-{i:03d}", "name": name, "domain": f"{_slug(name)}.example.com", "industry": industry,
            "size_band": rng.choice(C.SIZE_BANDS), "city": city, "country": country, "_currency": currency,
        })
    return orgs


def _make_contacts(rng: random.Random, orgs: list[dict[str, Any]], n_contacts: int) -> list[dict[str, Any]]:
    names = [f"{f} {l}" for f in C.FIRST for l in C.LAST]
    rng.shuffle(names)
    plan: list[tuple[dict[str, Any], str]] = []
    for o in orgs:  # every organisation has one senior and one junior contact
        plan += [(o, "senior"), (o, "junior")]
    while len(plan) < n_contacts:
        plan.append((rng.choice(orgs), "senior" if rng.random() < 0.4 else "junior"))
    plan = plan[:n_contacts]
    rng.shuffle(plan)
    contacts = []
    for i, ((org, seniority), name) in enumerate(zip(plan, names), start=1):
        first, last = name.split()
        titles = C.SENIOR_TITLES if seniority == "senior" else C.JUNIOR_TITLES
        contacts.append({
            "id": f"C-{i:04d}", "organization_id": org["id"], "full_name": name,
            "email": f"{first.lower()}.{last.lower()}@{org['domain']}",
            "phone": f"+1-555-{rng.randint(100, 999)}-{rng.randint(1000, 9999)}",
            "title": rng.choice(titles), "seniority": seniority,
            "source": rng.choice(["referral", "web form", "event", "outbound", "partner"]),
        })
    return contacts


def _roundto(x: float, step: int = 500) -> int:
    return max(step, int(round(x / step) * step))


def _make_deals(rng, orgs, contacts, n_deals):
    stages = _stage_list(rng, n_deals)
    by_org: dict[str, list[dict[str, Any]]] = {}
    for c in contacts:
        by_org.setdefault(c["organization_id"], []).append(c)
    org_cycle = [o for o in orgs] + [rng.choice(orgs) for _ in range(max(0, n_deals - len(orgs)))]
    rng.shuffle(org_cycle)
    deals, truths = [], {}
    for i, (stage, org) in enumerate(zip(stages, org_cycle), start=1):
        kind, scopes, pool = rng.choice(C.PROJECTS)
        currency = org["_currency"]
        value = _roundto(10 ** rng.uniform(3.7, 5.4))
        did = f"DEAL-{i:03d}"
        if stage == "won":
            kickoff = TODAY + timedelta(days=rng.randint(-45, 30))
        elif stage == "lost":
            kickoff = TODAY + timedelta(days=rng.randint(20, 120))
        else:
            kickoff = TODAY + timedelta(days=rng.randint(21, 210))
        deadline = kickoff + timedelta(days=rng.randint(40, 240))
        seniors = [c for c in by_org[org["id"]] if c["seniority"] == "senior"]
        dms = rng.sample(seniors, rng.randint(1, min(3, len(seniors))))
        truth: dict[str, Any] = {
            "scope": rng.choice(scopes),
            "deliverables": rng.sample(pool, rng.randint(3, min(5, len(pool)))),
            "budget": {"amount": _roundto(value * rng.uniform(0.9, 1.3)), "currency": currency},
            "dates": {"kickoff": kickoff.isoformat(), "deadline": deadline.isoformat()},
            "decision_makers": [{"name": c["full_name"], "title": c["title"]} for c in dms],
            "constraints": rng.sample(C.CONSTRAINTS, rng.randint(1, 3)),
        }
        for f, p in WITHHELD_RATE.items():
            if rng.random() < p:
                truth[f] = None
        truth["project_kind"] = kind
        truths[did] = truth
        deals.append({
            "id": did, "organization_id": org["id"], "primary_contact_id": rng.choice(by_org[org["id"]])["id"],
            "title": f"{kind.capitalize()} for {org['name']}", "stage": stage, "value": value, "currency": currency,
            "owner": rng.choice(C.OWNERS), "expected_close": (TODAY + timedelta(days=rng.randint(7, 150))).isoformat(),
            "created_at": (TODAY - timedelta(days=rng.randint(5, 400))).isoformat(),
        })
    return deals, truths


# ------------------------------------------------------------------ phrasing

class Ctx:
    def __init__(self, rng, org, sender, owner, surf):
        self.rng, self.org, self.sender, self.owner, self.surf = rng, org, sender, owner, surf

    def pick(self, options):
        return self.rng.choice(options)


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def f_scope(c: Ctx, tone: str) -> list:
    s = K(c.surf["scope"])
    return [("p", c.pick({
        "formal": [f"We are seeking a vendor to deliver {s}.", f"The scope of this engagement is {s}.", f"{c.org['name']} requires {s}."],
        "casual": [f"we are looking for {s}.", f"Basically we need {s} - can you help?", f"I am writing about {s}."],
        "notes": [f"Scope: {s}", f"They want {s}.", f"Core ask is {s}."],
    }[tone]))]


def f_deliverables(c: Ctx, tone: str) -> list:
    items = [K(x) for x in c.surf["deliverables"]]
    if tone == "formal":
        return [("p", "Expected deliverables:")] + [("li", x) for x in items]
    if tone == "casual":
        return [("p", c.pick([f"At a minimum we would need {_join(items)}.", f"What we have in mind: {_join(items)}."]))]
    return [("p", "Deliverables discussed: " + "; ".join(items))]


def f_budget(c: Ctx, tone: str) -> list:
    b = K(c.surf["budget"])
    return [("p", c.pick({
        "formal": [f"The approved budget for this project is {b}.", f"Proposals should not exceed {b} in total.", f"We have allocated {b} for the engagement."],
        "casual": [f"budget is around {b}.", f"We can stretch to {b} but not much more.", f"Our ceiling is {b}."],
        "notes": [f"Budget: {b}", f"Said they have {b} set aside.", f"Money: {b} approved."],
    }[tone]))]


def f_dates(c: Ctx, tone: str) -> list:
    d = c.surf["dates"]
    parts = []
    k, dl = d.get("kickoff"), d["deadline"]
    if tone == "formal":
        if k:
            parts.append(c.pick([f"We would like to start on {K(k)}.", f"Kick-off is planned for {K(k)}."]))
        parts.append(c.pick([f"The work must be completed by {K(dl)}.", f"Final delivery is due {K(dl)}.", f"Our target completion date is {K(dl)}."]))
    elif tone == "casual":
        if k:
            parts.append(f"ideally we start {K(k)}")
        parts.append(c.pick([f"and need it done by {K(dl)}." if k else f"we need it done by {K(dl)}.", f"hard deadline {K(dl)}." if not k else f"with a deadline of {K(dl)}."]))
    else:
        if k:
            parts.append(f"Start: {K(k)}.")
        parts.append(f"Deadline: {K(dl)}.")
    return [("p", " ".join(parts))]


def f_dms(c: Ctx, tone: str) -> list:
    people = [f"{K(n)} ({K(t)})" if c.rng.random() < 0.6 else f"{K(n)} - {K(t)}" for n, t in c.surf["dms"]]
    j = _join(people)
    return [("p", c.pick({
        "formal": [f"Final approval sits with {j}.", f"The decision group is {j}."],
        "casual": [f"{j} will sign off.", f"The people who decide: {j}."],
        "notes": [f"Decision makers: {j}", f"Sign-off from {j}."],
    }[tone]))]


def f_constraints(c: Ctx, tone: str) -> list:
    items = [K(x) for x in c.surf["constraints"]]
    if tone == "formal":
        return [("p", "Requirements and constraints:")] + [("li", x) for x in items]
    if tone == "casual":
        out = [f"One thing to flag: {items[0]}."] + [f"Also, {x}." for x in items[1:]]
        return [("p", " ".join(out))]
    return [("li", f"Constraint: {x}") for x in items]


FIELD_FN = {"scope": f_scope, "deliverables": f_deliverables, "budget": f_budget, "dates": f_dates,
            "decision_makers": f_dms, "constraints": f_constraints}


def vague(c: Ctx, f: str) -> list:
    return [("p", c.pick(C.VAGUE[f]))]


def blurb(c: Ctx) -> str:
    o = c.org
    return f"{o['name']} is a {o['industry']} business based in {o['city']}, with {o['size_band']} staff."


def fields_in_order(c: Ctx, present: set[str], tone: str, shuffle: bool) -> list:
    order = [f for f in FIELDS if f in present]
    if shuffle:
        c.rng.shuffle(order)
    out: list = []
    for f in order:
        out += FIELD_FN[f](c, tone)
    return out


# ------------------------------------------------------------------ document builders

def build_rfp_numbered(c: Ctx, present: set[str]):
    secs = [("About us", [("p", blurb(c)), ("p", c.pick(C.BACKGROUND))])]
    names = {"scope": "Scope of work", "deliverables": "Deliverables", "budget": "Budget", "dates": "Timeline",
             "decision_makers": "Decision process", "constraints": "Requirements and constraints"}
    for f in FIELDS:
        if f in present:
            secs.append((names[f], FIELD_FN[f](c, "formal")))
        elif f == "scope" or c.rng.random() < 0.55:
            secs.append((names[f], vague(c, f)))
    secs.append(("Submission", [("p", x) for x in c.rng.sample(C.SUBMISSION, 2)]))
    blocks: list = [("h", f"Request for Proposal - {c.org['name']}"), ("p", f"Reference: RFP-{c.rng.randint(100, 999)}")]
    for i, (title, body) in enumerate(secs, start=1):
        blocks.append(("h", f"{i}. {title}"))
        blocks += body
    return f"RFP - {c.org['name']}", blocks


def build_rfp_table(c: Ctx, present: set[str]):
    s = c.surf
    kv = [("Client", c.org["name"])]
    kv.append(("Budget", K(s["budget"]) if "budget" in present else c.pick(["To be confirmed", "Not set", "TBC"])))
    if "dates" in present:
        if s["dates"].get("kickoff"):
            kv.append(("Start date", K(s["dates"]["kickoff"])))
        kv.append(("Deadline", K(s["dates"]["deadline"])))
    else:
        kv.append(("Timing", c.pick(["To be confirmed", "Flexible"])))
    if "decision_makers" in present:
        kv.append(("Sponsor" if len(s["dms"]) == 1 else "Approvers", "; ".join(f"{K(n)} ({K(t)})" for n, t in s["dms"])))
    blocks: list = [("h", f"Project brief - {c.org['name']}"), ("p", blurb(c)), ("kv", kv)]
    rest = [f for f in ("scope", "deliverables", "constraints") if f in present]
    if "scope" not in present:
        blocks += vague(c, "scope")
    for f in rest:
        blocks.append(("h", {"scope": "What we need", "deliverables": "Deliverables", "constraints": "Conditions"}[f]))
        blocks += FIELD_FN[f](c, "formal")
    blocks.append(("p", c.pick(C.SUBMISSION)))
    return f"Project brief - {c.org['name']}", blocks


def build_rfp_qa(c: Ctx, present: set[str]):
    q = {"scope": "What do you need built or delivered?", "deliverables": "What should be handed over at the end?",
         "budget": "What budget is approved?", "dates": "What are the key dates?",
         "decision_makers": "Who makes the final decision?", "constraints": "Anything we must respect?"}
    blocks: list = [("h", f"Vendor questionnaire - {c.org['name']}"), ("p", blurb(c))]
    for f in FIELDS:
        blocks.append(("p", f"Q: {q[f]}"))
        if f in present:
            body = FIELD_FN[f](c, "notes")
            blocks.append(("p", "A: " + " ".join(v if k != "kv" else "" for k, v in body)))
        else:
            blocks.append(("p", "A: " + c.pick(["not decided yet", "to be discussed", "n/a for now"])))
    blocks.append(("p", c.pick(C.SUBMISSION)))
    return f"Questionnaire - {c.org['name']}", blocks


def _email_header(c, subject, prefix=""):
    s = c.sender
    return ("raw", f"{prefix}From: {s['full_name']} <{s['email']}>\n{prefix}To: {C.FIRM_EMAIL}\n{prefix}Subject: {subject}")


def build_email_formal(c: Ctx, present: set[str]):
    subject = c.pick(C.EMAIL_SUBJECTS)
    first = c.owner.split()[0]
    blocks: list = [_email_header(c, subject), ("p", f"Dear {first},"),
                    ("p", c.pick([f"I am writing on behalf of {c.org['name']}. {blurb(c)}", f"Thank you for taking our call. {blurb(c)}"]))]
    body = fields_in_order(c, present, "formal", shuffle=True)
    blocks += body
    for f in FIELDS:
        if f not in present and c.rng.random() < 0.25:
            blocks += vague(c, f)
    blocks += [("p", c.pick(["Please let me know if you need anything else from us.", "Happy to jump on a call whenever suits you."])),
               ("p", f"{c.pick(C.SIGNOFFS)},\n{c.sender['full_name']}\n{c.sender['title']}, {c.org['name']}")]
    return subject, blocks


def build_email_terse(c: Ctx, present: set[str]):
    subject = c.pick(C.EMAIL_SUBJECTS).lower()
    blocks: list = [_email_header(c, subject), ("p", f"hi {c.owner.split()[0].lower()},")]
    blocks += fields_in_order(c, present, "casual", shuffle=True)
    blocks += [("p", c.pick(["call me if easier", "let me know", "thx"])),
               ("p", f"{c.sender['full_name'].split()[0]}\nSent from my phone")]
    return subject, blocks


def build_email_forward(c: Ctx, present: set[str]):
    subject = "Fwd: " + c.pick(C.EMAIL_SUBJECTS)
    inner: list = []
    for kind, v in fields_in_order(c, present, "casual", shuffle=False):
        inner.append(("p", "> " + (f"- {v}" if kind == "li" else v)))
    blocks: list = [_email_header(c, subject),
                    ("p", f"{c.owner.split()[0]} - FYI, the client sent this over. Can you take a look?"),
                    ("p", "---------- Forwarded message ----------"), ("p", f"> {blurb(c)}")]
    blocks += inner
    blocks.append(("p", f"> {c.pick(C.SIGNOFFS)}, {c.sender['full_name']}"))
    return subject, blocks


def _note_head(c, tag):
    title = f"{c.pick(C.NOTE_TITLES)} - {c.org['name']}"
    return title, [("h", title), ("p", f"Attendees: {c.owner}; {c.sender['full_name']} ({c.org['name']})")]


def build_note_bullets(c: Ctx, present: set[str]):
    title, blocks = _note_head(c, "b")
    for kind, v in fields_in_order(c, present, "notes", shuffle=True):
        blocks.append(("li", v) if kind == "p" else (kind, v))
    blocks.append(("p", "Next steps:"))
    blocks += [("li", x) for x in c.rng.sample(["Send over a rough estimate", "Book a follow-up call", "Share two case studies",
                                                 "Confirm who joins the next meeting", "Draft a one-page outline"], 2)]
    return title, blocks


def build_note_prose(c: Ctx, present: set[str]):
    title, blocks = _note_head(c, "p")
    lines = [f"Spoke with {c.sender['full_name'].split()[0]} for about half an hour. {blurb(c)}"]
    for kind, v in fields_in_order(c, present, "notes", shuffle=True):
        lines.append(("- " + v) if kind == "li" else v)
    blocks.append(("p", " ".join(lines)))
    blocks.append(("p", c.pick(["Felt positive overall.", "They seemed unsure about timing.", "Need to follow up this week."])))
    return title, blocks


def build_note_actions(c: Ctx, present: set[str]):
    title, blocks = _note_head(c, "a")
    s = c.surf
    kv = []
    if "scope" in present:
        kv.append(("Scope", K(s["scope"])))
    if "deliverables" in present:
        kv.append(("Deliverables", "; ".join(K(x) for x in s["deliverables"])))
    if "budget" in present:
        kv.append(("Budget", K(s["budget"])))
    if "dates" in present:
        kv.append(("Dates", ", ".join(f"{role}: {K(v)}" for role, v in s["dates"].items())))
    if "decision_makers" in present:
        kv.append(("Decision makers", "; ".join(f"{K(n)} - {K(t)}" for n, t in s["dms"])))
    if "constraints" in present:
        kv.append(("Constraints", "; ".join(K(x) for x in s["constraints"])))
    blocks.append(("p", "Key facts"))
    if kv:
        blocks.append(("kv", kv))
    blocks.append(("p", "Action items:"))
    blocks += [("li", x) for x in c.rng.sample(["Send recap email", "Update the deal record", "Ask for sample data", "Schedule a walkthrough", "Check availability"], 2)]
    return title, blocks


BUILDERS = {
    "rfp_brief": [("rfp/numbered", build_rfp_numbered), ("rfp/table", build_rfp_table), ("rfp/qa", build_rfp_qa)],
    "email": [("email/formal", build_email_formal), ("email/terse", build_email_terse), ("email/forward", build_email_forward)],
    "meeting_note": [("note/bullets", build_note_bullets), ("note/prose", build_note_prose), ("note/actions", build_note_actions)],
}

# ------------------------------------------------------------------ noise

_SPLIT = re.compile(f"({_OPEN}.*?{_CLOSE})", re.S)
_WORD = re.compile(r"[A-Za-z]{5,}")


def _typo(word: str, rng: random.Random) -> str:
    i = rng.randint(1, len(word) - 2)
    kind = rng.choice(["swap", "drop", "double"])
    if kind == "swap":
        return word[:i] + word[i + 1] + word[i] + word[i + 2:]
    if kind == "drop":
        return word[:i] + word[i + 1:]
    return word[:i] + word[i] + word[i:]


def _noisy(text: str, rng: random.Random, rate: float, counter: list[int]) -> str:
    def prose(part: str) -> str:
        def sub(m: re.Match) -> str:
            if rate and rng.random() < rate:
                counter[0] += 1
                return _typo(m.group(0), rng)
            return m.group(0)
        return _WORD.sub(sub, part)
    return "".join(p[1:-1] if p.startswith(_OPEN) else prose(p) for p in _SPLIT.split(text))


def apply_noise(blocks, rng, rate):
    counter = [0]
    out = []
    for kind, value in blocks:
        if kind == "kv":
            out.append((kind, [(_noisy(k, rng, 0, counter), _noisy(v, rng, rate, counter)) for k, v in value]))
        else:
            out.append((kind, _noisy(value, rng, rate, counter)))
    return out, counter[0]


# ------------------------------------------------------------------ documents

def _subset(rng: random.Random, pool: list, n: int) -> list:
    """n items of pool, original order kept."""
    return [pool[j] for j in sorted(rng.sample(range(len(pool)), n))]


def generate(seed: int = SEED, n_contacts: int = 400, n_deals: int = 120, n_documents: int = 300) -> Dataset:
    rng = random.Random(seed)
    n_orgs = max(1, min(round(n_deals * 0.72), n_contacts // 3))
    orgs = _make_orgs(rng, n_orgs)
    contacts = _make_contacts(rng, orgs, n_contacts)
    deals, truths = _make_deals(rng, orgs, contacts, n_deals)
    org_by = {o["id"]: o for o in orgs}
    deal_by = {d["id"]: d for d in deals}
    by_org: dict[str, list[dict[str, Any]]] = {}
    for c in contacts:
        by_org.setdefault(c["organization_id"], []).append(c)

    # how many documents per deal (later stages carry more paper)
    stage_w = {"lead": 0.6, "qualified": 1.0, "proposal": 1.5, "negotiation": 1.8, "won": 1.6, "lost": 1.0}
    slots = [d["id"] for d in deals]
    extra = rng.choices([d["id"] for d in deals], weights=[stage_w[d["stage"]] for d in deals], k=max(0, n_documents - n_deals))
    slots = (slots + extra)[:n_documents]
    rng.shuffle(slots)

    documents: list[dict[str, Any]] = []
    gt_docs: dict[str, Any] = {}
    seen_first: set[str] = set()
    for i, deal_id in enumerate(slots, start=1):
        deal = deal_by[deal_id]
        truth = truths[deal_id]
        org = org_by[deal["organization_id"]]
        kind = "rfp_brief" if deal_id not in seen_first and rng.random() < 0.40 else _weighted(rng, KIND_WEIGHTS)
        seen_first.add(deal_id)
        fmt = _weighted(rng, FORMAT_WEIGHTS[kind])
        juniors = [c for c in by_org[org["id"]] if c["seniority"] == "junior"]
        sender = rng.choice(juniors)

        present = {f for f in FIELDS if truth[f] is not None and rng.random() < PRESENT_RATE[kind][f]}
        if not present:
            present = {next(f for f in FIELDS if truth[f] is not None)}

        facts: dict[str, Any] = {}
        surf: dict[str, Any] = {}
        date_style = rng.choice(DATE_STYLES)
        if "scope" in present:
            surf["scope"] = truth["scope"]
            facts["scope"] = {"value": truth["scope"], "evidence": truth["scope"]}
        if "deliverables" in present:
            pool = truth["deliverables"]
            n = len(pool) if (kind == "rfp_brief" and rng.random() < 0.7) else rng.randint(1, len(pool))
            chosen = _subset(rng, pool, n)
            surf["deliverables"] = chosen
            facts["deliverables"] = {"value": list(chosen), "evidence": list(chosen)}
        if "budget" in present:
            b = truth["budget"]
            text = format_money(b["amount"], b["currency"], rng)
            surf["budget"] = text
            facts["budget"] = {"value": dict(b), "evidence": text}
        if "dates" in present:
            roles = ["deadline"] + (["kickoff"] if rng.random() < (0.8 if kind == "rfp_brief" else 0.55) else [])
            surf["dates"] = {r: format_date(date.fromisoformat(truth["dates"][r]), rng, date_style) for r in roles}
            facts["dates"] = {"value": {r: truth["dates"][r] for r in roles}, "evidence": dict(surf["dates"])}
        if "decision_makers" in present:
            pool = truth["decision_makers"]
            n = len(pool) if (kind == "rfp_brief" and rng.random() < 0.7) else rng.randint(1, len(pool))
            chosen = _subset(rng, pool, n)
            surf["dms"] = [(x["name"], x["title"]) for x in chosen]
            facts["decision_makers"] = {"value": [dict(x) for x in chosen], "evidence": [dict(x) for x in chosen]}
        if "constraints" in present:
            pool = truth["constraints"]
            n = rng.randint(1, len(pool))
            chosen = _subset(rng, pool, n)
            surf["constraints"] = chosen
            facts["constraints"] = {"value": list(chosen), "evidence": list(chosen)}

        style, builder = rng.choice(BUILDERS[kind])
        ctx = Ctx(rng, org, sender, deal["owner"], surf)
        title, blocks = builder(ctx, set(facts))
        rate = rng.choice([0, 0, 0.015, 0.03, 0.06])
        if style == "email/terse":
            rate = rng.choice([0.04, 0.08])
        blocks, typos = apply_noise(blocks, rng, rate)

        doc_id = f"DOC-{i:04d}"
        filename = f"documents/{doc_id}.{fmt}"
        documents.append({
            "id": doc_id, "deal_id": deal_id, "organization_id": org["id"], "kind": kind, "format": fmt,
            "title": title, "filename": filename, "style": style, "author": sender["full_name"],
            "blocks": blocks, "text": blocks_to_text(blocks),
        })
        gt_docs[doc_id] = {
            "deal_id": deal_id, "kind": kind, "format": fmt, "filename": filename, "facts": facts,
            "missing": [f for f in FIELDS if f not in facts], "deal_scope_kind": truth["project_kind"],
            "noise": {"typos": typos, "style": style},
        }

    revealed: dict[str, set[str]] = {d["id"]: set() for d in deals}
    for g in gt_docs.values():
        revealed[g["deal_id"]] |= set(g["facts"])
    gt_deals = {}
    for deal_id, t in truths.items():
        gt_deals[deal_id] = {**{f: t[f] for f in FIELDS}, "project_kind": t["project_kind"],
                             "missing": [f for f in FIELDS if f not in revealed[deal_id]]}
    for o in orgs:
        o.pop("_currency", None)
    ground_truth = {"seed": seed, "fields": FIELDS, "deals": gt_deals, "documents": gt_docs}
    return Dataset(seed, orgs, contacts, deals, documents, ground_truth)
