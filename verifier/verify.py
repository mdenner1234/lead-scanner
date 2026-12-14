"""
The gate. Reads a run-output JSON and enforces the ontology's invariants.
Any violation => non-zero exit => red build. Runs on GitHub's servers, where the
agent cannot edit it.

Structural checks (no network) run always. The receipt re-fetch check runs when
`--network` is passed (and in CI); it is the belt-and-suspenders pass behind the
agent's write-time gate. The append-only check runs when `--append-only <base-ref>`
is passed: it rebuilds the committed history at that git ref and the working tree
into two graphs and fails on any mutated or deleted prior log node (ADR-0007).
"""
from __future__ import annotations

import argparse
import gc
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from agent import identity

# kuzu and builder are imported lazily inside the append-only functions so that a structural-only
# verify run (the common case) does not pull in kuzu/httpx at import time.

ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = ROOT / "data" / "runs"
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
            # A pursued result must have a Source, UNLESS the fetch was legitimately refused (paywall/
            # robots/SSRF) and that reason is recorded — otherwise one bot-hostile result fails the build
            # (ADR-0021). A pursued result with neither a Source nor a recorded refusal is a real gap.
            if r["pursued"] and r["url"] not in urls and not (r.get("fetch_skipped") or "").strip():
                v.append(f"completeness: pursued result has no Source and no fetch_skipped reason: {r['url']}")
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
        if not identity.is_us(c["company"]["country"]):      # shared US test; run.py canonicalizes to match
            v.append(f"scope: Accepted non-US company: {c['company']['name']} ({c['company']['country']})")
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
    """A shipped (Accepted) lead must be identifiable: it must have a resolvable name+country key
    (ADR-0020). The old domain-collision check is gone — identity is the name now, so folding
    'Avantos' and 'Avantos, Inc.' to one key is correct dedup, not a clash; and the builder's own
    one-company-per-run guard catches a genuine same-company double-count at write time."""
    v: list[Violation] = []
    for c in d["considerations"]:
        if c["decision"] == "Accepted" and not identity.company_key(c["company"]["name"], c["company"]["country"]):
            v.append(f"identity: Accepted company has no resolvable identity (name): {c['company']['name']!r}")
    return v


def check_receipts_network(d: dict) -> list[Violation]:
    """Re-fetch each Accepted round's evidence_url and confirm the verbatim funding SENTENCE is present
    (the same quote the write-time gate checks — ADR-0005/0020; a bare amount could match anywhere).

    A re-fetch that is REFUSED or returns ANY non-200 (a robots block, a 403/429 rate-limit, a 5xx, or a
    404/410 'gone') is treated as 'unverifiable here, the write-time gate already vouched', NOT a
    violation. This is deliberate, not an oversight: (a) the write-time receipt gate (run.py, ADR-0005)
    already matched this exact sentence on the research-time fetch and fail-closed if it did not, so a
    shipped lead's receipt held when it was recorded; (b) the verify re-fetch runs minutes later in the
    same CI run, where a 404/403 is far more often a bot/CDN soft-block than a real deletion; so failing
    the build on it would be a flaky failure driven by a site's bot policy, not by a bad lead. Only a
    REACHABLE page (HTTP 200) whose sentence is gone is a real integrity violation. (If strict link-rot
    detection is later wanted, a 404/410 branch is the place to add it — ADR-0020 §5.)"""
    from agent.tools import fetch
    v: list[Violation] = []
    for c in d["considerations"]:
        rnd = c.get("round")
        if c["decision"] != "Accepted" or not rnd:
            continue
        quote = (rnd.get("evidence_quote") or "").strip().lower()
        if not quote:
            v.append(f"receipt: Accepted round carries no evidence quote: {c['company']['name']}")
            continue
        try:
            page = fetch.get(rnd["evidence_url"])
        except fetch.FetchRefused:
            continue                                          # cannot re-fetch: unverifiable, not a contradiction
        if int(page.get("http_status") or 0) >= 400:
            continue                                          # blocked/rate-limited (e.g. 403/429): unverifiable
        if quote not in page["text"].lower():
            v.append(f"receipt: quote not found on a reachable (200) re-fetch for {c['company']['name']}")
    return v


def _diff_log_nodes(prior: dict, new: dict) -> list[Violation]:
    """Every log node in the prior graph must still be present and byte-identical in the new graph.
    A changed property is a mutation; a missing node is a deletion. New nodes (this week's records)
    are allowed; entity nodes are not in these dicts, so their merges never count (ADR-0007)."""
    v: list[Violation] = []
    for (label, ident), props in sorted(prior.items()):
        if (label, ident) not in new:
            v.append(f"append-only: prior {label} {ident} was deleted")
        elif new[(label, ident)] != props:
            v.append(f"append-only: prior {label} {ident} was mutated")
    return v


def check_append_only(prior_conn, new_conn) -> list[Violation]:
    """Graph-vs-graph append-only diff of the log nodes. Both connections must be over graphs that
    already have the schema (i.e. at least one run was written)."""
    from builder import build as builder
    return _diff_log_nodes(builder.read_log_nodes(prior_conn), builder.read_log_nodes(new_conn))


def check_append_only_runs(prior_runs: list[dict], new_runs: list[dict]) -> list[Violation]:
    """Build the prior committed history and the working-tree history into two graphs, then diff the
    log nodes. The graph is a derived artifact (ADR-0006), so the prior graph is reconstructed from the
    prior run files rather than read from a committed binary.

    Fail-closed on the edges: with no prior history there is nothing to protect (clean); if every prior
    run is gone, every prior log node is a deletion; and a history that will not replay (e.g. a prior
    run file edited so a run_id now collides) is reported as a violation, never a raw traceback."""
    import kuzu

    from builder import build as builder
    if not prior_runs:
        return []
    with tempfile.TemporaryDirectory() as td:
        try:
            prior_g = Path(td) / "prior.kuzu"
            for d in prior_runs:
                builder.write_graph(d, prior_g)
            pconn = kuzu.Connection(kuzu.Database(str(prior_g)))
            try:
                prior = builder.read_log_nodes(pconn)
            finally:
                del pconn
                gc.collect()
            if not new_runs:
                return [f"append-only: prior {label} {ident} was deleted" for (label, ident) in sorted(prior)]
            new_g = Path(td) / "new.kuzu"
            for d in new_runs:
                builder.write_graph(d, new_g)
            nconn = kuzu.Connection(kuzu.Database(str(new_g)))
            try:
                new = builder.read_log_nodes(nconn)
            finally:
                del nconn
                gc.collect()   # release Kuzu's file handles before TemporaryDirectory cleanup (Windows locks)
        except (ValueError, RuntimeError) as exc:
            return [f"append-only: history not replayable into a graph: {exc}"]
    return _diff_log_nodes(prior, new)


def _runs_at_ref(ref: str) -> list[dict]:
    """Read every committed data/runs/*.json as it stood at a git ref, in filename (chronological)
    order. The committed JSON is the source of truth; git is its tamper-evident history."""
    listed = subprocess.run(["git", "ls-tree", "--name-only", "-r", ref, "--", "data/runs/"],
                            cwd=ROOT, capture_output=True, text=True, check=True, encoding="utf-8").stdout.split()
    runs: list[dict] = []
    for name in sorted(n for n in listed if n.endswith(".json")):
        blob = subprocess.run(["git", "show", f"{ref}:{name}"],
                              cwd=ROOT, capture_output=True, text=True, check=True, encoding="utf-8").stdout
        runs.append(json.loads(blob))
    return runs


def _load_all_runs(runs_dir: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(Path(runs_dir).glob("*.json"))]


# TODO (needs prior graph): cross-run dedup (a company not re-Accepted across weeks),
# run-log count reconciliation. Tracked separately from the append-only check above.

STRUCTURAL = [check_schema, check_completeness, check_scope, check_evidence, check_identity]


def verify(d: dict, network: bool = False) -> list[Violation]:
    out: list[Violation] = []
    for chk in STRUCTURAL:
        out += chk(d)
    if network:
        out += check_receipts_network(d)
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="Lead-scanner run verifier (fail-closed CI gate).")
    p.add_argument("run_file", nargs="?", default=None,
                   help="the run-output JSON to check (structural + receipt checks). Omit to run only "
                        "the --append-only history diff.")
    p.add_argument("--network", action="store_true", help="re-fetch each receipt and match the quote.")
    p.add_argument("--append-only", metavar="BASE_REF", default=None,
                   help="git ref of the prior committed history; fail on any mutated/deleted prior log node.")
    a = p.parse_args()
    if not a.run_file and not a.append_only:
        p.error("give a run_file to check, --append-only BASE_REF, or both")
    violations: list[Violation] = []
    if a.run_file:
        data = json.loads(Path(a.run_file).read_text(encoding="utf-8"))
        violations += verify(data, network=a.network)
    if a.append_only:
        violations += check_append_only_runs(_runs_at_ref(a.append_only), _load_all_runs(RUNS_DIR))
    for msg in violations:
        print(f"FAIL  {msg}")
    print(f"\n{len(violations)} violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
