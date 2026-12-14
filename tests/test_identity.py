"""Discriminating tests for the shared identity normalizer (ADR-0020).

Each asserts a specific normalization rule, so a regression (dropping US-alias folding, dropping legal-
suffix stripping, or over-stripping a meaningful token) fails here. These are the one owner that run.py,
the builder, and the verifier all depend on, so the three can never disagree about scope or identity.
"""
from __future__ import annotations

from agent import identity

# --- country / US scope (the live-failure fix: "US" and "U.S." are US) ---------------------

def test_us_aliases_canonicalize_to_the_geography():
    for alias in ["US", "U.S.", "u.s.", "USA", "America", "united states of america"]:
        assert identity.norm_country(alias) == identity.GEOGRAPHY, alias
        assert identity.is_us(alias) is True, alias


def test_non_us_country_is_not_us_and_is_returned_trimmed():
    assert identity.is_us("United Kingdom") is False
    assert identity.norm_country("  Canada ") == "Canada"      # trimmed, not folded into the US


def test_missing_country_is_not_us():
    assert identity.is_us(None) is False and identity.norm_country(None) == ""


# --- name normalization --------------------------------------------------------------------

def test_legal_suffixes_are_stripped_so_variants_share_a_key():
    assert identity.norm_name("Avantos, Inc.") == identity.norm_name("Avantos") == "avantos"
    assert identity.norm_name("Acme Co, LLC") == "acme"       # strips ALL trailing legal suffixes


def test_meaningful_tokens_are_not_stripped():
    # "AI" / "Labs" / "Technologies" may mark a genuinely different company, so they are kept.
    assert identity.norm_name("Mistral AI") == "mistral ai"
    assert identity.norm_name("Example Labs") == "example labs"


def test_placeholders_and_blank_resolve_to_no_identity():
    for bad in ["", "   ", "(name not found)", "Name Not Found", None, 123]:
        assert identity.norm_name(bad) == "", repr(bad)


def test_a_name_that_is_only_a_legal_suffix_has_no_identity():
    assert identity.norm_name("Inc.") == ""                   # nothing left after stripping -> unresolved


# --- company_key (name + country) ----------------------------------------------------------

def test_company_key_is_normalized_name_and_country():
    assert identity.company_key("Avantos, Inc.", "U.S.") == "avantos|united states"


def test_company_key_is_empty_for_an_unresolvable_name():
    assert identity.company_key("(name not found)", "United States") == ""


def test_two_spellings_of_one_company_share_a_key_two_names_do_not():
    assert identity.company_key("Blue Origin", "US") == identity.company_key("Blue Origin, LLC", "U.S.")
    assert identity.company_key("Avantos", "US") != identity.company_key("Blue Origin", "US")
