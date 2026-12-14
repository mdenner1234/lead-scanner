"""Canonical company identity — the ONE owner of how a company is keyed and how its name and country
are normalized.

run.py (writes considerations), builder/build.py (the graph key + the Baserow upsert key) and
verifier/verify.py (the identity and scope checks) all import these, so the three can never disagree
the way they did when run.py accepted "US"/"U.S." but the verifier only accepted "United States"
(ADR-0020).

Identity model (ADR-0020, supersedes the domain-key decision in ADR-0006): a company is keyed by its
normalized NAME + normalized COUNTRY, because the evidence page is a news article that names the
company but almost never prints its own domain. Domain is kept as an attribute when the page gives it,
never as the identity. The key is deliberately conservative: it folds spelling and legal-suffix variants
of ONE name together ("Avantos", "Avantos, Inc." -> one key) but never folds two different names, so a
duplicate row is possible while a silent merge of two real companies is not.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

_CONFIG = yaml.safe_load((Path(__file__).resolve().parents[1] / "config.yaml").read_text(encoding="utf-8"))
GEOGRAPHY: str = _CONFIG["scope"]["geography"]        # the one canonical US string, e.g. "United States"

# Recovers obvious spellings of the configured geography only; the US gate stays fail-closed, so an
# unrecognised value is simply treated as non-US (reviewed out), never guessed into the US.
_US_ALIASES = {GEOGRAPHY.strip().lower(), "united states", "united states of america",
               "usa", "u.s.a.", "u.s.a", "us", "u.s.", "u.s", "america", "united states of america (usa)"}

# Trailing legal-entity suffixes folded away so "Avantos" and "Avantos, Inc." share one key. "AI", "Labs",
# "Technologies" and the like are NOT here: they may mark a genuinely different entity, and a duplicate
# row is a cheaper mistake than merging two real companies.
_LEGAL_SUFFIXES = {"inc", "incorporated", "llc", "llp", "ltd", "limited", "corp", "corporation",
                   "co", "company", "plc", "gmbh", "sa", "ag", "nv", "bv", "oy", "ab", "pte", "pvt"}

# Model placeholders that mean "not resolved" — never a real identity (run.py writes these for display).
_NAME_PLACEHOLDERS = {"", "(name not found)", "name not found"}


def norm_country(country: object) -> str:
    """Canonicalize a US-alias country to the configured geography; otherwise return it trimmed.
    So 'US', 'U.S.' and 'usa' all become the single value the scope gate and the verifier compare."""
    c = country.strip() if isinstance(country, str) else ""
    return GEOGRAPHY if c.lower() in _US_ALIASES else c


def is_us(country: object) -> bool:
    """The single US test shared by run.py's accept gate and the verifier's scope check."""
    return norm_country(country) == GEOGRAPHY


def norm_name(name: object) -> str:
    """Lowercase, drop punctuation to spaces, strip trailing legal suffixes, collapse whitespace.
    Returns "" for an absent name or a model 'not found' placeholder (an unidentifiable company)."""
    n = name.strip().lower() if isinstance(name, str) else ""
    if n in _NAME_PLACEHOLDERS:
        return ""
    n = re.sub(r"[^a-z0-9]+", " ", n)                 # punctuation/symbols -> space
    tokens = [t for t in n.split(" ") if t]
    while tokens and tokens[-1] in _LEGAL_SUFFIXES:   # strip ALL trailing legal suffixes ("Co, Inc.")
        tokens.pop()
    slug = " ".join(tokens)
    return "" if slug in _NAME_PLACEHOLDERS else slug


def company_key(name: object, country: object) -> str:
    """The canonical company identity: 'normalized-name|normalized-country'. Empty when the name is
    unresolved — such a company has no identity, and the caller (builder) disambiguates it so two
    unnamed companies never collide. US-scope note: accepted leads are all US, so within Baserow the
    name alone is an equivalent key (country is constant); the country matters in the full graph, where
    it keeps a US company distinct from a reviewed-out non-US namesake."""
    slug = norm_name(name)
    if not slug:
        return ""
    return f"{slug}|{norm_country(country).lower()}"
