Feature: The builder keeps an append-only graph and a deduped, browsable projection

  Each weekly run APPENDS to the Kuzu graph; prior log nodes are never changed or dropped, the same
  company resolves to one node across weeks (keyed on its normalized name + country, ADR-0020), and
  accepted leads project to one Baserow row each. The graph is the source of truth; Baserow is a view.

  @audience:api-consumer @usecase:keep-record-whole @category:happy @quality:reliability @severity:high
  Scenario: A second weekly run keeps the first run's records
    Given a graph built from run "r1"
    When run "r2" is built on top of it
    Then both runs are still recorded in the graph

  @audience:api-consumer @usecase:dedup-by-name @category:boundary @quality:functional @severity:high
  Scenario: Two spellings of one company resolve to a single node
    Given a graph built from run "r1" for domain "acme.com" named "Acme"
    When run "r2" is built for domain "acme.com" named "Acme, Inc."
    Then the graph holds exactly one company for "acme.com"
    And both names are kept as aliases

  @audience:api-consumer @usecase:project-accepted-lead @category:happy @quality:functional @severity:high
  Scenario: An accepted lead becomes exactly one Baserow row on a re-run
    Given the projection table already has a row for "Acme"
    When the accepted lead "Acme" is projected
    Then the existing row is updated and no duplicate row is created
