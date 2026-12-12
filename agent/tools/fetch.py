"""Page fetch (code fetches). Returns a Source record with tamper-evidence.

Code fetches pages; the model only reasons over text code fetched. ``get`` turns a page into
clean readable text plus a SHA-256 of that text, so the write-time receipt gate and the verifier
can re-open a source and confirm a verbatim quote.

Security (OWASP SSRF). The destination is validated before every request and on every redirect
hop: the scheme must be http/https, and every resolved IP must be public (private, loopback,
link-local, reserved, multicast and cloud-metadata addresses are refused). Redirects are not
auto-followed; each hop is re-validated. A page a site disallows via robots.txt is skipped, not
forced. A refused fetch raises ``FetchRefused`` so it can never become a malformed Source record.

Stated residual (docs/adr/0004): the connection is not pinned to the validated IP, so a domain
that rebinds between resolution and connect (DNS rebinding) is not fully closed. The URLs here are
first-party (our own filtered search results), the per-hop re-validation covers the practical
redirect vector, and this is recorded as an accepted limitation.
"""
from __future__ import annotations

import hashlib
import ipaddress
import socket
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
import yaml

_ALLOWED_SCHEMES = {"http", "https"}
_ROOT = Path(__file__).resolve().parent.parent.parent


class FetchRefused(Exception):
    """A fetch refused before or during the request. ``reason`` is one of
    ``scheme`` | ``ssrf`` | ``robots`` | ``too-large`` so the caller can record why."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason


def _load_fetch_config() -> dict:
    defaults = {
        "user_agent": "lead-scanner/0.1 (+research; contact via repo)",
        "timeout_seconds": 30,
        "max_redirects": 5,
        "max_bytes": 5_000_000,
        "respect_robots": True,
    }
    try:
        cfg = yaml.safe_load((_ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    except OSError:
        return defaults
    return {**defaults, **(cfg.get("fetch") or {})}


_CFG = _load_fetch_config()


def get(url: str, config: dict | None = None) -> dict:
    """Fetch ``url`` and return a Source record.

    Raises ``FetchRefused`` when the destination is not allowed (non-http scheme, a non-public
    resolved IP, a robots.txt disallow, or an over-cap response).
    """
    cfg = config or _CFG
    resp = _fetch_following(url, cfg)
    text = _readable_text(resp.text)
    return {
        "url": url,
        "fetched_at": datetime.now(UTC).isoformat(),
        "http_status": resp.status_code,
        "content_hash": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "text": text,     # kept in-process for analysis; the caller persists excerpt, not text
        "excerpt": "",     # filled by the caller with the load-bearing passage
    }


# --- destination validation (OWASP SSRF) -------------------------------------------------

def _require_allowed_destination(url: str) -> None:
    """Raise ``FetchRefused`` unless ``url`` is http(s) and every resolved IP is public.
    Run before EVERY request and redirect hop, so a validated hop cannot point somewhere unsafe."""
    parts = urlsplit(url)
    if parts.scheme not in _ALLOWED_SCHEMES or not parts.hostname:
        raise FetchRefused("scheme", url)
    for ip in _resolve(parts.hostname):
        if _ip_blocked(ip):
            raise FetchRefused("ssrf", f"{parts.hostname} -> {ip}")


def _resolve(host: str) -> list[str]:
    """Resolve ``host`` to its IP(s). A literal IP needs no DNS; an unresolvable host is refused."""
    literal = _as_ip_literal(host)
    if literal is not None:
        return [literal]
    try:
        return [info[4][0] for info in socket.getaddrinfo(host, None)]
    except socket.gaierror as exc:
        raise FetchRefused("ssrf", f"{host} does not resolve") from exc


def _as_ip_literal(host: str) -> str | None:
    """Return ``host`` when it is already a valid IP literal, else None (a name to resolve)."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return None
    return host


def _ip_blocked(ip: str) -> bool:
    """True for any non-public address (private, loopback, link-local incl. 169.254.169.254,
    reserved, multicast, unspecified) or an unparseable value."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved
            or addr.is_multicast or addr.is_unspecified)


# --- fetch with redirect re-validation + robots ------------------------------------------

def _fetch_following(url: str, cfg: dict) -> httpx.Response:
    hops = 0
    while True:
        _require_allowed_destination(url)
        if cfg.get("respect_robots", True) and not _robots_allows(url, cfg):
            raise FetchRefused("robots", url)
        resp = httpx.get(
            url,
            follow_redirects=False,
            timeout=cfg["timeout_seconds"],
            headers={"User-Agent": cfg["user_agent"]},
        )
        _enforce_size_cap(resp, cfg)
        if resp.is_redirect and hops < cfg["max_redirects"]:
            url = urljoin(url, resp.headers.get("location", ""))
            hops += 1
            continue
        return resp


def _enforce_size_cap(resp: httpx.Response, cfg: dict) -> None:
    """Bound the body we read into the Source record and hand downstream. Honest limit: httpx.get
    reads the full body before returning, so this bounds what is hashed and analyzed, not memory
    ingress; a streaming byte-cap is a later hardening item (docs/adr/0004). Checking the actual
    body length (not just content-length) also covers a chunked response with no declared size."""
    if len(resp.content) > cfg["max_bytes"]:
        raise FetchRefused("too-large", f"{len(resp.content)} bytes")


def _robots_allows(url: str, cfg: dict) -> bool:
    """Honor robots.txt. Robots is fetched through the same validated client; an unreachable or
    absent robots.txt means allowed (the standard crawler convention)."""
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        resp = httpx.get(robots_url, follow_redirects=False, timeout=cfg["timeout_seconds"],
                         headers={"User-Agent": cfg["user_agent"]})
    except httpx.HTTPError:
        return True   # robots unreachable: allowed (fail-open per convention; the fetch still runs)
    if resp.status_code >= 400:
        return True   # no robots.txt published: allowed
    rp = RobotFileParser()
    rp.parse(resp.text.splitlines())
    return rp.can_fetch(cfg["user_agent"], url)


# --- readable-text extraction ------------------------------------------------------------

def _readable_text(html: str) -> str:
    """Main readable text: trafilatura when it finds article content, else a tag strip.
    Deterministic for a given input and library version, so the content hash is stable."""
    import trafilatura
    extracted = trafilatura.extract(html, include_comments=False, include_tables=True)
    if extracted:
        return extracted.strip()
    return _strip_tags(html)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def _strip_tags(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    return " ".join(parser.parts)
