"""
Project validated run-output JSON into the two downstream stores:

  1. the Kuzu property graph  — APPEND-ONLY log + entity source of truth
  2. the Baserow table        — human-browsable projection of current accepted leads

The graph is a DERIVED, rebuildable artifact (see .gitignore): the committed source of truth is
data/runs/*.json, replayed into the graph. So `rebuild()` replays every committed run in order into
a fresh graph each time, which is what makes cross-week append and domain dedup real. Baserow is
downstream of the same validated JSON; neither store writes to the other.

APPEND-ONLY contract, enforced by construction (ADR-0006):
  * LOG nodes (Run / SearchQuery / SearchResult / Source / Consideration) are written with
    `MERGE ... ON CREATE SET` and NO `ON MATCH` clause, so a node created by a prior run is matched
    and left byte-identical — never updated, never deleted. Kuzu's MERGE cannot delete. A run is
    written once: a duplicate run_id is refused, so a retried run can never graft onto an old one.
  * ENTITY nodes (Company / Round / Investor) are MERGEd on their canonical key and may accumulate
    the latest resolved view with `ON MATCH SET` (never blanking a known value with an empty one),
    while the immutable Consideration/Round records keep the history. Company keys on its normalized
    name + country (ADR-0020, superseding the domain key), so the same company resolves to ONE node
    across weeks and spelling/legal-suffix variants even when the evidence page never prints its domain.
"""
from __future__ import annotations

import gc
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path

import kuzu
from jsonschema import Draft202012Validator

from agent import considerations, identity, modelcalls
from agent.tools import baserow

ROOT = Path(__file__).resolve().parent.parent
GRAPH_DIR = ROOT / "data" / "graph.kuzu"
RUNS_DIR = ROOT / "data" / "runs"
_SCHEMA = json.loads((ROOT / "schema" / "lead.schema.json").read_text(encoding="utf-8"))

_NODE_DDL = [
    "CREATE NODE TABLE IF NOT EXISTS Run(run_id STRING, started_at STRING, model STRING, config_hash STRING, PRIMARY KEY(run_id))",
    "CREATE NODE TABLE IF NOT EXISTS SearchQuery(id STRING, query_id STRING, text STRING, lane STRING, issued_at STRING, PRIMARY KEY(id))",
    "CREATE NODE TABLE IF NOT EXISTS SearchResult(id STRING, url STRING, title STRING, rank INT64, pursued BOOLEAN, skip_reason STRING, PRIMARY KEY(id))",
    "CREATE NODE TABLE IF NOT EXISTS Source(id STRING, url STRING, fetched_at STRING, http_status INT64, content_hash STRING, excerpt STRING, PRIMARY KEY(id))",
    "CREATE NODE TABLE IF NOT EXISTS Consideration(id STRING, run_id STRING, decision STRING, reason STRING, evidence_state STRING, fit_score DOUBLE, fit_breakdown STRING, industry STRING, PRIMARY KEY(id))",
    ("CREATE NODE TABLE IF NOT EXISTS Company(key STRING, domain STRING, name STRING, country STRING, org_type STRING, website STRING, hq_state STRING, "
     "design_gap STRING, ux_intensity STRING, company_scale STRING, business_phone STRING, contact_email STRING, aliases STRING[], PRIMARY KEY(key))"),
    "CREATE NODE TABLE IF NOT EXISTS Round(id STRING, stage STRING, amount_usd DOUBLE, amount_raw STRING, announced_date STRING, PRIMARY KEY(id))",
    "CREATE NODE TABLE IF NOT EXISTS Investor(name STRING, PRIMARY KEY(name))",
]
_REL_DDL = [
    "CREATE REL TABLE IF NOT EXISTS ISSUED(FROM Run TO SearchQuery)",
    "CREATE REL TABLE IF NOT EXISTS RETURNED(FROM SearchQuery TO SearchResult)",
    "CREATE REL TABLE IF NOT EXISTS POINTS_TO(FROM SearchResult TO Source)",
    "CREATE REL TABLE IF NOT EXISTS PRODUCED(FROM Run TO Consideration)",
    "CREATE REL TABLE IF NOT EXISTS ABOUT(FROM Consideration TO Company)",
    "CREATE REL TABLE IF NOT EXISTS CITES(FROM Consideration TO Source)",
    "CREATE REL TABLE IF NOT EXISTS RAISED(FROM Company TO Round)",
    "CREATE REL TABLE IF NOT EXISTS LED_BY(FROM Round TO Investor)",
    "CREATE REL TABLE IF NOT EXISTS HAS_PARTICIPANT(FROM Round TO Investor)",
    "CREATE REL TABLE IF NOT EXISTS EVIDENCED_BY(FROM Round TO Source)",
]

# Log-node labels (the append-only set): written ON CREATE only, never ON MATCH.
# A guard test asserts no log-node MERGE in this file carries an ON MATCH clause.
LOG_NODES = ("Run", "SearchQuery", "SearchResult", "Source", "Consideration")

# Company properties the graph stores, so the Baserow projection is rebuildable FROM the graph.
# `domain` is now a stored attribute (kept when the page prints it), not the identity key (ADR-0020).
_COMPANY_PROPS = ("domain", "name", "country", "org_type", "website", "hq_state",
                  "design_gap", "ux_intensity", "company_scale", "business_phone", "contact_email")


def rebuild(runs_dir: Path = RUNS_DIR, graph_dir: Path = GRAPH_DIR, project_latest: bool = True) -> None:
    """Replay every committed run, in order, into a FRESH graph (the derived-artifact model), then
    project the latest run's accepted leads. Lexicographic filename order == chronological (ts prefix).

    Atomic and fail-loud: every run is validated BEFORE anything is deleted, and the replay builds a
    staging graph that is swapped in only if the whole replay succeeds — so one bad committed run fails
    the build loudly and leaves the prior good graph untouched, never a half-written one."""
    run_paths = sorted(Path(runs_dir).glob("*.json"))
    datas = [_load_validated(path) for path in run_paths]   # validate ALL first (schema); raises before any write
    if not datas:
        return
    staging = Path(str(graph_dir) + ".rebuilding")
    _remove_graph(staging)
    try:
        for data in datas:
            write_graph(data, staging)                       # a structural raise here aborts the swap
    except BaseException:
        _remove_graph(staging)
        raise
    gc.collect()                                             # release Kuzu's file handle before the swap
    _swap_graph(staging, graph_dir)
    if project_latest:
        _project_baserow(datas[-1])
        _project_log(datas[-1])


def _graph_paths(path: Path) -> list[Path]:
    """A Kuzu DB is a single file plus a transient .wal sidecar (not a directory)."""
    p = Path(path)
    return [p, Path(str(p) + ".wal")]


def _remove_graph(path: Path) -> None:
    for f in _graph_paths(path):
        if f.is_dir():
            shutil.rmtree(f)
        elif f.exists():
            f.unlink()


def _swap_graph(staging: Path, graph_dir: Path) -> None:
    _remove_graph(graph_dir)
    os.replace(staging, graph_dir)
    wal = Path(str(staging) + ".wal")
    if wal.exists():
        os.replace(wal, Path(str(graph_dir) + ".wal"))


def build(run_output_path: Path, graph_dir: Path | None = None, project: bool = True) -> None:
    """Append one validated run to the graph and (optionally) project its accepted leads."""
    data = _load_validated(run_output_path)
    write_graph(data, graph_dir or GRAPH_DIR)
    if project:
        _project_baserow(data)
        _project_log(data)


def _load_validated(path: Path) -> dict:
    """Read and schema-validate a run-output file. Invariant 3: the builder trusts only validated
    JSON, so it re-validates at the boundary rather than relying on an upstream caller's discipline."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    errors = sorted(Draft202012Validator(_SCHEMA).iter_errors(data), key=lambda e: list(e.path))
    if errors:
        raise ValueError(f"{path}: run-output failed schema validation: {errors[0].message}")
    return data


def write_graph(data: dict, graph_dir: Path) -> None:
    """MERGE entity nodes; append (never update) log nodes and their edges."""
    conn = kuzu.Connection(kuzu.Database(str(graph_dir)))
    for ddl in _NODE_DDL + _REL_DDL:
        conn.execute(ddl)
    _write_run(conn, data)


def _s(value: object) -> str:
    return "" if value is None else str(value)


def _norm_domain(domain: object) -> str:
    """Normalize the optional domain ATTRIBUTE: lowercase, no scheme, no leading www., no trailing
    dot/slash. So acme.com, A.com, www.acme.com and https://acme.com/ store as one value. Returns ""
    for an absent domain (domain is an attribute now, not the identity key — ADR-0020)."""
    d = _s(domain).strip().lower()
    d = d.removeprefix("https://").removeprefix("http://")
    d = d.split("/")[0].split("?")[0].split("#")[0]   # drop path, query, fragment
    if "@" in d:
        d = d.rsplit("@", 1)[1]                        # drop userinfo
    d = d.split(":")[0]                                # drop port
    return d.removeprefix("www.").rstrip(".")


def _rid(*parts: object) -> str:
    """A deterministic single-column key for a composite-identity node (full digest, no truncation)."""
    return hashlib.sha1("\x1f".join("" if p is None else str(p) for p in parts).encode()).hexdigest()


def _rows(conn: kuzu.Connection, query: str, params: dict | None = None) -> list:
    result = conn.execute(query, params) if params else conn.execute(query)
    out = []
    while result.has_next():
        out.append(result.get_next())
    return out


def read_log_nodes(conn: kuzu.Connection) -> dict[tuple[str, str], dict]:
    """Every APPEND-ONLY log node, keyed by (label, primary-key), with its stored properties. The
    physical `_id`/`_label` keys are dropped: `_id` is a storage offset that differs between two
    separately built graphs, so comparing it would flag every node. Entity nodes (Company / Round /
    Investor) are intentionally absent — they may accumulate the latest resolved view (ADR-0006). The
    verifier's append-only check (ADR-0007) diffs this across two graphs; it lives here because the
    builder owns the graph schema and the LOG_NODES set."""
    out: dict[tuple[str, str], dict] = {}
    for label in LOG_NODES:
        key = "run_id" if label == "Run" else "id"
        for row in _rows(conn, f"MATCH (n:{label}) RETURN n"):
            props = {k: v for k, v in row[0].items() if not k.startswith("_")}
            out[(label, props[key])] = props
    return out


def _num(value: object) -> float | None:
    """A finite number, or None for a genuinely absent value. A present-but-non-numeric value is a
    bug in validated input, so it raises rather than silently becoming null."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"expected a number or null, got {value!r}")  # noqa: TRY004 - validated-input value error, not a caller type bug
    return float(value)


def _write_run(conn: kuzu.Connection, data: dict) -> None:
    run = data["run"]
    run_id = run["run_id"]
    if _rows(conn, "MATCH (r:Run {run_id:$id}) RETURN r.run_id", {"id": run_id}):
        raise ValueError(f"run_id already in graph (a run is written once): {run_id}")
    conn.execute(
        "MERGE (r:Run {run_id:$id}) ON CREATE SET r.started_at=$s, r.model=$m, r.config_hash=$h",
        {"id": run_id, "s": _s(run.get("started_at")), "m": _s(run.get("model")), "h": _s(run.get("config_hash"))},
    )

    url_to_source: dict[str, str] = {}
    for s in data.get("sources", []):
        sid = _rid(s["url"], s["fetched_at"])
        conn.execute(
            "MERGE (x:Source {id:$id}) ON CREATE SET x.url=$u, x.fetched_at=$f, x.http_status=$st, "
            "x.content_hash=$ch, x.excerpt=$ex",
            {"id": sid, "u": s["url"], "f": s["fetched_at"], "st": int(s.get("http_status") or 0),
             "ch": _s(s.get("content_hash")), "ex": _s(s.get("excerpt"))},
        )
        url_to_source.setdefault(s["url"], sid)

    for q in data.get("queries", []):
        qid = q["query_id"]
        # SCOPE the search-node ids by run: a query_id is stable across weeks (sha1 of lane+text), so
        # without this a later run would match the prior week's node and silently drop its own text,
        # rank, pursued and issued_at. Each run's search is its own immutable log record.
        sqid = _rid(run_id, qid)
        conn.execute(
            "MERGE (x:SearchQuery {id:$id}) ON CREATE SET x.query_id=$qid, x.text=$t, x.lane=$l, x.issued_at=$i",
            {"id": sqid, "qid": qid, "t": _s(q.get("text")), "l": _s(q.get("lane")), "i": _s(q.get("issued_at"))},
        )
        conn.execute("MATCH (r:Run {run_id:$r}),(q:SearchQuery {id:$q}) MERGE (r)-[:ISSUED]->(q)",
                     {"r": run_id, "q": sqid})
        for res in q.get("results", []):
            rrid = _rid(run_id, qid, res["url"])
            conn.execute(
                "MERGE (x:SearchResult {id:$id}) ON CREATE SET x.url=$u, x.title=$t, x.rank=$rk, "
                "x.pursued=$p, x.skip_reason=$sr",
                {"id": rrid, "u": res["url"], "t": _s(res.get("title")), "rk": int(res.get("rank") or 0),
                 "p": bool(res.get("pursued")), "sr": _s(res.get("skip_reason"))},
            )
            conn.execute("MATCH (q:SearchQuery {id:$q}),(x:SearchResult {id:$id}) MERGE (q)-[:RETURNED]->(x)",
                         {"q": sqid, "id": rrid})
            if res.get("pursued") and res["url"] in url_to_source:
                conn.execute("MATCH (x:SearchResult {id:$id}),(s:Source {id:$sid}) MERGE (x)-[:POINTS_TO]->(s)",
                             {"id": rrid, "sid": url_to_source[res["url"]]})

    # Fold same-company considerations BEFORE writing so ANY committed run stays replayable — the research
    # job commits its JSON even when verify is red, so a run with the same company covered by two outlets
    # can already be in history (ADR-0021). The producer folds too; this is the guarantee for history that
    # is already committed. Named duplicates are gone after this, so the key-collision guard below is a
    # post-fold invariant that can only fire on a fold regression, never on normal data.
    seen_keys: set[str] = set()
    for idx, cons in enumerate(considerations.fold(data.get("considerations", []))):
        co = cons["company"]
        key = identity.company_key(co["name"], co["country"])
        if not key:
            # An unnamed/unidentifiable company (always reviewed out): give it a per-consideration key so
            # two different unnamed companies in one run never collide or silently merge into one node.
            key = f"unnamed:{run_id}:{idx}"
        if key in seen_keys:
            raise ValueError(f"two considerations for one company in a single run: {key}")
        seen_keys.add(key)
        _merge_company(conn, co, key)
        cid = _rid(run_id, key)
        conn.execute(
            "MERGE (x:Consideration {id:$id}) ON CREATE SET x.run_id=$r, x.decision=$d, x.reason=$rs, "
            "x.evidence_state=$es, x.fit_score=$fs, x.fit_breakdown=$fb, x.industry=$ind",
            {"id": cid, "r": run_id, "d": cons["decision"], "rs": cons["reason"],
             "es": cons["evidence_state"], "fs": _num(cons.get("fit_score")),
             "fb": cons.get("fit_breakdown"), "ind": cons.get("industry")},
        )
        conn.execute("MATCH (r:Run {run_id:$r}),(x:Consideration {id:$id}) MERGE (r)-[:PRODUCED]->(x)",
                     {"r": run_id, "id": cid})
        conn.execute("MATCH (x:Consideration {id:$id}),(c:Company {key:$k}) MERGE (x)-[:ABOUT]->(c)",
                     {"id": cid, "k": key})
        for url in cons.get("cites", []):
            if url in url_to_source:
                conn.execute("MATCH (x:Consideration {id:$id}),(s:Source {id:$sid}) MERGE (x)-[:CITES]->(s)",
                             {"id": cid, "sid": url_to_source[url]})
        if cons.get("round"):
            _merge_round(conn, key, cons["round"], url_to_source)


def _merge_company(conn: kuzu.Connection, co: dict, key: str) -> None:
    """Entity upsert keyed on the normalized name+country KEY (ADR-0020). On match, a non-empty incoming
    value updates the node but a blank one never overwrites a known value; the company's name and any
    domain variant accumulate into `aliases`, which records the spellings seen across weeks. The stored
    `domain` attribute is normalized here (it is no longer the identity)."""
    co = {**co, "domain": _norm_domain(co.get("domain"))}      # normalize the optional domain attribute
    cols = ", ".join(f"c.{p}" for p in _COMPANY_PROPS)
    existing = _rows(conn, f"MATCH (c:Company {{key:$k}}) RETURN {cols}, c.aliases", {"k": key})
    prior = existing[0] if existing else [None] * (len(_COMPANY_PROPS) + 1)
    props = {p: (_s(co.get(p)) or _s(prior[i])) for i, p in enumerate(_COMPANY_PROPS)}

    prior_aliases = set(prior[-1]) if prior[-1] else set()
    variants = {props["name"], props["domain"]}
    aliases = sorted(prior_aliases | {a for a in variants if a})

    sets = ", ".join(f"c.{p}=${p}" for p in _COMPANY_PROPS) + ", c.aliases=$aliases"
    conn.execute(
        f"MERGE (c:Company {{key:$k}}) ON CREATE SET {sets} ON MATCH SET {sets}",
        {"k": key, "aliases": aliases, **props},
    )


def _merge_round(conn: kuzu.Connection, key: str, rnd: dict, url_to_source: dict[str, str]) -> None:
    rid = _rid(key, rnd.get("stage"), rnd.get("announced_date"))
    amount = _num(rnd.get("amount_usd"))
    raw = _s(rnd.get("amount_raw"))
    prior = _rows(conn, "MATCH (x:Round {id:$id}) RETURN x.amount_usd, x.amount_raw", {"id": rid})
    if prior:                                             # a later week may correct the amount, but a
        amount = amount if amount is not None else prior[0][0]  # blank must never wipe a known one
        raw = raw or _s(prior[0][1])
    conn.execute(
        "MERGE (x:Round {id:$id}) ON CREATE SET x.stage=$s, x.amount_usd=$a, x.amount_raw=$ar, x.announced_date=$d "
        "ON MATCH SET x.amount_usd=$a, x.amount_raw=$ar",
        {"id": rid, "s": _s(rnd.get("stage")), "a": amount, "ar": raw, "d": _s(rnd.get("announced_date"))},
    )
    conn.execute("MATCH (c:Company {key:$k}),(x:Round {id:$id}) MERGE (c)-[:RAISED]->(x)", {"k": key, "id": rid})
    if rnd.get("lead_investor"):
        conn.execute("MERGE (i:Investor {name:$n})", {"n": rnd["lead_investor"]})
        conn.execute("MATCH (x:Round {id:$id}),(i:Investor {name:$n}) MERGE (x)-[:LED_BY]->(i)",
                     {"id": rid, "n": rnd["lead_investor"]})
    for participant in rnd.get("participants") or []:
        if participant:
            conn.execute("MERGE (i:Investor {name:$n})", {"n": participant})
            conn.execute("MATCH (x:Round {id:$id}),(i:Investor {name:$n}) MERGE (x)-[:HAS_PARTICIPANT]->(i)",
                         {"id": rid, "n": participant})
    ev = rnd.get("evidence_url")
    if ev and ev in url_to_source:
        conn.execute("MATCH (x:Round {id:$id}),(s:Source {id:$sid}) MERGE (x)-[:EVIDENCED_BY]->(s)",
                     {"id": rid, "sid": url_to_source[ev]})


# The single-select Baserow columns whose stored option text differs from our schema's enum value.
# Every other single-select (Country, Funding Stage, Evidence State, Design Gap Signal, Product UX
# Intensity, Company Scale) already uses the exact option text our schema emits, so it maps straight through.
_ORG_TYPE_TO_SELECT = {"for-profit": "For-profit", "nonprofit": "Nonprofit"}
_DECISION_TO_STATUS = {"Accepted": "Accepted", "ReviewedOut": "Reviewed Out"}
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Wide single-selects the model fills with a value that may not match an option. Sending an unknown option
# 400s the row, so these are projected ONLY when the value is in the table's option set; otherwise dropped
# (the fact still lives in the graph). Both sets mirror the live table (get_table_schema, table 1376362,
# 2026-12-14); an option added in Baserow is dropped here until the set is updated — safe degradation, not a
# 400 (ADR-0024).
_US_STATES = {
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado", "Connecticut", "Delaware",
    "District of Columbia", "Florida", "Georgia", "Hawaii", "Idaho", "Illinois", "Indiana", "Iowa",
    "Kansas", "Kentucky", "Louisiana", "Maine", "Maryland", "Massachusetts", "Michigan", "Minnesota",
    "Mississippi", "Missouri", "Montana", "Nebraska", "Nevada", "New Hampshire", "New Jersey", "New Mexico",
    "New York", "North Carolina", "North Dakota", "Ohio", "Oklahoma", "Oregon", "Pennsylvania",
    "Rhode Island", "South Carolina", "South Dakota", "Tennessee", "Texas", "Utah", "Vermont", "Virginia",
    "Washington", "West Virginia", "Wisconsin", "Wyoming",
}
_INDUSTRY_OPTIONS = {
    "Healthtech", "Fintech", "Cybersecurity", "Edtech", "AI Research / Data", "Robotics / Infrastructure",
    "Nonprofit — Edtech", "Medtech", "Insurtech", "Payments", "Wealthtech", "Devtools", "AI SaaS",
    "Energy / Climate", "Logistics / Supply Chain", "Proptech", "Martech", "Retail-tech", "Vertical SaaS",
    "HRtech", "Media", "Govtech", "Legaltech", "Nonprofit — Social Impact",
}


def _iso_date_or_none(value) -> str | None:
    """A Baserow date column 400s on a non-ISO string, and the schema's "format": date is annotation-only
    (not asserted — verify.py builds the validator with no format_checker), so a committed run can carry a
    free-form announced_date like "late 2026". Send it only when it is a bare ISO date; otherwise drop it
    (the date still lives in the graph and in the Funding Evidence receipt) rather than break the row."""
    return value if isinstance(value, str) and _ISO_DATE.match(value) else None


def _select_or_none(value, options: set) -> str | None:
    """A Baserow single-select 400s on a value that is not one of its options. For the wide, model-filled
    selects (HQ state, industry) the value may not match, so project it only when it is a known option;
    otherwise drop it (the fact stays in the graph) rather than break the row (ADR-0024)."""
    return value if value in options else None


def _project_baserow(data: dict) -> None:
    """Upsert one Baserow row per Accepted company (the browsable current-leads view). Projects the SAME
    folded list the graph is built from (considerations.fold), so a run with one company covered by two
    outlets projects the stronger, cite-unioned record once — the graph and the projection never diverge
    (ADR-0006/0021).

    Resilient per row (ADR-0022): one lead whose upsert is rejected (a 4xx on a single value) is logged
    and skipped, never aborting the projection of the rest. A config failure (missing token: KeyError) or
    an empty key (ValueError) still propagates, and if EVERY lead fails the whole projection fails loud —
    so a systemic break is never hidden, only a single odd row is tolerated."""
    accepted = [c for c in considerations.fold(data.get("considerations", [])) if c["decision"] == "Accepted"]
    failures: list[str] = []
    for c in accepted:
        name = c["company"].get("name")
        try:
            baserow.upsert_lead(_to_row(c, data.get("run")))
        except RuntimeError as exc:                           # a per-lead API rejection (4xx/5xx): isolate it
            failures.append(f"{name}: {exc}")
            print(f"  projection: skipped {name!r} ({exc})", file=sys.stderr)
    if accepted and len(failures) == len(accepted):
        raise RuntimeError(f"Baserow projection failed for ALL {len(accepted)} leads (systemic): {failures[:3]}")


_LOG_CAP = 2000     # per-field Detail cap for the log (field names + outcomes + values, never page text)


def _field_specs(consideration: dict, run: dict | None = None) -> list[tuple]:
    """The single source for BOTH the projected Baserow row and the per-field log: one tuple per target
    column, (field_name, action, raw_value, final_value). `raw_value` is what the agent produced before the
    mapping/validation named by `action`; `final_value` is what the column gets (None/"" when dropped). Row
    and log derive from this same list, so they can never drift (ADR-0025)."""
    run = run or {}
    co = consideration["company"]
    rnd = consideration.get("round") or {}
    week = (run.get("started_at") or "")[:10]
    cites = consideration.get("cites") or []
    return [
        ("Company", "map company.name", co.get("name"), co.get("name")),
        ("Status", "map decision to status", consideration.get("decision"),
         _DECISION_TO_STATUS.get(consideration.get("decision"))),
        ("Week Of", "validate ISO date", week, _iso_date_or_none(week)),
        ("Scan ID", "map run.run_id", run.get("run_id"), run.get("run_id")),
        ("Domain", "normalize domain", co.get("domain"), _norm_domain(co.get("domain"))),
        ("Website", "map company.website", co.get("website"), co.get("website")),
        ("Org Type", "map org_type to option", co.get("org_type"), _ORG_TYPE_TO_SELECT.get(co.get("org_type"))),
        ("Country", "map company.country", co.get("country"), co.get("country")),
        ("Industry", "select from Industry options", consideration.get("industry"),
         _select_or_none(consideration.get("industry"), _INDUSTRY_OPTIONS)),   # consideration-level, not company (schema)
        ("State (US — HQ)", "select from US states", co.get("hq_state"),
         _select_or_none(co.get("hq_state"), _US_STATES)),
        ("Funding Stage", "map round.stage", rnd.get("stage"), rnd.get("stage")),
        ("Funding Amount", "map round.amount_raw (verbatim)", rnd.get("amount_raw"), rnd.get("amount_raw")),
        ("Funding Round Date", "validate ISO date", rnd.get("announced_date"),
         _iso_date_or_none(rnd.get("announced_date"))),
        ("Lead Investor / Top Funder", "map round.lead_investor", rnd.get("lead_investor"), rnd.get("lead_investor")),
        ("Funding Evidence (Receipt)", "map round.evidence_quote (verbatim)", rnd.get("evidence_quote"),
         rnd.get("evidence_quote")),
        ("Evidence State", "map evidence_state", consideration.get("evidence_state"),
         consideration.get("evidence_state")),
        ("Source Links", "join cites", cites or None, "\n".join(cites) or None),
        ("Design Gap Signal", "map design_gap", co.get("design_gap"), co.get("design_gap")),
        ("Product UX Intensity", "map ux_intensity", co.get("ux_intensity"), co.get("ux_intensity")),
        ("Company Scale", "map company_scale", co.get("company_scale"), co.get("company_scale")),
        ("Business Phone (verified, no cell)", "map business_phone", co.get("business_phone"), co.get("business_phone")),
        ("Company Contact Email", "map contact_email", co.get("contact_email"), co.get("contact_email")),
        ("Notes", "map reason", consideration.get("reason"), consideration.get("reason")),
        ("Limitations / Not Verified", "map fit_breakdown", consideration.get("fit_breakdown"),
         consideration.get("fit_breakdown")),
    ]


# The numbered pipeline step (the Scan Steps table) that PRODUCES each field's value, so a blank field in the
# Log joins to the model-call log (ADR-0026) by Company + Run + this step: blank field -> its Source Step ->
# the AI Model Call for that company/step -> the raw response that did or did not produce it. For a field a
# model produced, this MUST be a step the seam actually records a call at (11 extract, 13 classify from the
# shared owner) — NOT the verbatim gate (12), which runs no model call, so the verbatim-gated fields point at
# the EXTRACT call that produced them; the field-log Detail still says "rejected by verbatim" when the gate
# nulled a value, so that distinction is not lost (judge-arch F2/F3). The code-only steps are deterministic
# (no model call expected): 4 run-id stamp, 18 decision/record, 26 projection-time assembly.
_EXTRACT, _CLASSIFY = modelcalls.STEP_EXTRACT, modelcalls.STEP_CLASSIFY   # single owner (agent/modelcalls.py)
_STEP_RUN_OPEN, _STEP_DECISION, _STEP_PROJECTION = 4, 18, 26              # deterministic, code-only steps
_FIELD_SOURCE_STEP = {
    "Company": _EXTRACT, "Status": _STEP_DECISION, "Week Of": _STEP_PROJECTION, "Scan ID": _STEP_RUN_OPEN,
    "Domain": _EXTRACT, "Website": _EXTRACT, "Org Type": _EXTRACT, "Country": _EXTRACT,
    "Industry": _CLASSIFY, "State (US — HQ)": _EXTRACT, "Funding Stage": _EXTRACT,
    "Funding Amount": _EXTRACT, "Funding Round Date": _EXTRACT, "Lead Investor / Top Funder": _EXTRACT,
    "Funding Evidence (Receipt)": _EXTRACT, "Evidence State": _CLASSIFY, "Source Links": _STEP_PROJECTION,
    "Design Gap Signal": _CLASSIFY, "Product UX Intensity": _CLASSIFY, "Company Scale": _CLASSIFY,
    "Business Phone (verified, no cell)": _EXTRACT, "Company Contact Email": _EXTRACT,
    "Notes": _STEP_DECISION, "Limitations / Not Verified": _CLASSIFY,
}


# Contact-PII fields whose VALUE is never echoed into the log: the log records only whether they populated
# (success/failure), so the Scanned Leads row stays the single store of that PII and the Log is not a second
# one needing its own erasure path (ADR-0025, judge-arch Finding 1).
_PII_LOG_FIELDS = {"Business Phone (verified, no cell)", "Company Contact Email"}


def _project_log(data: dict) -> None:
    """Project the per-field population log for this run's accepted leads to the Baserow Log table (ADR-0025):
    for every target field, the field, the action taken, and the result (success/failure). It is a
    deterministic view of the committed run JSON (regenerable, so no new data lands in git), append-only,
    idempotent per run, and non-fatal. The whole path is wrapped so building OR writing the log can never red
    the build — the log is an aid; the committed run JSON is the source of truth."""
    try:
        baserow.append_log_rows(_to_log_rows(data))
    except Exception as exc:  # noqa: BLE001 — intentional non-fatal boundary: the log must NEVER red the build
        print(f"  field-log: not written ({type(exc).__name__}: {exc})", file=sys.stderr)   # recover + report


def _to_log_rows(data: dict) -> list[dict]:
    """One Log row per (accepted lead, target field): what field was attempted, the action, and whether it
    populated (success) or not (failure, with why). Mirrors the projection set (accepted leads), so the log
    says exactly why each field the operator sees did or did not fill. 'failure' means NOT POPULATED — either
    'no value produced by the agent' (an absent/optional field) or 'rejected by <action>' (produced but
    dropped as invalid); Detail distinguishes the two, so a real drop is never hidden among empty optionals."""
    run = data.get("run") or {}
    run_id, at = run.get("run_id"), run.get("started_at")
    accepted = [c for c in considerations.fold(data.get("considerations", [])) if c["decision"] == "Accepted"]
    rows, step = [], 0
    for cons in accepted:
        company = cons["company"].get("name")
        for field, action, raw, final in _field_specs(cons, run):
            step += 1
            populated = final is not None and final != ""
            if field in _PII_LOG_FIELDS:                   # never echo contact PII into the log (value only)
                result, detail = ("success", "populated") if populated else ("failure", "no value produced by the agent")
            elif populated:
                result, detail = "success", str(final)
            elif raw is not None and raw != "":
                result, detail = "failure", f"{raw!r} rejected by {action}"   # produced but dropped as invalid
            else:
                result, detail = "failure", "no value produced by the agent"
            rows.append({"Run ID": run_id, "Step": step, "Source Step": _FIELD_SOURCE_STEP.get(field, 26),
                         "Timestamp": at, "Company": company, "Field": field, "Action": action,
                         "Result": result, "Detail": detail[:_LOG_CAP]})
    return rows


def _to_row(consideration: dict, run: dict | None = None) -> dict:
    """Map a Consideration to the 'Scanned Leads' Baserow row from _field_specs (the shared source, so the
    row and the per-field log never drift — ADR-0022/0024/0025). The Company name is the upsert key (the
    identity; a re-run must not create a second row — ADR-0020). Formula columns (Unique ID, Fit Score, Fit
    Score %) are NOT written — Baserow owns those derivations (so the run's own fit_score, a different 0-100
    scale, is deliberately not sent; the agent's fit *reasoning* goes to Limitations instead). None/empty
    fields are dropped so a re-run never blanks an operator's manual edit."""
    specs = _field_specs(consideration, run)
    # The no-drift guarantee (row keys == log success set) relies on each field name appearing once.
    assert len({f for f, *_ in specs}) == len(specs), "duplicate field name in _field_specs breaks no-drift"
    return {field: final for field, _action, _raw, final in specs if final is not None and final != ""}


if __name__ == "__main__":
    if len(sys.argv) > 1:
        build(Path(sys.argv[1]))        # one named run
    else:
        rebuild()                        # replay all committed runs + project the latest
