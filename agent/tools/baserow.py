"""Baserow REST client (projection writes). Token auth — NOT the hosted MCP connector,
so it works headless in CI. Writes the current-leads projection; the graph is the truth.
"""
from __future__ import annotations

import os
import sys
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


def append_log_rows(rows: list[dict]) -> None:
    """Append step-log rows to the Log table (append-only; the committed run JSON is the permanent source,
    this is the browsable projection — ADR-0025). Idempotent per run: if this run_id is already logged, the
    batch is skipped, so a re-build does not duplicate the log. A log write failure is REPORTED and skipped,
    never fatal — losing the convenience log must not block the leads projection or red the build."""
    if not rows:
        return
    table = CONFIG["baserow"].get("log_table_id")
    if not table:
        return
    base = f"/api/database/rows/table/{table}/"
    run_id = rows[0].get("Run ID")
    try:
        with _client() as client:
            try:
                already = bool(run_id) and _log_has_run(client, table, run_id)
            except httpx.HTTPError:
                already = False                           # cannot check: append rather than lose the log entirely
            if already:
                return                                    # already logged this run: do not duplicate on re-build
            for row in rows:
                try:
                    _send(client, "POST", base, json=row)
                except httpx.HTTPError as exc:            # one bad step never aborts the rest of the log
                    print(f"  step-log: skipped a step ({exc})", file=sys.stderr)
    except (httpx.HTTPError, KeyError) as exc:            # log table down or no token: report, do not fail the build
        print(f"  step-log: not written ({exc})", file=sys.stderr)


def append_model_calls(rows: list[dict]) -> None:
    """Append model-call rows (request + raw response + status, per call) to the Baserow AI Model Calls table
    for troubleshooting (ADR-0026). Same discipline as append_log_rows: append-only, idempotent per run (skip
    if this run_id is already logged, dedup self-verified client-side), per-row isolated, and NON-FATAL — the
    debug log must never fail the research run. Baserow-only: this raw I/O never enters the committed run JSON.
    """
    if not rows:
        return
    table = CONFIG["baserow"].get("model_calls_table_id")
    if not table:
        return
    base = f"/api/database/rows/table/{table}/"
    run_id = rows[0].get("Run ID")
    try:
        with _client() as client:
            try:
                already = bool(run_id) and _log_has_run(client, table, run_id)
            except httpx.HTTPError:
                already = False                           # cannot check: append rather than lose the log entirely
            if already:
                return                                    # already logged this run: do not duplicate on re-dispatch
            for row in rows:
                try:
                    _send(client, "POST", base, json=row)
                except httpx.HTTPError as exc:            # one bad call never aborts the rest of the log
                    print(f"  model-call log: skipped a call ({exc})", file=sys.stderr)
    except (httpx.HTTPError, KeyError) as exc:            # table down or no token: report, do not fail the run
        print(f"  model-call log: not written ({exc})", file=sys.stderr)


def _log_has_run(client: httpx.Client, table: int, run_id: str) -> bool:
    """True only if the Log already holds a row whose Run ID equals run_id. The returned row is checked
    client-side: if Baserow ignored or mis-applied the space-containing "Run ID" filter and returned an
    unrelated row, this returns False, so dedup degrades to append/duplicate (a tolerable, visible cost)
    rather than the silent trap of skipping every later run's log (judge-arch Finding 2)."""
    resp = _send(client, "GET", f"/api/database/rows/table/{table}/",
                 params={**_PARAMS, "filter__Run ID__equal": run_id, "size": 1})
    results = resp.json().get("results") or []
    return bool(results) and results[0].get("Run ID") == run_id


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
