# Earnings signals live in a package of their own, and count only on calls after the model's cutoff

`earnings_signals` reads Earnings Calls and measures whether its Call Signals help avoid shares that lag their peers. It sits next to `stock_agent` in this repository, in a Postgres schema of its own (`earnings`), and imports `stock_agent` for Companies, Share Prices and settings. `stock_agent` imports it in two places only: the API serves its results, and `stock-ingest-task` runs its Ingestion for Airflow.

A model may already know what a share did after a call it saw in training, so a backtest on old calls measures memory, not reading. The signals are therefore made by one named model, Gemini 3.8 Flash (knowledge cutoff March 2026), and validated only on Earnings Releases announced from 2026-04-01. Earlier calls serve only as the previous call.

The model never sees a price or gives a score. A fixed formula turns its signals into a Caution Score; the weights and threshold were set on 2026-12-24, before any result was seen.

Entry is at the close of the first Trading Day after the announcement's date in US Eastern time. The transcripts carry no time of day, so the day after is the first close that certainly follows both the release and nearly every call.

The model was changed twice on 2026-12-24, before any validation was computed: from Gemini 3.6 Flash to Gemini Helium, then to Gemini 3.8 Flash, because the project's account may not use Helium and Google Cloud retires 3.6 Flash on 2027-01-28. All three have the same published cutoff. By then only the readings of five calls had been seen, without any prices; 3.6 and 3.8 Flash had found the same signals in them.

The reading instructions changed on 2026-12-24 (#76), after a first validation of 8 calls had been seen, and because of it: a guidance cut now names what was lowered and quotes the Earlier Outlook. Both are for the reader and never decide whether a signal counts. The definitions of the signals and of New in the Call did not change, and the nine calls read before are read again to check that their signals stay the same.

A Call Reading made after the entry day's close could not have been acted on. The Validation Report therefore says which calls were In Time, and reports them apart; reading a call again later makes it a backtest. The Trading Cost formula was fixed on 2026-12-24 too, before it was computed on any call.

Three Checks were added on 2026-12-25 (#78), again because of what those 8 calls showed: a baseline that looks at the reaction alone, the Peers' mean without Peers that announce in the same days, and an adjustment for Beta. All 8 are backtests, and some of the adjusted figures had been seen before the definitions were fixed. The Checks stand beside the main result, which did not change, and are an honest test only on calls announced after that date.

The entry day of a New Call is found in a list of NYSE holidays, since its price is not stored yet. The validation still takes its Trading Days from the stored prices.

## Considered Options

- **A repository of its own.** A clearer story for each product, but Share Price Ingestion, the database, Airflow, tracing and CI would be rebuilt or copied.
- **A large public transcript dataset.** Thousands of calls, but all from before the cutoff, and its right to the text is unclear.
- **Hiding names and numbers from the model.** Lets old calls be used, but published work finds it loses more information than the bias it removes.
- **Entry at the announcement day's close.** Closer to what a fast trader gets, but for a release after the close that price came before the news.
- **Letting the model score the call.** Simpler, but an error could not be traced to a reading, a weight or the market.

## Consequences

- About three quarters of calls can be measured, some 150 in two industries. The result is an early indication, and grows by one quarter at a time.
- Changing the model, the weights or the threshold after seeing a result needs calls announced later than the change to be an honest test.
- Adding the Companies makes the agent treat them as ingested: asked for their Revenue, it says that data is missing, not that the Company was never ingested. Scheduled price Ingestion covers them too.
- Alpha Vantage's free plan is for personal, non-commercial use, 25 requests a day. As with Share Prices (ADR 0006), no transcript enters git, a log kept in git, an issue or a pull request.
