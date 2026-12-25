-- Idempotent, like stock_agent's schema.sql, which must be applied first. A Postgres schema of
-- its own keeps these tables apart from the agent's (ADR 0008).
CREATE SCHEMA IF NOT EXISTS earnings;

CREATE TABLE IF NOT EXISTS earnings.transcripts (
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    -- Empty when the source had no transcript at fetched_at, so that a request is not spent
    -- on it again the next day.
    turns jsonb NOT NULL,
    fetched_at timestamptz NOT NULL,
    PRIMARY KEY (cik, fiscal_quarter)
);

CREATE TABLE IF NOT EXISTS earnings.announcements (
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    period_end date NOT NULL,
    announced_at timestamptz NOT NULL,
    accession_number text NOT NULL,
    release_text text NOT NULL,
    PRIMARY KEY (cik, fiscal_quarter)
);

CREATE TABLE IF NOT EXISTS earnings.eps_results (
    cik bigint NOT NULL REFERENCES companies (cik),
    period_end date NOT NULL,
    reported_on date NOT NULL,
    report_time text,
    reported_eps numeric,
    estimated_eps numeric,
    PRIMARY KEY (cik, period_end)
);

-- Every request for a transcript or EPS results, so that a day's requests are counted across
-- runs and retries, and an item that keeps failing is asked for less and less often.
CREATE TABLE IF NOT EXISTS earnings.source_requests (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cik bigint NOT NULL REFERENCES companies (cik),
    -- A fiscal quarter for its transcript, or 'eps' for the Company's EPS results.
    -- With " unreached" after it when the source, not the item, was at fault: such a request
    -- counts towards the day, but not towards the item's back-off.
    item text NOT NULL,
    asked_at timestamptz NOT NULL,
    -- Whether the source gave a usable answer, "it has none" included.
    answered boolean NOT NULL
);

CREATE TABLE IF NOT EXISTS earnings.readings (
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    reading jsonb NOT NULL,
    read_at timestamptz NOT NULL,
    PRIMARY KEY (cik, fiscal_quarter)
);

CREATE TABLE IF NOT EXISTS earnings.validation_reports (
    created_at timestamptz PRIMARY KEY,
    report jsonb NOT NULL
);

-- What a model found in the Earnings Release alone. The release it was made from is named in it,
-- so one of a release replaced since is told apart.
CREATE TABLE IF NOT EXISTS earnings.release_readings (
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    reading jsonb NOT NULL,
    PRIMARY KEY (cik, fiscal_quarter)
);

-- The releases that got no Release Reading, so that no run pays for the same failure for ever.
-- Saving a reading leaves the row; it is counted anew for another release, model or instructions.
CREATE TABLE IF NOT EXISTS earnings.release_failures (
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    accession_number text NOT NULL,
    model text NOT NULL,
    instructions_hash text NOT NULL,
    tries integer NOT NULL,
    PRIMARY KEY (cik, fiscal_quarter)
);

-- The counts of the hand check of the Call Readings, and none of its words: the sheet itself
-- quotes transcripts and stays on the machine it was filled in on.
CREATE TABLE IF NOT EXISTS earnings.hand_checks (
    model text NOT NULL,
    instructions_hash text NOT NULL,
    calls integer NOT NULL,
    missed integer NOT NULL,
    checked_at timestamptz NOT NULL,
    PRIMARY KEY (model, instructions_hash)
);
