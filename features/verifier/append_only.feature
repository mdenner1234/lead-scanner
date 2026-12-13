Feature: The verifier keeps the record whole (append-only)

  The log is append-only and is the source of truth. The verifier rebuilds the prior committed history
  and the working tree into two graphs and fails the run on any mutation or deletion of a prior log
  node. Adding this week's records, and resolving an entity (Company) node, are allowed (UC #9, ADR-0007).

  @audience:api-consumer @usecase:keep-record-whole @category:happy @quality:reliability @severity:critical
  Scenario: A clean second run appends without a violation
    Given a prior run's records exist in the graph
    When a new run adds its own records
    Then the verifier passes

  @audience:api-consumer @usecase:keep-record-whole @category:error @quality:reliability @severity:critical
  Scenario: A run that changes a prior record fails
    Given a prior run's records exist in the graph
    When a new run changes a prior record
    Then the verifier fails the run

  @audience:api-consumer @usecase:keep-record-whole @category:error @quality:reliability @severity:critical
  Scenario: A run that deletes a prior record fails
    Given a prior run's records exist in the graph
    When a new run deletes a prior record
    Then the verifier fails the run
