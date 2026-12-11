# Classification prompt (judgment against the rubric — separate from extraction)

Given the page text and the extracted facts, classify the company against the rubric below.
Classify ONLY from evidence in the text. If a field is not determinable, use "Unknown"
(design_gap) or null, and say why in `reason`. Do not infer a design gap from company size
or sector alone.

{{RUBRIC}}   <!-- injected verbatim from ontology.yaml: design_gap, product_ux_intensity,
                  company_scale, evidence_state, decision -->

Return strict JSON:
{
  "decision": "Accepted|ReviewedOut",
  "reason": "<specific; never blank — especially for ReviewedOut>",
  "evidence_state": "observed|observed-via-secondary|reported|inferred|not-assessed",
  "design_gap": "...", "ux_intensity": "...", "company_scale": "...",
  "industry": "...",
  "revisit_trigger": "<what would requalify a ReviewedOut company, or null>",
  "cites": ["<url>", ...]
}
