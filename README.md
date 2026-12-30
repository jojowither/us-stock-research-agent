# US Stock Research Agent

An LLM agent that answers questions about US companies' reported financials, what their 10-Ks say and their share prices, with every number traced back to the SEC Filing it came from, every statement about a 10-K citing the Passage it came from, and every price naming the Trading Day it is from.

Example (the answer's wording comes from the model and varies; the Sources lines are printed by the code):

```console
$ uv run stock-agent "What was Microsoft's revenue last year?"
Microsoft's revenue for Fiscal Year 2026 (period ended 2026-06-30) was US$331.8 billion.

Sources:
- MSFT revenue FY2026 (period ended 2026-06-30): 331,839,000,000 USD — 10-K filed 2026-07-29
```

The same agent behind a local web page:

![The web page answering a question about Microsoft's revenue, with the 10-K behind the number](docs/images/web-page.png)

It also reads earnings calls for warnings from management and measures whether they would have helped: see [Earnings signals](#earnings-signals).

It is a learning project built in thin end-to-end slices; see [docs/ROADMAP.md](docs/ROADMAP.md). It gives no investment advice.

## How it works

```mermaid
flowchart LR
    page["Web page<br/>(React)"] -->|HTTP| api["API<br/>(FastAPI)"]
    cli["CLI"] --> agent
    api --> agent["Agent<br/>(Pydantic AI)"]
    agent <--> gemini["Gemini"]
    agent <-->|MCP over stdio| mcp["MCP server<br/>(FastMCP)"]
    mcp --> db[("Postgres<br/>+ pgvector")]
    mcp -->|embeds queries| gemini
    agent -.->|traces| langfuse["Langfuse"]
    langfuse -.->|prompt| agent
    airflow["Airflow"] -->|schedules| ingest["Ingestion"]
    sources["SEC EDGAR, Tiingo"] --> ingest --> db
    ingest -->|embeds Passages| gemini
    ci["GitHub Actions"] -->|evaluation gate| agent
```

- **CLI** (`stock-agent`) takes one question, prints the answer and its Sources, and exits.
- **API** (`stock-api`, [FastAPI](https://fastapi.tiangolo.com/)) answers one question per request. It responds once the whole answer has passed the output validators, so it never shows text that is later rejected. It also serves the **web page** (`web/`, [React](https://react.dev/)), which asks it questions and shows the earnings signals and their validation.
- **Agent** ([Pydantic AI](https://ai.pydantic.dev/) + Gemini) decides which Financial Facts and prices to look up and writes the answer. Output validators reject any Financial Fact, Share Price or Price Change the tools did not return.
- **MCP server** ([FastMCP](https://gofastmcp.com/)) runs as a separate process over stdio and reads from Postgres. It exposes four tools. `get_financial_fact(ticker, metric, fiscal_year?)` returns Financial Facts. `search_filings(ticker, query)` returns the five Passages of the Company's latest 10-K that best match the query, by hybrid search: meaning (pgvector embeddings) and words (Postgres full-text search), fused by rank. Only Item 1A Risk Factors is ingested so far, so text questions are about a Company's risks. An output validator rejects any citation of a Passage the search did not return. `get_share_price(ticker, date?)` returns a Trading Day's Share Price (the last Trading Day on or before the date, or the latest stored one), and `get_price_change(ticker, start, end)` the percentage change in Adjusted Close, which counts dividends as reinvested. See [ADR 0001](docs/adr/0001-mcp-server-as-separate-process.md).
- **Tracing** ([Langfuse](https://langfuse.com/), optional): each run sends one trace with every model request (tokens, latency) and tool call. The agent's instructions live in `src/stock_agent/instructions.txt`; merging a change to `main` makes CI push them to Langfuse as the new production prompt, and each trace links to the version it used. See [ADR 0004](docs/adr/0004-git-owns-the-prompt-langfuse-serves-it.md).
- **Ingestion** (`stock-ingest`) copies Revenue and Net Income for every Fiscal Year in a Company's 10-Ks from the SEC into Postgres, ahead of any question, and cuts the latest 10-K's Item 1A into Passages, each stored with its embedding. See [ADR 0002](docs/adr/0002-ingest-before-querying.md); each value is the one the first 10-K reported, per [ADR 0003](docs/adr/0003-cite-the-first-reporting-10k.md). Price Ingestion (`stock-ingest-prices`) copies each stored Company's daily Share Prices, Adjusted Closes, adjusted opening prices and trading volumes from [Tiingo](https://www.tiingo.com/). Tiingo's free plan is for personal use only, so real prices never enter git and the evaluation uses synthetic ones; see [ADR 0006](docs/adr/0006-real-share-prices-never-enter-git.md).
- **Scheduling** ([Airflow](https://airflow.apache.org/), optional, local only) runs both Ingestions on a schedule, one task per Company, in an image where the package has a virtual environment of its own. See [ADR 0007](docs/adr/0007-local-airflow-schedules-ingestion.md).

A trace of one question about NVIDIA's supply chain risks: two searches of its 10-K, each asked for by the model, then the answer, with the time and cost of every step:

![The Langfuse trace of one answer: three Gemini calls and two search_filings calls](docs/images/langfuse-trace.png)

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

For prices, set `TIINGO_API_KEY` to the API token of a free [Tiingo](https://www.tiingo.com/account/api/token) account; only `stock-ingest-prices` needs it.

Then pick one way to reach Gemini. `stock-ingest` needs it too, to embed Passages with `gemini-embedding-2`:

- **API key** (default): set `GOOGLE_API_KEY` to a key from [Google AI Studio](https://aistudio.google.com/apikey). `STOCK_AGENT_MODEL` (`google:<model>`) is optional.
- **Service account** (Vertex AI): set `STOCK_AGENT_MODEL=google-cloud:<model>` and `GOOGLE_APPLICATION_CREDENTIALS` to the key file's path. The Google Cloud project comes from the key file; `GOOGLE_CLOUD_LOCATION` defaults to `global`. Keep the key file outside the repository.

Optionally, to trace runs: create a project in [Langfuse Cloud](https://jp.cloud.langfuse.com) and set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` (and `LANGFUSE_BASE_URL` for a region other than Japan). Push the instructions once with `uv run stock-prompt push`; until a production prompt exists, runs use the repository's copy, say so in one line, and their traces are marked `prompt_fallback`.

## Ingest the data

```bash
docker compose up -d     # Postgres, data kept on a named volume
uv run stock-ingest      # AAPL, MSFT, NVDA, GOOGL, AMZN, META, TSLA, WMT, JPM, BRK.B
```

Each Company prints how many Financial Facts it stored and which Financial Metrics it skipped, then how many Passages of its latest 10-K it stored. Pass tickers to ingest others, e.g. `uv run stock-ingest COST`. Re-running replaces each Company's Financial Facts and Passages with the SEC's current data.

Embedding costs model requests: one per Passage, five at a time. A Company's Item 1A runs from about 10 Passages (BRK.B, 3k words) to about 100 (META, 30k words); the ten default Companies took 469 requests for about 137k words (roughly 180k input tokens) on a first run, under a minute with a service account; see [Vertex AI pricing](https://cloud.google.com/vertex-ai/generative-ai/pricing) for the rate. A re-run embeds only Passages whose text is new. A Company whose 10-K cannot be cut, or whose embedding fails, keeps its Financial Facts and is reported on stderr.

```bash
uv run stock-ingest-prices   # every Company stock-ingest stored
```

Each Company prints how many Trading Days of prices it stored. The first run fetches its full history. A later one asks only for the last 15 stored Trading Days and the new ones, and adds the new ones when the others still agree. After a split, a dividend or a correction they do not, since a split or dividend restates every earlier Adjusted Close; the full history is then fetched again and replaces the stored one. It also comes again within 90 days, so that an older correction is found. Pass tickers to fetch the full history of some, e.g. `uv run stock-ingest-prices AAPL`; a ticker must be ingested by `stock-ingest` first. The output says how much Tiingo sent in the last 30 days, or since when it has counted if that is less; its free plan allows 1 GB a month and 50 requests an hour. Without tickers, a Company whose newest prices lack the opening price or the volume, as those stored by an earlier version do, is fetched again even when no newer Trading Day exists. A Company Tiingo cannot serve keeps its previous prices and is reported on stderr. Tiingo publishes most US closing prices around 5:30 PM US Eastern and may correct them until 8 PM.

A history that lacks a stored Trading Day is refused: the Company keeps its previous prices and fails, without a retry in Airflow. If the loss is right, accept it with `uv run stock-ingest-prices AAPL --accept-lost-days`. A missing Trading Day since 2026-01-01 and an Adjusted Close that jumps without the Share Price, jumps by half and back the next day, or was not restated for a split that Tiingo names, are stored with a warning; so is a move of both closes by a quarter and back, which leaves nothing out, and one beyond a factor of 2. A return that needs such a doubtful price is shown as not known.

A row for a day the US market was closed is not stored, and one stored before is not read. The holidays are listed in `src/stock_agent/market_calendar.py` until 2028.

## Schedule Ingestion with Airflow (optional)

[Airflow](https://airflow.apache.org/) runs Ingestion on a schedule, on your machine only. It starts only when asked, so a plain `docker compose up` still starts Postgres alone:

```bash
docker compose --profile airflow up -d --build   # Airflow UI at http://localhost:8080
# Frees Airflow's memory; Postgres keeps running. `--profile airflow stop` stops Postgres too.
docker compose stop airflow-apiserver airflow-scheduler airflow-dag-processor airflow-db
```

| DAG | When (US Eastern) | Companies |
|---|---|---|
| `ingest_share_prices` | weekdays at 8 PM, after the close | every stored Company, four at a time |
| `ingest_sec_data` | Saturdays at 6 AM | the default Companies, one at a time |
| `ingest_earnings_calls` | every day at 9 PM | the [earnings signals](#earnings-signals) Companies, one task for all: at most 25 requests a day |

Without Airflow, [`signals-catch-up`](#everything-by-hand) does the work of the first and the last, and what follows them, in one command; `uv run stock-ingest` is the second.

![A scheduled run of ingest_share_prices in the Airflow UI: one successful task per Company](docs/images/airflow-run.png)

Each Company is a task of its own, so the UI shows which one failed and why. A failure that may pass (a 429 or 5xx answer, no connection, the database starting) is retried three times, waiting 5 to 10, 10 to 20, then 20 to 40 minutes, or for prices five times after 65 minutes each, since Tiingo's free plan serves 50 Companies an hour; one that will not (a rejected token, an unknown ticker, a Company never ingested) fails at once. Schedules run only while Airflow is up: missed runs are not replayed, but starting Airflow runs the latest missed one of each DAG. Trigger a DAG by hand from the UI to refresh now. See [ADR 0007](docs/adr/0007-local-airflow-schedules-ingestion.md).

Airflow reads `.env`. To embed with a service account rather than `GOOGLE_API_KEY`, start it with `STOCK_AGENT_MODEL=google-cloud:<model>` and `GOOGLE_APPLICATION_CREDENTIALS=<key file>` in the shell; the key is mounted read-only and never enters the image. Measured with `docker stats`, Airflow's containers take about 1.3 GB of memory idle and about 1.7 GB after running both DAGs, most of it the scheduler. Task logs stay in `airflow/logs/`, which git ignores: run output stays off git (ADR 0006).

## Run

In the browser, with the API and the page in containers:

```bash
# Earnings signals at http://localhost:8000, questions at http://localhost:8000/?page=ask,
# API docs at http://localhost:8000/docs
GIT_COMMIT=$(git rev-parse HEAD) docker compose --profile app up -d --build
docker compose stop api   # Postgres keeps running
```

Everything is on port 8000. The Streamlit pages that used port 8501 are gone; if their container is still there from an earlier version, remove it with `docker rm -f us-stock-research-agent-ui-1`.

The API reads the data you ingested and the settings in `.env` (for a service account, start it as described for Airflow above); each trace names the commit in `GIT_COMMIT`. It has no login and every question spends model quota, so it is published on this machine only. `POST /ask` takes `{"question": "..."}`, up to 1,000 characters, and returns the answer and its sources; an invalid question is a 422, a model failure a 502, and a database that is stopped or holds no Companies a 503, which `GET /health` reports without calling the model. Merging to `main` pushes the API image to `ghcr.io/jojowither/us-stock-research-agent-api`.

From the terminal:

```bash
uv run stock-agent "NVDA 去年營收多少？"
```

The answer comes back in the question's language. If the data isn't available, the agent says what is missing. A question about what a 10-K says, e.g. `uv run stock-agent "What are Apple's main risks?"`, is answered from Passages, and its Sources list names, for each cited Passage, the Company, the 10-K, its Filing Section and the Passage. A price question, e.g. `uv run stock-agent "How much did NVDA change over the past year?"`, is answered from the stored prices; a "current" price is the latest stored close, never a live quote. If Postgres is stopped or holds no Companies, `stock-agent` says so before asking the model. With Langfuse configured, the run's trace appears in the project's Tracing page within about 30 seconds; if Langfuse is unreachable, the answer is printed anyway with a one-line warning.

## Earnings signals

A second tool, in a package of its own (`src/earnings_signals`), with two goals: find new warnings in the earnings calls of semiconductor, software and watched emerging-industry Companies, each with a word-for-word quote, and test honestly whether they add anything to the published numbers. It is for research, not for trading, and gives no investment advice.

**Today** you can use it to see which calls hold new warnings, check each against its quote, and prepare for the coming calls. **Not shown yet** is whether the warnings help to avoid shares that do worse than their Peers. [What counts as success](#what-counts-as-success) says how the work itself is judged.

It reads an earnings call, the previous call and the earnings release, and records five Call Signals: guidance cut, cautious tone, customer delay, milestone delay and funding pressure. Code checks that every quote behind a signal is management's own words in that call. A fixed formula, not the model, turns the signals into a Caution Score. The **Validation** page shows whether avoiding the flagged calls would have improved on the published numbers alone, for 150 semiconductor and software Companies (50 for calls announced before 2027); 40 more, in industries from nuclear to quantum, are only watched.

The page names the newest flagged calls of any quarter first. Its list holds the newest announced call of every Company, read or not, and can be switched to every read quarter or to flagged calls only, searched and sorted. Every reading says whether it was made in time or is a backtest, and by how many days it was late. Beside each call stands what a reader needs to judge it: the share's reaction and how much of it was over at the open, EPS beside the estimate, and the outlook. EPS is called above or below the estimate only when both are shown to be on the Company's non-GAAP basis; otherwise the page says why.

**Coming calls**, at <http://localhost:8000/?page=coming>, is for preparing the week. It lists the Companies of both groups expected to announce in the next 14 days, each with what the last call warned of, the outlook given for the quarter now coming, and the share's last reactions one by one. The day is an estimate, the same quarter's announcement a year ago plus 364 days. It is usually right within a week, but a Company can come much earlier. A last call that was not read says why and never shows a score. The page has filters and a CSV of its own, and the front page names the next few.

On each card you can write down what you expect before the announcement: the results against the Company's own outlook, the tone of the new outlook, how sure you are, and a note. The server sets the time, and an entry is never changed or deleted; a changed mind is another entry, and the last one before the results counts. An entry made when the results may have been out is marked late, also when the release is stored only days afterwards. After the call the entry stands beside what came, without a score of you. This is the only thing the page writes: `POST /signals/expectations` takes JSON alone, only from the page itself and only under the name `localhost` or `127.0.0.1`. The first `signals-update` after an upgrade makes its table.

Both pages also set the last results against the Company's own outlook of one quarter before: above, within or below its range, and how far from its middle. GAAP EPS is compared with GAAP only. Where nothing can be compared, such as when the release before was not read or has no known revenue, or for EPS after a share split, the page says why. It never changes the Caution Score; its EPS is one of the published numbers the validation compares with.

A second, smaller reading takes the outlook and the EPS figures from the earnings release alone, each with its quote. Code refuses a figure that is not in its quote, or a quote that is not in the release; it is then shown as not known. Which period and basis a figure has, and whether it is the whole Company's, is the model's word unless the text near it says otherwise; so is an answer that the release gives none. The reading never changes a score. It is there because the source's EPS is often not the Company's own, and because a first outlook for a new period would otherwise look like none. The Validation page lists every measured call with its Peers' returns, an estimated trading cost, and whether its signals existed before the entry day's close; a call read later is a backtest and is labelled as one. Five Checks ask the same question with one thing changed: a baseline that looks at the reaction alone, Peers without those that announce in the same days, an adjustment for Beta, a first outlook below the quarter just reported, and the analysts' estimate. Each says how many calls it really tested. The list of calls and the measured calls can be downloaded as CSV.

EPS comes on two bases. GAAP is the official US accounting; non-GAAP is the Company's own version, which leaves out some costs, often the shares it pays its employees with, and so is usually higher. Only figures on one basis can be compared.

The published numbers warn about EPS when a Company reported less than the low end of its own outlook of one quarter before, both taken from its releases. They no longer use the analysts' estimate: the source states no basis for its two figures and changes it between quarters. The estimate is a Check, for the calls where both figures are shown to be on the Company's non-GAAP basis.

One more Check, the **Increment**, measures what the signals add: among the calls the published numbers keep, the mean return of those not flagged minus that of the flagged ones. Above zero, the signals found laggards the numbers had missed. The page also shows when the score is judged. The stopping rule, **confirmed by the developer on 2026-12-29**, allows one decision, at 40 calls that only the signals avoid, all announced after 2026-12-25. If the lower end of the Increment's 95% interval is then above zero, the score stays as a filter; otherwise it is retired and the quotes stay. With 40 calls in too few weeks for an interval, the decision waits for one; without one by 2028-12-31, the answer is "could not be measured". Only calls known on the day that allowed the decision count, so it does not matter when the command is run. Only calls read before the close of their fifth Trading Day count, so nobody can choose what to read by the finished result. Being retired does not prove the score useless: with a true effect of 3 points that would happen about 3 times in 10.

Only calls announced after the model's knowledge cutoff count, since a model may remember what a share did after an older one. That leaves few calls, so "no difference shown" is a likely and honest result. See [ADR 0008](docs/adr/0008-earnings-signals-count-only-after-the-models-cutoff.md).

The page at <http://localhost:8000> leads with one call, never one whose transcript is in doubt while another read one is not, told like a story: a headline by fixed rules, the score, the quotes word for word and the published numbers. The band below the headline is the call itself, drawn from its transcript: tall is long sentences, dark is a long speech, and red is where a new warning is said. Its other pages are Coming calls, Validation and Ask a question; a measured call links to its row in the validation, and the row back to the call.

![The earnings signals page with made-up Companies, scores and quotes](docs/images/earnings-signals.jpg)

It needs `ALPHA_VANTAGE_KEY`, a free [Alpha Vantage](https://www.alphavantage.co/support/#api-key) key for personal use, besides the settings above. One command does the daily work, and `--dry-run` shows what it would do without asking any source or model:

```bash
uv run signals-update                 # the first three steps below in one run; reads at most 15 calls, and their releases
```

It fetches and reads by deadline first: calls that can still be read in time, and those that would still count for the stopping rule. Then come the newest transcript of every measured Company, which its next call is read against, the Companies that are only watched, older quarters, and last the EPS results. It asks again for the transcript of a call with a deadline when 3 hours have passed. Of the Companies expected within 21 days it also reads the newest release, whether or not the call is read, because the page of coming calls shows the outlook it gave for the coming quarter. When there is room it reads the release one quarter before too, to compare the outlook with what came. Up to a third of the 15 readings is kept for them. With what is left it reads the release one quarter before each call that the validation can measure, since the published numbers compare its EPS with that outlook. Each such release counts as one of the 15 and is read once; the output says how many wait for a later run and what they will cost. `--limit` changes the 15. It prints the estimated cost before it reads, and ends with a line for each new call. The steps by themselves, in order:

```bash
uv run signals-ingest-announcements   # earnings releases and their times, from the SEC
```

For a quarter without a release, dated by its 10-Q or 10-K, the line of the Company names the 8-Ks filed near it and why none was taken, so that a missed release is seen.

```bash
uv run signals-ingest-calls           # transcripts and EPS results: at most 25 requests a day
```

```bash
uv run signals-read                   # reads each complete call with Gemini; costs money
```

```bash
uv run signals-validate               # after stock-ingest-prices has stored the shares' prices
```

To be in time, a call has to be ingested and read before 16:00 US Eastern on the Trading Day after its announcement. The first fill of the transcripts takes many daily runs, by hand or by the Airflow DAG, at the free plan's 25 requests a day; each run goes on where the last one stopped, and `uv run signals-catch-up --dry-run` says how many days are left. Transcripts and prices never enter git.

To check the readings by hand, `uv run signals-label export` writes a sheet of 40 calls and their texts into `local/`, which git ignores. It asks whether each call has each kind of signal and whether it is new there, and shows nothing of the model's answers. `uv run signals-label score` locks the finished answers in the database, prints how often you and the model agree on whether a call would be flagged, and stores the counts, without any text, for the page. It also writes `local/quotes.yaml`, where you say whether the model's quotes are right. Run `export` again later to add calls, drawn at random from those read since the last export.

### In an earnings season

The Airflow DAG fetches transcripts and EPS results only. To find the new quarters and read them, run `signals-update` every day, or `signals-catch-up`, which also does prices and validation. Until 26 March 2027, when the last expected call's counting deadline has passed, raise the limit:

```bash
uv run signals-update --limit 40
```

The largest day expected, 25 February 2027, has 23 calls in both groups, estimated from last year's dates, and releases read alone count towards the limit too. The default stays 15, since readings cost money and most days have fewer calls.

Two things decide whether a call can be read In Time:

- **When announcements are looked for.** A call is found only by the first run after its release. So from 4 January there are two runs a day, about 14:00 and 22:00 in Taiwan. The first one is given `ALPHA_VANTAGE_DAILY_REQUESTS=18`, which leaves 7 of the day's 25 requests for the second.
- **How late the source has the transcript.** This is not known yet. The report below shows it for each call as an interval between two looks, never as an exact time. It also gives the figures of the first two criteria below. It only reads what is stored; `--since` changes the first day, 2027-01-01, and `--until` sets a last one.

```bash
uv run python scripts/transcript_delay.py --until 2027-03-20
```

From 5 January until the daily runs end, the reading instructions and the model stay as they are. New ones make every call be read again, and a reading that was on time would then count as too late, for the stopping rule too.

### What counts as success

These six criteria, confirmed on 2026-12-30 ([#103](https://github.com/jojowither/us-stock-research-agent/issues/103)), judge the work, not the signals. They are separate from the stopping rule, never change it, and promise no result.

1. **Complete:** of the Validation Group's calls announced from 1 January to 20 March 2027 whose transcript the source was seen to have before the counting deadline (the last moment a reading counts for the stopping rule), at least 95% were read before it. Every one that was not is listed with its reason. The source may have had others between two looks, which nobody can tell.
2. **Delay known:** the transcript's delay is reported as an interval for every call, with how many transcripts the source was seen to have before the In Time deadline. That is a lower bound, for the same reason.
3. **Correct:** 20 measured calls drawn at random are compared by hand with the SEC release and the transcript: quarter, time and EPS. Every error is fixed or explained.
4. **Checked by a person:** the blind Hand Check of at least 20 calls is finished, and its agreement is published, whatever it is.
5. **Repeatable:** `recompute.py` gives the published result from the [export](#let-somebody-else-check-the-validation) alone.
6. **Honest:** the result is published with its sample size. "No difference shown" and "could not be measured" both count as success.

### Everything by hand

```bash
uv run signals-catch-up --dry-run   # what it would ask for, how long it would wait, what it would cost
uv run signals-catch-up             # without Airflow: prices, new calls, readings, validation
```

It makes the daily backup, then fetches prices, announcements, and transcripts with EPS results, reads what is ready and validates. `--limit` bounds the readings as in `signals-update`. It goes on where the last run stopped, and a step that fails does not stop the others. When Tiingo's hourly limit is reached, it does the other steps and then says how many Companies are left and from when on to run it again, with exit code 1. With `--wait` it stays until every Company has its prices; Ctrl-C ends the wait and loses nothing.

The last line names two dates to run it again by. After the first, a call is no longer In Time; after the second, the stopping rule can never count one. **Follow the second date**: it must not be missed, and it leaves some days between runs. Follow the first too when you want the calls In Time; in an earnings season that means nearly every day. Start at least half an hour before the time named, since a run takes a while.

Both dates allow for the requests a day and the readings a run (`--limit`) that the waiting calls need, with one run a day from then on when the line says "every day". When the readings are what is short, the line names a `--limit`, or a number of runs a day, that should do. A transcript that the source does not have yet at the first request costs another one, which the dates do not allow for.

In an earnings season, run it at least once a week whatever the line says. A call that is not announced yet is expected from a week before its estimated day on, but 2 of 85 past estimates were more than a week late. So while calls are expected, no date is more than 7 days ahead. Companies of which no announcement is stored, or whose last look at the SEC failed, are named as not covered.

The line also says for how many days requests are needed to fetch every transcript that is missing: 25 a day are free, and unused ones are lost. In a month on a paid plan, set `ALPHA_VANTAGE_DAILY_REQUESTS`.

It can run while Airflow does: neither stores anything twice, and the hourly limit counts for both. It needs the settings of `signals-update` and `TIINGO_API_KEY`.

### A wrong transcript is held

The source sometimes has another call under a quarter's name, such as the analysts' follow-up call. A transcript that shows signs of another call, quarter or Company, or that is too short to be the whole call, is kept but never used; the source is asked again, and the page shows the call without a score and says why. A transcript that has not been checked yet is not used either: `uv run signals-update` checks it, and until then the pages and `signals-validate` say so. Every value the sources send for transcripts, announcements and EPS results stays in `earnings.source_history`, also after it was replaced, and so does the EPS source's whole answer each time it differs from the one before.

A ticker can have belonged to another Company, as S did to Sprint. EPS results before a gap of more than 270 days between two reports are neither used nor stored.

### Test the checks of releases on the real ones

Code checks every figure the model copies from an Earnings Release. `uv run signals-replay-releases export` writes the stored answers, and what the checks made of them, to `local/release-checks.yaml`. Compare each entry with the release and write `checked: yes`. After a change of the checks, `uv run signals-replay-releases` runs them again on those answers, without a model, and names each figure that is no longer as on the list (exit code 1), but not its value. Readings made before 2026-12-26 did not keep the model's answer. Theirs is worked out from the figures they kept, so it shows a figure that is lost or changed, not one that was refused or missed.

CI runs the checks on invented texts, and fails when an outcome changed and `CHECKS_VERSION` was not raised. Raising it makes the stored Release Readings outdated: the next `signals-update` reads those releases again, which costs money.

### How old the data is

The page and `signals-update` say when announcements were last looked for, also when nothing was new, and until when share prices are stored. They warn when a Company's announcements were not looked for in the last 24 hours, or its prices end before the last finished Trading Day or lack one since 2026-01-01. A day's prices are due from the midnight after it in New York (12:00 or 13:00 in Taiwan), since the scheduled run stores them during the evening. Until the first run of this version nobody knows when announcements were looked for, so the page warns.

`signals-update` also lists each EPS result and announcement time that its source changed since the run before, with the old and the new value. The Validation Report names the measured calls whose source changed after they were read. Nothing is recalculated for it. One line names the reported EPS figures of the last 100 days that are on another basis than their estimates and, apart from them, those whose basis is not shown.

### No reading is overwritten

Every reading of a call or a release adds a row to `earnings.call_reading_log` or `earnings.release_reading_log`, and the database refuses to change or delete one. The reading that counts is the earliest one by the validated model, under the current instructions and with every text stored by now, so reading a call again never picks a better version. Under a call the page says what the reading was made without, and whether an earlier one was overwritten before the logs existed. See [ADR 0008](docs/adr/0008-earnings-signals-count-only-after-the-models-cutoff.md).

**Update everything together.** A version from before the logs does not see readings made by a newer one: it would show those calls as unread, and pay to read them again. So stop the old containers, rebuild the web page's image and Airflow's images from the same commit, and use the commands of that commit:

```bash
GIT_COMMIT=$(git rev-parse HEAD) docker compose --profile app up -d --build
docker compose --profile airflow up -d --build   # if you use Airflow
```

**To go back to a version from before 2026-12-29**, drop the log of price requests first: `DROP TABLE price_requests`. That version does not know the table, and would leave gaps in the log, by which the next newer version decides what to fetch. No price is lost. A newer one makes the table again, but no longer knows when each whole price history was stored, so the stopping rule's decision waits until they are stored again.

The next run of `signals-update`, `signals-read` or one of the ingestion steps makes the logs and copies the readings of the two old tables, `earnings.readings` and `earnings.release_readings`, with their own times. The old tables stay as they were, and nothing writes to them any more. Drop them only when all of these hold: no older version runs anywhere, each of their rows is in the logs, and a [backup](#back-up-and-restore) made since then holds the logs. A backup from before the logs brings the old tables back, and the next command copies them again.

### Let somebody else check the validation

```bash
uv run signals-export ~/validation-2026-12-26   # a new or empty directory that git does not track
```

It writes the newest Validation Report's measured calls, their Peers' returns, the published numbers behind the baseline and the result as CSV files, with `DESCRIPTION.txt` on every column. `python3 -I recompute.py` in that directory computes the 5-day result and the Increment again from the files alone; it needs only Python 3.9 or newer. There is no transcript, quote or price in it. The returns and the EPS still come from sources for your own use, so ask what their terms allow before you pass the files on.

`SHA256SUMS` holds a hash of each file, and `reading_log.csv` one of each stored reading. By themselves they prove little: whoever holds the database can rewrite rows and hashes together. So keep an earlier export where you cannot change it, for example with somebody else. `python3 -I recompute.py EARLIER_EXPORT` then lists each reading that was changed, deleted, or slipped in with an earlier time since. The database also refuses to change or delete a stored Validation Report, as it does for the readings.

### Daily backup

`signals-update` also makes the daily [backup](#back-up-and-restore) before its other work, when the newest is more than 20 hours old. A failed backup, a missing `BACKUP_DIR` included, is reported and gives exit code 1, and the rest still runs.

## Back up and restore

All data is on one Docker volume, and transcripts, EPS results and readings are slow, costly or impossible to get back. Make a folder outside the repository, set `BACKUP_DIR` to it in `.env`, and run:

```bash
uv run stock-backup        # one file with the whole database and local/; tried out by restoring it
uv run stock-backup list   # date, size and rows of each table
```

It keeps the newest backup of each of the last 14 days and of each of the last 12 months that have one. When a table or a file of `local/` is missing from the new backup, or has become smaller, the backup before it is held for good: it is renamed to end in `.keep.tar`, is never removed by the command, and is named on every run and marked in `list`. It restores like any other. Delete it by hand once you know the loss was right, for example fewer Passages after a new 10-K. A file is named after its database, and only that database's backups are compared and removed. One that cannot be read, or is dated in the future, is reported and left alone. `pg_dump` runs in the Postgres container, so nothing is installed. `.env` and the service account key are not in a backup: keep them in a password manager.

**After a mistake in the data**, restore next to it and look before you switch:

```bash
uv run stock-backup restore stock-20261225T031500Z.tar   # into a new database, stock_restored
# Stop what uses the database first: `docker compose stop api` and Airflow's services.
docker compose exec postgres psql -U stock -d postgres \
  -c 'ALTER DATABASE stock RENAME TO stock_old' -c 'ALTER DATABASE stock_restored RENAME TO stock'
docker compose --profile app up -d                       # and Airflow's services, as you started them
```

A rename fails while anything is connected to that database. If only the second one failed, there is no `stock` now: stop what is connected to `stock_restored` and run the second `ALTER DATABASE` again, or go back with `ALTER DATABASE stock_old RENAME TO stock`.

**After a lost volume**, restore into the empty `stock` before any other command or Airflow makes its tables:

```bash
docker compose up -d
uv run stock-backup list   # choose one whose rows look complete
uv run stock-backup restore stock-20261225T031500Z.tar --database stock
```

A backup from before the decision on the Caution Score does not hold it. The next `signals-validate` makes it again, and it comes out the same as long as the same calls are read, with the same times, and no figure was corrected since. A call whose reading was lost with the backup and is made again counts from its new day, so look for a newer backup, or an old copy of the database, first.

A restore never writes into a database that has tables. If something made them already, restore into `stock_restored` and switch as above. Labels come back in `local-restored/`, never over `local/`; copy over what you need.

**To keep the backups in Google Drive**, so that they survive a broken Mac:

1. Install [Google Drive for desktop](https://support.google.com/drive/answer/10838124) and sign in.
2. Make a folder in My Drive, copy the old backups into it, and set `BACKUP_DIR` to its path.
3. Run `uv run stock-backup`, then look on [drive.google.com](https://drive.google.com) that the files arrived. The command checks the file on your Mac and cannot see whether it was uploaded, so look again now and then.
4. Never share the folder: the files hold prices and transcripts that are for personal use only.

## Evaluate

```bash
uv run stock-eval
```

`stock-eval` asks every question of the golden dataset, `evals/dataset.yaml`, with the instructions in this checkout, and checks each answer's Financial Facts, the Filing Sections it cites, and its Share Prices and Price Changes against the expected ones. It ingests the SEC data snapshot in `evals/snapshot/` into a database of its own (`stock_eval` next to `stock`), embedding each 10-K's Passages on every run, and the made-up Share Prices in `evals/synthetic_prices/`, so it never touches the data you ingested and never calls the SEC or Tiingo. An LLM judge also checks each answer against the answer rules in `evals/judge.txt` (language, Fiscal Year and period end, readable currency, plain "unavailable", every statement about a 10-K supported by a Passage it cites, and the Trading Day of every price); its verdicts are reported but never change the result. The exit code is 0 when every question's Financial Facts, Filing Sections and prices are right, 1 when any is wrong, and 2 when the evaluation could not run.

The Filing Sections check has a known limit: only Item 1A is ingested, so every Passage belongs to the expected Filing Section. It catches an answer that cites nothing or cites another Company's 10-K, not one that cites a poorly chosen Passage; the judge covers whether an answer stays faithful to the Passages it cites.

It needs the model settings and both Langfuse keys: each run is recorded as a Langfuse experiment on the `stock-agent-golden` dataset, and the report's last line links to it. It calls the real model, about 2 to 4 requests per question plus one for the judge: read [the real-model checks](docs/agents/real-model-checks.md) first.

After changing `evals/judge.txt`, run `uv run stock-judge-calibrate`: it runs the judge over `evals/calibration.yaml`, answers labelled pass or fail by hand, and prints the agreement rate and every disagreement.

## Develop

```bash
uv run pre-commit install   # once per clone: blocks commits that contain secrets
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
```

The web page needs [Node.js](https://nodejs.org/) 24 only to work on it; the image builds it by itself. In `web/`:

```bash
npm ci --ignore-scripts
npm run dev         # http://localhost:5173, with the data of a running stock-api
npm run lint && npm run typecheck && npm test
npm run types       # after a change to the API's answers
```

Tests need the Postgres from `docker compose up -d`; they use a separate `stock_test` database, run the backup clients in its container with `docker`, and serve trimmed real SEC responses from `tests/samples/`, so they never call the SEC. Tests never call a real LLM or Langfuse and need no keys: the CLI and API tests replace only the model, talk to the real MCP server process, and capture trace spans in memory. CI runs the same commands on every pull request, plus a gitleaks scan of the full history, and builds the API and Airflow images, starts the first and checks the DAGs. On `main` it also pushes the API image and runs `stock-prompt push`, using the `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` repository secrets.

A pull request that changes the instructions, the agent, the data server, the facts model, prompt handling, the evaluation, `evals/` or `uv.lock` also runs `stock-eval` against the real model (the `eval` job in `.github/workflows/ci.yml`), once the `check` job has passed; it can be started by hand from the Actions tab (the CI workflow), and never runs on a push to `main`. That job runs in the GitHub Environment `eval`, which holds its secrets: `GOOGLE_SERVICE_ACCOUNT_KEY` (the service account's JSON key), and `EVAL_LANGFUSE_PUBLIC_KEY` and `EVAL_LANGFUSE_SECRET_KEY` (a Langfuse key with the Developer permission preset).
