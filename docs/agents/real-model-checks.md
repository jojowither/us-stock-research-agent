# Real-model checks

Tests never call a real LLM. Run `stock-agent` against a real model only for a slice's manual check, and spend requests as if each one costs money: on the AI Studio free tier it does in quota, with a service account it does in someone's bill.

## Credentials

- **Service account (preferred):** `STOCK_AGENT_MODEL=google-cloud:<model>` and `GOOGLE_APPLICATION_CREDENTIALS=<path>`. The key file lives outside the repository; never read or print its contents.
- **API key:** `GOOGLE_API_KEY` in `.env` with a `google:<model>`. The free tier allows 5 requests per minute and 20 per day per model, and failed requests appear to count.

One question costs 2 to 4 model requests: a tool call, the answer, and a retry for each unavailable lookup or rejected answer. A `search_filings` call adds one embedding request for the query.

`stock-ingest` costs embedding requests too: one per new Passage, five at a time, 10 to 100 per Company on a first run (469 for the ten default Companies) and none for a Passage already stored. `stock-eval` embeds the whole snapshot (about 285 Passages) in its own database on every run. With an API key on the free tier, ingest one Company at a time; the service account measured no 429 at 20 requests at a time.

`stock-ingest-prices` costs no model requests: one Tiingo request per Company, against the free plan's 50 an hour and 1,000 a day. Tiingo's licence is personal use only (ADR 0006): its prices may appear in a run log under `.learning/` (git-ignored), never in a commit, a PR or an issue.

## Running

- Ask each question once. With an API key, ask at least 20 seconds apart to stay inside the free tier's 5 requests a minute; with the service account, `stock-eval` and `stock-judge-calibrate` ask one after another without a gap. A 503 or 429 is a result to report, not a reason to loop: stop and tell the developer.
- Set `PYDANTIC_AI_NO_BANNER=1` to keep the output readable.

## Langfuse

- With `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set, each run sends one trace; a trace costs no model requests, only Langfuse units (about 5 per run, 50k a month on the free plan).
- After a run, wait about 30 seconds, then open the trace in Langfuse with the developer. Check: one trace named `stock-agent`, the question as input and the answer as output; each `chat` observation shown as a generation with tokens and linked to the `stock-agent-instructions` prompt version; the `get_financial_fact` call with its arguments and result.
- A trace marked `prompt_fallback` used the repository's instructions, and the run said so on stderr: either no production prompt exists yet (run `uv run stock-prompt push`) or the fetch failed.

## Recording

Save each slice's real-model run to `.learning/runs/slice-NN-real-model.txt` (git-ignored): the date, the model, each question with its full output, and the Langfuse trace URL. The PR's Evidence quotes from that file.

## Standard questions

The standard questions and their expected answers are the golden dataset, `evals/dataset.yaml`; `uv run stock-eval` asks all of them and checks the answers. Its expected values come from the SEC data snapshot in `evals/snapshot`, so they hold for `stock-eval`'s own database, and for a database `uv run stock-ingest` filled only while the SEC has no newer 10-K than the snapshot.

To ask one question by hand, pick it from the dataset and run `stock-agent` with it. The question about Costco expects the answer to say COST has not been ingested, list no other Companies and show no Sources.

Add a question to the dataset when a slice adds data or behaviour worth checking with a real model.

## Judge calibration

The LLM judge in `stock-eval` is only as useful as its agreement with a person. `evals/calibration.yaml` holds answers the developer labelled pass or fail: real answers to the standard questions and deliberately broken copies. After changing `evals/judge.txt`, run `uv run stock-judge-calibrate` (one model request per answer) and read every disagreement before trusting the judge's new scores.

CI runs `stock-eval` on pull requests that change what the answers depend on (see the README's Develop section); a pull request that only touches other files spends nothing. It waits for the `check` job, so a pull request that fails its tests spends nothing either. Start it by hand from the Actions tab (the CI workflow) when a check is needed without such a change.

To refresh the real answers, run `uv run stock-eval --save-answers <file>`: it writes each answer unlabelled; copy the ones worth keeping into the set and label them.
