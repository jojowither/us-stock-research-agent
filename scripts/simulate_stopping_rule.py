"""How soon the Stopping Rule decides, and how likely it keeps the Caution Score, by the number of
Companies, the number of newly avoided calls it decides at, and the effect the signals truly have.

    uv run python scripts/simulate_stopping_rule.py

It writes docs/validation-group/power.csv from power-inputs.json beside it, which holds summary
figures and no price or return. It takes about 10 seconds and asks no source. The interval is that
of the validation: the same draws of whole weeks, limits and percentiles. Every call is made up: the
days are the Companies' real ones of 2026, 52 and 104 weeks later, and the returns are random.

The figures are only as good as these assumptions. A second review with others got a wider range for
an effect of 5.5 points: 4 to 7 quarters and a score kept in 75 to 96% of the runs with 150
Companies and 40 calls, and 5 to 8 quarters or no decision and 45 to 87% with 50 and 20. When only
about 4% of the calls are newly avoided, 40 are usually not reached by the end of 2028. A useless
score is kept in 4 to 5% of the runs, not in the nominal 2.5%."""

import csv
import json
import random
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import numpy as np

from earnings_signals import returns
from earnings_signals.groups import ADDED_COMPANIES, FIRST_VALIDATION_GROUP, LARGER_GROUP_FROM
from earnings_signals.stopping_rule import COUNTED_AFTER, ENDS_ON

FOLDER = Path(__file__).parents[1] / "docs" / "validation-group"
INPUT, OUTPUT, FLOATS = (
    FOLDER / name for name in ("power-inputs.json", "power.csv", "candidates.csv")
)

RUNS = 3_000
SEED = 20261229
DECIDED_AT = (20, 30, 40, 60)
EFFECTS = (0.0, 3.0, 4.0, 5.5, 8.0)  # Points by which a newly avoided call truly lags.
SHARES = (0.04, 0.06, 0.08, 0.10, 0.125)  # Newly avoided, of the measured calls.
# Assumed: about three quarters of the calls can be measured, and of these the baseline avoids 20%.
MEASURED, BASELINE_AVOIDS = 0.75, 0.20
# A call is known about 8 days after its announcement, once its five Trading Days are over.
KNOWN_AFTER = timedelta(days=8)
# The added Companies' volatility is not known. "size": as the size of the first 50 tells it, which
# is hardly at all. "watch": higher by the ratio of the Watch Group's to theirs.
VOLATILITIES = ("size", "watch")


@dataclass(frozen=True)
class Case:
    companies: int
    volatility: str
    newly_avoided_share: float
    same_week_correlation: float


@dataclass(frozen=True)
class _Call:
    day: date
    ticker: str
    industry: str
    sd: float


def cases() -> Iterator[Case]:
    inputs = json.loads(INPUT.read_text(encoding="utf-8"))
    low, high = inputs["same_week_correlation_95"]
    for companies in (50, 100, 150):
        for share in SHARES:
            for correlation in (0.0, low, high):
                yield Case(companies, "size", share, correlation)
        if companies > 50:
            yield Case(companies, "watch", 0.10, 0.0)


def calls_of(case: Case) -> list[_Call]:
    """Every call the Stopping Rule could count, by day. 100 Companies are the first 50 and the 50
    largest of the added ones."""
    inputs = json.loads(INPUT.read_text(encoding="utf-8"))
    with FLOATS.open(encoding="utf-8", newline="") as file:
        floats = {
            row["ticker"]: np.log(float(row["public_float"]))
            for row in csv.DictReader(file)
            if row["chosen"] == "yes"
        }
    first = [(t, i) for i, own in FIRST_VALIDATION_GROUP.items() for t in own]
    added = [(t, i) for i, own in ADDED_COMPANIES.items() for t in own]
    added = sorted(added, key=lambda each: -floats[each[0]])[: case.companies - len(first)]
    level = {
        industry: np.mean([floats[ticker] for ticker in own])
        for industry, own in FIRST_VALIDATION_GROUP.items()
    }
    found = []
    for ticker, industry in [*first, *added]:
        is_first = (ticker, industry) in first
        sd = inputs["percent_sd"][industry]
        sd *= np.exp(inputs["size_slope"] * (floats[ticker] - level[industry]))
        if case.volatility == "watch" and not is_first:
            sd *= inputs["watch_group_ratio"]
        since = COUNTED_AFTER + timedelta(days=1) if is_first else LARGER_GROUP_FROM
        for weeks in (52, 104):
            for text in inputs["results_days"][ticker]:
                day = date.fromisoformat(text) + timedelta(weeks=weeks)
                if since <= day <= ENDS_ON - KNOWN_AFTER:
                    found.append(_Call(day, ticker, industry, float(sd)))
    return sorted(found, key=lambda call: (call.day, call.ticker))


@cache
def _draws(weeks: int) -> np.ndarray:
    """How often each week is in each of the draws the validation makes."""
    rng = random.Random(returns.BOOTSTRAP_SEED)
    counts = np.zeros((returns.BOOTSTRAP_DRAWS, weeks), dtype=np.float32)
    for draw in counts:
        for week in rng.choices(range(weeks), k=weeks):
            draw[week] += 1
    return counts


def lower_end(weeks: np.ndarray, flagged: np.ndarray, percent: np.ndarray) -> float | None:
    """The lower end of `returns.increment_interval` for the calls the baseline keeps, or None. An
    effect shifts it by as much, and never decides whether there is one."""
    _, week = np.unique(weeks, return_inverse=True)
    number = int(week.max()) + 1
    if (
        flagged.sum() < returns.MIN_NEWLY_AVOIDED
        or len(np.unique(week[flagged])) < returns.MIN_NEWLY_AVOIDED_WEEKS
        or min(flagged.sum(), (~flagged).sum()) < returns.MIN_CALLS_PER_SIDE
        or number < returns.MIN_WEEKS
    ):
        return None
    by_week = [
        np.bincount(week, values, number)
        for side in (flagged, ~flagged)
        for values in (side * 1.0, side * percent)
    ]
    avoided, avoided_sum, kept, kept_sum = (_draws(number) @ np.stack(by_week, axis=1)).T
    known = (avoided > 0) & (kept > 0)
    if (~known).sum() > returns.MAX_SKIPPED_SHARE * len(known):
        return None
    spreads = kept_sum[known] / kept[known] - avoided_sum[known] / avoided[known]
    return float(np.percentile(spreads, 2.5))


def simulate(case: Case) -> list[dict[str, Any]]:
    """One row for each number of calls to decide at."""
    calls = calls_of(case)
    kurtosis = json.loads(INPUT.read_text(encoding="utf-8"))["kurtosis"]
    # Student's t with the kurtosis of the real returns, scaled to a variance of 1.
    freedom = 4 + 6 / (kurtosis - 3)
    sd = np.array([call.sd for call in calls])
    weeks = np.array([year * 100 + week for year, week, _ in (c.day.isocalendar() for c in calls)])
    clusters = np.array(
        [week * 2 + (c.industry == "software") for week, c in zip(weeks, calls, strict=True)]
    )
    _, cluster = np.unique(clusters, return_inverse=True)
    number = int(cluster.max()) + 1

    quarters = np.full((len(DECIDED_AT), RUNS), np.inf)
    lows = np.full((len(DECIDED_AT), RUNS), -np.inf)
    for run in range(RUNS):
        rng = np.random.default_rng([SEED, run])
        chance, measured = rng.random(len(calls)), rng.random(len(calls)) < MEASURED
        noise = rng.standard_t(freedom, len(calls)) * np.sqrt((freedom - 2) / freedom)
        shared = rng.standard_normal(number)
        avoided_already = (chance >= case.newly_avoided_share) & (
            chance < case.newly_avoided_share + BASELINE_AVOIDS
        )
        kept = np.flatnonzero(measured & ~avoided_already)
        flagged = chance[kept] < case.newly_avoided_share
        noise = _correlated(noise[kept], cluster[kept], shared, case.same_week_correlation)
        percent = noise * sd[kept]
        newly = np.cumsum(flagged)
        for row, needed in enumerate(DECIDED_AT):
            for end in range(int(np.searchsorted(newly, needed)) + 1, len(kept) + 1):
                low = lower_end(weeks[kept][:end], flagged[:end], percent[:end])
                if low is not None:
                    known_on = calls[kept[end - 1]].day + KNOWN_AFTER
                    quarters[row, run] = (known_on.year - 2027) * 4 + (known_on.month + 2) // 3
                    lows[row, run] = low
                    break
    return [
        asdict(case)
        | {
            "decided_at": needed,
            "median_quarter": _quarter(np.sort(quarters[row])[RUNS // 2]),
            "quarter_of_90_percent": _quarter(np.sort(quarters[row])[int(RUNS * 0.9)]),
            "no_decision": f"{np.isinf(quarters[row]).mean():.3f}",
        }
        | {f"kept_at_{effect:g}": f"{(lows[row] + effect > 0).mean():.3f}" for effect in EFFECTS}
        for row, needed in enumerate(DECIDED_AT)
    ]


def _correlated(
    noise: np.ndarray, cluster: np.ndarray, shared: np.ndarray, correlation: float
) -> np.ndarray:
    """`noise` with that correlation among the calls of one week and industry. A negative one is
    limited to what the number of calls allows."""
    if correlation >= 0:
        return np.sqrt(correlation) * shared[cluster] + np.sqrt(1 - correlation) * noise
    size = np.bincount(cluster, minlength=len(shared)).clip(1)
    taken = np.minimum(1, size * -correlation / (1 - correlation))
    mean = np.bincount(cluster, noise, len(shared)) / size
    left = np.where(taken < size, 1 - taken / size, 1)
    return (noise - ((1 - np.sqrt(1 - taken)) * mean)[cluster]) / np.sqrt(left)[cluster]


def _quarter(number: float) -> str:
    if np.isinf(number):
        return f"not by {ENDS_ON}"
    years, quarter = divmod(int(number) - 1, 4)
    return f"{2027 + years}Q{quarter + 1}"


def main() -> None:
    with ProcessPoolExecutor() as pool:
        rows = [row for found in pool.map(simulate, cases()) for row in found]
    with OUTPUT.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows)} rows to {OUTPUT}")


if __name__ == "__main__":
    main()
