# Ingestion is scheduled by a local Airflow, one task per Company, and Airflow owns the retries

Both Ingestions run on a schedule in Airflow: Share Prices every weekday at 20:00 America/New_York, after the close; Financial Facts and Passages once a week, since a Company files one 10-K a year. Airflow runs only on the developer's machine, in Docker Compose behind the `airflow` profile, so a plain `docker compose up` still starts Postgres alone. The free cloud plans the project deploys to cannot host it.

Each Company is its own task, mapped at run time over the Companies, running the same per-Company Ingestion the `stock-ingest` and `stock-ingest-prices` commands run. The package lives in a virtual environment of its own inside the Airflow image, since its locked dependencies differ from the versions Airflow pins; a task runs the package's `stock-ingest-task` command there, which exits 75 (`EX_TEMPFAIL`) for a failure that may pass. A failure that passes (HTTP 429, 5xx, no connection) is retried by Airflow with exponential backoff. A failure that cannot pass by waiting (401, 404, a Company that was never ingested) fails its task at once, without retries. The Ingestion code itself never retries.

One exception (2026-12-24): earnings call transcripts and EPS results are one task a day for all Companies, at 21:00 America/New_York. Alpha Vantage's free plan allows 25 requests a day in all, so a task per Company would only compete for them; the step itself picks the most useful missing items, stores each at once, and counts the day's requests across runs and retries, so a retry goes on where the last attempt stopped.

Airflow pools cap how many Companies call each source at once: one at a time for the SEC, whose 10 requests per second limit the Ingestion code paces within a single process only, and four for Tiingo.

Share Prices wait longer between attempts (2026-12-24): 65 minutes, without backoff, up to three times. Tiingo's free plan allows 50 requests an hour and there are now about 98 stored Companies, so the first round stores 50 of them and Tiingo refuses the others at once; those try again when the hour has passed. All are done about an hour after the start, and four rounds suffice for 200 Companies. The price is that a passing fault at Tiingo also waits an hour, which a daily close can bear. The `stock-ingest-prices` command stops at the first refusal instead, and starts its next run with the Companies that still lack an opening price and volume, then those whose prices are oldest.

## Considered Options

- **Retry inside the HTTP client, honouring `Retry-After`.** Waits exactly as long as the source asks, but stacks a second layer of retries under Airflow's, and a task that sleeps in a retry loop holds its worker. Rejected: at Tiingo's 50 requests an hour a task would sleep for most of an hour, and the SEC rarely answers 429 when paced.
- **One task per command.** Simplest, but one Company's 429 reruns every Company, repeating SEC requests and spending Tiingo quota.
- **Run the existing CLI commands from a BashOperator.** No refactoring, but their exit codes cannot tell a 429 from a 404; `stock-ingest-task` adds the exit code that can.
- **Install the package into Airflow's own environment and call it from the task.** Rejected: its locked OpenTelemetry and protobuf versions differ from Airflow's pins, and `pip check` refuses the mix. Installing it under Airflow's constraints instead would run versions the tests never ran.
- **Catch up missed runs.** Off: each run copies the latest state, not one day's data, so a missed run is made good by the next one.

## Consequences

- Data stays fresh only while the developer's Airflow is running; a stopped Airflow misses its runs, and the next run catches up in full.
- Airflow is not a dependency of the Python package: the DAGs stay thin and live outside it, the per-Company functions and the sorting of failures are tested with pytest, and CI checks that the DAGs load inside the Airflow image.
- How the deployed database receives data is left to the deployment slice.
