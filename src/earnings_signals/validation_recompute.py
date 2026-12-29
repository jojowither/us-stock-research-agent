"""Compute the 5-day result and the Increment again from the files of this export, check their
hashes and, given an earlier export, look for readings that were changed or slipped in since.

    python3 -I recompute.py [EARLIER_EXPORT]

It needs Python 3.9 or newer and nothing else. DESCRIPTION.txt says what each file holds and what
the hashes do not prove. Exit code: 0 all the same, 1 a difference, 2 the files cannot be read."""

import csv
import hashlib
import random
import sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from statistics import fmean, quantiles

# signals-export copies this file into each export, so it imports the standard library alone, and
# the limits below are those of the validation, written down a second time.
BASELINE_NEGATIVES = 2
FLAG_SCORE = 2
MIN_CALLS_PER_SIDE = 5
MIN_WEEKS = 4
MIN_NEWLY_AVOIDED = 10
MIN_NEWLY_AVOIDED_WEEKS = 4
BOOTSTRAP_DRAWS = 2_000
BOOTSTRAP_SEED = 20261224
MAX_SKIPPED_SHARE = 0.05

HASHES = "SHA256SUMS"
HASHED = (
    "calls.csv",
    "peer_returns.csv",
    "group.csv",
    "result.csv",
    "reading_log.csv",
    "DESCRIPTION.txt",
    "recompute.py",
)
# Not in the exports made before the group grew.
MAY_LACK = ("group.csv",)
# Percent. The same arithmetic in another version of Python may differ in the last digits.
TOLERANCE = 1e-9


def main(argv):
    if len(argv) > 1:
        print("usage: python3 -I recompute.py [EARLIER_EXPORT]", file=sys.stderr)
        return 2
    folder = Path(__file__).resolve().parent
    try:
        for part, figures in recompute(folder).items():
            for figure, value in figures.items():
                print(f"{part:<22} {figure:<20} {_text(value)}")
        for call in _calls(folder):
            if call["left_out"]:
                print(f"{call['name']}: without {', '.join(call['left_out'])} among its Peers")
        found = problems(folder)
        if argv:
            added, since = compare(Path(argv[0]), folder)
            noun = "reading" if added == 1 else "readings"
            print(f"{added} {noun} added since the earlier export, with a later time.")
            found += since
    except (OSError, KeyError, ValueError, TypeError, InvalidOperation) as error:
        # A KeyError's own text is only the name of the column.
        text = str(error).splitlines()[0] if str(error) else ""
        print(
            f"recompute.py: the export cannot be read ({type(error).__name__}: {text})",
            file=sys.stderr,
        )
        return 2
    for problem in found:
        print(f"DIFFERENT: {problem}")
    if found:
        return 1
    print("All the same: the hashes, each call's own figures, and the result.")
    return 0


def problems(folder):
    """Every difference between the files and their hashes, the calls' own figures, and the
    result; one line each."""
    return [
        *_changed_files(folder),
        *(problem for call in _calls(folder) for problem in call["problems"]),
        *_other_results(folder),
    ]


def recompute(folder):
    """The figures of result.csv by part, from calls.csv and peer_returns.csv alone."""
    calls = _calls(folder)
    return {
        "baseline": _rule(calls, _baseline),
        "baseline_plus_signals": _rule(calls, _combined),
        "signals_only": _rule(calls, _flagged),
        "improvement": _improvement(calls),
        "increment": _increment(calls),
    }


def compare(earlier, now):
    """How many readings were added since the earlier export, and the differences no honest run
    makes: a reading changed, gone, or added with a time from before that export, and a change of
    the group."""
    found = [f"earlier export: {problem}" for problem in _changed_files(earlier, MAY_LACK)]
    [made_at] = [
        datetime.fromisoformat(row["value"])
        for row in _rows(earlier, "result.csv")
        if (row["part"], row["figure"]) == ("export", "exported_at")
    ]
    before, after = _logged(earlier), _logged(now)
    for key, row in before.items():
        if key not in after:
            found.append(f"{_named(row)}: in the earlier export and gone now")
        elif after[key]["sha256"] != row["sha256"]:
            found.append(f"{_named(row)}: changed since the earlier export")
    added = 0
    if (earlier / "group.csv").exists():
        found += _group_changes(_rows(earlier, "group.csv"), _rows(now, "group.csv"))
    for key, row in after.items():
        if key in before:
            continue
        if datetime.fromisoformat(row["read_at"]) > made_at:
            added += 1
            continue
        migrated = " (marked as migrated)" if row["migrated"] == "true" else ""
        found.append(
            f"{_named(row)}{migrated}: not in the earlier export, although it says it was read "
            "before that was made"
        )
    return added, found


def _group_changes(earlier, now):
    """Every Company gone, added or changed. Only a figure that was empty may be filled in: the
    number at the SEC once it is stored, and the last Trading Day once a Company leaves."""
    before, after = ({row["ticker"]: row for row in rows} for rows in (earlier, now))
    found = []
    for ticker, row in before.items():
        if ticker not in after:
            found.append(f"group.csv, {ticker}: in the earlier export and gone now")
            continue
        found += [
            f"group.csv, {ticker}: {column} was {value or 'empty'} and is "
            f"{after[ticker][column] or 'empty'}"
            for column, value in row.items()
            if after[ticker][column] != value
            if value or column not in ("cik", "delisted_after")
        ]
    found += [f"group.csv, {t}: not in the earlier export" for t in after if t not in before]
    return found


def _rows(folder, name):
    with (folder / name).open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def _logged(folder):
    return {
        (row["log"], row["cik"], row["fiscal_quarter"], row["read_at"]): row
        for row in _rows(folder, "reading_log.csv")
    }


def _named(row):
    return (
        f"{row['log']} reading of CIK {row['cik']}, {row['fiscal_quarter']}, "
        f"read at {row['read_at']}"
    )


def _changed_files(folder, may_lack=()):
    lines = (folder / HASHES).read_text(encoding="utf-8").splitlines()
    named = {name: digest for digest, name in (line.split("  ", 1) for line in lines)}
    return [
        f"{name} is not the file {HASHES} names"
        for name in HASHED
        if name in named or name not in may_lack
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != named.get(name)
    ]


def _calls(folder):
    """Each call with its return worked out from the Peers', what the published numbers say from
    their three inputs, and every figure of its row that does not fit these."""
    peers = {}
    for row in _rows(folder, "peer_returns.csv"):
        key = row["ticker"], row["fiscal_quarter"]
        peers.setdefault(key, {})[row["peer_ticker"]] = float(row["percent"])
    group = _rows(folder, "group.csv")
    log = _logged(folder)
    calls = []
    for row in _rows(folder, "calls.csv"):
        quarter = row["fiscal_quarter"]
        used = peers[row["ticker"], quarter]
        peers_mean = fmean(used.values())
        relative = float(row["own_percent"]) - peers_mean
        # The Company's own EPS below the low end of its own outlook.
        missed = row["eps_not_known"] == "" and (
            Decimal(row["eps_reported"]) < Decimal(row["eps_outlook_low"])
        )
        lowered = row["release_guidance"] == "lowered"
        fell = float(row["reaction_vs_peers_percent"]) < 0
        baseline = missed + lowered + fell >= BASELINE_NEGATIVES
        flagged = int(row["caution_score"]) >= FLAG_SCORE
        name = f"{row['ticker']} {quarter}"
        found = [
            f"{name}: {column} is {row[column]}, and its inputs give {_text(value)}"
            for column, value in (
                ("peers_mean_percent", peers_mean),
                ("relative_percent", relative),
                ("baseline_avoids", baseline),
                ("flagged", flagged),
            )
            if not _same(value, row[column])
        ]
        industry = _industry(group, row["ticker"], row["announced_on"])
        if row["ticker"] not in industry:
            found.append(f"{name}: not in group.csv for a call announced on {row['announced_on']}")
        if others := sorted(used.keys() - (industry - {row["ticker"]})):
            found.append(f"{name}: {', '.join(others)} not a Peer of it by group.csv")
        if ("call", row["cik"], quarter, row["read_at"]) not in log:
            found.append(f"{name}: no reading in reading_log.csv was made at {row['read_at']}")
        year, week, _ = date.fromisoformat(row["announced_on"]).isocalendar()
        calls.append(
            {
                "name": name,
                "left_out": sorted(industry - {row["ticker"]} - used.keys()),
                "week": (year, week),
                "relative": relative,
                "baseline": baseline,
                "flagged": flagged,
                "in_time": row["in_time"] == "true",
                "problems": found,
            }
        )
    return calls


def _industry(group, ticker, announced_on):
    """The Companies of its industry a call announced on that day is compared with, itself
    included."""
    listed = [row for row in group if row["peer_from"] <= announced_on]
    own = {row["industry"] for row in listed if row["ticker"] == ticker}
    return {row["ticker"] for row in listed if row["industry"] in own}


def _other_results(folder):
    said = {(row["part"], row["figure"]): row["value"] for row in _rows(folder, "result.csv")}
    return [
        f"{part} {figure}: the files give {_text(value) or 'none'}, "
        f"result.csv says {said.get((part, figure), 'nothing') or 'none'}"
        for part, figures in recompute(folder).items()
        for figure, value in figures.items()
        if (part, figure) not in said or not _same(value, said[part, figure])
    ]


def _text(value):
    if value is None:
        return ""
    return str(value).lower() if isinstance(value, bool) else str(value)


def _same(value, text):
    if isinstance(value, float) and text != "":
        return abs(value - float(text)) <= TOLERANCE
    return _text(value) == text


def _baseline(call):
    return call["baseline"]


def _flagged(call):
    return call["flagged"]


def _combined(call):
    return call["baseline"] or call["flagged"]


def _mean(calls):
    return fmean(call["relative"] for call in calls) if calls else None


def _split(calls, avoids):
    return [c for c in calls if avoids(c)], [c for c in calls if not avoids(c)]


def _spread(calls, avoids):
    """The kept calls' mean minus the avoided calls'; None when either side is empty."""
    avoided, kept = _split(calls, avoids)
    if not avoided or not kept:
        return None
    return fmean(c["relative"] for c in kept) - fmean(c["relative"] for c in avoided)


def _by_week(calls):
    weeks = {}
    for call in calls:
        weeks.setdefault(call["week"], []).append(call)
    return [weeks[week] for week in sorted(weeks)]


def _enough(calls, avoids):
    return (
        min(len(side) for side in _split(calls, avoids)) >= MIN_CALLS_PER_SIDE
        and len(_by_week(calls)) >= MIN_WEEKS
    )


def _enough_new(new):
    return len(new) >= MIN_NEWLY_AVOIDED and len(_by_week(new)) >= MIN_NEWLY_AVOIDED_WEEKS


def _interval(calls, statistic):
    """The middle 95% of the statistic over random draws of whole announcement weeks."""
    weeks = _by_week(calls)
    rng = random.Random(BOOTSTRAP_SEED)
    draws = [
        statistic([call for week in rng.choices(weeks, k=len(weeks)) for call in week])
        for _ in range(BOOTSTRAP_DRAWS)
    ]
    known = [draw for draw in draws if draw is not None]
    if len(draws) - len(known) > MAX_SKIPPED_SHARE * len(draws):
        return None, None
    cuts = quantiles(known, n=40, method="inclusive")
    return cuts[0], cuts[-1]


def _rule(calls, avoids):
    avoided, kept = _split(calls, avoids)
    low = high = None
    if _enough(calls, avoids):
        low, high = _interval(calls, lambda drawn: _spread(drawn, avoids))
    return {
        "avoided": len(avoided),
        "kept": len(kept),
        "avoided_mean": _mean(avoided),
        "kept_mean": _mean(kept),
        "spread": _spread(calls, avoids),
        "spread_low": low,
        "spread_high": high,
    }


def _improvement(calls):
    """What adding the signals to the published numbers changed."""

    def change(drawn):
        before, after = _spread(drawn, _baseline), _spread(drawn, _combined)
        return None if before is None or after is None else after - before

    new = [call for call in calls if call["flagged"] and not call["baseline"]]
    low = high = None
    if _enough_new(new) and _enough(calls, _baseline) and _enough(calls, _combined):
        low, high = _interval(calls, change)
    return {
        "newly_avoided": len(new),
        # Without a new one the two rules are the same; without a call there is nothing to say.
        "spread_change": change(calls) if new else 0.0 if calls else None,
        "low": low,
        "high": high,
    }


def _increment(calls):
    """Among the calls the published numbers keep, the unflagged ones against the flagged."""
    overlap, kept = _split(calls, _baseline)
    flagged, unflagged = _split(kept, _flagged)
    low = high = None
    if _enough_new(flagged) and _enough(kept, _flagged):
        low, high = _interval(kept, lambda drawn: _spread(drawn, _flagged))
    shown = low is not None
    return {
        "flagged": len(flagged),
        "flagged_weeks": len(_by_week(flagged)),
        "flagged_not_in_time": sum(not call["in_time"] for call in flagged),
        "unflagged": len(unflagged),
        "overlap": sum(call["flagged"] for call in overlap),
        "flagged_mean": _mean(flagged) if shown else None,
        "unflagged_mean": _mean(unflagged) if shown else None,
        "value": _spread(kept, _flagged) if shown else None,
        "low": low,
        "high": high,
    }


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
