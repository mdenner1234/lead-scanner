# Architecture review — fetch layer (SSRF-hardened page fetch client)

- Date: 2026-12-12
- Change ref: `feat/agent-fetch-layer` (off `main`)
- Reviewer: judge-arch, fresh-context subagent (read all 11 files + ADR-0001/0004 + `schema/lead.schema.json` + sibling `agent/tools/search.py`; ran the grep battery; ran `pytest tests/test_fetch.py tests/test_fetch_bdd.py -q` → 13 passed; ran a standalone `ipaddress` probe for IPv6 bypass vectors)
- Verdict: **PASS** — 2 LOW findings (both on the response size cap), both resolved in this change.

## Matrix (changed file × four questions)

| File | Boundary | Data ownership | Dependency direction | Error handling |
|---|---|---|---|---|
| agent/tools/fetch.py | cleared — leaf adapter, URL→Source, mirrors `search.py` (`fetch.py:64-78`) | cleared — owns `content_hash`=SHA-256 of extracted text (`fetch.py:73`) | cleared — httpx/redirects/headers stay in the adapter; grep clean | cleared (F1 resolved) — robots fail-open is documented recover; `_resolve` gaierror→FetchRefused; `_as_ip_literal` ValueError→None is branch logic |
| agent/run.py | cleared — orchestrator only; receipt gate is the owned decision (`run.py:107-138`) | cleared — `text` popped before `out.sources.append` (`run.py:113-114`); grep confirms no persisted `text`; schema `sources` forbids it | cleared — reaches fetch only via `get`/`FetchRefused` | cleared — `_consider` recovers (skip URL); `_receipt_holds` fails closed |
| config.yaml | cleared — fetch tunables only; deny-ranges deliberately in code | cleared | n/a | cleared — code defaults back-stop missing config |
| pyproject.toml | cleared — trafilatura dep + scoped mark allowlist | n/a | n/a | n/a |
| features/fetch/fetch_client.feature | cleared — happy/boundary/robots/ssrf | n/a | n/a | cleared — negative + security paths |
| tests/test_fetch.py | cleared — asserts no connection opened on scheme/metadata/private-DNS/redirect | cleared | cleared | cleared |
| tests/test_fetch_bdd.py | cleared — binds feature, strict | n/a | n/a | cleared |
| tests/fixtures/sample_funding.html | cleared — real trafilatura + script-strip | n/a | n/a | n/a |
| docs/adr/0004 | cleared — MADR + OWASP security-decision record; residuals stated | cleared — documents `text` exclusion + hash-over-text | cleared — rejects `follow_redirects=True` with reason | cleared (F2 resolved) |
| features/INDEX.md | cleared — 4 rows appended | n/a | n/a | n/a |
| features/bdd-coverage-log entry | cleared — append-only, names gate + ADR | n/a | n/a | n/a |

## Security correctness (SSRF surface), verified by the reviewer
- SSRF validation runs **before any socket to the target** and on **every redirect hop** (`get`→`_fetch_following`→`_require_allowed_destination`); tests assert `calls==0` on scheme + metadata refusals.
- `_ip_blocked` covers IPv4 **and** IPv6: a probe over 11 vectors (`::1`, `fe80::1`, IPv4-mapped `::ffff:169.254.169.254`, `::ffff:10.0.0.5`, NAT64 `64:ff9b::a9fe:a9fe`, …) all returned blocked; public `8.8.8.8`/`2607:f8b0::1` allowed. No mapped-IPv6 bypass on 3.12.
- No malformed-record path: `get` returns all six keys or raises `FetchRefused`; run.py depends only on always-present keys.

## Grep battery (re-runnable)
- `grep -rnE '\b(request|response|session|cookie|window|document|localStorage)\b' agent/` → only docstrings + search.py internal httpx. Clean.
- `grep -rnE 'except[^:]*:\s*pass' agent/` → no matches.
- `grep -n text agent/run.py` → pop at :113, local at :115, fresh re-fetch at :138. No persisted-`text` path.

## Findings (both LOW, both resolved in this change)
- **F1 — size cap did not bound memory, only downstream.** `httpx.get` reads the full body before the `content-length` check. Resolved: `_enforce_size_cap` now refuses on the actual body length (`fetch.py`), covering chunked bodies too, and the honest limit (bounds what is hashed/analyzed, not memory ingress; streaming is a later item) is stated in code and ADR. `@question:error-handling @severity:low @file:agent/tools/fetch.py`
- **F2 — ADR over-stated the size cap as a DoS countermeasure.** Resolved: ADR-0004 step-3 and the residuals now describe the cap honestly (refused before hashing/analysis; `httpx.get` reads the full body first; streaming is a later hardening item). `@question:error-handling @severity:low @file:docs/adr/0004-fetch-client-ssrf.md`

## Mechanical gate
- `ruff check .` → clean; `pytest -q` → 30 passed.
- Offline enterprise-gate suite (arch-gate, reference-links, owasp-lints, skill-gate-parity, bootstrap-presence, …) → PASS. (Network-only manifest-provenance runs in CI.)
