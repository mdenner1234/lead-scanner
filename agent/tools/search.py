"""Web search (code queries). Swappable provider; must return general web results only.

Must NOT return or follow results from banned sources (Glassdoor/Reddit; no bulk LinkedIn).
"""
from __future__ import annotations


def run(query_text: str, search_config: dict) -> list[dict]:
    """Return [{'url','title','rank'}, ...] from the configured search provider."""
    raise NotImplementedError("call Tavily/Serper; filter banned domains; cap results")
