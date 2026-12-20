# Financial Facts and Passages are ingested ahead of time; the MCP server never calls the SEC

Financial Facts and the Passages of each Company's latest 10-K reach Postgres through a separate Ingestion command (`stock-ingest`) that calls the SEC. The MCP server reads them from Postgres alone and never calls the SEC while a question is being answered. Answers then never wait on the SEC's latency, rate limit (10 requests per second) or outages.

The one call the MCP server makes outside Postgres is to the embedding model, once per `search_filings` call, to embed the query: a query is only known while the question is being answered. Tests of the query path select a deterministic fake embedding model, so they still need no network.

## Considered Options

- **Fetch on demand**: the MCP server calls the SEC when a Company is missing and caches the result in Postgres. Any Company could be asked about with no setup, but every first question about a Company pays the SEC round trip and can fail for reasons unrelated to the question.

## Consequences

- A Company that was never ingested has no data, and the agent says so. Data goes stale until Ingestion runs again.
- Fetching on demand is still the long-term goal. It is planned as a later slice that calls the same Ingestion function from the query path, so this decision fixes where fetching code lives, not whether it can run on demand.
- Each Ingestion run replaces a Company's stored Financial Facts in one transaction, so Postgres matches the SEC's latest data, a Fiscal Year the SEC no longer reports disappears, and a failed run leaves the previous Financial Facts in place. Its Passages are replaced the same way, in a transaction of their own.
- A search fails when the embedding model is unreachable, though the Passages are in Postgres: the agent receives a tool error. Looking up Financial Facts does not depend on the model API.

## Revisions

- 2026-12-16 (slice 5): the MCP server now embeds each search query through the model API, so "the MCP server reads only Postgres" no longer held as written. It still never calls the SEC.
- 2026-12-20 (slice 7): Ingestion also runs on a schedule, in a local Airflow (ADR 0007). The MCP server still never calls the SEC.
