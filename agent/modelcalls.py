"""In-process capture of model calls for troubleshooting (ADR-0026).

Records, per model call, the request (system+user, capped), the raw response text (even when it does not
parse), a status, and any error — so a blank or wrong field can be traced to what the model actually
returned, and a failed call is visible instead of silently yielding nothing.

Scope guarantees, by construction:
  * NEVER serialized into the committed run JSON — a ModelCallLog is held only in memory and flushed to the
    Baserow AI Model Calls table by the research job's composition root (agent/run.py __main__). Raw page
    text and contact PII therefore stay OUT of git; the Baserow store is deletable (ADR-0026).
  * The model seam (agent/tools/openrouter.py) only appends plain dicts here — it gains no Baserow or HTTP
    dependency, and this module imports nothing from the tools layer (no cycle).
  * Request/response are capped here, so one pathological page cannot write an unbounded row.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

# Cap for each stored request and response. Bounds row size and exposure; a longer value is truncated with a
# visible marker, never silently cut (ADR-0026 minimization).
_CALL_CAP = 8000

# The numbered pipeline step (the Scan Steps table) at which each model call is made. ONE owner for these
# join-key numbers, imported by the model seam (openrouter) AND the field-log (builder/build.py) so the two
# cannot drift and a field-log Source Step can only point at a step the seam actually records (judge-arch F3).
STEP_PREFLIGHT = 3
STEP_TRIAGE = 8
STEP_EXTRACT = 11
STEP_CLASSIFY = 13
MODEL_CALL_STEPS = frozenset({STEP_PREFLIGHT, STEP_TRIAGE, STEP_EXTRACT, STEP_CLASSIFY})


def _cap(text: object) -> str:
    """A string, capped, with an explicit truncation marker so a cut is never mistaken for the whole value."""
    s = "" if text is None else str(text)
    if len(s) <= _CALL_CAP:
        return s
    return s[:_CALL_CAP] + f"\n…[truncated {len(s) - _CALL_CAP} chars]"


class ModelCallLog:
    """A list of model-call records. One per call to the model seam; flushed to Baserow at end of run."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def record(self, *, call_type: str, step: int, context: dict | None,
               request: object, response: object, status: str, error: str = "") -> None:
        """Append one call record. `context` carries the correlation (url/query/lane); `company` is filled
        later by tag_since once extraction resolves it."""
        ctx = context or {}
        self.calls.append({
            "call_type": call_type,
            "step": step,
            "company": ctx.get("company") or "",
            "url": ctx.get("url") or ctx.get("query") or "",
            "status": status,
            "error": _cap(error),
            "request": _cap(request),
            "response": _cap(response),
            "at": datetime.now(UTC).isoformat(),
        })

    def mark(self) -> int:
        """A cursor into the current call list, so tag_since can tag only the calls made after it."""
        return len(self.calls)

    def tag_since(self, start: int, **fields: object) -> None:
        """Set fields (e.g. company=...) on every call recorded since `start`. Used to back-fill the resolved
        company onto a page's extract/classify calls, which the model seam could not know at call time."""
        for call in self.calls[start:]:
            for key, value in fields.items():
                if value:
                    call[key] = value

    def baserow_rows(self, run_id: str) -> list[dict]:
        """Column-named rows for the Baserow AI Model Calls table (one per call). The transport layer
        (baserow.append_model_calls) posts these; the column mapping lives with the log that owns the shape."""
        return [{
            "Run ID": run_id,
            "Step": c["step"],
            "Call Type": c["call_type"],
            "Company": c["company"],
            "URL": c["url"],
            "Status": c["status"],
            "Error": c["error"],
            "Request": c["request"],
            "Response": c["response"],
            "Timestamp": c["at"],
        } for c in self.calls]


def render_request(messages: list[dict], temperature: object) -> str:
    """A compact, readable rendering of the request messages for the log (role: content per line), with the
    temperature noted. Capping happens in record()."""
    lines = [f"temperature={temperature}"]
    for m in messages:
        lines.append(f"[{m.get('role')}] {m.get('content')}")
    return "\n".join(lines)


def content_or_empty(api_response: object) -> str:
    """The model's raw message content string, or "" — never raises, so an unparseable response is still
    captured verbatim for troubleshooting."""
    try:
        content = api_response["choices"][0]["message"]["content"]  # type: ignore[index]
    except (KeyError, IndexError, TypeError):
        return ""
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


def raw_envelope(api_response: object) -> str:
    """The whole response envelope as JSON — captured when there is NO message content (e.g. a 200 carrying an
    {"error": ...} object or a moderation block), so "the model returned null content" is distinguishable from
    "the provider returned an error body" instead of both logging a blank (judge-arch F1). Never raises."""
    try:
        return json.dumps(api_response, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(api_response)
