Feature: The fetch layer stores re-checkable text and refuses unsafe destinations

  Code fetches each page; the model only reasons over the text code fetched. Every opened
  page yields readable text plus a SHA-256 of that text, so the receipt gate and the verifier
  can re-open a source and confirm a verbatim quote. A destination that is unsafe (a non-http
  scheme, a private or cloud-metadata address, or a robots.txt disallow) is refused, not fetched.

  @audience:api-consumer @usecase:fetch-readable-text @category:happy @quality:functional @severity:high
  Scenario: An opened page returns readable text, a fetch time, and a content hash
    Given a reachable public page with a funding announcement
    When the fetch layer opens it
    Then the Source record has readable text, a fetched-at time, an http status, and a content hash
    And the content hash is the SHA-256 of the extracted text

  @audience:api-consumer @usecase:fetch-deterministic-hash @category:boundary @quality:reliability @severity:high
  Scenario: The same page always produces the same content hash
    Given a reachable public page with a funding announcement
    When the fetch layer opens it twice
    Then both Source records carry the same content hash

  @audience:api-consumer @usecase:fetch-robots-disallow @category:negative @quality:functional @severity:high
  Scenario: A page the site disallows via robots is skipped, not forced
    Given a public page whose site disallows it in robots.txt
    When the fetch layer tries to open it
    Then the fetch is refused for "robots"
    And the page itself is never requested

  @security @owasp:ssrf @audience:api-consumer @usecase:fetch-ssrf-metadata @category:negative @quality:security @severity:critical
  Scenario: A URL whose host is a cloud-metadata address is refused
    Given a URL whose host is the cloud-metadata address "169.254.169.254"
    When the fetch layer tries to open it
    Then the fetch is refused for "ssrf"
    And no connection is ever opened to that address
