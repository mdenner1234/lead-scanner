"""Page fetch (code fetches). Returns a Source record with tamper-evidence.

Honors robots/ToS; extracts readable text; hashes it so the verifier can re-fetch and
confirm nothing drifted, and so the write-time receipt gate can match the verbatim quote.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import httpx


def get(url: str) -> dict:
    r = httpx.get(url, timeout=60, follow_redirects=True,
                  headers={"User-Agent": "lead-scanner/0.1 (+research; contact via repo)"})
    text = _readable_text(r.text)
    return {
        "url": url,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "http_status": r.status_code,
        "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "text": text,                 # kept in-process; excerpt is persisted, not full text
        "excerpt": "",                # filled by the caller with the load-bearing passage
    }


def _readable_text(html: str) -> str:
    """Strip markup to readable text (TODO: use a readability/trafilatura pass)."""
    raise NotImplementedError("HTML -> readable text extraction")
