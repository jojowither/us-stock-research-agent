-- Idempotent, like stock_agent's schema.sql, which must be applied first. A Postgres schema of
-- its own keeps these tables apart from the agent's (ADR 0008).

-- Held until the commit. Two runs at once would otherwise both create what is not there yet, and
-- the second would fail. The number only has to be the same for every run.
SELECT pg_advisory_xact_lock(20261225);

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
    -- When the source first gave these figures. Null when that is not known: they were stored
    -- before 2026-12-25, when it was not kept.
    fetched_at timestamptz,
    -- When both figures were first there; a later correction of them does not move it. Null while
    -- one is missing, and when the time is not known.
    complete_since timestamptz,
    PRIMARY KEY (cik, period_end)
);

-- Asked first, since adding a column that is there already still waits for every reader.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = 'earnings.eps_results'::regclass AND attname = 'fetched_at'
            AND NOT attisdropped
    ) THEN
        ALTER TABLE earnings.eps_results ADD COLUMN fetched_at timestamptz;
    END IF;
    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = 'earnings.eps_results'::regclass AND attname = 'complete_since'
            AND NOT attisdropped
    ) THEN
        ALTER TABLE earnings.eps_results ADD COLUMN complete_since timestamptz;
        UPDATE earnings.eps_results SET complete_since = fetched_at
        WHERE reported_eps IS NOT NULL AND estimated_eps IS NOT NULL;
    END IF;
END
$$;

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

-- Every Call Reading ever made: a call read again adds a row. reading_log.py decides which counts.
CREATE TABLE IF NOT EXISTS earnings.call_reading_log (
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    reading jsonb NOT NULL,
    read_at timestamptz NOT NULL,
    -- Made by a version that kept only one reading of each call, and moved here from its table.
    migrated boolean NOT NULL DEFAULT false,
    -- The instructions of an earlier reading that this one is known to have overwritten in that
    -- table. Null does not prove that there was none.
    overwrote_instructions text,
    PRIMARY KEY (cik, fiscal_quarter, read_at)
);

CREATE TABLE IF NOT EXISTS earnings.validation_reports (
    created_at timestamptz PRIMARY KEY,
    report jsonb NOT NULL
);

-- What a model found in the Earnings Release alone, every time it was read. The release it was
-- made from is named in it, so one of a release replaced since is told apart.
CREATE TABLE IF NOT EXISTS earnings.release_reading_log (
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    reading jsonb NOT NULL,
    read_at timestamptz NOT NULL,
    migrated boolean NOT NULL DEFAULT false,
    PRIMARY KEY (cik, fiscal_quarter, read_at)
);

-- What the developer expected of a call, written down before it was announced. The server sets the
-- time; expectations.py decides which entry counts.
CREATE TABLE IF NOT EXISTS earnings.expectations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    results text NOT NULL,
    next_outlook text NOT NULL,
    confidence text NOT NULL,
    note text NOT NULL CHECK (char_length(note) <= 500),
    written_at timestamptz NOT NULL
);

-- The logs prove when a signal or an expectation existed, and the reports what was found and
-- decided, so the database itself refuses to change them, whoever asks. This stops a mistake, not
-- an owner who drops the trigger first.
DO $$
DECLARE
    log regclass;
BEGIN
    FOREACH log IN ARRAY ARRAY[
        'earnings.call_reading_log', 'earnings.release_reading_log',
        'earnings.validation_reports', 'earnings.expectations'
    ]::regclass[] LOOP
        IF NOT EXISTS (
            SELECT FROM pg_trigger WHERE tgrelid = log AND tgname = 'only_adds_rows'
        ) THEN
            CREATE OR REPLACE FUNCTION earnings.refuse_change() RETURNS trigger
            LANGUAGE plpgsql AS $body$
            BEGIN
                RAISE EXCEPTION 'rows of %.% are never changed or deleted',
                    TG_TABLE_SCHEMA, TG_TABLE_NAME;
            END
            $body$;
            EXECUTE format(
                'CREATE TRIGGER only_adds_rows BEFORE UPDATE OR DELETE OR TRUNCATE ON %s '
                'FOR EACH STATEMENT EXECUTE FUNCTION earnings.refuse_change()', log
            );
        END IF;
    END LOOP;
END
$$;

-- Until 2026-12-25 two tables kept the latest reading of each call and release alone. Their rows
-- are copied with their own times, and the tables stay as they were. Copied on every run: a
-- backup from before, or an earlier version of the commands, can bring rows that are not here yet.
DO $$
BEGIN
    IF to_regclass('earnings.readings') IS NOT NULL THEN
        INSERT INTO earnings.call_reading_log (
            cik, fiscal_quarter, reading, read_at, migrated, overwrote_instructions
        )
        SELECT r.cik, r.fiscal_quarter, r.reading, r.read_at, true,
               CASE WHEN again.ticker IS NOT NULL THEN '81a490d4d641' END
        FROM earnings.readings r
        JOIN companies c USING (cik)
        -- The nine calls that ADR 0008 says were read again on 2026-12-24, each named by the
        -- time of the reading that stayed. No rule could find them: the rows do not show it.
        LEFT JOIN (VALUES
            ('PANW', '2027Q1', timestamptz '2026-12-24 15:22:19.222677+00'),
            ('CRM', '2027Q3', '2026-12-24 15:22:24.483703+00'),
            ('NVDA', '2027Q3', '2026-12-24 15:22:24.959043+00'),
            ('MU', '2026Q4', '2026-12-24 15:22:32.819609+00'),
            ('MU', '2027Q1', '2026-12-24 15:22:35.211986+00'),
            ('CRM', '2027Q2', '2026-12-24 15:22:36.218531+00'),
            ('INTC', '2026Q2', '2026-12-24 15:22:47.637415+00'),
            ('INTC', '2026Q3', '2026-12-24 15:22:52.669349+00'),
            ('NVDA', '2027Q2', '2026-12-24 15:23:08.028004+00')
        ) AS again (ticker, fiscal_quarter, read_at)
            ON (again.ticker, again.fiscal_quarter, again.read_at)
                = (c.ticker, r.fiscal_quarter, r.read_at)
        ON CONFLICT DO NOTHING;
    END IF;
    IF to_regclass('earnings.release_readings') IS NOT NULL THEN
        INSERT INTO earnings.release_reading_log (cik, fiscal_quarter, reading, read_at, migrated)
        SELECT cik, fiscal_quarter, reading, (reading ->> 'read_at')::timestamptz, true
        FROM earnings.release_readings
        -- One without its time cannot be placed, and stays where it is.
        WHERE reading ->> 'read_at' IS NOT NULL
        ON CONFLICT DO NOTHING;
    END IF;
END
$$;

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

-- The counts of the hand check of the Call Readings, and none of its words: the sheets quote
-- transcripts and stay on the machine they were filled in on.
CREATE TABLE IF NOT EXISTS earnings.hand_checks (
    model text NOT NULL,
    instructions_hash text NOT NULL,
    calls integer NOT NULL,
    agreed integer NOT NULL,
    flagged integer NOT NULL,
    flagged_agreed integer NOT NULL,
    missed integer NOT NULL,
    added integer NOT NULL,
    checked_at timestamptz NOT NULL,
    PRIMARY KEY (model, instructions_hash)
);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_attribute
        WHERE attrelid = 'earnings.hand_checks'::regclass AND attname = 'agreed'
            AND NOT attisdropped
    ) THEN
        -- Until 2026-12-26 the person saw the model's answers first. No such check was ever
        -- stored. Were there one, NOT NULL would refuse the columns: better than deleting it.
        ALTER TABLE earnings.hand_checks
            ADD COLUMN agreed integer NOT NULL,
            ADD COLUMN flagged integer NOT NULL,
            ADD COLUMN flagged_agreed integer NOT NULL,
            ADD COLUMN added integer NOT NULL;
    END IF;
END
$$;

-- What a person answered about a call before the model's signals were shown: yes or no for each
-- kind, and no word of the call. Locked like the logs of readings, by the same trigger.
CREATE TABLE IF NOT EXISTS earnings.blind_answers (
    cik bigint NOT NULL REFERENCES companies (cik),
    fiscal_quarter text NOT NULL,
    -- Names the texts the person read.
    texts_hash text NOT NULL,
    answers jsonb NOT NULL,
    locked_at timestamptz NOT NULL,
    -- Of the columns above, the Company's aside.
    answers_hash text NOT NULL,
    PRIMARY KEY (cik, fiscal_quarter)
);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_trigger
        WHERE tgrelid = 'earnings.blind_answers'::regclass AND tgname = 'only_adds_rows'
    ) THEN
        CREATE TRIGGER only_adds_rows
            BEFORE UPDATE OR DELETE OR TRUNCATE ON earnings.blind_answers
            FOR EACH STATEMENT EXECUTE FUNCTION earnings.refuse_change();
    END IF;
END
$$;
