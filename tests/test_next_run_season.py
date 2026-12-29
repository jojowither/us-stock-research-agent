"""Seam: somebody who runs everything by hand only when the last line says so, through an invented
season of 150 calls. The run below is written from the documented order of work, apart from the
code that names the dates: the first deadline first, `daily` requests a day in New York, `limit`
readings a run."""

import random
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

import pytest

from earnings_signals.calls import EASTERN
from earnings_signals.next_run import Capacity, OpenCall, run_again_by
from earnings_signals.trading_calendar import (
    counting_deadline,
    in_time_deadline,
    is_trading_day,
)

DAILY = 25
# Calls announced on each Trading Day from Monday 2027-01-25 on: 150, up to 17 a day.
A_DAY = [1, 4, 8, 9, 2, 4, 17, 17, 17, 3, 4, 16, 17, 14, 2, 3, 6, 3, 2, 1]
IN_TIME, RULE = "In Time", "the Stopping Rule"


@dataclass
class Season:
    announced: dict[str, datetime]
    expected: dict[str, datetime]
    # The previous transcripts that are still to be fetched.
    missing: set[tuple[str, str]]
    # Those that come more than a week before their estimated day.
    came_early: set[str]
    read_at: dict[str, datetime] = field(default_factory=dict)
    used: dict[object, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.missing |= {(ticker, "2027Q1") for ticker in self.announced}

    def deadline(self, ticker: str, now: datetime) -> datetime | None:
        at = self.announced[ticker]
        ahead = [d for d in (in_time_deadline(at), counting_deadline(at)) if d > now]
        return min(ahead, default=None)

    def run(self, now: datetime, limit: int) -> None:
        there = [t for t, at in self.announced.items() if at <= now and t not in self.read_at]
        due = sorted((d, t) for t in there if (d := self.deadline(t, now)) is not None)
        wanted = [(t, quarter) for _, t in due for quarter in ("2027Q1", "2026Q4")]
        wanted += [(t, "2026Q4") for t in sorted(self.expected, key=self.expected.__getitem__)]
        for item in dict.fromkeys(wanted):
            if item in self.missing and self.used.get(now.date(), 0) < DAILY:
                self.missing.remove(item)
                self.used[now.date()] = self.used.get(now.date(), 0) + 1
        ready = [t for _, t in due if not {(t, "2027Q1"), (t, "2026Q4")} & self.missing]
        for ticker in ready[:limit]:
            self.read_at[ticker] = now

    def line(self, now: datetime, limit: int) -> str:
        calls = []
        for ticker, at in self.announced.items():
            if ticker in self.read_at:
                continue
            is_there = at <= now
            earliest = datetime.combine(
                self.expected[ticker].date() - timedelta(days=7), time(), EASTERN
            )
            quarters = [q for q in ("2026Q4", "2027Q1") if (ticker, q) in self.missing]
            calls.append(
                OpenCall(
                    ticker,
                    "2027Q1",
                    at if is_there else max(now, earliest),
                    for_the_rule=True,
                    is_announced=is_there,
                    expected_on=None if is_there else self.expected[ticker].date(),
                    to_fetch=tuple(quarters),
                )
            )
        used = self.used.get(now.date(), 0)
        return run_again_by(calls, now, Capacity(daily=DAILY, used_today=used, readings=limit))

    def lost(self, kind: str) -> list[str]:
        deadline = in_time_deadline if kind == IN_TIME else counting_deadline
        return [
            t
            for t, at in self.announced.items()
            if self.read_at.get(t, deadline(at)) >= deadline(at)
        ]


def invented_season(seed: int, *, without_previous: int, off: tuple[int, int]) -> Season:
    """Each call is estimated for `off[0]` to `off[1]` days after the day it comes on, and four of
    them for 8 to 12: 2 of 85 past estimates were off by more than a week that way."""
    chance = random.Random(seed)
    announced, expected = {}, {}
    day = datetime(2027, 1, 25, tzinfo=EASTERN)
    for count in A_DAY:
        # Monday 2027-02-15 is a holiday.
        while not is_trading_day(day.date()):
            day += timedelta(days=1)
        for _ in range(count):
            ticker = f"T{len(announced):03}"
            hour, minute = chance.choice([(7, 0), (8, 30), (16, 5), (16, 30)])
            announced[ticker] = day.replace(hour=hour, minute=minute)
            expected[ticker] = day + timedelta(days=chance.randint(*off))
        day += timedelta(days=1)
    early = set(chance.sample(sorted(announced), 4))
    for ticker in sorted(early):
        expected[ticker] = announced[ticker] + timedelta(days=chance.randint(8, 12))
    lacking = chance.sample(sorted(announced), without_previous)
    return Season(announced, expected, {(ticker, "2026Q4") for ticker in lacking}, early)


def date_for(kind: str, line: str) -> datetime | None:
    """The date the line gives for calls of this kind, or else its first one, which is for both."""
    dates = {
        sentence: datetime.strptime(found[1], "%Y-%m-%d %H:%M").replace(tzinfo=EASTERN)
        for sentence in line.split(". ")
        if (found := re.search(r"[Bb]y (\S+ \S+) US Eastern", sentence))
    }
    own = [at for sentence, at in dates.items() if kind in sentence]
    return next(iter([*own, *dates.values()]), None)


LEADS = [timedelta(minutes=30), timedelta(hours=19)]


def follow(season: Season, kind: str, limit: int, lead: timedelta) -> None:
    """Run so long before each named date, or just before it, or at once, when that is past."""
    now = datetime(2027, 1, 11, 20, tzinfo=EASTERN)
    while len(season.read_at) < len(season.announced):
        season.run(now, limit)
        named = date_for(kind, season.line(now, limit))
        if named is None:
            break
        planned = [named - lead, named - timedelta(minutes=30), now + timedelta(minutes=5)]
        now = next(at for at in planned if at > now)


@pytest.mark.parametrize("lead", LEADS, ids=["just before", "the evening before"])
@pytest.mark.parametrize("limit", [15, 45])
@pytest.mark.parametrize("without_previous", [0, 150])
@pytest.mark.parametrize("off", [(-7, 7), (0, 0), (7, 7)], ids=["random", "right", "late"])
def test_following_the_first_date_loses_only_calls_that_came_over_a_week_early(
    off, without_previous, limit, lead
):
    season = invented_season(1, without_previous=without_previous, off=off)
    assert len(season.announced) == 150

    follow(season, IN_TIME, limit, lead)

    assert set(season.lost(IN_TIME)) <= season.came_early


@pytest.mark.parametrize("lead", LEADS, ids=["just before", "the evening before"])
@pytest.mark.parametrize("limit", [15, 45])
@pytest.mark.parametrize("without_previous", [0, 150])
@pytest.mark.parametrize("off", [(-7, 7), (0, 0), (7, 7)], ids=["random", "right", "late"])
@pytest.mark.parametrize("seed", [1, 2])
def test_following_the_rules_date_loses_no_call_for_the_rule(
    seed, off, without_previous, limit, lead
):
    season = invented_season(seed, without_previous=without_previous, off=off)

    follow(season, RULE, limit, lead)

    assert season.lost(RULE) == []
