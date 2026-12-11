"""
Project a validated run-output JSON into the two downstream stores:

  1. the Kuzu property graph  — APPEND-ONLY log + entity source of truth
  2. the Baserow table        — human-browsable projection of current leads

Both are downstream of the same validated JSON. Neither writes to the other.

APPEND-ONLY contract: log nodes (Run/SearchQuery/SearchResult/Source/Consideration) are
only ever CREATEd, never updated or deleted. Entity nodes (Company/Investor/...) are
MERGEd (upsert on canonical key) so the latest resolved view accumulates, but the history
lives in the immutable Consideration/Round records that reference them.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from agent.tools import baserow

ROOT = Path(__file__).resolve().parent.parent
GRAPH_DIR = ROOT / "data" / "graph.kuzu"


def build(run_output_path: Path) -> None:
    data = json.loads(run_output_path.read_text(encoding="utf-8"))
    _write_graph(data)        # append-only log + entity upserts
    _project_baserow(data)    # current-leads projection


def _write_graph(data: dict) -> None:
    """MERGE entity nodes; CREATE (never update) log nodes and their edges.

    Sketch (Cypher-ish, via kuzu):
      CREATE (:Run {run_id, started_at, model, config_hash})
      for q in queries:        CREATE (:SearchQuery)-[:ISSUED from Run]; CREATE (:SearchResult)-[:RETURNED]
      for s in sources:        CREATE (:Source {url, fetched_at, content_hash, excerpt})
      for c in considerations:
          MERGE (co:Company {domain})            # entity upsert + alias accumulation
          CREATE (:Consideration {decision, reason, evidence_state, fit_score})
                 -[:ABOUT]->(co), -[:PRODUCED from Run], -[:CITES]->(Source)
          if c.round: MERGE (:Round) <-[:RAISED]- (co); (Round)-[:LED_BY]->(:Investor); (Round)-[:EVIDENCED_BY]->(:Source)
    """
    raise NotImplementedError("kuzu connection + the MERGE/CREATE statements above")


def _project_baserow(data: dict) -> None:
    """Upsert one Baserow row per Accepted company (the browsable current-leads view)."""
    for c in data["considerations"]:
        if c["decision"] != "Accepted":
            continue
        baserow.upsert_lead(_to_row(c))


def _to_row(consideration: dict) -> dict:
    raise NotImplementedError("map a Consideration -> Baserow field dict")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
