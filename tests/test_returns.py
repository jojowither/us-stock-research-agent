"""Every expected number is worked out by hand from made-up prices."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import product
from statistics import fmean, quantiles

import pytest

from earnings_signals import macro_events
from earnings_signals.returns import (
    Outcome,
    Unmeasurable,
    beta,
    close_before,
    day_after_announcement,
    day_before_announcement,
    group_trading_days,
    peer_relative_return,
    price_change,
    spread,
    spread_change,
    spread_change_interval,
    spread_interval,
    trading_days_of,
)
from stock_agent.db import DailyPrice

# Around Good Friday, 2026-04-03: Wed, Thu, (holiday, weekend,) Mon, Tue, Wed, Thu, Fri, Mon.
DAYS = [date(2026, 4, day) for day in (1, 2, 6, 7, 8, 9, 10, 13)]


def april(day: int, hour: int, minute: int = 0) -> datetime:
    """A moment in UTC; New York is four hours behind in April."""
    return datetime(2026, 4, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("announced_at", "before", "entry"),
    [
        pytest.param(april(8, 11), 7, 9, id="before the open"),
        pytest.param(april(8, 17), 7, 9, id="during trading"),
        pytest.param(april(8, 20), 7, 9, id="at the close, so not after it"),
        pytest.param(april(8, 20, 5), 8, 9, id="after the close"),
        pytest.param(april(10, 11), 9, 13, id="Friday before the open"),
        pytest.param(april(10, 20, 5), 10, 13, id="Friday after the close"),
        pytest.param(april(3, 12), 2, 6, id="on a holiday"),
        pytest.param(april(2, 20, 5), 2, 6, id="the evening before a holiday"),
        pytest.param(april(5, 12), 2, 6, id="on a Sunday"),
        pytest.param(april(9, 3, 30), 8, 9, id="late evening in New York, next day in UTC"),
        pytest.param(april(9, 4, 5), 8, 10, id="just after midnight in New York"),
    ],
)
def test_the_reaction_starts_before_the_announcement_and_entry_is_a_day_after(
    announced_at, before, entry
):
    assert close_before(DAYS, announced_at) == date(2026, 4, before)
    assert day_after_announcement(DAYS, announced_at) == date(2026, 4, entry)


def test_the_close_is_at_four_in_new_york_in_winter_too():
    days = [date(2026, 12, 1), date(2026, 12, 2)]

    assert close_before(days, datetime(2026, 12, 2, 20, 30, tzinfo=UTC)) == days[0]
    assert close_before(days, datetime(2026, 12, 2, 21, 30, tzinfo=UTC)) == days[1]


def test_the_exit_counts_trading_days_and_is_unknown_past_the_stored_ones():
    # Entry on the 6th; five Trading Days later is the 13th, the last one stored.
    assert day_after_announcement(DAYS, april(2, 20, 5), later=5) == date(2026, 4, 13)
    assert day_after_announcement(DAYS, april(2, 20, 5), later=6) is None
    assert day_after_announcement(DAYS, april(13, 20, 5)) is None


def test_the_day_before_the_announcement_ignores_its_time():
    # Accepted after the close on the 8th, and on the Monday after Good Friday.
    assert day_before_announcement(DAYS, april(8, 20, 5)) == date(2026, 4, 7)
    assert day_before_announcement(DAYS, april(6, 20, 5)) == date(2026, 4, 2)
    assert day_before_announcement(DAYS, april(1, 20, 5)) is None


def test_no_close_is_stored_before_an_early_announcement():
    assert close_before(DAYS, april(1, 12)) is None


START, END = date(2026, 4, 7), date(2026, 4, 14)


def closes(**ends: float | None) -> dict[str, dict[date, Decimal]]:
    """Each ticker at 50 on START and at the given price on END, or with no price then."""
    return {
        ticker: {START: Decimal(50)} | ({} if end is None else {END: Decimal(str(end))})
        for ticker, end in ends.items()
    }


def test_the_price_change_is_in_percent():
    assert price_change(closes(OWN=53), "OWN", START, END) == pytest.approx(6)


def test_the_return_is_against_the_mean_of_the_other_companies_with_both_prices():
    # Own +10%. Peers +2, +4, +6, -2 and 0%, mean +2%; GAP has no price on END.
    prices = closes(OWN=55, A=51, B=52, C=53, D=49, E=50, GAP=None)

    value = peer_relative_return(prices, "OWN", list(prices), START, END)

    assert value == pytest.approx(8)


def test_four_peers_are_too_few():
    prices = closes(OWN=55, A=51, B=52, C=53, D=49, GAP=None)

    with pytest.raises(Unmeasurable, match="^fewer than 5 peers with prices$"):
        peer_relative_return(prices, "OWN", list(prices), START, END)


@pytest.mark.parametrize("end", [None, 0])
def test_a_missing_price_is_never_filled_in(end):
    prices = closes(OWN=end, A=51, B=52, C=53, D=49, E=50)

    with pytest.raises(Unmeasurable, match="^no price on a needed Trading Day$"):
        peer_relative_return(prices, "OWN", list(prices), START, END)


def outcome(week: int, value: float, *, avoided: bool) -> Outcome:
    return Outcome(date(2026, 4, 6) + timedelta(weeks=week), avoided, value)


def test_the_spread_is_the_kept_mean_minus_the_avoided_mean():
    outcomes = [
        outcome(0, -3, avoided=True),
        outcome(0, -1, avoided=True),
        outcome(0, 4, avoided=False),
        outcome(1, 0, avoided=False),
        outcome(1, -1, avoided=False),
    ]

    # Kept (4 + 0 - 1) / 3 = 1, avoided -2.
    assert spread(outcomes) == pytest.approx(3)
    assert spread(outcomes[:2]) is None
    assert spread(outcomes[2:]) is None


def test_whole_weeks_are_resampled_not_single_calls():
    """Within each week the kept call beats the avoided one by exactly 1, while the weeks lie
    10 apart: any set of whole weeks gives a spread of 1, single calls would not."""
    outcomes = [
        outcome(week, 10 * week + gain, avoided=gain == 0) for week in range(5) for gain in (0, 1)
    ]

    assert spread_interval(outcomes) == pytest.approx((1, 1))


def test_the_interval_is_the_middle_95_percent_of_the_resampled_spreads():
    losses = (0, 10, 20, 30, 40)
    outcomes = [
        o
        for week, loss in enumerate(losses)
        for o in (outcome(week, -loss, avoided=True), outcome(week, 0, avoided=False))
    ]
    # All 3,125 ways to draw five weeks from five; the spread is the mean loss drawn.
    cuts = quantiles([fmean(draw) for draw in product(losses, repeat=5)], n=40)

    interval = spread_interval(outcomes)

    assert interval == pytest.approx((cuts[0], cuts[-1]), abs=1)
    assert spread_interval(outcomes) == interval


def test_no_interval_from_fewer_than_five_calls_on_a_side_or_four_weeks():
    def calls(weeks: int, avoided: int, kept: int) -> list[Outcome]:
        return [outcome(i % weeks, -1, avoided=True) for i in range(avoided)] + [
            outcome(i % weeks, 1, avoided=False) for i in range(kept)
        ]

    assert spread_interval(calls(4, 5, 5)) is not None
    assert spread_interval(calls(4, 4, 20)) is None
    assert spread_interval(calls(4, 20, 4)) is None
    assert spread_interval(calls(3, 20, 20)) is None
    assert spread_interval([]) is None


@pytest.mark.parametrize(("weeks_with_avoided", "interval"), [(3, (2, 2)), (2, None)])
def test_no_interval_when_many_draws_miss_one_side(weeks_with_avoided, interval):
    """Of five weeks, three hold the avoided calls: (2/5)^5 = 1% of draws miss them all, and
    are left out. With two it is (3/5)^5 = 8%, over the 5% allowed."""
    outcomes = [outcome(week, 1, avoided=False) for week in range(5)]
    outcomes += [outcome(i % weeks_with_avoided, -1, avoided=True) for i in range(6)]

    assert spread_interval(outcomes) == (interval and pytest.approx(interval))


def paired(week: int, *calls: tuple[float, bool, bool]) -> list[tuple[Outcome, Outcome]]:
    """Calls of one week as (return, baseline avoids, baseline plus signals avoids)."""
    return [
        (outcome(week, value, avoided=before), outcome(week, value, avoided=after))
        for value, before, after in calls
    ]


def rules(pairs: list[tuple[Outcome, Outcome]]) -> tuple[list[Outcome], list[Outcome]]:
    return [before for before, _ in pairs], [after for _, after in pairs]


def test_the_spread_change_is_the_combined_spread_minus_the_baselines():
    # Baseline: kept (2 - 2) / 2 = 0 against -4, spread 4. Combined: 2 against -3, spread 5.
    baseline, combined = rules(paired(0, (-4, True, True), (-2, False, True), (2, False, False)))

    assert spread_change(baseline, combined) == pytest.approx(1)
    assert spread_change(baseline[1:], combined[1:]) is None


def test_the_change_is_resampled_with_both_rules_on_the_same_weeks():
    """With one call avoided by both, one by the signals only and one kept, a week's change is
    (avoided + kept) / 2 - newly avoided. It is 1 in every week here, while the spreads differ
    from week to week: rules resampled apart would give a wide interval. Every call is there
    twice, to have ten newly avoided ones."""
    pairs = [
        pair
        for week, (avoided, kept) in enumerate([(-10, 0), (0, 2), (-3, 9), (4, -4), (-20, 30)])
        for pair in paired(
            week,
            *[(avoided, True, True)] * 2,
            *[((avoided + kept) / 2 - 1, False, True)] * 2,
            *[(kept, False, False)] * 2,
        )
    ]
    baseline, combined = rules(pairs)
    low, high = spread_interval(baseline) or (0, 0)

    assert high - low > 10
    assert spread_change_interval(baseline, combined) == pytest.approx((1, 1))


def test_no_change_interval_when_either_rule_has_too_few_calls_or_weeks():
    def interval(weeks: int, avoided: int, newly: int, kept: int):
        kinds = [(-1, True, True)] * avoided + [(-1, False, True)] * newly
        kinds += [(1, False, False)] * kept
        pairs = [pair for i, kind in enumerate(kinds) for pair in paired(i % weeks, kind)]
        return spread_change_interval(*rules(pairs))

    assert interval(4, 8, 12, 8) is not None
    assert interval(4, 4, 12, 8) is None  # the baseline avoids too few
    assert interval(4, 8, 12, 4) is None  # the combined rule keeps too few
    assert interval(3, 12, 12, 12) is None


@pytest.mark.parametrize(
    ("newly", "weeks", "known"), [(10, 4, True), (9, 4, False), (12, 3, False)]
)
def test_a_change_interval_needs_ten_newly_avoided_calls_in_four_weeks(newly, weeks, known):
    pairs = [
        pair
        for week in range(6)
        for pair in paired(week, *[(-2, True, True)] * 2, *[(1, False, False)] * 2)
    ]
    pairs += [pair for i in range(newly) for pair in paired(i % weeks, (-1, False, True))]

    assert (spread_change_interval(*rules(pairs)) is not None) is known


@pytest.mark.parametrize(("weeks_with_avoided", "known"), [(3, True), (2, False)])
def test_no_change_interval_when_many_draws_miss_one_side(weeks_with_avoided, known):
    """Of five weeks, three hold the avoided calls: (2/5)^5 = 1% of draws miss them all. With
    two it is (3/5)^5 = 8%, over the 5% allowed."""
    pairs = [
        pair
        for week in range(5)
        for pair in paired(week, (1, False, False), *[(-1, False, True)] * 2)
        + (paired(week, *[(-2, True, True)] * 3) if week < weeks_with_avoided else [])
    ]

    assert (spread_change_interval(*rules(pairs)) is not None) is known


def test_every_month_has_a_cpi_release_and_every_year_eight_fomc_decisions():
    months = [(year, month) for year in (2026, 2027) for month in range(1, 13)]

    assert [(d.year, d.month) for d in macro_events.CPI_RELEASES] == months
    assert [d.year for d in macro_events.FOMC_DECISIONS] == [2026] * 8 + [2027] * 8
    listed = macro_events.FOMC_DECISIONS + macro_events.CPI_RELEASES
    assert all(d.weekday() < 5 and d <= macro_events.LISTED_UNTIL for d in listed)


def test_a_window_has_a_macro_event_on_its_first_and_last_day_too():
    day = date(2026, 4, 10)  # a CPI release, and the only event that week

    assert macro_events.has_macro_event(day, day + timedelta(days=3))
    assert macro_events.has_macro_event(day - timedelta(days=3), day)
    assert not macro_events.has_macro_event(day - timedelta(days=3), day - timedelta(days=1))
    assert not macro_events.has_macro_event(day + timedelta(days=1), day + timedelta(days=3))


PEERS = ["P1", "P2", "P3", "P4", "P5"]
# 124 days; beta at BETA_END uses the closes from BETA_DAYS[2] on, 121 of them.
BETA_DAYS = [date(2026, 1, 1) + timedelta(days=n) for n in range(124)]
BETA_END = BETA_DAYS[122]


def closes_from(moves: dict[str, list[int]]) -> dict[str, dict[date, Decimal]]:
    """Closes from each share's daily percent moves, one for each of BETA_DAYS."""
    closes: dict[str, dict[date, Decimal]] = {}
    for ticker, percents in moves.items():
        close, closes[ticker] = Decimal(100), {}
        for day, percent in zip(BETA_DAYS, percents, strict=True):
            close *= 1 + Decimal(percent) / 100
            closes[ticker][day] = close
    return closes


def beta_moves() -> dict[str, list[int]]:
    """In turns of four days the Peers' mean moves by 0, 0, 2 and 2 (one of the five by 10), and
    the share by 0, 2, 3 and 5: 1 on average when they stand still, 4 when they rise by 2. The
    slope is (4 - 1) / 2 = 1.5."""
    still = [0] * len(BETA_DAYS)
    return {"OWN": [0, 2, 3, 5] * 31, "P1": [0, 0, 10, 10] * 31} | dict.fromkeys(PEERS[1:], still)


def test_beta_is_the_slope_on_the_peers_mean_daily_return():
    closes = closes_from(beta_moves())

    assert beta(BETA_DAYS, closes, "OWN", ["OWN", *PEERS], BETA_END) == pytest.approx(1.5)


def test_beta_uses_120_returns_and_nothing_after_the_last_close():
    moves = beta_moves()
    # The move into the first of the 121 closes, and the one after the last.
    for outside in (2, 123):
        moves["OWN"][outside] = 90
    closes = closes_from(moves)
    del closes["OWN"][BETA_DAYS[1]]

    assert beta(BETA_DAYS, closes, "OWN", PEERS, BETA_END) == pytest.approx(1.5)
    assert beta(BETA_DAYS[2:], closes, "OWN", PEERS, BETA_END) == pytest.approx(1.5)
    assert beta(BETA_DAYS[3:], closes, "OWN", PEERS, BETA_END) is None
    for inside in (3, 122):
        moves = beta_moves()
        moves["OWN"][inside] = 90
        assert beta(BETA_DAYS, closes_from(moves), "OWN", PEERS, BETA_END) != pytest.approx(1.5)


@pytest.mark.parametrize("day", [2, 60, 122])
def test_there_is_no_beta_with_a_price_of_the_share_missing(day):
    closes = closes_from(beta_moves())
    del closes["OWN"][BETA_DAYS[day]]

    assert beta(BETA_DAYS, closes, "OWN", PEERS, BETA_END) is None


def test_a_day_of_beta_averages_the_peers_with_prices_and_needs_five():
    moves = beta_moves()
    # As the mean of the other five, so leaving it out on a day changes nothing.
    moves["P6"] = [0, 0, 2, 2] * 31
    closes = closes_from(moves)
    del closes["P6"][BETA_DAYS[60]]

    assert beta(BETA_DAYS, closes, "OWN", [*PEERS, "P6"], BETA_END) == pytest.approx(1.5)
    assert beta(BETA_DAYS, closes, "OWN", [*PEERS[:4], "P6"], BETA_END) is None


def test_peers_that_never_move_give_no_beta():
    moves = beta_moves() | {"P1": [0] * len(BETA_DAYS)}

    assert beta(BETA_DAYS, closes_from(moves), "OWN", PEERS, BETA_END) is None


def test_a_halted_share_alone_does_not_close_the_market():
    ten = Decimal(10)
    days = {day: DailyPrice(day, ten, ten, None, 0) for day in DAYS[:2]}

    assert trading_days_of(dict.fromkeys(("A", "B", "C", "D"), days)) == DAYS[:2]
    # The first row has none before it to compare with.
    assert trading_days_of(dict.fromkeys(("A", "B", "C", "D", "E"), days)) == DAYS[:1]


def test_no_price_of_an_added_company_moves_a_trading_day_before_2027():
    def traded(*days: date) -> dict[date, DailyPrice]:
        return {day: DailyPrice(day, Decimal(1), Decimal(1), None, 1) for day in days}

    before, after = date(2026, 12, 30), date(2027, 1, 4)
    prices = {"NVDA": traded(before), "MTSI": traded(before - timedelta(days=1), before, after)}

    assert group_trading_days(prices) == [before, after]
