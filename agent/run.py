"""
Pattern-B research driver.

CODE queries; the MODEL reasons. Deterministic code issues searches, fetches pages,
and writes; the LLM only (a) triages search results into candidates, and (b) extracts
the verbatim funding receipt + classifies fit from text code already fetched.

Every query, every result, every fetch, and every company considered (accepted OR
reviewed out) is recorded into the run-output JSON — the append-only log hand-off.

The run LOGIC writes to neither the graph nor Baserow: run() emits a schema-valid run-output JSON that
builder/build.py persists. The write-time receipt gate lives here: a funding fact survives only if its
cited URL re-fetches and contains the verbatim quote.

One narrow exception, at the composition root only (__main__, never run()): after writing the run JSON, it
flushes the in-memory model-call log to a Baserow table for troubleshooting (ADR-0026). That raw model I/O
is Baserow-only (deletable) and never enters the run JSON/git; the flush is non-fatal. run() itself stays
Baserow-free, so its unit tests remain offline.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import yaml
from jsonschema import validate

from agent import considerations, identity, modelcalls
from agent.tools import fetch, openrouter, search

ROOT = Path(__file__).resolve().parent.parent
ONTOLOGY = yaml.safe_load((ROOT / "ontology.yaml").read_text(encoding="utf-8"))
CONFIG = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "schema" / "lead.schema.json").read_text(encoding="utf-8"))


@dataclass
class RunOutput:
    run: dict
    queries: list = field(default_factory=list)
    sources: list = field(default_factory=list)
    considerations: list = field(default_factory=list)
    # The model-call log is held in memory for the composition root to flush to Baserow (ADR-0026). It is
    # DELIBERATELY excluded from as_dict(): raw model I/O (page text + any contact PII) must never enter the
    # committed run JSON / git — only the deletable Baserow store.
    model_call_log: modelcalls.ModelCallLog | None = None

    def as_dict(self) -> dict:
        return {
            "run": self.run,
            "queries": self.queries,
            "sources": self.sources,
            "considerations": self.considerations,
        }


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _config_hash() -> str:
    blob = (ROOT / "ontology.yaml").read_bytes() + (ROOT / "config.yaml").read_bytes()
    return hashlib.sha256(blob).hexdigest()[:16]


def run() -> RunOutput:
    out = RunOutput(
        run={
            "run_id": datetime.now(UTC).strftime("%Y%m%d-%H%M%S"),
            "started_at": _now(),
            "model": CONFIG["model"]["slug"],
            "config_hash": _config_hash(),
            "lane_set": CONFIG["lanes"],
        }
    )
    log = modelcalls.ModelCallLog()   # captures each model call for troubleshooting; flushed by __main__ (ADR-0026)
    out.model_call_log = log
    openrouter.preflight(log)      # fail fast + legible if the model/provider routing is a dead end
    stats = {"model_calls": 0, "model_fail": 0}

    for lane in CONFIG["lanes"]:
        for query_text in _plan_queries(lane):
            results = search.run(query_text, CONFIG["search"])          # code queries
            qrec = {
                "query_id": hashlib.sha1(f"{lane}:{query_text}".encode()).hexdigest()[:12],
                "text": query_text,
                "lane": lane,
                "issued_at": _now(),
                "results": [],
            }
            # model triages which results are worth opening (reasons, fetches nothing)
            triage = _triage(query_text, results, stats, log, {"query": query_text, "lane": lane})
            result_by_url: dict[str, dict] = {}
            for r in results:
                pursued = r["url"] in triage["pursue"]
                rd = {
                    "url": r["url"], "title": r.get("title"), "rank": r.get("rank"),
                    "pursued": pursued,
                    **({"skip_reason": triage["skip"].get(r["url"], "not prioritized")} if not pursued else {}),
                }
                qrec["results"].append(rd)
                result_by_url[r["url"]] = rd
            out.queries.append(qrec)

            for url in triage["pursue"]:
                refused = _consider(url, lane, out, stats, log)
                if refused and url in result_by_url:
                    # A pursued result the fetch refused (paywall/robots/SSRF) legitimately yields no
                    # Source; record WHY so the pursued->Source invariant becomes pursued->(Source OR a
                    # recorded refusal), not a red build on a bot-hostile site (ADR-0021).
                    result_by_url[url]["fetch_skipped"] = refused

    out.considerations = considerations.fold(out.considerations)     # one record per company per run

    # Fail CLOSED on a total model outage: if every model call failed, do not commit a degraded,
    # near-empty run as a success (that would silently ship an empty list). A PARTIAL failure is
    # tolerated — the pages that succeeded are recorded, the rest reviewed out, and the verifier still
    # gates downstream. preflight should prevent a total-down start; this backstops a mid-run outage.
    if stats["model_calls"] and stats["model_fail"] == stats["model_calls"]:
        raise RuntimeError(
            f"model unavailable for the entire run ({stats['model_fail']}/{stats['model_calls']} calls "
            "failed); not committing a degraded run"
        )

    out.run["counts"] = {
        "queries": len(out.queries),
        "results": sum(len(q["results"]) for q in out.queries),
        "fetched": len(out.sources),
        "considered": len(out.considerations),
        "accepted": sum(1 for c in out.considerations if c["decision"] == "Accepted"),
        "reviewed_out": sum(1 for c in out.considerations if c["decision"] == "ReviewedOut"),
        "model_calls": stats["model_calls"],
        "model_failures": stats["model_fail"],
    }
    validate(out.as_dict(), SCHEMA)       # nothing leaves this process unvalidated
    return out


def _triage(query_text: str, results: list[dict], stats: dict,
            log: modelcalls.ModelCallLog | None = None, context: dict | None = None) -> dict:
    """Model triage for one query, ISOLATED: a provider or parse failure skips this query's results with
    a recorded reason instead of aborting the whole weekly run. Returns a valid triage dict either way."""
    stats["model_calls"] += 1
    try:
        return openrouter.triage(query_text, results, ONTOLOGY, log=log, context=context)
    except (RuntimeError, httpx.HTTPError) as exc:         # recover: skip this query, record why, go on
        stats["model_fail"] += 1
        return {"pursue": [], "skip": {r["url"]: f"triage unavailable: {str(exc)[:200]}" for r in results}}


def _consider(url: str, lane: str, out: RunOutput, stats: dict | None = None,
              log: modelcalls.ModelCallLog | None = None) -> str | None:
    """Fetch a company source, have the model extract+classify, apply the receipt gate.

    A model failure on this one URL is ISOLATED: the fetched source is still recorded and the URL simply
    yields no consideration (the same outcome as a fetch refusal), so one bad call cannot abort the run.
    No company is invented from a failed analysis. `stats` carries the run-level model-health counters;
    a direct unit-test caller that only exercises the decision logic may omit it.

    Returns the fetch-refusal reason (a short kind like "robots"/"paywall"/"ssrf") when the page could not
    be opened, so the caller can record it on the pursued result; returns None otherwise.
    """
    if stats is None:
        stats = {"model_calls": 0, "model_fail": 0}
    try:
        src = fetch.get(url)                              # code fetches
    except fetch.FetchRefused as exc:
        return exc.reason or "fetch refused"              # paywall/robots/SSRF: no Source, record the kind
    text = src.pop("text")                                # keep for analysis; persist excerpt, not text
    stats["model_calls"] += 1
    mark = log.mark() if log is not None else 0           # tag this page's model calls with the company once resolved
    try:
        analysis = openrouter.extract_and_classify(text, ONTOLOGY, log=log,
                                                   context={"url": url, "lane": lane})   # model reasons over fetched text
    except (RuntimeError, httpx.HTTPError):               # recover: log the source, invent no company
        stats["model_fail"] += 1
        out.sources.append(src)
        return                                            # the failed call is still in the model-call log (by url)

    cons = _to_consideration(analysis, lane, url)         # code owns the decision + the cited URL
    if log is not None:
        log.tag_since(mark, company=cons["company"]["name"])   # back-fill the resolved company onto its calls

    quote = (analysis.get("extracted") or {}).get("evidence_quote")
    if quote:
        src["excerpt"] = quote                            # persist the verbatim funding sentence
    out.sources.append(src)

    # WRITE-TIME RECEIPT GATE: an accepted funding fact is trusted only if the verbatim funding
    # SENTENCE (not a bare amount, which could match anywhere) re-fetches and is still present.
    rnd = cons.get("round")
    if cons["decision"] == "Accepted" and rnd and not _receipt_holds(rnd, quote, cons["cites"]):
        _review_out(cons, "receipt unverifiable — cited funding sentence not found on re-fetch")
        cons["evidence_state"] = "not-assessed"
    out.considerations.append(cons)


def _receipt_holds(rnd: dict, evidence_quote: object, cites: list[str]) -> bool:
    """Re-fetch the cited URL and confirm the verbatim funding SENTENCE is still present."""
    quote = (evidence_quote or "").strip() if isinstance(evidence_quote, str) else ""
    if not quote or rnd.get("evidence_url") not in cites:
        return False
    try:
        refetch = fetch.get(rnd["evidence_url"])          # re-open the cited source
    except fetch.FetchRefused:
        return False                                      # unverifiable receipt: fail closed
    return quote.lower() in refetch["text"].lower()


# --- stubs to flesh out next (kept narrow; the control flow above is the contract) ---

def _plan_queries(lane: str) -> list[str]:
    """Deterministic per-lane query templates (funding + US), from config."""
    return [t.format(lane=lane) for t in CONFIG["search"]["query_templates"]]


# Enum vocabularies are DERIVED from the schema, so a schema edit can never leave this file
# silently coercing a real value to None (one source of truth, not a hand-typed copy).
_CONS_SCHEMA = SCHEMA["properties"]["considerations"]["items"]
_COMPANY_SCHEMA = _CONS_SCHEMA["properties"]["company"]["properties"]


def _schema_enum(node: dict) -> set:
    return {v for v in node["enum"] if v is not None}


_ORG_TYPES = _schema_enum(_COMPANY_SCHEMA["org_type"])
_DECISIONS = _schema_enum(_CONS_SCHEMA["properties"]["decision"])
_EVIDENCE_STATES = _schema_enum(_CONS_SCHEMA["properties"]["evidence_state"])
_STAGES = _schema_enum(_CONS_SCHEMA["properties"]["round"]["properties"]["stage"])
_DESIGN_GAPS = _schema_enum(_COMPANY_SCHEMA["design_gap"])
_UX_LEVELS = _schema_enum(_COMPANY_SCHEMA["ux_intensity"])
_SCALES = _schema_enum(_COMPANY_SCHEMA["company_scale"])

# Business rules (the ontology decision rubric), NOT schema enums:
_ACCEPTED_FORPROFIT_STAGES = {"Series A", "Series B", "Series C", "Series D"}
_GRANT_STAGE = "Nonprofit (grant-funded)"
_NONPROFIT_MIN = CONFIG["scope"]["nonprofit_min_grant_usd"]
# The US test is owned by agent.identity (shared with the verifier so the two can never disagree).

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_USD_RE = re.compile(r"\$?\s*([\d,]+(?:\.\d+)?)\s*(billion|million|thousand|b|m|k)?", re.IGNORECASE)
_USD_MULT = {"billion": 1e9, "b": 1e9, "million": 1e6, "m": 1e6, "thousand": 1e3, "k": 1e3, "": 1}


def _domain_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _s(value: object) -> str | None:
    """A non-empty stripped string, or None — safe when the model returns a non-string."""
    return value.strip() or None if isinstance(value, str) else None


def _enum_or_none(value: object, allowed: set) -> object | None:
    return value if value in allowed else None


def _is_iso_date(value: object) -> bool:
    return isinstance(value, str) and bool(_ISO_DATE.match(value))


def _is_pos_number(value: object) -> bool:
    """A real, finite, non-bool number (rejects NaN, inf, and True/False)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _parse_usd(amount_raw: object) -> int | None:
    """Parse a USD integer from the VERBATIM amount string, so the threshold gate never trusts a
    model-supplied number that could disagree with the quoted amount (e.g. '$100,000' vs 99000000)."""
    if not isinstance(amount_raw, str):
        return None
    m = _USD_RE.search(amount_raw)
    if not m:
        return None
    return int(float(m.group(1).replace(",", "")) * _USD_MULT[(m.group(2) or "").lower()])


def _to_consideration(analysis: dict, lane: str, url: str) -> dict:
    """Map the model's analysis to a schema-valid Consideration, then apply the hard scope gates.

    The model proposes; code decides. amount_usd is parsed in code from the verbatim amount_raw (the
    model's number is never trusted); org_type falls back to the grant stage, never to a permissive
    default; and _apply_scope_gates enforces US-only, the stage rubric, and the nonprofit grant
    threshold regardless of what the model said. The domain/website come only from the extracted
    domain, never the publisher host (the domain is the Company identity key).
    """
    ex = analysis.get("extracted") or {}
    cl = analysis.get("classified") or {}

    model_domain = (_s(ex.get("domain")) or "").lower()
    stage = ex.get("stage") if ex.get("stage") in _STAGES else None
    raw_org = ex.get("org_type")
    if raw_org in _ORG_TYPES:
        org_type, org_determined = raw_org, True
    elif stage == _GRANT_STAGE:
        org_type, org_determined = "nonprofit", True          # a grant stage implies a nonprofit
    else:
        org_type, org_determined = "for-profit", False        # undetermined: schema placeholder, cannot accept

    company = {
        "name": _s(ex.get("name")) or "(name not found)",
        "domain": model_domain or None,                       # attribute only; identity is name+country (ADR-0020)
        "country": identity.norm_country(_s(ex.get("country")) or "Unknown"),  # canonical US; verifier agrees
        "org_type": org_type,
        "hq_state": _s(ex.get("hq_state")),
        "website": f"https://{model_domain}" if model_domain else None,
        "design_gap": _enum_or_none(cl.get("design_gap"), _DESIGN_GAPS),
        "ux_intensity": _enum_or_none(cl.get("ux_intensity"), _UX_LEVELS),
        "company_scale": _enum_or_none(cl.get("company_scale"), _SCALES),
        "business_phone": _s(ex.get("business_phone")),
        "contact_email": _s(ex.get("contact_email")),
    }

    cons = {
        "company": company,
        "decision": cl.get("decision") if cl.get("decision") in _DECISIONS else "ReviewedOut",
        "reason": _s(cl.get("reason")) or "no reason returned by the classifier",
        "evidence_state": _enum_or_none(cl.get("evidence_state"), _EVIDENCE_STATES) or "not-assessed",
        "cites": [url],
    }

    amount_raw = _s(ex.get("amount_raw"))
    if amount_raw and stage:                                  # a round exists only with a verbatim amount
        cons["round"] = {
            "stage": stage,
            "amount_usd": _parse_usd(amount_raw),             # parsed from the verbatim amount, not the model int
            "amount_raw": amount_raw,
            "announced_date": ex.get("announced_date") if _is_iso_date(ex.get("announced_date")) else None,
            "lead_investor": _s(ex.get("lead_investor")),
            "participants": [],
            "evidence_url": url,
            "evidence_quote": _s(ex.get("evidence_quote")),   # the verbatim sentence; the receipt both gates check
        }

    fit = cl.get("fit_score")
    if _is_pos_number(fit) and 0 <= fit <= 100:
        cons["fit_score"] = fit
    breakdown = _s(cl.get("fit_breakdown"))
    if breakdown:
        cons["fit_breakdown"] = breakdown

    if not org_determined and cons["decision"] == "Accepted":
        _review_out(cons, "org type undetermined (for-profit vs nonprofit)")
    _apply_scope_gates(cons)
    return cons


def _apply_scope_gates(cons: dict) -> None:
    """Deterministic hard gates (the ontology decision rubric), enforced in code so neither a model
    mistake nor a prompt injection in a fetched page can accept a company that fails them:
    US-only, a for-profit stage of Series A-D, and a nonprofit grant above the threshold. A company with
    no resolvable name has no identity and cannot be a lead, so it is reviewed out before the rest."""
    if cons["decision"] != "Accepted":
        return
    if not identity.norm_name(cons["company"]["name"]):
        _review_out(cons, "company name unresolved (no identity)")
        return
    country = cons["company"]["country"]
    if not identity.is_us(country):
        _review_out(cons, f"outside the US ({country})")
        return
    rnd = cons.get("round")
    stage = (rnd or {}).get("stage")
    if cons["company"]["org_type"] == "nonprofit":
        if stage != _GRANT_STAGE:
            _review_out(cons, "nonprofit without a grant receipt")
            return
        amount = (rnd or {}).get("amount_usd")
        if not _is_pos_number(amount) or amount <= _NONPROFIT_MIN:
            _review_out(cons, f"nonprofit grant not above ${_NONPROFIT_MIN:,} ({(rnd or {}).get('amount_raw')})")
            return
    elif stage not in _ACCEPTED_FORPROFIT_STAGES:             # for-profit must be Series A-D
        _review_out(cons, f"for-profit funding stage not Series A-D ({stage})")
        return


def _review_out(cons: dict, reason: str) -> None:
    cons["decision"] = "ReviewedOut"
    cons["reason"] = reason


def _flush_model_call_log(output: RunOutput) -> None:
    """Composition root ONLY (never run()): flush the in-memory model-call log to the Baserow AI Model Calls
    table for troubleshooting (ADR-0026). Baserow-only by design — this raw I/O never enters the run JSON/git.
    Imported here, not at module top, so run()'s own logic keeps no Baserow dependency and its tests stay
    offline. Non-fatal: a logging failure must never fail the research run."""
    log = output.model_call_log
    if log is None:
        return
    try:
        from agent.tools import baserow
        baserow.append_model_calls(log.baserow_rows(output.run["run_id"]))
    except Exception as exc:  # noqa: BLE001 — intentional non-fatal boundary: the debug log must NEVER fail the run
        print(f"  model-call log: not written ({type(exc).__name__}: {exc})", file=sys.stderr)   # recover + report


if __name__ == "__main__":
    output = run()
    out_dir = ROOT / "data" / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{output.run['run_id']}.json"
    path.write_text(json.dumps(output.as_dict(), indent=2), encoding="utf-8")
    print(f"wrote {path}  ({output.run['counts']})")
    _flush_model_call_log(output)   # Baserow-only model-call log for troubleshooting (ADR-0026)
    # builder + verifier run as separate workflow steps (see .github/workflows/weekly.yml)
    sys.exit(0)
