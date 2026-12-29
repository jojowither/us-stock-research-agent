# Ingestion is scheduled by a local Airflow, one task per Company, and Airflow owns the retries

Both Ingestions run on a schedule in Airflow: Share Prices every weekday at 20:00 America/New_York, after the close; Financial Facts and Passages once a week, since a Company files one 10-K a year. Airflow runs only on the developer's machine, in Docker Compose behind the `airflow` profile, so a plain `docker compose up` still starts Postgres alone. The free cloud plans the project deploys to cannot host it.

Each Company is its own task, mapped at run time over the Companies, running the same per-Company Ingestion the `stock-ingest` and `stock-ingest-prices` commands run. The package lives in a virtual environment of its own inside the Airflow image, since its locked dependencies differ from the versions Airflow pins; a task runs the package's `stock-ingest-task` command there, which exits 75 (`EX_TEMPFAIL`) for a failure that may pass. A failure that passes (HTTP 429, 5xx, no connection) is retried by Airflow with exponential backoff. A failure that cannot pass by waiting (401, 404, a Company that was never ingested) fails its task at once, without retries. The Ingestion code itself never retries.

One exception (2026-12-24): earnings call transcripts and EPS results are one task a day for all Companies, at 21:00 America/New_York. Alpha Vantage's free plan allows 25 requests a day in all, so a task per Company would only compete for them; the step itself picks the most useful missing items, stores each at once, and counts the day's requests across runs and retries, so a retry goes on where the last attempt stopped.

Airflow pools cap how many Companies call each source at once: one at a time for the SEC, whose 10 requests per second limit the Ingestion code paces within a single process only, and four for Tiingo.

Share Prices wait longer between attempts (2026-12-24): 65 minutes, without backoff, up to five times (three until 2026-12-29). Tiingo's free plan allows 50 requests an hour and there are now about 98 stored Companies, so the first round stores 50 of them and Tiingo refuses the others at once; those try again when the hour has passed. All are done about an hour after the start. 200 Companies take four rounds; the other two are for second requests, as after a dividend, and for a `signals-catch-up` that uses the same hours. The price is that a passing fault at Tiingo also waits an hour, which a daily close can bear. The `stock-ingest-prices` command stops at the first refusal instead, and starts its next run with the Companies that still lack an opening price and volume, then those whose prices are oldest.

## Only the new days (2026-12-29)

A run used to download every Company's whole history, about 1.2 MB each: 119 MB for 98 Companies, some 2.5 GB in a month of Trading Days, where Tiingo's free plan allows 1 GB. Now a Company with stored prices is asked for its last 15 stored Trading Days and what came after. A split or a dividend restates the Adjusted Close of every earlier day, so it shows in those 15:

- When all of them agree with the stored ones, the new days are added. Adjusted figures may differ by a ten-millionth, as the source rounds them. A volume of the newest stored day that the source has corrected since is taken over: it is counted for hours after the close and says nothing about older days.
- Otherwise the whole history is asked for and replaces the stored one, by the same guards as before (lost days, closed days, doubtful prices).
- The whole history also comes again every 84 days, so within 90 with a weekend between, on days that follow from the Company's CIK: about three Companies a Trading Day with 200, however many were stored at once. Until then, a correction older than 15 Trading Days goes unseen. While a Trading Day since 2026 is missing or doubtful, the whole history is asked for weekly.
- `stock-ingest-prices TICKER` always asks for the whole history.

That is about 3 MB a run for 98 Companies and 6 MB for 200. Each request is logged in `price_requests` with its bytes, unpacked, so at least what Tiingo counts. The table belongs to the database, not to a process, since the limits belong to the account.

## Everything by hand (2026-12-29)

The developer will not keep Airflow running, so `signals-catch-up` does in one command what the scheduled price and transcript runs do and what follows them: backup, prices, announcements, transcripts, readings, validation. Financial Facts and Passages keep `stock-ingest`. Airflow stays as a choice, and both may run at once:

- A Company's prices are compared and stored under a lock on that Company, so two runs add a day once, and none adds a day to a history the other has just restated.
- Transcripts are fetched by one process at a time; the other waits, and then plans with what is stored.
- Only one run reads calls at a time, since both would pay; the second one leaves that step out.
- Tiingo decides when the hour is full. The log of all requests only tells how long to wait.

It ends with the time to run it again, once for In Time and once for the Stopping Rule. A deadline alone is too late: up to 17 calls a day can wait for 25 requests a day and 15 readings a run. So the command plays through one run a day, in the order of work that the transcripts and readings really have, and names the last start that loses no more calls than starting now:

- A coming call is taken to come as early as it can: a week before its estimated day, but not before the last look at the SEC that worked, and at most 22 on a day, the busiest day so far scaled to 190 Companies. For the Stopping Rule's date it goes before every announced one, since a New Call comes first whenever it comes.
- EPS results do not count, as they are asked for after all of these.
- While calls are expected, no date is more than 7 days ahead: 2 of 85 past estimates were more than a week late.

In 300 invented seasons of 150 calls, following the Stopping Rule's bare deadline until half an hour before it lost calls in 95 of them, up to 19; following the date named now lost none.

## Considered Options

- **Retry inside the HTTP client, honouring `Retry-After`.** Waits exactly as long as the source asks, but stacks a second layer of retries under Airflow's, and a task that sleeps in a retry loop holds its worker. Rejected: at Tiingo's 50 requests an hour a task would sleep for most of an hour, and the SEC rarely answers 429 when paced.
- **One task per command.** Simplest, but one Company's 429 reruns every Company, repeating SEC requests and spending Tiingo quota.
- **Run the existing CLI commands from a BashOperator.** No refactoring, but their exit codes cannot tell a 429 from a 404; `stock-ingest-task` adds the exit code that can.
- **Install the package into Airflow's own environment and call it from the task.** Rejected: its locked OpenTelemetry and protobuf versions differ from Airflow's pins, and `pip check` refuses the mix. Installing it under Airflow's constraints instead would run versions the tests never ran.
- **Catch up missed runs.** Off: each run copies the latest state, not one day's data, so a missed run is made good by the next one.

## Consequences

- Data stays fresh only while the developer's Airflow is running or `signals-catch-up` is run by hand; after a pause, the next run catches up in full.
- Airflow is not a dependency of the Python package: the DAGs stay thin and live outside it, the per-Company functions and the sorting of failures are tested with pytest, and CI checks that the DAGs load inside the Airflow image.
- How the deployed database receives data is left to the deployment slice.
