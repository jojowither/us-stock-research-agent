# A Financial Fact cites the 10-K that first reported its period

The same period appears in several 10-Ks: Apple's FY2025 Revenue is reported in the FY2025 10-K and repeated as a comparative in the FY2026 10-K, possibly restated. A Financial Fact takes its value and Filing from the 10-K that first reported the period. Its Fiscal Year follows the Company's own naming, learned from its latest 10-K: the SEC's fiscal year field is wrong in some older Filings (Walmart's 10-Ks filed 2010 to 2014 name each year one too low). "What Apple reported for FY2025" is then one checkable value with one source, matching the Fiscal Year definition in the glossary.

## Considered Options

- **Latest value**: take the most recent 10-K that lists the period, so restatements replace the original. Closer to today's accounting view, but the cited Filing is no longer the one that reported the year, and an answer can change whenever a new 10-K arrives.

## Consequences

- A Company that changes how it names its Fiscal Years gets its older years labelled the new way.
- Restated values are not shown. Adding them later means a new concept (for example a Restatement), not a change to Financial Fact.
- Only the 10-K about a period counts as reporting it; a period that appears only as a comparative in a later 10-K is not stored. A Company's earliest one or two Fiscal Years can be missing: NVIDIA's FY2008 and FY2009 appear only in its FY2010 10-K, the first with XBRL data.
- Changing this rule changes the meaning of every stored Financial Fact and requires re-running Ingestion for every Company.
