"""OpenRouter chat client. Model + provider routing come from config.yaml.

The model only ever reasons over text the caller fetched; it has no tools and does not
fetch or query. Provider routing pins US hosts and sets ZDR + no-training.
"""
from __future__ import annotations

import os
from pathlib import Path

import httpx
import yaml

CONFIG = yaml.safe_load((Path(__file__).resolve().parents[2] / "config.yaml").read_text())
_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
_PROMPTS = Path(__file__).resolve().parents[1] / "prompts"


def _chat(system: str, user: str, temperature: float) -> dict:
    body = {
        "model": CONFIG["model"]["slug"],
        "provider": CONFIG["model"]["provider"],   # only/allow_fallbacks/zdr/data_collection
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }
    headers = {"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"}
    r = httpx.post(_ENDPOINT, json=body, headers=headers, timeout=120)
    r.raise_for_status()
    return r.json()


def triage(query_text: str, results: list[dict], ontology: dict) -> dict:
    """Return {'pursue': [...], 'skip': {url: reason}}. Reasons over snippets only."""
    raise NotImplementedError("render triage.md + parse JSON response")


def extract_and_classify(page_text: str, ontology: dict) -> dict:
    """Two-pass: extract.md (temp 0, verbatim) then classify.md (rubric injected)."""
    raise NotImplementedError("render extract.md + classify.md, merge, parse JSON")
