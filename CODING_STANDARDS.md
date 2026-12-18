# Coding Standards

Judgement calls a reviewer checks against the diff. Anything a tool can enforce belongs in ruff, the tests or CI instead.

## Comments

- Comment only the non-obvious *why*: a gotcha, a constraint, a deliberate deviation the code cannot show. A comment that restates the code is a finding.

## LLM-facing text

- MCP tool docstrings and `Field(description=...)` are prompts the LLM reads. Every tool and every parameter has one, written for a model that sees nothing else.

## Rules live in code

- Express rules through names, types, Pydantic validation and tests.
- Guard real invariants with explicit checks that raise, not `assert` (skipped under `python -O`).
- A rule that spans fields ("google-cloud: needs a key file") is visible in the types where it is used. A value typed `X | None` that the code treats as always present is a finding, even when a validator guarantees it.

## Failures

- Every failure a user can cause or meet (bad settings, bad key file, LLM or auth errors) ends in one readable line on stderr, prefixed with the command's name (`stock-agent: ...`, `stock-ingest: ...`), and a deliberate exit code: 2 for setup, 1 for a failed run. A traceback reaching the user is a finding.
- Every boundary a command reads (HTTP status and body, JSON shape, database calls, settings) has a test for its failure that asserts the one-line message and exit code; a boundary without one is a finding.
- A database transaction that spans several units of work (an Ingestion spans Companies) runs each unit's statements inside that unit's savepoint (`conn.transaction()`). One failed statement outside it aborts the whole transaction, so every unit after it fails too; a statement outside its savepoint is a finding.
- Error text quotes only what helps the user act (`error_text.first_line`): a variable name, a path, the provider's first message line. It never echoes a secret's value or a whole provider response body.

## Language

- Repo text (code, comments, docs, issues, PRs) is in English. Prompt examples that show the model a non-English answer are the exception.

## Tests

- Every acceptance criterion a test can observe has one. A criterion with no test is a finding, even when the code looks right; the PR's Evidence names each criterion's test.
- Test a timeout or deadline with the real client against a local server that never answers (`silent_server` in `tests/conftest.py`), and check that the test fails when the limit is raised. A fake that returns or blocks on its own skips the very timeout under test.
- Test a query that depends on an index or a planner setting with the index forced (`SET LOCAL enable_seqscan = off`) and data the index tells apart (identical vectors collapse into one HNSW node), and check that the test fails without the fix. Otherwise a sequential scan passes the test whatever the setting.

## Spec

- Each way the diff departs from its spec issue, including behaviour the spec did not ask for, has a dated line under the issue's Revisions heading. A departure without one is a finding.
