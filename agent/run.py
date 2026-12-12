"""
Pattern-B research driver.

CODE queries; the MODEL reasons. Deterministic code issues searches, fetches pages,
and writes; the LLM only (a) triages search results into candidates, and (b) extracts
the verbatim funding receipt + classifies fit from text code already fetched.

Every query, every result, every fetch, and every company considered (accepted OR
reviewed out) is recorded into the run-output JSON — the append-only log hand-off.

Nothing here writes to the graph or Baserow directly; it emits a schema-valid
run-output JSON that builder/build.py persists. The write-time receipt gate lives here:
a funding fact survives only if its cited URL re-fetches and contains the verbatim quote.
"""
from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import yaml
from jsonschema import validate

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
            triage = openrouter.triage(query_text, results, ONTOLOGY)
            for r in results:
                pursued = r["url"] in triage["pursue"]
                qrec["results"].append({
                    "url": r["url"], "title": r.get("title"), "rank": r.get("rank"),
                    "pursued": pursued,
                    **({"skip_reason": triage["skip"].get(r["url"], "not prioritized")} if not pursued else {}),
                })
            out.queries.append(qrec)

            for url in triage["pursue"]:
                _consider(url, lane, out)

    out.run["counts"] = {
        "queries": len(out.queries),
        "results": sum(len(q["results"]) for q in out.queries),
        "fetched": len(out.sources),
        "considered": len(out.considerations),
        "accepted": sum(1 for c in out.considerations if c["decision"] == "Accepted"),
        "reviewed_out": sum(1 for c in out.considerations if c["decision"] == "ReviewedOut"),
    }
    validate(out.as_dict(), SCHEMA)       # nothing leaves this process unvalidated
    return out


def _consider(url: str, lane: str, out: RunOutput) -> None:
    """Fetch a company source, have the model extract+classify, apply the receipt gate."""
    try:
        src = fetch.get(url)                              # code fetches
    except fetch.FetchRefused:
        return                                            # robots/SSRF/scheme: this URL yields nothing
    text = src.pop("text")                                # keep for analysis; persist excerpt, not text
    out.sources.append(src)
    analysis = openrouter.extract_and_classify(text, ONTOLOGY)   # model reasons over fetched text

    cons = _to_consideration(analysis, lane)

    # WRITE-TIME RECEIPT GATE: a funding fact is trusted only if re-fetch + match holds.
    rnd = cons.get("round")
    needs_receipt = cons["decision"] == "Accepted" and rnd
    if needs_receipt and not _receipt_holds(rnd, cons["cites"], out.sources):
        cons["decision"] = "ReviewedOut"
        cons["reason"] = "receipt unverifiable — cited quote not found on re-fetch"
        cons["evidence_state"] = "not-assessed"
    out.considerations.append(cons)


def _receipt_holds(rnd: dict, cites: list[str], sources: list[dict]) -> bool:
    """Re-fetch the evidence URL and confirm the verbatim receipt is present."""
    quote = (rnd.get("amount_raw") or "").strip()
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


def _to_consideration(analysis: dict, lane: str) -> dict:
    """Map the model's structured analysis to a schema-valid Consideration dict."""
    raise NotImplementedError("map analysis -> Consideration")


if __name__ == "__main__":
    output = run()
    out_dir = ROOT / "data" / "runs"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{output.run['run_id']}.json"
    path.write_text(json.dumps(output.as_dict(), indent=2), encoding="utf-8")
    print(f"wrote {path}  ({output.run['counts']})")
    # builder + verifier run as separate workflow steps (see .github/workflows/weekly.yml)
    sys.exit(0)
