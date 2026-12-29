"""signals-export: write what the newest Validation Report rests on as files that somebody else can
check without the database. It holds returns, not prices, and no word of a call (ADR 0008)."""

import argparse
import csv
import hashlib
import io
import json
import os
import subprocess
import sys
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import psycopg
from psycopg import sql
from pydantic import ValidationError

from earnings_signals import store, validation_recompute
from earnings_signals.calls import eastern_date, previous_quarter
from earnings_signals.groups import (
    ADDED_COMPANIES,
    DELISTED,
    LARGER_GROUP_FROM,
    VALIDATION_GROUP,
)
from earnings_signals.readings import (
    chosen_call_readings,
    chosen_release_readings,
    require_tables,
    require_verdicts,
)
from earnings_signals.release_numbers import EpsBasis
from earnings_signals.release_reading import Amount, FigureName, Range, ReleaseReading
from earnings_signals.signals import caution_score
from earnings_signals.validation import MAIN_HORIZON
from earnings_signals.validation_report import CallResult, Increment, Rule, ValidationReport, Weeks
from stock_agent import db
from stock_agent.error_text import first_line
from stock_agent.passing import Failure
from stock_agent.settings import DatabaseSettings, explain

DESCRIPTION = "DESCRIPTION.txt"
SCRIPT = "recompute.py"
HASHES = validation_recompute.HASHES

# Each file's columns with what they hold: the header and the description are both made from it.
CALLS = {
    "ticker": "The Company's ticker.",
    "cik": "The number the SEC knows the Company by.",
    "fiscal_quarter": "As the Company names it.",
    "accession_number": "The SEC's number of the filing with the earnings release.",
    "announced_at": "When the SEC accepted that filing.",
    "announced_on": "The day of it in New York. Calls of one ISO week are drawn together.",
    "entry_day": "The first Trading Day after announced_on; the return starts at its close.",
    "exit_day": f"{MAIN_HORIZON} Trading Days later; the return ends at its close.",
    "own_percent": "The share's return from entry to exit, with dividends and splits.",
    "peers_mean_percent": "The mean of the Peers' returns in peer_returns.csv.",
    "relative_percent": "own_percent minus peers_mean_percent: what the result averages.",
    "eps_basis": "'non_gaap' or 'gaap': what both EPS figures are, by the Company's releases.",
    "eps_reported": "EPS in the release under accession_number, as the model read it.",
    "eps_outlook_low": "The low end of the EPS the Company expected for the quarter, or its one "
    "figure, one quarter before. Reported below it warns.",
    "outlook_accession_number": "The SEC's number of the filing that gave that outlook.",
    "eps_not_known": "Why the two are not compared, which does not warn. Empty when they are.",
    "release_guidance": "What the release does to the Company's outlook, as the model read it. "
    "'lowered' warns.",
    "reaction_vs_peers_percent": "The share's return minus the Peers' mean, from the last close "
    "before the release to the entry. Below 0 warns.",
    "baseline_avoids": "Whether the published numbers alone avoid the call: 2 of the 3 warn.",
    "caution_score": "The sum of the weights of the signals that were new in the call.",
    "flagged": f"Whether the signals avoid it: a caution_score of {validation_recompute.FLAG_SCORE}"
    " or more.",
    "read_at": "When the reading that counts was stored.",
    "in_time": "Whether that was before the close of entry_day. If not, the call is a backtest.",
    "migrated": "Whether the reading is from before the logs, so its time proves nothing.",
}
PEER_RETURNS = {
    "ticker": "The Company whose call it is.",
    "fiscal_quarter": "The quarter of that call.",
    "peer_ticker": "One Peer that was used: it has a price on both days.",
    "peer_cik": "The Peer's number at the SEC.",
    "percent": "The Peer's return over the same days.",
}
GROUP = {
    "ticker": "A Company of the Validation Group.",
    "cik": "The Company's number at the SEC; empty while none is stored.",
    "industry": "Its Peers are the others of the same industry.",
    "peer_from": "It is a Peer for calls announced on this day in New York or later, and for all "
    "when it is empty. Its own calls are measured from this day on too.",
    "delisted_after": "Its last Trading Day when it is no longer listed. It stays in the list, and "
    "nothing replaces it.",
}
RESULT = {
    "part": "'export' and 'left_out' (calls not measured, by reason) are for information. "
    "'baseline', 'baseline_plus_signals' and 'signals_only' are the three rules, 'improvement' is "
    "the main result, and 'increment' the Increment.",
    "figure": "The name of the figure. low and high are the ends of its 95% interval.",
    "value": "Returns are in percent, their differences in points. Empty: not given, because "
    "there is no such call or the sample is too small.",
}
READING_LOG = {
    "log": "'call' for a reading of an Earnings Call, 'release' for one of a release.",
    "cik": "The Company's number at the SEC.",
    "fiscal_quarter": "The quarter it was about.",
    "read_at": "When it was stored, by its own word.",
    "migrated": "Whether it was taken over from the tables before the logs.",
    "sha256": "Hash of the whole row. It is of the UTF-8 text of a JSON list of strings, without "
    "spaces between them: the five columns before this one, overwrote_instructions (or null), and "
    "the reading as Postgres prints it (reading::text).",
}
RULE_FIGURES = (
    "avoided",
    "kept",
    "avoided_mean",
    "kept_mean",
    "spread",
    "spread_low",
    "spread_high",
)
IMPROVEMENT_FIGURES = ("newly_avoided", "spread_change", "low", "high")

INTRODUCTION = f"""\
What the Validation Report rests on
===================================

The question is whether avoiding the calls that the signals flag would have avoided shares that
then lagged their Peers. These files hold every measured call and the result. This describes past
calls. It is not investment advice.

To check it, read {SCRIPT}, then run it with Python 3.9 or newer; it needs nothing else:

    python3 -I {SCRIPT}
    python3 -I {SCRIPT} EARLIER_EXPORT

It compares the hashes, works out each call's return, what the published numbers say and whether
the call is flagged, checks that its Peers are of its industry in group.csv on the day it was
announced, computes the {MAIN_HORIZON}-day result and the Increment again, and compares
them with result.csv. Given the directory of an earlier export, it also lists every reading that
was changed, deleted, or added with a time from before that export, and every change of the
Companies in group.csv.

What the hashes prove, and what they do not
-------------------------------------------

{HASHES} has the SHA-256 of each other file: a file changed after the export no longer fits. The
hash of reading_log.csv is the one hash of the content of both reading logs, since that file has a
hash of each row in them.

The arithmetic does not catch every change. Somebody who changes a value and renews the file's hash
can pass it with an altered eps_reported, eps_outlook_low, reaction_vs_peers_percent, entry_day or
exit_day, as long as the call stays avoided or kept. Only an earlier copy of {HASHES} or of the
export proves these.

They prove nothing about the time before the export, and nothing if this directory is all you
have. Whoever holds the database can rewrite rows and hashes together, remove the trigger that
refuses changes, or insert a reading with an earlier time, and then export again. Only
an earlier export kept elsewhere, by somebody else or where its date is proven, makes such a change
visible, and only a change made after it. A reading that was stored while the earlier export was
being made can look slipped in.

The returns cannot be checked from these files: they hold no price, so compare a few of them with a
price source of your own. The signals cannot be judged either: the files hold no word of a call.
Both releases, with the EPS and its outlook, are at the SEC under their accession numbers. The
20-day results, the other Checks, the costs and the decision of the stopping rule are in the report
and not here.

The returns come from a source whose plan is for the developer's own use. Ask what its terms allow
before you pass these files on or publish them.
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="signals-export",
        description="Write the newest Validation Report's measured calls, their Peers' returns and "
        "the main result as CSV files, with a script that computes the result again from them and "
        "hashes of the files and of the reading logs. The hashes show a later change only to "
        "somebody who has an earlier export: whoever holds the database can rewrite rows and "
        "hashes together, so keep one elsewhere.",
    )
    parser.add_argument(
        "directory", type=Path, metavar="DIR", help="a new or empty directory git does not track"
    )
    folder = parser.parse_args(argv).directory.expanduser().resolve()

    try:
        settings = DatabaseSettings()
    except ValidationError as error:
        for problem in error.errors():
            print(f"signals-export: {explain(problem)}", file=sys.stderr)
        return 2
    try:
        _require_free(folder)
        with db.connect(settings.database_url) as conn:
            # One moment for the report and the logs, whatever is stored meanwhile.
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            conn.read_only = True
            contents = _contents(conn)
        _write(folder, contents)
    except db.DatabaseUnreachable as error:
        print(f"signals-export: {error}", file=sys.stderr)
        return 2
    except Failure as error:
        print(f"signals-export: {error}", file=sys.stderr)
        return 2 if error.setup else 1
    except psycopg.Error as error:
        print(f"signals-export: the database failed ({first_line(error)})", file=sys.stderr)
        return 1
    except OSError as error:
        print(
            f"signals-export: the export could not be written ({first_line(error)})",
            file=sys.stderr,
        )
        return 1
    print(
        f"Wrote {len(contents) + 1} files to {folder}. {DESCRIPTION} explains them.\n"
        f"SHA-256 of the content of the reading logs: {_sha256(contents['reading_log.csv'])}\n"
        "Keep a copy where you cannot change it: only an earlier export shows a later change.\n"
        "The returns come from a source for your own use: ask what its terms allow before you pass "
        "the files on."
    )
    return 0


def _now() -> datetime:
    return datetime.now(UTC)


def _require_free(folder: Path) -> None:
    """Raises Failure unless `folder`, a resolved path, is new or empty and git leaves it alone."""
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise Failure(f"{folder} is not a new or empty directory", setup=True)
    if _git_would_track(folder):
        raise Failure(
            f"git would track {folder}; choose a directory outside the repository or one that git "
            "ignores, such as local/",
            setup=True,
        )


def _git_would_track(folder: Path) -> bool:
    if not any((parent / ".git").exists() for parent in (folder, *folder.parents)):
        return False
    existing = next(parent for parent in (folder, *folder.parents) if parent.is_dir())
    names = [str(folder / name) for name in (*validation_recompute.HASHED, HASHES)]
    # A variable like GIT_DIR, set inside a git hook, would point it at another repository.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        ignored = subprocess.run(
            ["git", "-C", str(existing), "check-ignore", "--", *names],
            capture_output=True,
            text=True,
            env=environment,
        )
    except OSError:
        return True  # Without git nobody can say that it ignores the path.
    return len(ignored.stdout.splitlines()) != len(names)


def _contents(conn: psycopg.Connection) -> dict[str, bytes]:
    """Every file but the hashes, by name; raises Failure."""
    require_tables(conn)
    require_verdicts(conn)
    exported_at = _now()
    report, increment = _newest_report(conn)
    log = _csv(READING_LOG, _log_rows(conn))
    calls, peers = _call_rows(conn, report.measured)
    _require_same_readings(conn, report.measured)
    tables = {
        "calls.csv": (CALLS, calls),
        "peer_returns.csv": (PEER_RETURNS, peers),
        "group.csv": (GROUP, _group_rows(conn)),
        "result.csv": (RESULT, _result_rows(report, increment, exported_at)),
    }
    described = {name: columns for name, (columns, _) in tables.items()}
    described["reading_log.csv"] = READING_LOG
    return {
        **{name: _csv(columns, rows) for name, (columns, rows) in tables.items()},
        "reading_log.csv": log,
        DESCRIPTION: _description(described, report.notes).encode(),
        SCRIPT: files("earnings_signals").joinpath("validation_recompute.py").read_bytes(),
    }


def _write(folder: Path, contents: Mapping[str, bytes]) -> None:
    """Write the files and their hashes, then check them as their reader would."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in contents.items():
        (folder / name).write_bytes(content)
    # Last, so an export that was cut short has none and is not taken for a whole one.
    hashes = "".join(f"{_sha256(content)}  {name}\n" for name, content in contents.items())
    (folder / HASHES).write_text(hashes, encoding="utf-8")
    if problems := validation_recompute.problems(folder):
        raise Failure(
            f"the files in {folder} do not give the result of the stored report ({problems[0]})"
        )


def _newest_report(conn: psycopg.Connection) -> tuple[ValidationReport, Increment]:
    try:
        report = store.latest_report(conn)
    except ValidationError:
        raise Failure(
            "the newest Validation Report is in an older format; run `uv run signals-validate` "
            "first"
        ) from None
    if report is None:
        raise Failure("no Validation Report is stored; run `uv run signals-validate` first")
    if report.increment is None:
        raise Failure(
            "the newest Validation Report does not have the Increment; run "
            "`uv run signals-validate` first"
        )
    return report, report.increment


def _require_same_readings(conn: psycopg.Connection, measured: Iterable[CallResult]) -> None:
    """Raises Failure when a call's readings that count now are not the ones the report measured: a
    transcript can be held, or the call or a release read again, after the report."""
    chosen = chosen_call_readings(conn)
    releases = chosen_release_readings(conn)

    def release(ticker: str, quarter: str) -> ReleaseReading | None:
        found = releases.get((ticker, quarter))
        return found.reading if found is not None and found.counts else None

    def is_same_eps(call: CallResult) -> bool:
        """Of a condition that was compared; one that waited for a reading stays as it was."""
        eps = call.eps_condition
        if eps.not_known is not None:
            return True
        before = release(call.ticker, previous_quarter(call.fiscal_quarter))
        since = release(call.ticker, call.fiscal_quarter)
        if before is None or since is None:
            return False
        name = FigureName.EPS_GAAP if eps.basis is EpsBasis.GAAP else FigureName.EPS_NON_GAAP
        outlook = before.figure(FigureName(f"next_quarter_{name}"))
        reported = since.figure(name)
        return (
            isinstance(outlook, Range)
            and isinstance(reported, Amount)
            and (outlook.low, reported.value) == (eps.low, eps.reported)
        )

    def is_same(call: CallResult) -> bool:
        now = chosen.get((call.ticker, call.fiscal_quarter))
        return (
            now is not None
            and now.counts
            and now.reading is not None
            and (now.read_at, now.reading.release_guidance, caution_score(now.reading))
            == (call.read_at, call.release_guidance, call.caution_score)
            and is_same_eps(call)
        )

    if other := sorted(f"{c.ticker} {c.fiscal_quarter}" for c in measured if not is_same(c)):
        raise Failure(
            "the newest Validation Report measured readings that no longer count or have changed "
            f"({', '.join(other)}); run `uv run signals-validate` first"
        )


type Row = dict[str, object]


def _call_rows(
    conn: psycopg.Connection, measured: Iterable[CallResult]
) -> tuple[list[Row], list[Row]]:
    """The measured calls, oldest first, and their Peers' returns."""
    ciks: dict[str, int] = dict(conn.execute("SELECT ticker, cik FROM companies").fetchall())
    announcements = {
        (cik, quarter): (announced_at, accession)
        for cik, quarter, announced_at, accession in conn.execute(
            "SELECT cik, fiscal_quarter, announced_at, accession_number FROM earnings.announcements"
        )
    }

    def cik_of(ticker: str) -> int:
        if ticker not in ciks:
            raise Failure(
                f"no Company is stored as {ticker} any more, but the newest Validation Report "
                "names it; run `uv run signals-validate` first"
            )
        return ciks[ticker]

    calls: list[Row] = []
    peers: list[Row] = []
    for call in sorted(measured, key=lambda call: (call.announced_at, call.ticker)):
        cik = cik_of(call.ticker)
        announced_at, accession = announcements.get((cik, call.fiscal_quarter), (None, None))
        # The report does not name the release, and a replaced one has another number.
        if announced_at != call.announced_at:
            raise Failure(
                f"the announcement of {call.ticker} {call.fiscal_quarter} changed after the "
                "newest Validation Report; run `uv run signals-validate` first"
            )
        eps = call.eps_condition
        _, outlook_accession = announcements.get(
            (cik, previous_quarter(call.fiscal_quarter)), (None, None)
        )
        calls.append(
            {
                "ticker": call.ticker,
                "cik": cik,
                "fiscal_quarter": call.fiscal_quarter,
                "accession_number": accession,
                "announced_at": _utc(call.announced_at),
                "announced_on": eastern_date(call.announced_at),
                "entry_day": call.entry_day,
                "exit_day": call.main.exit_day,
                "own_percent": call.main.own,
                "peers_mean_percent": call.main.peers_mean,
                "relative_percent": call.main.relative,
                "eps_basis": eps.basis,
                "eps_reported": eps.reported,
                "eps_outlook_low": eps.low,
                "outlook_accession_number": None if eps.low is None else outlook_accession,
                "eps_not_known": eps.not_known,
                "release_guidance": call.release_guidance,
                "reaction_vs_peers_percent": call.reaction_vs_peers,
                "baseline_avoids": _yes(Rule.BASELINE in call.avoided_by),
                "caution_score": call.caution_score,
                "flagged": _yes(Rule.SIGNALS_ONLY in call.avoided_by),
                "read_at": _utc(call.read_at),
                "in_time": _yes(call.in_time),
                "migrated": _yes(call.migrated),
            }
        )
        peers += [
            {
                "ticker": call.ticker,
                "fiscal_quarter": call.fiscal_quarter,
                "peer_ticker": peer.ticker,
                "peer_cik": cik_of(peer.ticker),
                "percent": peer.percent,
            }
            for peer in call.peers
        ]
    return calls, peers


def _group_rows(conn: psycopg.Connection) -> list[Row]:
    ciks: dict[str, int] = dict(conn.execute("SELECT ticker, cik FROM companies").fetchall())
    return [
        {
            "ticker": ticker,
            "cik": ciks.get(ticker),
            "industry": industry,
            "peer_from": LARGER_GROUP_FROM if ticker in ADDED_COMPANIES[industry] else None,
            "delisted_after": DELISTED.get(ticker),
        }
        for industry, tickers in VALIDATION_GROUP.items()
        for ticker in tickers
    ]


def _result_rows(
    report: ValidationReport, increment: Increment, exported_at: datetime
) -> list[Row]:
    parts: dict[str, dict[str, object]] = {
        "export": {
            "exported_at": _utc(exported_at),
            "report_created_at": _utc(report.created_at),
            "models": ", ".join(report.models),
            "measured_calls": report.calls,
        },
        "left_out": dict(sorted(report.excluded.items())),
    }
    for rule in Rule:
        [found] = [
            result
            for result in report.results
            if (result.rule, result.weeks, result.trading_days) == (rule, Weeks.ALL, MAIN_HORIZON)
        ]
        parts[rule] = {figure: getattr(found, figure) for figure in RULE_FIGURES}
    [main_result] = [
        improvement
        for improvement in report.improvements
        if (improvement.weeks, improvement.trading_days) == (Weeks.ALL, MAIN_HORIZON)
    ]
    parts["improvement"] = {figure: getattr(main_result, figure) for figure in IMPROVEMENT_FIGURES}
    parts["increment"] = increment.model_dump()
    return [
        {"part": part, "figure": figure, "value": value}
        for part, figures in parts.items()
        for figure, value in figures.items()
    ]


def _log_rows(conn: psycopg.Connection) -> list[Row]:
    """Every row of both reading logs as its hash: the readings themselves quote the calls."""
    rows: list[Row] = []
    for log, table, overwrote in (
        ("call", "call_reading_log", sql.SQL("overwrote_instructions")),
        ("release", "release_reading_log", sql.SQL("NULL")),
    ):
        stored = conn.execute(
            sql.SQL(
                "SELECT cik, fiscal_quarter, read_at, migrated, {}, reading::text FROM {}"
            ).format(overwrote, sql.Identifier("earnings", table))
        ).fetchall()
        for cik, quarter, read_at, migrated, overwritten, reading in sorted(
            stored, key=lambda row: row[:3]
        ):
            shown = [log, str(cik), quarter, _utc(read_at), _yes(migrated)]
            content = json.dumps(
                [*shown, overwritten, reading], ensure_ascii=False, separators=(",", ":")
            )
            rows.append(dict(zip(READING_LOG, [*shown, _sha256(content.encode())], strict=True)))
    return rows


def _csv(columns: Mapping[str, str], rows: Iterable[Row]) -> bytes:
    text = io.StringIO()
    writer = csv.DictWriter(text, list(columns), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return text.getvalue().encode()


def _description(described: Mapping[str, Mapping[str, str]], notes: Iterable[str]) -> str:
    heading = "What the report says to keep in mind"
    sections = [
        "\n".join([name, *(f"    {column}: {words}" for column, words in columns.items())])
        for name, columns in described.items()
    ]
    kept_in_mind = [heading, "-" * len(heading), "", *(f"- {note}" for note in notes), ""]
    return "\n".join(
        [INTRODUCTION, *kept_in_mind, "The files", "---------", "", "\n\n".join(sections), ""]
    )


def _utc(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _yes(value: bool) -> str:
    return "true" if value else "false"


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
