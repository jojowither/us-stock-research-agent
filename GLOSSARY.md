# US Stock Research Agent

An agent that answers research questions about US-listed companies from their SEC filings, prices and news.

## Companies and periods

**Company**:
A US-listed issuer that files with the SEC, referred to by its ticker (e.g. AAPL).
_Avoid_: Stock, symbol, issuer

**CIK**:
The SEC's permanent identifier for a Company (Central Index Key). A Company's ticker can change (FB became META); its CIK never does.
_Avoid_: SEC ID, company ID

**Fiscal Year**:
The company's own reporting year, named as the company names it in its 10-K (Apple's FY2024 ended 2024-09-28). Never a calendar year unless the company's fiscal year happens to end in December.
_Avoid_: Year, calendar year, FY field

**Period End**:
The last day of the period a reported number covers. The reliable identifier for a period, since a filing's own year can differ from the period it reports.
_Avoid_: Filing date, report date

## Financial data

**Filing**:
A document a company submits to the SEC, such as a 10-K annual report.
_Avoid_: Report, statement, document

**Filing Section**:
One Item of a 10-K, such as Item 1A Risk Factors, named by its Filing and Item number.
_Avoid_: Item (on its own), part, chapter

**Passage**:
A few consecutive paragraphs of one Filing Section, the unit the agent searches and cites when an answer rests on a Filing's text rather than its numbers.
_Avoid_: Chunk, snippet, excerpt, document

**Financial Fact**:
One reported value of a Financial Metric for a Company and Fiscal Year, together with its Period End and the Filing it came from: the 10-K that first reported that period, even if a later Filing repeats or restates it.
_Avoid_: Data point, record, row, number

**Financial Metric**:
A named measure a company reports for a period, such as Revenue or Net Income.
_Avoid_: Number, figure, KPI, field

**Revenue**:
The company's total revenue for a period, the first line of its income statement (Walmart's includes membership income; Berkshire Hathaway's includes insurance premiums).
_Avoid_: Sales, turnover, top line

**Net Income**:
Profit attributable to the company's shareholders for a period, after all expenses and taxes.
_Avoid_: Profit, earnings, bottom line

## Prices

**Trading Day**:
A day the US stock exchanges are open. A Share Price exists only for a Trading Day.
_Avoid_: Business day, market day

**Share Price**:
A Company's closing price on one trading day, as the share actually traded that day, before any later split or dividend restates it.
_Avoid_: Stock price, quote, price (on its own)

**Adjusted Close**:
A Company's closing price on one trading day, restated for every later split and dividend so that prices across a period compare directly. Used for a price change over a period, never quoted as what a share cost that day.
_Avoid_: Adjusted price, total-return price

**Price Change**:
The percentage change in a Company's Adjusted Close from one Trading Day to a later one, so it counts dividends as reinvested as well as the change in Share Price.
_Avoid_: Return, performance, gain

**Doubtful Price**:
A stored Adjusted Close that moves otherwise than the Share Price by a tenth or more, or by half or more and nearly all the way back the next day, or that was not restated for a split its source names. Prices alone decide it. A return that needs one is not known, and a Peer's is left out of the mean.
_Avoid_: Wrong price, outlier

## Ingestion

**Ingestion**:
Copying a Company's data (Financial Facts, Passages, Share Prices) from an outside source into the project's own store, ahead of any question.
_Avoid_: Sync, import, load, crawl

## Earnings signals

**Earnings Release**:
The press release in which a Company publishes a quarter's results, attached to an 8-K Filing. It counts under another Item than 2.02, or in an amendment (8-K/A), only when no 8-K under Item 2.02 holds it. The statements of a Company that was bought are none.
_Avoid_: Earnings report, announcement text, press release (on its own)

**Earnings Call**:
The call on which a Company's management discusses a quarter's results and answers analysts, named by the Company and its fiscal quarter.
_Avoid_: Conference call, webcast, meeting

**Fiscal Quarter**:
One quarter of a Fiscal Year, named as the Company names it (NVIDIA's quarter ended 2026-10-25 is 2027Q3).
_Avoid_: Calendar quarter, quarter (on its own)

**Call Signal**:
One kind of warning management gives on an Earnings Call, with the exact words that show it: guidance cut, cautious tone, customer delay, milestone delay or funding pressure. A guidance cut is an explicit lowering of the Company's own outlook; wording that is only more careful is a cautious tone.
_Avoid_: Sentiment, red flag, trading signal

**New in the Call**:
Said of a Call Signal that neither the Earnings Release nor the previous Earnings Call contains. A lowered outlook whose figures the release gives is not, even when the release does not call it lowered.
_Avoid_: Surprise, change

**Held Transcript**:
A stored transcript that is not the whole Earnings Call it was sent for: another call, or only a part. It is recognised by texts alone and kept with the reason, but counts as not there: it is never read, compared with or measured, and no score rests on it.
_Avoid_: Wrong, deleted, rejected, invalid transcript

**Transcript Delay**:
How long after the SEC accepted an Earnings Release the outside source had a usable transcript of its call. It is only known as an interval, between the last look without one and the first look that found it; a call found on the first look has only an upper bound, and one not found yet only a lower one. A look is a request the source answered. A Held Transcript is not usable.
_Avoid_: Latency, waiting time, exact hours

**Call Reading**:
Every Call Signal a model found in one Earnings Call. It holds no price and no opinion on the share. A call read again has several, and none is ever changed or removed.
_Avoid_: Analysis, summary, rating

**Reading That Counts**:
The one Call Reading or Release Reading of a call that is shown and measured: the earliest made by the validated model, under the current instructions, from the release stored now and with every text stored now. A later one takes its place only when a text it was made without is stored since, its release is replaced, or a transcript it was made from is a Held Transcript. While a text stays missing, a reading made without it counts, and what was missing is named.
_Avoid_: Latest reading, current reading, final reading

**Release Reading**:
The outlook, the revenue and the EPS that a model found in one Earnings Release alone, each with the exact words that give it. A figure whose words are not in the release is not known. What a figure stands for is the model's word unless the text contradicts it. It never changes a Call Signal or the Caution Score.
_Avoid_: Call Reading (that is of the call), guidance, summary

**New-Period Outlook**:
The first outlook a Company gives for a period, which has no earlier one to be compared with. It is neither raised, maintained nor lowered, and is not the same as a release without any outlook.
_Avoid_: No outlook, initial guidance, forecast

**Outlook Result**:
What a Company reported for a Fiscal Quarter against the outlook it gave one quarter before: above, within or below its range, each figure on its own basis, and EPS only when the shares were not split in between. It comes from two Release Readings and never enters the Caution Score. An EPS below its range is one of the three warnings of the Published Numbers.
_Avoid_: Beat, miss, surprise (those are against analysts' estimates)

**Published Numbers**:
The baseline the Call Signals must improve on. It avoids a call when two of three warn: the Company's own EPS is below the low end of the outlook it gave one quarter before, the release lowers an outlook, or the share did worse than its Peers right after the announcement. A figure that is not known does not warn. In the code and the API, `published` holds more: every number around a call that anyone can look up, and its `eps` is the EPS Pair, which this baseline no longer uses.
_Avoid_: Fundamentals, consensus miss

**EPS Condition**:
The first of the three warnings of the Published Numbers: the Company's own EPS is below the low end of the outlook it gave one quarter before, both from its own releases and on one basis. When the two cannot be compared it is not known, with a reason, and does not warn.
_Avoid_: EPS miss, earnings surprise

**EPS Pair**:
The reported EPS and the analysts' estimate that the outside source gives for one quarter, without saying on which basis each is.
_Avoid_: Surprise, beat, miss

**EPS Pair Basis**:
Whether the reported EPS and its estimate are shown, by the Company's own releases of the quarter and the one before, to be on its non-GAAP basis: same, different (one is, the other is not) or not shown. Only with same can the EPS be called above or below the estimate.
_Avoid_: Uncertain, wrong EPS

**Caution Score**:
The fixed sum of weights of a Call Reading's signals that are New in the Call. A Company is Flagged when it reaches the threshold.
_Avoid_: Sentiment score, rating, recommendation

**Hand Check**:
A person's own answers to the questions of a Call Reading, given and locked before the model's signals are shown, and compared with them. What counts is whether both lead to the same flag.
_Avoid_: Calibration (that is of the Judge), label, second opinion

**Validation Group**:
The Companies whose calls measure whether Call Signals help: 50 for calls announced before 2027-01-01, 150 from then on. The others, the **Watch Group**, are shown without that claim.
_Avoid_: Portfolio, universe, watchlist (for both)

**Peer**:
Another Company of the same industry in the same group, as the group was on the day of the announcement. A Company that is delisted stays one until its last Trading Day.
_Avoid_: Competitor, comparable

**Peer-Relative Return**:
A Company's Price Change minus the average Price Change of its Peers over the same Trading Days.
_Avoid_: Alpha, excess return, outperformance

**In Time**:
Said of an Earnings Call whose Call Reading was stored before the close at which the validation enters. A call that is not In Time is a backtest: nobody could have acted on its signals then.
_Avoid_: Live, out of sample, real-time

**New Call**:
An Earnings Call whose reading would still be In Time if it were stored now. Its deadline is the close at which the validation enters.
_Avoid_: Recent call, latest call, last night's call

**Coming Call**:
An Earnings Call that is not announced yet, listed by a day estimated from the same quarter's announcement a year ago. The day is usually right within a week, and is never an announced date.
_Avoid_: Scheduled call, upcoming earnings date, New Call (that one is announced)

**Expectation**:
What the developer wrote down of a Coming Call before its announcement: the results against the Company's own outlook, the tone of the new one, and how sure they are. A changed mind adds another; the last one before the results may have been out counts, and a later one is late.
_Avoid_: Prediction, forecast, bet, estimate (that is the analysts')

**Beta**:
How much a share moved, on average, when its Peers moved by one percent, measured before the announcement.
_Avoid_: Correlation, market beta, sensitivity

**Check**:
The Validation Report's main question asked again with one thing changed: a stricter baseline, or another way to compare with the Peers. It stands beside the main result and never replaces it.
_Avoid_: Robustness test, scenario, variant

**Newly Avoided Call**:
A call that the published numbers alone would have kept and that is Flagged.
_Avoid_: Extra call, new signal

**Overlap**:
The calls that the published numbers avoid and that are Flagged as well. They say nothing about what the signals add.
_Avoid_: Agreement, confirmation

**Increment**:
The Check of what the signals add: among the calls the published numbers keep, the mean Peer-Relative Return of those not Flagged minus that of the Flagged ones. Above zero, the signals found laggards the numbers had missed. When every Flagged call is Overlap there is none to measure, which is not an Increment of 0.
_Avoid_: Improvement (the main result: the change of the whole spread), alpha, uplift

**Stopping Rule**:
When the validation judges the Caution Score, once, and when it gives up; fixed before the calls that decide it.
_Avoid_: Target, milestone, review

**Earlier Outlook**:
The outlook the Company gave before a guidance cut, quoted from the previous Earnings Call or the Earnings Release for the reader to compare. It never decides whether the signal counts.
_Avoid_: Old guidance, consensus, estimate

**Opening Gap**:
The move from the last close before an Earnings Release to the next open, which nobody trading after the news could get. A release that came while the market was open has none.
_Avoid_: Overnight return, jump, slippage

**Trading Cost**:
The estimated cost, in percent, of buying and later selling one share position, from the share's volatility and trading volume. An assumption, not a measurement.
_Avoid_: Commission, fee, slippage (each is only a part)

**Validation Report**:
The stored result of one validation: whether avoiding Flagged calls improved on the published numbers alone, with what was left out and what was not corrected for.
_Avoid_: Backtest, performance report

**Validation Export**:
Files with the measured calls, the returns and the result of the newest Validation Report, and hashes of the readings, from which somebody else can compute the result again. It holds no word of a call and no Share Price.
_Avoid_: Evidence (the quotes behind a Call Signal), backup, dump

## Evaluation

**Golden Dataset**:
The questions the agent is evaluated on, each with the Financial Facts or Share Prices a correct answer must carry (none, for a question the store cannot answer). Kept in git with the data its expected values come from: a snapshot of SEC data, and synthetic Share Prices, since real ones may not be shared.
_Avoid_: Test set, benchmark, eval data

**Judge**:
An LLM that checks an answer against the answer rules (language, Fiscal Year and Period End, the Trading Day a price is from, readable currency, saying plainly when data is unavailable). Its Verdict is recorded but never decides whether an evaluation passes; only the expected Financial Facts and Share Prices do.
_Avoid_: Grader, scorer, evaluator

**Verdict**:
The Judge's pass or fail on one answer, with its reason.
_Avoid_: Grade, judgement (a Langfuse score is how a Verdict is recorded, not the Verdict itself)

**Calibration Set**:
Answers the developer labelled pass or fail by hand, some of them deliberately broken, used to measure how often the Judge agrees with those labels before its Verdicts are trusted.
_Avoid_: Labelled set, judge test set, gold labels
