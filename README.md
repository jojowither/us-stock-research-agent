# US Stock Research Agent

An LLM agent that answers questions about US companies' reported financials, with every number traced back to the SEC Filing it came from.

Example (the answer's wording comes from the model and varies; the Sources lines are printed by the code):

```console
$ uv run stock-agent "What was Microsoft's revenue last year?"
Microsoft's revenue for Fiscal Year 2026 (period ended 2026-06-30) was US$331.8 billion.

Sources:
- MSFT revenue FY2026 (period ended 2026-06-30): 331,839,000,000 USD — 10-K filed 2026-07-29
```

It is a learning project built in thin end-to-end slices; see [docs/ROADMAP.md](docs/ROADMAP.md). It gives no investment advice.

## How it works

- **CLI** (`stock-agent`) takes one question, prints the answer and its Sources, and exits.
- **Agent** ([Pydantic AI](https://ai.pydantic.dev/) + Gemini) decides which Financial Facts to look up and writes the answer. An output validator rejects any Financial Fact the tool did not return.
- **MCP server** ([FastMCP](https://gofastmcp.com/)) runs as a separate process over stdio and reads Financial Facts from Postgres. It exposes one tool, `get_financial_fact(ticker, metric, fiscal_year?)`. See [ADR 0001](docs/adr/0001-mcp-server-as-separate-process.md).
- **Ingestion** (`stock-ingest`) copies Revenue and Net Income for every Fiscal Year in a Company's 10-Ks from the SEC into Postgres, ahead of any question. See [ADR 0002](docs/adr/0002-ingest-before-querying.md); each value is the one the first 10-K reported, per [ADR 0003](docs/adr/0003-cite-the-first-reporting-10k.md).

Domain terms are defined in [GLOSSARY.md](GLOSSARY.md).

## Install

Requires [uv](https://docs.astral.sh/uv/) and Docker (for Postgres). uv installs the Python version in `.python-version` for you.

```bash
git clone https://github.com/jojowither/us-stock-research-agent.git
cd us-stock-research-agent
uv sync
```

## Configure

```bash
cp .env.example .env
```

Set `SEC_USER_AGENT` to your name and email: the SEC requires them in every request. `DATABASE_URL` already points at the Postgres from `docker-compose.yml`.

Then pick one way to reach Gemini:

- **API key** (default): set `GOOGLE_API_KEY` to a key from [Google AI Studio](https://aistudio.google.com/apikey). `STOCK_AGENT_MODEL` (`google:<model>`) is optional.
- **Service account** (Vertex AI): set `STOCK_AGENT_MODEL=google-cloud:<model>` and `GOOGLE_APPLICATION_CREDENTIALS` to the key file's path. The Google Cloud project comes from the key file; `GOOGLE_CLOUD_LOCATION` defaults to `global`. Keep the key file outside the repository.

## Ingest the data

```bash
docker compose up -d     # Postgres, data kept on a named volume
uv run stock-ingest      # AAPL, MSFT, NVDA, GOOGL, AMZN, META, TSLA, WMT, JPM, BRK.B
```

Each Company prints how many Financial Facts it stored and which Financial Metrics it skipped. Pass tickers to ingest others, e.g. `uv run stock-ingest COST`. Re-running replaces each Company's Financial Facts with the SEC's current data.

## Run

```bash
uv run stock-agent "NVDA 去年營收多少？"
```

The answer comes back in the question's language. If the data isn't available, the agent says what is missing. If Postgres is stopped or holds no Companies, `stock-agent` says so before asking the model.

## Develop

```bash
uv run pre-commit install   # once per clone: blocks commits that contain secrets
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

Tests need the Postgres from `docker compose up -d`; they use a separate `stock_test` database and serve trimmed real SEC responses from `tests/samples/`, so they never call the SEC. Tests never call a real LLM and need no API key: the CLI test replaces only the model, and talks to the real MCP server process. CI runs the same four commands on every pull request, plus a gitleaks scan of the full history.
