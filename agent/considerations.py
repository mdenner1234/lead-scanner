"""Folding considerations down to one record per company per run — the ONE owner of that rule, shared by
the producer (agent/run.py, so the committed JSON is clean) and the builder (builder/build.py, so ANY
committed run stays replayable into the append-only graph).

Why both: the weekly research job commits its run JSON even when the downstream verify fails (observed:
run 49355095603 / commit b3644d7 landed a run whose verify was red). So a run with two search results
about one company (same name+country key) can already be in committed history. The append-only graph's
Consideration id is one per (run, company key), so replaying such a run would collide. Folding here, in a
place the builder also calls, keeps the derived-artifact/rebuild guarantee (ADR-0006) intact for history
that is already committed — not just for new runs the producer cleans (ADR-0021).
"""
from __future__ import annotations

from agent import identity


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def stronger(a: dict, b: dict) -> dict:
    """The consideration to keep when two describe one company: Accepted beats ReviewedOut, then higher
    fit_score, then the first seen (a)."""
    rank = {"Accepted": 1, "ReviewedOut": 0}
    ra, rb = rank.get(a.get("decision"), 0), rank.get(b.get("decision"), 0)
    if ra != rb:
        return a if ra > rb else b
    fa = a["fit_score"] if _is_number(a.get("fit_score")) else -1.0
    fb = b["fit_score"] if _is_number(b.get("fit_score")) else -1.0
    return a if fa >= fb else b


def fold(considerations: list[dict]) -> list[dict]:
    """One consideration per company (name+country key) per run. Keep the stronger outcome and union the
    cited URLs so every source stays linked. Unnamed companies (no identity key) are NEVER folded — they
    are not known to be the same company, so each keeps its own record (the builder later gives each a
    distinct per-consideration key). Deterministic and order-preserving, so a committed run always folds
    to the same graph — the append-only replay stays stable."""
    result: list[dict] = []
    index_by_key: dict[str, int] = {}
    for cons in considerations:
        co = cons["company"]
        key = identity.company_key(co.get("name"), co.get("country"))
        if not key:
            result.append(cons)                           # unidentifiable: never fold two unnamed into one
            continue
        if key not in index_by_key:
            index_by_key[key] = len(result)
            result.append(cons)
            continue
        kept = result[index_by_key[key]]
        win = stronger(kept, cons)
        other = cons if win is kept else kept
        merged = dict(win)                                # a fresh dict: fold never mutates a caller's dict
        merged["cites"] = list(dict.fromkeys([*win.get("cites", []), *other.get("cites", [])]))
        result[index_by_key[key]] = merged
    return result
