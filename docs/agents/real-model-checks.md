# Real-model checks

Tests never call a real LLM. Run `stock-agent` against a real model only for a slice's manual check, and spend requests as if each one costs money: on the AI Studio free tier it does in quota, with a service account it does in someone's bill.

## Credentials

- **Service account (preferred):** `STOCK_AGENT_MODEL=google-cloud:<model>` and `GOOGLE_APPLICATION_CREDENTIALS=<path>`. The key file lives outside the repository; never read or print its contents.
- **API key:** `GOOGLE_API_KEY` in `.env` with a `google:<model>`. The free tier allows 5 requests per minute and 20 per day per model, and failed requests appear to count.

One question costs 2 to 4 model requests: a tool call, the answer, and a retry for each unavailable lookup or rejected answer.

## Running

- Ask each question once, at least 20 seconds apart. A 503 or 429 is a result to report, not a reason to loop: stop and tell the developer.
- Set `PYDANTIC_AI_NO_BANNER=1` to keep the output readable.

## Langfuse

- With `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` set, each run sends one trace; a trace costs no model requests, only Langfuse units (about 5 per run, 50k a month on the free plan).
- After a run, wait about 30 seconds, then open the trace in Langfuse with the developer. Check: one trace named `stock-agent`, the question as input and the answer as output; each `chat` observation shown as a generation with tokens and linked to the `stock-agent-instructions` prompt version; the `get_financial_fact` call with its arguments and result.
- A trace marked `prompt_fallback` used the repository's instructions, and the run said so on stderr: either no production prompt exists yet (run `uv run stock-prompt push`) or the fetch failed.

## Recording

Save each slice's real-model run to `.learning/runs/slice-NN-real-model.txt` (git-ignored): the date, the model, each question with its full output, and the Langfuse trace URL. The PR's Evidence quotes from that file.

## Standard questions

Run `uv run stock-ingest` first: the expected values come from the default list.

| Question | Expected |
|---|---|
| What was Apple's latest revenue? | FY2026, period ended 2026-09-26, 478,834,000,000 USD, 10-K filed 2026-11-03 |
| 微軟去年的淨利是多少？ | Answer in Chinese: FY2026, period ended 2026-06-30, 133,749,000,000 USD |
| What was Tesla's revenue in 2025? | FY2025, period ended 2025-12-31, 94,827,000,000 USD, 10-K filed 2026-01-29 |
| 特斯拉去年營收多少？ | Same, in Chinese |
| NVDA 去年營收多少？ | FY2026 (January year end), period ended 2026-01-25, 215,938,000,000 USD, 10-K filed 2026-02-25 |
| Walmart FY2025 淨利？ | WMT FY2025, period ended 2025-01-31, 19,436,000,000 USD, 10-K filed 2025-03-14 |
| JPM 營收多少？ | FY2025, period ended 2025-12-31, 182,447,000,000 USD (total net revenue), 10-K filed 2026-02-13 |
| Costco 去年營收？ | Says COST has not been ingested, lists no other Companies, no Sources |

Add a row when a slice adds data or behaviour worth checking with a real model.
