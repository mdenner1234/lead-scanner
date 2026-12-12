# BDD scenario index

The `.feature` files under `features/` are the source of truth; this table is a
human-readable registry of the scenarios in them. Keep it in step when scenarios change.

Runner: **pytest-bdd** (strict). The scenarios run in the same `pytest -q` CI step as the
unit tests (see `.github/workflows/ci.yml`), so they block merge.

| Domain | Scenario | Audience | Category | Quality | Severity |
|---|---|---|---|---|---|
| search | A banned source is excluded from search results | api-consumer | permission | security | critical |
| search | A non-http result URL is dropped | api-consumer | negative | security | high |
| search | Results are capped at the configured maximum | api-consumer | boundary | performance | medium |
| fetch | An opened page returns readable text, a fetch time, and a content hash | api-consumer | happy | functional | high |
| fetch | The same page always produces the same content hash | api-consumer | boundary | reliability | high |
| fetch | A page the site disallows via robots is skipped, not forced | api-consumer | negative | functional | high |
| fetch | A URL whose host is a cloud-metadata address is refused | api-consumer | negative | security | critical |
| builder | A second weekly run keeps the first run's records | api-consumer | happy | reliability | high |
| builder | Two spellings of one company resolve to a single node | api-consumer | boundary | functional | high |
| builder | An accepted lead becomes exactly one Baserow row on a re-run | api-consumer | happy | functional | high |
