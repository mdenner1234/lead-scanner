"""OpenRouter chat client (the model seam). Model + provider routing come from config.yaml.

The model only ever reasons over text the caller fetched; it has no tools and does not fetch or
query. Provider routing pins US hosts and sets no-training (`data_collection: deny`), with fallbacks enabled
among them so one deranked provider cannot dead-end the run (config.yaml model.provider; ADR-0019).

Security (OWASP LLM prompt injection). The model reasons over untrusted fetched page text, so the
real guarantees are OUT of the model, in deterministic code, not in prompt wording:
  * the prompts frame page text and search results as untrusted data, never instructions;
  * verbatim enforcement: amount_raw / evidence_quote / contact_email / business_phone are kept only
    when they are exact substrings of the fetched text, else nulled, so an invented funding fact or a
    guessed contact cannot survive (docs/adr/0005);
  * triage can only pursue URLs that were actually in the (already banned-filtered) results;
  * the hard accept gates (US-only, nonprofit grant threshold, a funding receipt) and the re-fetch
    receipt gate live in agent/run.py, not here.
A malformed model response raises; it never degrades to "pursue everything" or a fabricated record.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import yaml

from agent import modelcalls

CONFIG = yaml.safe_load((Path(__file__).resolve().parents[2] / "config.yaml").read_text())
_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
_PROMPTS = Path(__file__).resolve().parents[1] / "prompts"

# Fields the model may report ONLY as a verbatim quote from the fetched text (else null).
_VERBATIM_FIELDS = ("amount_raw", "evidence_quote", "contact_email", "business_phone")


def _chat(system: str, user: str, temperature: float, *, log: modelcalls.ModelCallLog | None = None,
          call_type: str = "", step: int = 0, context: dict | None = None) -> dict:
    """Call the model and return its JSON object. Raises on a missing key or a malformed response.

    When `log` (a modelcalls.ModelCallLog) is given, record THIS call's request, raw response and status —
    on success AND on every failure path, then re-raise — so a blank or wrong field can be traced to exactly
    what the model returned, and a failed call is visible rather than silently yielding nothing (ADR-0026).
    The seam itself writes nothing to Baserow; it only appends plain data to `log`.
    """
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is not set (configure the GitHub Actions secret)")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    body = {
        "model": CONFIG["model"]["slug"],
        "provider": CONFIG["model"]["provider"],   # US hosts + no-training; fallbacks on (ADR-0019)
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "messages": messages,
    }

    def _note(response: object, status: str, error: str = "") -> None:
        if log is not None:
            log.record(call_type=call_type, step=step, context=context,
                       request=modelcalls.render_request(messages, temperature),
                       response=response, status=status, error=error)

    try:
        api = _post_with_retry(body, key)
    except httpx.HTTPError as exc:                    # report the failed call, then re-raise (caller isolates)
        _note("", "http_error" if isinstance(exc, httpx.HTTPStatusError) else "transport_error", repr(exc))
        raise
    except RuntimeError as exc:                        # a 200 whose body was not JSON (see _post_with_retry)
        _note(str(exc), "parse_error", str(exc))      # the body snippet is in the message; record it, then raise
        raise
    content = modelcalls.content_or_empty(api)        # the raw message, even if it does not parse
    try:
        parsed = _message_json(api)
    except RuntimeError as exc:
        body_text = content or modelcalls.raw_envelope(api)   # no message content -> capture the error envelope
        _note(body_text, "empty" if not content else "parse_error", str(exc))
        raise
    _note(content, "ok")
    return parsed


def preflight(log: modelcalls.ModelCallLog | None = None) -> None:
    """One cheap call to confirm the configured model + provider routing actually resolves.

    A dead-end routing config — a slug none of the pinned providers serve, or constraints that filter
    every endpoint — makes chat/completions return 404. Calling this ONCE before the run issues its
    searches turns that into an immediate, legible failure that names the model and routing, instead of
    an unhandled 404 traceback after the whole search budget is already spent. Raises RuntimeError on any
    failure (the message says what to fix); returns None on success.
    """
    try:
        _chat("You are a readiness probe.", 'Reply with {"ok": true}.', 0.0,
              log=log, call_type="preflight", step=modelcalls.STEP_PREFLIGHT)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        hint = {
            404: "no provider matches the routing constraints (the slug is not served by the pinned "
                 "providers, or every endpoint is filtered by the privacy policy)",
            401: "the OPENROUTER_API_KEY is missing or invalid",
            402: "the OpenRouter account is out of credit",
            429: "the model/provider is rate-limited",
        }.get(code, "the model/provider request was rejected")
        raise RuntimeError(
            f"OpenRouter preflight failed ({code}): {hint}. "
            f"model={CONFIG['model']['slug']!r} provider={CONFIG['model']['provider']}. "
            f"Fix config.yaml model.* or the OPENROUTER_API_KEY secret before the run."
        ) from exc
    except httpx.HTTPError as exc:                         # connect/timeout after the retry budget
        raise RuntimeError(
            f"OpenRouter preflight could not reach the API: {exc}. "
            f"Check network connectivity and the OPENROUTER_API_KEY secret."
        ) from exc


def _post_with_retry(body: dict, key: str, *, attempts: int = 3) -> object:
    """POST with a small backoff on transient faults (connect/timeout/5xx); a 4xx fails fast.

    Mirrors search._post_with_retry so one 429 or 5xx does not abort the whole weekly run.
    """
    headers = {"Authorization": f"Bearer {key}"}
    for attempt in range(1, attempts + 1):
        try:
            r = httpx.post(_ENDPOINT, json=body, headers=headers, timeout=120)
            r.raise_for_status()
            try:
                return r.json()
            except ValueError as exc:                     # a 200 with a non-JSON body: not transient — fail with
                raise RuntimeError(                       # the body so the call is isolated AND logged, not a crash
                    f"model response body was not JSON: {r.text[:500]}") from exc
        except httpx.TransportError:                      # connect/read timeouts, network errors
            if attempt == attempts:
                raise
        except httpx.HTTPStatusError as exc:              # 4xx is a real error; only retry 5xx
            if exc.response.status_code < 500 or attempt == attempts:
                raise
        time.sleep(0.5 * attempt)
    raise RuntimeError("unreachable: retry loop exhausted without return or raise")


def _message_json(api_response: object) -> dict:
    """Parse the model's message content as a JSON object. A malformed response raises."""
    try:
        content = api_response["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("model response had no message content") from exc
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError) as exc:
        raise RuntimeError("model response was not valid JSON") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("model response was not a JSON object")  # noqa: TRY004 - malformed model output, not a caller TypeError
    return parsed


def triage(query_text: str, results: list[dict], ontology: dict, *,
           log: modelcalls.ModelCallLog | None = None, context: dict | None = None) -> dict:
    """Return {'pursue': [url, ...], 'skip': {url: reason}}. Reasons over result metadata only.

    Enforced in code, not trusted to the model: pursue is intersected with the input URLs (so an
    invented URL is dropped and, since the input was already banned-filtered, pursue is banned-free),
    and every non-pursued input URL gets a skip reason. A malformed response raises.
    """
    shown = [{"url": r["url"], "title": r.get("title"), "rank": r.get("rank")} for r in results]
    prompt = _fill(_load_prompt("triage.md"), {
        "query": query_text,
        "results": json.dumps(shown, ensure_ascii=False),
    })
    raw = _chat(prompt, "Return the pursue/skip JSON.", CONFIG["model"]["temperature_extract"],
                log=log, call_type="triage", step=modelcalls.STEP_TRIAGE, context=context)
    if not isinstance(raw.get("pursue"), list):
        raise RuntimeError("triage response missing a 'pursue' list")  # noqa: TRY004 - malformed model output, not a caller TypeError
    input_urls = [r["url"] for r in results]
    model_skip = raw.get("skip") if isinstance(raw.get("skip"), dict) else {}
    pursue = [u for u in input_urls if u in set(raw["pursue"])]   # drop invented URLs; keep input order
    skip = {u: str(model_skip.get(u, "not prioritized")) for u in input_urls if u not in pursue}
    return {"pursue": pursue, "skip": skip}


def extract_and_classify(page_text: str, ontology: dict, *,
                         log: modelcalls.ModelCallLog | None = None, context: dict | None = None) -> dict:
    """Two pass. extract.md (temp 0, verbatim) then classify.md (rubric injected from ontology).

    Returns {'extracted': {...}, 'classified': {...}}. Verbatim fields the model could not have
    copied from the page text are nulled here, so no invented figure or guessed contact survives.
    """
    extracted = _chat(
        _fill(_load_prompt("extract.md"), {"page_text": page_text}),
        "Return the extraction JSON.",
        CONFIG["model"]["temperature_extract"],
        log=log, call_type="extract", step=modelcalls.STEP_EXTRACT, context=context,
    )
    for field in _VERBATIM_FIELDS:
        extracted[field] = _verbatim_or_none(extracted.get(field), page_text)

    classified = _chat(
        _fill(_load_prompt("classify.md"), {
            "rubric": _render_rubric(ontology),
            "extracted": json.dumps(extracted, ensure_ascii=False),
            "page_text": page_text,
        }),
        "Return the classification JSON.",
        CONFIG["model"]["temperature_classify"],
        log=log, call_type="classify", step=modelcalls.STEP_CLASSIFY, context=context,
    )
    return {"extracted": extracted, "classified": classified}


# --- helpers ------------------------------------------------------------------------------

def _verbatim_or_none(value: object, text: str) -> str | None:
    """Keep value only if it is a non-empty exact substring of text; otherwise null it."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value if value in text else None


def _load_prompt(name: str) -> str:
    return (_PROMPTS / name).read_text(encoding="utf-8")


def _fill(template: str, mapping: dict) -> str:
    """Replace {{key}} tokens. Not str.format, so JSON braces in the template are left alone."""
    out = template
    for key, value in mapping.items():
        out = out.replace("{{" + key + "}}", value)
    return out


def _render_rubric(ontology: dict) -> str:
    lines: list[str] = []
    for group, entries in (ontology.get("rubrics") or {}).items():
        lines.append(f"[{group}]")
        for key, desc in entries.items():
            lines.append(f"  {key}: {desc}")
    return "\n".join(lines)
