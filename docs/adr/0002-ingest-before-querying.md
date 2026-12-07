# Financial Facts are ingested ahead of time; the MCP server reads only Postgres

Financial Facts reach Postgres through a separate Ingestion command (`stock-ingest`) that calls the SEC. The MCP server answers tool calls from Postgres alone and never calls the SEC while a question is being answered. Answers then never wait on the SEC's latency, rate limit (10 requests per second) or outages, and tests of the query path need no network.

## Considered Options

- **Fetch on demand**: the MCP server calls the SEC when a Company is missing and caches the result in Postgres. Any Company could be asked about with no setup, but every first question about a Company pays the SEC round trip and can fail for reasons unrelated to the question.

## Consequences

- A Company that was never ingested has no data, and the agent says so. Data goes stale until Ingestion runs again.
- Fetching on demand is still the long-term goal. It is planned as a later slice that calls the same Ingestion function from the query path, so this decision fixes where fetching code lives, not whether it can run on demand.
- Each Ingestion run replaces a Company's stored Financial Facts in one transaction, so Postgres matches the SEC's latest data, a Fiscal Year the SEC no longer reports disappears, and a failed run leaves the previous Financial Facts in place.
