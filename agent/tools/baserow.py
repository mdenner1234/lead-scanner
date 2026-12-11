"""Baserow REST client (projection writes). Token auth — NOT the hosted MCP connector,
so it works headless in CI. Writes the current-leads projection; the graph is the truth.
"""
from __future__ import annotations

import os
from pathlib import Path

import httpx
import yaml

CONFIG = yaml.safe_load((Path(__file__).resolve().parents[2] / "config.yaml").read_text())


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=os.environ.get("BASEROW_URL", "https://api.baserow.io"),
        headers={"Authorization": f"Token {os.environ['BASEROW_API_TOKEN']}"},
        timeout=60,
    )


def upsert_lead(row: dict) -> None:
    """Upsert one projected lead row into table CONFIG['baserow']['table_id'] by Company."""
    raise NotImplementedError("list_rows by Company then create/update")
