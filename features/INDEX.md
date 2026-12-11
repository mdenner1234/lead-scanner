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
