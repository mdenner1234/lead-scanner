# Extraction prompt (verbatim; low temperature)

You are given the TEXT of one page the system already fetched. Extract funding facts ONLY
from this text. Do not use outside knowledge. Do not paraphrase.

Rules:
- Copy the **exact sentence** that states the funding as `amount_raw` — verbatim, character
  for character. If no such sentence exists in the text, return `round: null`.
- A value you cannot find in the text is `null`. A blank is correct; a guess is a failure.
- `evidence_url` is the URL of THIS page.

Return strict JSON:
{
  "round": {
    "stage": "Series A|Series B|Series C|Series D|Seed|Nonprofit (grant-funded)|null",
    "amount_raw": "<verbatim funding sentence, or null>",
    "amount_usd": <number or null>,
    "announced_date": "YYYY-MM-DD or null",
    "lead_investor": "<name or null>",
    "participants": ["..."],
    "evidence_url": "<this page's url>"
  },
  "company": {"name": "...", "domain": "...", "country": "...", "org_type": "for-profit|nonprofit",
              "hq_state": "<US state or null>", "website": "<url or null>"},
  "founders": [{"name": "...", "title": "..."}]
}
