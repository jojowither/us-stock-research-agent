-- Idempotent: Ingestion runs this before every write. Numbered migrations replace it
-- at the first schema change.

-- Vector columns and similarity search for Passages; the image ships the extension.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS companies (
    -- The CIK never changes; the ticker can, so it is a plain unique column.
    cik bigint PRIMARY KEY,
    ticker text NOT NULL UNIQUE,
    name text NOT NULL
);

CREATE TABLE IF NOT EXISTS financial_facts (
    cik bigint NOT NULL REFERENCES companies (cik),
    metric text NOT NULL,
    fiscal_year integer NOT NULL,
    period_end date NOT NULL,
    value bigint NOT NULL,
    unit text NOT NULL,
    form text NOT NULL,
    filed_on date NOT NULL,
    accession_number text NOT NULL,
    -- One value per Company, Financial Metric and Fiscal Year (ADR 0003).
    PRIMARY KEY (cik, metric, fiscal_year)
);

-- The Passages of each Company's latest 10-K; replaced whole when a newer 10-K arrives.
CREATE TABLE IF NOT EXISTS passages (
    -- Accession number, Filing Section and position: stable while the Filing is.
    id text PRIMARY KEY,
    cik bigint NOT NULL REFERENCES companies (cik),
    accession_number text NOT NULL,
    form text NOT NULL,
    filed_on date NOT NULL,
    section text NOT NULL,
    position integer NOT NULL,
    text text NOT NULL,
    -- Hash of the text, embedding model and dimensions: an unchanged text keeps its
    -- embedding across Ingestions.
    embedding_key text NOT NULL,
    embedding vector(768) NOT NULL,
    search tsvector GENERATED ALWAYS AS (to_tsvector('english', text)) STORED
);

CREATE INDEX IF NOT EXISTS passages_embedding ON passages USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS passages_search ON passages USING gin (search);

-- Each Trading Day's close as traded (Share Price) and restated for later splits and
-- dividends (Adjusted Close). numeric, so a price is stored exactly as Tiingo sent it.
CREATE TABLE IF NOT EXISTS share_prices (
    cik bigint NOT NULL REFERENCES companies (cik),
    trading_day date NOT NULL,
    share_price numeric NOT NULL,
    adjusted_close numeric NOT NULL,
    PRIMARY KEY (cik, trading_day)
);
-- Added later: null in rows stored before, until the Company's prices are ingested again.
-- The volume is in shares as traded, so it goes with share_price, not with adjusted_open.
-- Checked first, since ALTER TABLE locks out every reader even when it has nothing to add, and
-- would wait for a price Ingestion that is still running.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = 'share_prices'::regclass AND attname = 'volume' AND NOT attisdropped
    ) THEN
        ALTER TABLE share_prices ADD COLUMN adjusted_open numeric, ADD COLUMN volume bigint;
    END IF;
END
$$;
-- Added later too: what the source says one share became on that day; null when it names no split.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = 'share_prices'::regclass AND attname = 'split_factor' AND NOT attisdropped
    ) THEN
        ALTER TABLE share_prices ADD COLUMN split_factor numeric;
    END IF;
END
$$;

-- Every request for prices, by whichever process made it: the source counts requests an hour and
-- bytes a month per account. It also says when a Company's whole history was last stored.
CREATE TABLE IF NOT EXISTS price_requests (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cik bigint NOT NULL REFERENCES companies (cik),
    asked_at timestamptz NOT NULL,
    -- Refused for a limit of the account, so it does not use up another request.
    refused boolean NOT NULL,
    bytes bigint NOT NULL,
    -- Whether its answer took the place of the Company's stored history.
    replaced_history boolean NOT NULL DEFAULT false
);
