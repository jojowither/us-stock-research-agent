# Synthetic Share Prices

Every price in this folder is made up. None comes from Tiingo or any other source: Tiingo's free
licence forbids sharing real prices (ADR 0006).

Each file is shaped like Tiingo's end-of-day answer for one Company, so `stock-eval` ingests it
through `stock-ingest-prices` without contacting Tiingo. `scripts/make_synthetic_prices.py` writes
them; the golden dataset's price questions expect their values.
