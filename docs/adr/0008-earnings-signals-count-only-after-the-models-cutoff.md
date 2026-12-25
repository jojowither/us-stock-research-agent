# Earnings signals live in a package of their own, and count only on calls after the model's cutoff

`earnings_signals` reads Earnings Calls and measures whether its Call Signals help avoid shares that lag their peers. It sits next to `stock_agent` in this repository, in a Postgres schema of its own (`earnings`), and imports `stock_agent` for Companies, Share Prices and settings. `stock_agent` imports it in two places only: the API serves its results, and `stock-ingest-task` runs its Ingestion for Airflow.

A model may already know what a share did after a call it saw in training, so a backtest on old calls measures memory, not reading. The signals are therefore made by one named model, Gemini 3.8 Flash (knowledge cutoff March 2026), and validated only on Earnings Releases announced from 2026-04-01. Earlier calls serve only as the previous call.

The model never sees a price or gives a score. A fixed formula turns its signals into a Caution Score; the weights and threshold were set on 2026-12-24, before any result was seen.

Entry is at the close of the first Trading Day after the announcement's date in US Eastern time. The transcripts carry no time of day, so the day after is the first close that certainly follows both the release and nearly every call.

The model was changed twice on 2026-12-24, before any validation was computed: from Gemini 3.6 Flash to Gemini Helium, then to Gemini 3.8 Flash, because the project's account may not use Helium and Google Cloud retires 3.6 Flash on 2027-01-28. All three have the same published cutoff. By then only the readings of five calls had been seen, without any prices; 3.6 and 3.8 Flash had found the same signals in them.

The reading instructions changed on 2026-12-24 (#76), after a first validation of 8 calls had been seen, and because of it: a guidance cut now names what was lowered and quotes the Earlier Outlook. Both are for the reader and never decide whether a signal counts. The definitions of the signals and of New in the Call did not change, and the nine calls read before are read again to check that their signals stay the same.

A Call Reading made after the entry day's close could not have been acted on. The Validation Report therefore says which calls were In Time, and reports them apart; reading a call again later makes it a backtest. The Trading Cost formula was fixed on 2026-12-24 too, before it was computed on any call.

Three Checks were added on 2026-12-25 (#78), again because of what those 8 calls showed: a baseline that looks at the reaction alone, the Peers' mean without Peers that announce in the same days, and an adjustment for Beta. All 8 are backtests, and some of the adjusted figures had been seen before the definitions were fixed. The Checks stand beside the main result, which did not change, and are an honest test only on calls announced after that date.

A second, separate reading was decided on 2026-12-25 (#84): the Release Reading, made from the Earnings Release alone. It holds the outlook for the next quarter and the year, the revenue just reported, and the Company's own diluted EPS, GAAP and non-GAAP. It has instructions, a hash and a table of its own, so the reading instructions, the weights, the threshold and every stored Call Reading stay as they are. It never sees a price and never changes a signal or the Caution Score. Code refuses a figure whose quote is not in the release or does not give it, and the figure then counts as not known, which is told from a release that does not give it. Which period and basis a figure has, and whether it is the whole Company's, is the model's word unless the text near it says otherwise; so is an answer that the release gives none. A Release Reading counts only for the release it was made from: a corrected one is filed under another number.

Two more Checks were fixed on 2026-12-25 (#84), before any Release Reading was made:

- **New-period outlook.** When the release compares no outlook, the baseline's outlook condition is met if the midpoint for the next quarter's revenue is below the revenue just reported. A release without any outlook does not meet it, nor does a first outlook that gives no revenue for the next quarter. The difference includes the season, which the Check cannot tell from a weaker outlook.
- **EPS from the release.** The baseline's EPS condition uses the release's non-GAAP figure, or the GAAP one when there is none, against the same estimate. The estimate counts even when its source has no reported EPS; without an estimate the condition is not met.

Both were chosen after the first 11 calls had been seen, and because of them: releases with a first outlook for a new period had counted as having none, and the source's EPS was often not the Company's own. Only calls announced after that date are an honest test of them. They follow the same minimum sample as the other Checks and never replace the main result, which did not change. A Check in which no call used what it changes has tested nothing, and is not compared with the main result. A call is left out of a Check alone when a figure it needs is not known: there is no usable Release Reading, the figure was refused, or it cannot be worked out.

The entry day of a New Call is found in a list of NYSE holidays, since its price is not stored yet. The validation still takes its Trading Days from the stored prices.

## Considered Options

- **A repository of its own.** A clearer story for each product, but Share Price Ingestion, the database, Airflow, tracing and CI would be rebuilt or copied.
- **A large public transcript dataset.** Thousands of calls, but all from before the cutoff, and its right to the text is unclear.
- **Hiding names and numbers from the model.** Lets old calls be used, but published work finds it loses more information than the bias it removes.
- **Entry at the announcement day's close.** Closer to what a fast trader gets, but for a release after the close that price came before the news.
- **Asking for the release's figures in the Call Reading.** One request instead of two, but new instructions would make every stored reading outdated, and the readings made again would be backtests.
- **Replacing the source's EPS with the Company's own.** Closer to the release, but only the source's figure is on the same basis as its estimate, if at all.
- **Letting the model score the call.** Simpler, but an error could not be traced to a reading, a weight or the market.

## Consequences

- About three quarters of calls can be measured, some 150 in two industries. The result is an early indication, and grows by one quarter at a time.
- Changing the model, the weights or the threshold after seeing a result needs calls announced later than the change to be an honest test.
- Adding the Companies makes the agent treat them as ingested: asked for their Revenue, it says that data is missing, not that the Company was never ingested. Scheduled price Ingestion covers them too.
- Alpha Vantage's free plan is for personal, non-commercial use, 25 requests a day. As with Share Prices (ADR 0006), no transcript enters git, a log kept in git, an issue or a pull request.
