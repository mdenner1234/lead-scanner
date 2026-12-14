"""Baserow REST client (projection writes). Token auth — NOT the hosted MCP connector,
so it works headless in CI. Writes the current-leads projection; the graph is the truth.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import httpx
import yaml

CONFIG = yaml.safe_load((Path(__file__).resolve().parents[2] / "config.yaml").read_text())

# The upsert key: a company's identity is its name (same as the graph key's name part — ADR-0020), so
# a re-run upserts one row per company instead of duplicating it. Accepted leads are all US-scope, so
# the name alone matches the graph's name+country key (country is constant for accepts).
_KEY_FIELD = "Company"
_PARAMS = {"user_field_names": "true"}


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ.get("BASEROW_URL", "https://api.baserow.io"),
        headers={"Authorization": f"Token {os.environ['BASEROW_API_TOKEN']}"},
        timeout=60,
    )


def upsert_lead(row: dict) -> None:
    """Upsert one projected lead row into the table by Company name, so a re-run never duplicates a
    row (ADR-0020).

    Lists the table filtered on the Company field; PATCHes the existing row if found, else POSTs a new
    one. An empty key fails loud (never a silent create-every-run). The table id comes from config;
    the token comes from the environment (never committed).
    """
    key = row.get(_KEY_FIELD)
    if not key:
        raise ValueError(f"cannot upsert a lead with no {_KEY_FIELD} (the upsert key)")
    table = CONFIG["baserow"]["table_id"]
    base = f"/api/database/rows/table/{table}/"
    try:
        with _client() as client:
            row_id = _find_row_id(client, table, key)
            if row_id is None:
                _send(client, "POST", base, json=row)
            else:
                _send(client, "PATCH", f"{base}{row_id}/", json=row)
    except httpx.HTTPError as exc:                        # report which lead failed, then re-raise
        raise RuntimeError(f"Baserow upsert failed for {_KEY_FIELD}={key!r}: {exc}") from exc


def _find_row_id(client: httpx.Client, table: int, key: object) -> int | None:
    """The id of the existing row for this company, or None. Upsert key = the Company field (ADR-0020)."""
    resp = _send(client, "GET", f"/api/database/rows/table/{table}/",
                 params={**_PARAMS, f"filter__{_KEY_FIELD}__equal": key, "size": 1})
    results = resp.json().get("results") or []
    return results[0]["id"] if results else None


def _send(client: httpx.Client, method: str, url: str, *, attempts: int = 3, **kwargs) -> httpx.Response:
    """One Baserow request with a small backoff on transient faults. GET/PATCH are idempotent and are
    retried on connect/timeout, 429 and 5xx. POST is NOT idempotent — a timeout or 5xx may have created
    the row — so it is retried only on a 429 (the server definitively rejected it), never otherwise, to
    avoid duplicate rows. A 4xx other than 429 is a real error and fails fast."""
    kwargs.setdefault("params", _PARAMS)
    idempotent = method.upper() in ("GET", "PATCH")
    for attempt in range(1, attempts + 1):
        try:
            resp = client.request(method, url, **kwargs)
            resp.raise_for_status()
            return resp
        except httpx.TransportError:
            if not idempotent or attempt == attempts:    # a POST timeout may have succeeded: do not retry
                raise
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            retryable = code == 429 or (code >= 500 and idempotent)
            if not retryable or attempt == attempts:
                raise
        time.sleep(0.5 * attempt)
    raise RuntimeError("unreachable: retry loop exhausted without return or raise")
