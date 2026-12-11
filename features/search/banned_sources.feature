Feature: Search layer only surfaces openable, allowed sources

  Code (not the model) issues each query and filters the results, so a banned or
  unopenable source can never reach the fetch, triage, or extraction stages downstream.

  @audience:api-consumer @usecase:search-banned-source @category:permission @quality:security @severity:critical
  Scenario: A banned source is excluded from search results
    Given the search provider returns a result from "glassdoor.com"
    And the search provider returns a result from a company's own site
    When the search layer runs a lane query
    Then the "glassdoor.com" result is not in the output
    And the company's own result is in the output

  @audience:api-consumer @usecase:search-nonhttp-url @category:negative @quality:security @severity:high
  Scenario: A non-http result URL is dropped
    Given the search provider returns a result with a "javascript" scheme URL
    When the search layer runs a lane query
    Then no result with that scheme is in the output

  @audience:api-consumer @usecase:search-result-cap @category:boundary @quality:performance @severity:medium
  Scenario: Results are capped at the configured maximum
    Given the search provider returns 25 allowed results
    And the configured maximum per query is 10
    When the search layer runs a lane query
    Then at most 10 results are returned
