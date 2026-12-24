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

-- When the source was last asked for a Company's EPS results, whatever it answered, so that one
-- it does not cover is not asked for every day.
CREATE TABLE IF NOT EXISTS earnings.eps_checks (
    cik bigint PRIMARY KEY REFERENCES companies (cik),
    asked_at timestamptz NOT NULL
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
