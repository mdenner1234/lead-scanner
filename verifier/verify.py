"""
The gate. Reads a run-output JSON and enforces the ontology's invariants.
Any violation => non-zero exit => red build. Runs on GitHub's servers, where the
agent cannot edit it.

Structural checks (no network) run always. The receipt re-fetch check runs when
`--network` is passed (and in CI); it is the belt-and-suspenders pass behind the
agent's write-time gate. Append-only / cross-run checks need the prior graph and are
marked TODO until the graph layer lands.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schema" / "lead.schema.json").read_text(encoding="utf-8"))
CONFIG = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))

Violation = str


def check_schema(d: dict) -> list[Violation]:
    errs = sorted(Draft202012Validator(SCHEMA).iter_errors(d), key=lambda e: e.path)
    return [f"schema: {'/'.join(map(str, e.path))}: {e.message}" for e in errs]


def check_completeness(d: dict) -> list[Violation]:
    v: list[Violation] = []
    urls = {s["url"] for s in d["sources"]}
    for q in d["queries"]:
        for r in q["results"]:
            if r["pursued"] and r["url"] not in urls:
                v.append(f"completeness: pursued result has no Source: {r['url']}")
    for c in d["considerations"]:
        if c["decision"] not in ("Accepted", "ReviewedOut"):
            v.append(f"completeness: bad decision for {c['company']['name']}: {c['decision']}")
        if not (c.get("reason") or "").strip():
            v.append(f"completeness: empty reason for {c['company']['name']}")
    return v


def check_scope(d: dict) -> list[Violation]:
    v: list[Violation] = []
    minimum = CONFIG["scope"]["nonprofit_min_grant_usd"]
    for c in d["considerations"]:
        if c["decision"] != "Accepted":
            continue
        if c["company"]["country"] != CONFIG["scope"]["geography"]:
            v.append(f"scope: Accepted non-US company: {c['company']['name']}")
        if c["company"]["org_type"] == "nonprofit":
            amt = ((c.get("round") or {}).get("amount_usd")) or 0
            if amt <= minimum:
                v.append(f"scope: nonprofit grant <= ${minimum}: {c['company']['name']} ({amt})")
    return v


def check_evidence(d: dict) -> list[Violation]:
    v: list[Violation] = []
    urls = {s["url"] for s in d["sources"]}
    for c in d["considerations"]:
        if c["decision"] != "Accepted":
            continue
        if not c.get("cites"):
            v.append(f"evidence: Accepted with no cited sources: {c['company']['name']}")
        rnd = c.get("round")
        if rnd:
            if rnd["evidence_url"] not in urls:
                v.append(f"evidence: round evidence_url not in sources: {c['company']['name']}")
            if rnd["evidence_url"] not in c.get("cites", []):
                v.append(f"evidence: round evidence_url not cited: {c['company']['name']}")
        if c["evidence_state"] == "observed" and not c.get("cites"):
            v.append(f"evidence: 'observed' with no source: {c['company']['name']}")
    return v


def check_identity(d: dict) -> list[Violation]:
    seen: dict[str, str] = {}
    v: list[Violation] = []
    for c in d["considerations"]:
        dom = c["company"]["domain"]
        if dom in seen and seen[dom] != c["company"]["name"]:
            v.append(f"identity: domain {dom} on two names: {seen[dom]} / {c['company']['name']}")
        seen[dom] = c["company"]["name"]
    return v


def check_receipts_network(d: dict) -> list[Violation]:
    """Re-fetch each Accepted round's evidence_url; confirm the verbatim quote is present."""
    from agent.tools import fetch
    v: list[Violation] = []
    for c in d["considerations"]:
        rnd = c.get("round")
        if c["decision"] != "Accepted" or not rnd:
            continue
        quote = (rnd.get("amount_raw") or "").strip().lower()
        page = fetch.get(rnd["evidence_url"])
        if not quote or quote not in page["text"].lower():
            v.append(f"receipt: quote not found on re-fetch for {c['company']['name']}")
    return v


# TODO (needs prior graph): append-only (no prior log node mutated/deleted),
# cross-run dedup (company not re-accepted), run-log count reconciliation.

STRUCTURAL = [check_schema, check_completeness, check_scope, check_evidence, check_identity]


def verify(d: dict, network: bool = False) -> list[Violation]:
    out: list[Violation] = []
    for chk in STRUCTURAL:
        out += chk(d)
    if network:
        out += check_receipts_network(d)
    return out


def main() -> int:
    args = sys.argv[1:]
    network = "--network" in args
    path = Path(next(a for a in args if not a.startswith("--")))
    data = json.loads(path.read_text(encoding="utf-8"))
    violations = verify(data, network=network)
    for msg in violations:
        print(f"FAIL  {msg}")
    print(f"\n{len(violations)} violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
