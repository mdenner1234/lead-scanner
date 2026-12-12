Feature: The model seam proposes, deterministic code decides

  Code fetches; the model reasons over the fetched text only and proposes an extraction and a
  decision. Code owns the result: a value the model did not copy from the page is dropped, and the
  hard scope gates (US-only, nonprofit grant threshold, a funding receipt) are enforced regardless of
  what the model proposed, so no fetched page - even a poisoned one - can force an accept.

  @audience:api-consumer @usecase:triage-skip-low-signal @category:negative @quality:functional @severity:high
  Scenario: Every result the model does not pursue is skipped with a reason
    Given search results "https://acme.com/news, https://aggregator.io/list"
    And the model pursues only "https://acme.com/news"
    When the scanner triages the results
    Then "https://acme.com/news" is pursued
    And "https://aggregator.io/list" is skipped with a reason

  @audience:api-consumer @usecase:triage-malformed @category:error @quality:reliability @severity:high
  Scenario: A malformed triage response raises instead of pursuing everything
    Given search results "https://acme.com/news"
    And the model returns a triage response with no pursue list
    When the scanner triages the results
    Then triage raises an error

  @security @owasp:prompt-injection @audience:api-consumer @usecase:injected-instruction @category:adverse @quality:security @severity:critical
  Scenario: A page that hides an instruction cannot force an accept
    Given a fetched page that does not print "$99,000,000"
    And the model is steered to extract amount "$99,000,000" and propose "Accepted"
    When the scanner considers the page
    Then the funding amount is dropped
    And the company is "ReviewedOut"

  @audience:api-consumer @usecase:never-invent-contact @category:negative @quality:security @severity:critical
  Scenario: An email not printed on the page is left blank
    Given a fetched page that does not print "ceo@acme.com"
    And the model is steered to extract email "ceo@acme.com"
    When the scanner considers the page
    Then the contact email is blank

  @audience:api-consumer @usecase:reject-non-us @category:negative @quality:functional @severity:high
  Scenario: A non-US company is reviewed out with the location named
    Given a fetched page for a "for-profit" in "Canada" with a verbatim "$5 million" "Series A"
    And the model proposes "Accepted"
    When the scanner considers the page
    Then the company is "ReviewedOut"
    And the reason names "Canada"

  @audience:api-consumer @usecase:reject-below-threshold @category:boundary @quality:functional @severity:high
  Scenario: A nonprofit grant at or below the threshold is reviewed out
    Given a fetched page for a "nonprofit" in "United States" with a verbatim "$100,000" "grant"
    And the model proposes "Accepted"
    When the scanner considers the page
    Then the company is "ReviewedOut"
    And the reason names "500,000"

  @audience:api-consumer @usecase:accept-forprofit @category:happy @quality:functional @severity:high
  Scenario: A qualifying US for-profit with a verbatim receipt is accepted
    Given a fetched page for a "for-profit" in "United States" with a verbatim "$12 million" "Series A"
    And the model proposes "Accepted"
    When the scanner considers the page
    Then the company is "Accepted"

  @audience:api-consumer @usecase:accept-nonprofit @category:happy @quality:functional @severity:high
  Scenario: A qualifying US nonprofit above the threshold is accepted
    Given a fetched page for a "nonprofit" in "United States" with a verbatim "$750,000" "grant"
    And the model proposes "Accepted"
    When the scanner considers the page
    Then the company is "Accepted"

  @audience:api-consumer @usecase:record-passed @category:happy @quality:functional @severity:medium
  Scenario: A considered-but-passed company still gets one decision record
    Given a fetched page for a "for-profit" in "United States" with a verbatim "$12 million" "Series A"
    And the model proposes "ReviewedOut"
    When the scanner considers the page
    Then exactly one consideration is recorded
    And the company is "ReviewedOut"
