"""signals-validate on made-up calls and prices, with results worked out by hand."""

import random
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from itertools import count

import psycopg
import pytest
from psycopg.types.json import Jsonb
from signals_api_fixtures import get
from signals_fixtures import OTHER_CALL, as_before_the_logs, change_log
from signals_fixtures import call as made_up_call

from earnings_signals import macro_events, stopping_rule, store, validation
from earnings_signals.calls import EASTERN, Announcement, EpsResult, previous_quarter
from earnings_signals.eps_basis import PairBasis
from earnings_signals.groups import FIRST_VALIDATION_GROUP
from earnings_signals.held_transcript import HoldReason, Verdict
from earnings_signals.outlook_result import NoResult, NoResults
from earnings_signals.reading import instructions_hash
from earnings_signals.release_instructions import release_instructions_hash
from earnings_signals.release_numbers import NotCompared, OutlookState
from earnings_signals.release_reading import (
    Amount,
    FigureName,
    Outlook,
    Range,
    ReleaseReading,
    RevenueAmount,
    RevenueRange,
)
from earnings_signals.signals import (
    VALIDATED_MODEL,
    CallReading,
    CallSignal,
    Evidence,
    Guidance,
    SignalKind,
    Source,
)
from earnings_signals.validation import (
    baseline_avoids,
    rules_avoiding,
)
from earnings_signals.validation_report import (
    CallResult,
    Check,
    Coverage,
    Decision,
    EpsBasisRule,
    Improvement,
    Rule,
    RuleResult,
    SignalCard,
    ValidationReport,
    Weeks,
)
from stock_agent import db
from stock_agent.db import Company, DailyPrice

CHIPS = FIRST_VALIDATION_GROUP["semiconductors"]
SOFTWARE = FIRST_VALIDATION_GROUP["software"]
HOLIDAYS = {
    *(date(2026, month, day) for month, day in ((4, 3), (5, 25), (6, 19), (7, 3), (9, 7))),
    *(date(2026, 11, 26), date(2026, 12, 25), date(2027, 1, 1), date(2027, 1, 18)),
}
# Mondays: five weeks in a row, one chip maker and one software Company announcing in each.
MONDAYS = [date(2026, 4, 6) + timedelta(weeks=week) for week in range(5)]
ACCESSION = "0000000001-26-000001"
CIKS = {ticker: cik for cik, ticker in enumerate((*CHIPS, *SOFTWARE), start=1)}


def weekdays(first: date, last: date) -> list[date]:
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return [day for day in days if day.weekday() < 5 and day not in HOLIDAYS]


def own_eps(gaap: str | None = None, non_gaap: str | None = None) -> dict[str, object]:
    figures = {"eps_gaap": gaap, "eps_non_gaap": non_gaap}
    return {
        name: Amount(value=Decimal(value), quote="Made up.")
        for name, value in figures.items()
        if value is not None
    }


def expecting_eps(
    low: str = "1.00",
    high: str = "1.00",
    basis: str = "eps_non_gaap",
    quarter: str = "2026Q2",
) -> dict[str, object]:
    """A release that expects this EPS for `quarter`, the next one, and the same revenue again."""
    revenue = RevenueRange(low=Decimal(100), high=Decimal(100), quote="Made up.")
    eps = Range(low=Decimal(low), high=Decimal(high), quote="Made up.")
    outlook = {"period": quarter, "revenue": revenue, basis: eps}
    return {
        "gives_outlook": True,
        "revenue": RevenueAmount(value=Decimal(100), quote="Made up."),
        "next_quarter": Outlook.model_validate(outlook),
    }


class Market:
    """Writes made-up rows: every share stays at 100 except for the steps a test adds."""

    def __init__(
        self, conn: psycopg.Connection, last: date, first: date = date(2026, 2, 16)
    ) -> None:
        self.conn = conn
        self.days = weekdays(first, last)
        self.steps: dict[str, list[tuple[date, str]]] = {}
        self.missing: set[tuple[str, date]] = set()
        # Adjusted opens; a day not listed has none.
        self.opens: dict[tuple[str, date], str] = {}
        self.without_volume: set[str] = set()
        # Release Readings of the announced quarters, stored with the prices.
        self.unsaved_readings: dict[tuple[str, str], dict[str, object]] = {}
        self.read_releases: set[tuple[str, str]] = set()
        self.ciks: dict[str, int] = {}
        self.add(*CIKS)

    def add(self, *tickers: str) -> None:
        for ticker in tickers:
            self.ciks[ticker] = cik = len(self.ciks) + 1
            store.add_company(
                self.conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)")
            )

    def step(self, ticker: str, day: date, factor: str) -> None:
        """The share closes at `factor` times the previous close on `day`."""
        self.steps.setdefault(ticker, []).append((day, factor))

    def announce(
        self,
        ticker: str,
        day: date,
        *,
        eps: str | None = "1.10",
        guidance: Guidance | None = Guidance.MAINTAINED,
        flagged: bool = False,
        pre_market: bool = False,
        at: time = time(20, 30),
        read_at: datetime | None = None,
        eps_at: datetime | None = None,
        **reading_fields: object,
    ) -> None:
        """An announcement with its reading and its EPS, in the source against an estimate of 1.00
        and in the Company's own releases against an outlook of 1.00, both non-GAAP. Without `eps`
        the source has none and there is no release of the quarter before. `at` is in UTC, by
        default 16:30 in New York in summer."""
        cik, quarter = self.ciks[ticker], f"2026Q{(day.month + 2) // 3}"
        store.save_announcement(
            self.conn,
            cik,
            Announcement(
                ticker=ticker,
                fiscal_quarter=quarter,
                period_end=date(2026, 3, 31),
                announced_at=datetime.combine(day, at, UTC),
                accession_number=ACCESSION,
                release_text="Made up.",
            ),
        )
        if eps is not None:
            result = EpsResult(
                ticker=ticker,
                period_end=date(2026, 3, 31),
                reported_on=day,
                report_time="pre-market" if pre_market else "post-market",
                reported_eps=Decimal(eps),
                estimated_eps=Decimal("1.00"),
            )
            store.save_eps_results(self.conn, cik, [result], eps_at or datetime.now(UTC))
            read = {"read_at": eps_at or datetime.now(UTC)}
            self.announce_before(ticker, quarter)
            if (ticker, previous_quarter(quarter)) not in self.read_releases:
                self.read_release(
                    ticker, expecting_eps(quarter=quarter) | read, previous_quarter(quarter)
                )
            self.unsaved_readings[ticker, quarter] = own_eps(non_gaap=eps) | read
        if guidance is not None:
            delay = CallSignal(
                kind=SignalKind.CUSTOMER_DELAY,
                new_in_call=True,
                explanation="Made up.",
                evidence=[Evidence(source=Source.CALL, quote="Made up.")],
            )
            reading = CallReading(
                ticker=ticker,
                fiscal_quarter=quarter,
                release_guidance=guidance,
                signals=[delay] if flagged else [],
                model=VALIDATED_MODEL,
                instructions_hash=instructions_hash(),
                had_previous_call=True,
                had_release=True,
                release_accession=ACCESSION,
            ).model_copy(update=reading_fields)
            store.save_reading(self.conn, cik, reading, read_at or datetime.now(UTC))

    def announce_before(self, ticker: str, quarter: str, text: str = "Made up.") -> None:
        """The announcement of the quarter before `quarter`, on a day from which on every test
        has prices: the first of them can be a holiday."""
        stored = store.find_announcements(self.conn, ticker)
        if any(found.fiscal_quarter == previous_quarter(quarter) for found in stored):
            return
        store.save_announcement(
            self.conn,
            self.ciks[ticker],
            Announcement(
                ticker=ticker,
                fiscal_quarter=previous_quarter(quarter),
                period_end=date(2025, 12, 31),
                announced_at=datetime.combine(
                    max(self.days[1], date(2026, 2, 18)), time(21, 30), UTC
                ),
                accession_number=ACCESSION,
                release_text=text,
            ),
        )

    def read_release(self, ticker: str, fields: dict[str, object], quarter: str = "2026Q2") -> None:
        """A Release Reading of a release `announce` stores. `fields` go before those of a reading
        not saved yet."""
        fields = self.unsaved_readings.pop((ticker, quarter), {}) | fields
        self.read_releases.add((ticker, quarter))
        reading = ReleaseReading(
            ticker=ticker,
            fiscal_quarter=quarter,
            gives_outlook=False,
            model=VALIDATED_MODEL,
            instructions_hash=release_instructions_hash(),
            release_accession=ACCESSION,
            read_at=datetime.now(UTC),
        ).model_copy(update=fields)
        store.save_release_reading(self.conn, self.ciks[ticker], reading)

    def save_prices(self) -> None:
        for ticker, quarter in list(self.unsaved_readings):
            self.read_release(ticker, {}, quarter)
        for ticker, cik in self.ciks.items():
            close, prices = Decimal(100), []
            for day in self.days:
                for step_day, factor in self.steps.get(ticker, []):
                    if step_day == day:
                        close *= Decimal(factor)
                if (ticker, day) not in self.missing:
                    # The Share Price is far off, so reading it instead would show.
                    share_price = close * 7 + day.day
                    opened = self.opens.get((ticker, day))
                    # USD 100 million a day, whatever the price.
                    volume = None if ticker in self.without_volume else int(10**8 / share_price)
                    prices.append(
                        DailyPrice(
                            day,
                            share_price,
                            close,
                            None if opened is None else Decimal(opened),
                            volume,
                        )
                    )
            db.save_share_prices(self.conn, cik, prices)
            self.reload(ticker, self.days[-1] + timedelta(days=1))

    def reload(self, ticker: str, day: date) -> None:
        """Its whole price history was stored on `day`, at noon in New York."""
        at = datetime.combine(day, time(12), EASTERN)
        request = db.log_price_request(self.conn, self.ciks[ticker], at, refused=False, size=1)
        db.mark_history_replaced(self.conn, request)


@pytest.fixture
def conn(empty_database):
    with psycopg.connect(empty_database, autocommit=True) as conn:
        store.apply_schema(conn)
        yield conn


def five_weeks(market: Market) -> None:
    """Chip makers miss, cut and then fall 4%; software Companies beat and then rise 2%, the
    first of them with a flagged reading. Each move is on the day after entry, a Wednesday, so
    no other call's five days (Tuesday to Tuesday) contain it."""
    for week, monday in enumerate(MONDAYS):
        market.announce(CHIPS[week], monday, eps="0.90", guidance=Guidance.LOWERED)
        market.step(CHIPS[week], monday + timedelta(days=2), "0.96")
        market.announce(SOFTWARE[week], monday, flagged=week == 0)
        market.step(SOFTWARE[week], monday + timedelta(days=2), "1.02")


def latest_report(conn: psycopg.Connection) -> ValidationReport:
    report = store.latest_report(conn)
    assert report is not None
    return report


def result(
    report: ValidationReport, rule: Rule, weeks: Weeks = Weeks.ALL, days: int = 5
) -> RuleResult:
    [found] = [
        r for r in report.results if (r.rule, r.weeks, r.trading_days) == (rule, weeks, days)
    ]
    return found


def improvement(report: ValidationReport, weeks: Weeks = Weeks.ALL, days: int = 5) -> Improvement:
    [found] = [i for i in report.improvements if (i.weeks, i.trading_days) == (weeks, days)]
    return found


def test_the_report_measures_every_rule_from_stored_rows(conn, capsys):
    # The last exit at 5 days is 2026-05-12; the first two weeks also have 20 days behind them:
    # entry 2026-04-14 and 20 Trading Days later is 2026-05-12.
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert (report.calls, report.excluded, report.models) == (10, {}, [VALIDATED_MODEL])
    assert (report.announced_from, report.announced_to) == (date(2026, 4, 1), MONDAYS[-1])
    assert len(report.results) == 12

    baseline = result(report, Rule.BASELINE)
    assert (baseline.avoided, baseline.kept) == (5, 5)
    assert baseline.avoided_mean == pytest.approx(-4)
    assert baseline.kept_mean == pytest.approx(2)
    assert baseline.spread == pytest.approx(6)
    assert (baseline.spread_low, baseline.spread_high) == pytest.approx((6, 6))
    assert baseline.avoided_lagging_share == 1
    # No share moved in the 20 days before its announcement, so only the fixed 0.05 is left.
    assert baseline.kept_mean_after_costs == pytest.approx(1.95)
    assert baseline.kept_mean_after_hedged_costs == pytest.approx(1.9)

    # The flagged software Company joins the avoided: (5 * -4 + 2) / 6 = -3.
    combined = result(report, Rule.BASELINE_PLUS_SIGNALS)
    assert (combined.avoided, combined.kept) == (6, 4)
    assert combined.avoided_mean == pytest.approx(-3)
    assert combined.spread == pytest.approx(5)
    assert combined.avoided_lagging_share == pytest.approx(5 / 6)
    assert combined.spread_low is None

    signals = result(report, Rule.SIGNALS_ONLY)
    assert (signals.avoided, signals.kept) == (1, 9)
    assert signals.avoided_lagging_share == 0

    # CPI on 04-10 and 05-12 (the last exit day) and FOMC on 04-29 fall in weeks 1, 5 and 4.
    # The one newly avoided call was announced in week 1.
    assert len(report.improvements) == 4
    assert improvement(report).spread_change == pytest.approx(-1)
    assert improvement(report).newly_avoided == 1
    assert improvement(report, Weeks.MACRO).newly_avoided == 1
    assert improvement(report, Weeks.QUIET).newly_avoided == 0
    assert improvement(report, days=20).newly_avoided == 1

    macro, quiet = (result(report, Rule.BASELINE, w) for w in (Weeks.MACRO, Weeks.QUIET))
    assert (macro.avoided, macro.kept, quiet.avoided, quiet.kept) == (3, 3, 2, 2)

    # The macro label comes from the 5-day window, so 20 days are reported for all weeks only.
    twenty = [r.weeks for r in (*report.results, *report.improvements) if r.trading_days == 20]
    assert set(twenty) == {Weeks.ALL}
    secondary = result(report, Rule.BASELINE, days=20)
    assert (secondary.avoided, secondary.kept) == (2, 2)

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("Do the Call Signals help")
    assert lines[2:8] == [
        "- Adding the signals changes the spread by -1.00, 95% interval none (avoided by the "
        "signals alone: 1)",
        f"  {validation.TOO_FEW_NEW}",
        "- published numbers: spread +6.00, 95% interval +6.00 to +6.00 (5 avoided, 5 kept)",
        "  In this sample the avoided calls lagged the kept ones; an early indication only.",
        "- numbers + signals: spread +5.00, 95% interval none (6 avoided, 4 kept)",
        f"  {validation.TOO_SMALL}",
    ]
    assert report.notes[0] == "Measured at 5 days but not at 20: 20 days not over yet (6)."
    assert sum(note.startswith("Not corrected for: ") for note in report.notes) == 7


def test_each_call_left_out_is_counted_once_with_its_reason(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 3, 31))  # before the cutoff's end: not a call at all
    market.announce("NVDA", MONDAYS[0], guidance=None)  # only the earlier quarter was read
    market.announce("AMD", MONDAYS[0], guidance=None)
    market.announce("AVGO", date(2026, 5, 11), guidance=None)  # two reasons, one count
    market.announce("QCOM", date(2026, 5, 5))  # entry 05-06, exit 05-13: one day short
    market.announce("TXN", MONDAYS[0])
    market.missing.add(("TXN", date(2026, 4, 14)))  # its exit
    market.announce("INTC", MONDAYS[0])
    market.missing.add(("INTC", date(2026, 4, 6)))  # the close its reaction starts from
    market.announce("ADI", MONDAYS[0], model="another-model")
    market.announce("MRVL", MONDAYS[0], had_release=False)  # stored by now
    market.announce("ON", MONDAYS[0], had_release=False)
    conn.execute(
        "UPDATE earnings.announcements SET release_text = '' WHERE cik = %s", (CIKS["ON"],)
    )
    market.announce("NXPI", MONDAYS[0], had_previous_call=False)
    market.announce("KLAC", MONDAYS[0], release_accession="0000000001-26-000009")
    market.announce("MCHP", MONDAYS[0])
    conn.execute("DELETE FROM earnings.announcements WHERE cik = %s", (CIKS["MCHP"],))
    market.announce("MU", date(2026, 5, 4), eps=None)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert report.calls == 1
    assert report.excluded == {
        "no reading": 3,
        "read by another model": 1,
        "no earnings release to compare with": 1,
        "read without a text that is stored by now": 1,
        "no previous call to compare with": 1,
        "read with a release replaced since": 1,
        "no announcement for the reading": 1,
        "5 days not over yet": 1,
        "no price on a needed Trading Day": 2,
    }
    assert report.models == [VALIDATED_MODEL]
    assert (
        "The EPS condition is not known, so it does not warn, where no release is stored for the "
        "quarter before: 1 of 1 (MU 2026Q2)."
    ) in report.notes
    # QCOM announced on the second day of MU's window.
    assert "With a Peer announcing between the announcement and the 5-day exit: 1 of 1." in (
        report.notes
    )
    printed = capsys.readouterr().out.splitlines()
    assert [line for line in printed if line in {f"- {note}" for note in report.notes}] == [
        f"- {note}" for note in report.notes
    ]


def test_a_release_reading_of_an_unread_call_changes_no_result(conn):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    market.announce("KLAC", MONDAYS[1], guidance=None)
    market.announce("LRCX", MONDAYS[2], guidance=None)
    market.save_prices()
    assert validation.main([]) == 0
    before = latest_report(conn)

    lower = RevenueRange(low=Decimal(90), high=Decimal(95), quote="Made up.")
    fields: dict[str, object] = {
        "gives_outlook": True,
        "revenue": RevenueAmount(value=Decimal(100), quote="Made up."),
        "next_quarter": Outlook(period="2026Q3", revenue=lower),
    }
    for ticker in ("KLAC", "LRCX"):
        market.read_release(ticker, fields)
    assert validation.main([]) == 0

    after = latest_report(conn)
    assert after.model_dump(exclude={"created_at"}) == before.model_dump(exclude={"created_at"})


def test_only_readings_under_the_current_instructions_are_pooled(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    market.announce("AMD", MONDAYS[0], instructions_hash="older")
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert (report.calls, report.excluded) == (1, {"read under other instructions": 1})


@pytest.mark.parametrize(("pre_market", "avoided"), [(True, 1), (False, 0)])
def test_a_pre_market_release_reacts_from_the_previous_close(conn, pre_market, avoided):
    """The SEC accepted it at 16:30, after a day on which the share fell 20%. That fall is the
    reaction only when the EPS result says the release came before the open."""
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], eps="0.90", pre_market=pre_market)
    market.step("NVDA", MONDAYS[0], "0.80")
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert result(report, Rule.BASELINE).avoided == avoided
    assert (
        "Published before the open but accepted by the SEC later, so the reaction starts from the "
        f"previous Trading Day's close: {avoided} of 1."
    ) in report.notes


def test_a_pre_market_result_of_another_day_does_not_move_the_reaction(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], eps="0.90", pre_market=True)
    conn.execute("UPDATE earnings.eps_results SET reported_on = reported_on + 1")
    market.step("NVDA", MONDAYS[0], "0.80")
    market.save_prices()

    assert validation.main([]) == 0

    assert result(latest_report(conn), Rule.BASELINE).avoided == 0


@pytest.mark.parametrize(("days_earlier", "counted"), [(1, 1), (0, 0)])
def test_a_release_accepted_on_a_later_day_is_counted_in_the_notes(conn, days_earlier, counted):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    conn.execute(
        "UPDATE earnings.eps_results SET reported_on = reported_on - %s::int", [days_earlier]
    )
    market.save_prices()

    assert validation.main([]) == 0

    assert (
        "Accepted by the SEC on a later day than the results were reported, so the reaction may "
        f"miss the first move and no Opening Gap is given: {counted} of 1."
    ) in latest_report(conn).notes


def test_two_calls_in_the_same_days_are_in_each_others_peer_mean(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    market.step("NVDA", date(2026, 4, 8), "1.24")
    market.announce("AMD", MONDAYS[0])
    market.save_prices()

    assert validation.main([]) == 0

    # NVDA +24 against 0; AMD 0 against 24 / 24 peers = 1. Mean (24 - 1) / 2.
    kept_mean = result(latest_report(conn), Rule.BASELINE).kept_mean
    assert kept_mean == pytest.approx(11.5)


def test_the_reaction_counts_for_the_baseline_and_never_as_a_result(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], eps="0.90")
    market.step("NVDA", date(2026, 4, 7), "0.80")  # the entry day
    market.save_prices()

    assert validation.main([]) == 0

    baseline = result(latest_report(conn), Rule.BASELINE)
    assert (baseline.avoided, baseline.avoided_mean) == (1, pytest.approx(0))
    assert (baseline.kept_mean, baseline.spread) == (None, None)


def test_a_fall_after_entry_never_reaches_the_baseline(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], eps="0.90")
    market.step("NVDA", date(2026, 4, 8), "0.80")  # the day after entry
    market.save_prices()

    assert validation.main([]) == 0

    # The EPS is one negative; the later fall must not make a second.
    baseline = result(latest_report(conn), Rule.BASELINE)
    assert (baseline.avoided, baseline.kept_mean) == (0, pytest.approx(-20))


def test_an_event_on_the_announcement_day_makes_a_macro_week(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 4, 10))  # a CPI release; entry 04-13, exit 04-20
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert result(report, Rule.BASELINE, Weeks.MACRO).kept == 1
    assert result(report, Rule.BASELINE, Weeks.QUIET).kept == 0


def test_an_interval_that_includes_zero_is_said_in_plain_words(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    # The avoided chip makers of three weeks now rise instead: 0.96 * 1.10 = +5.6%.
    for week in (0, 2, 4):
        market.step(CHIPS[week], MONDAYS[week] + timedelta(days=2), "1.10")
    market.save_prices()

    assert validation.main([]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[5] == "  The interval includes zero, so this may be chance: no effect is shown."


def newly_avoided_weeks(market: Market, factors: list[str]) -> None:
    """In each week the baseline avoids a chip maker that falls 4% and keeps three software
    Companies: one rises 2%, the other two are flagged and move by the week's factor."""
    for week, (monday, factor) in enumerate(zip(MONDAYS, factors, strict=True)):
        market.announce(CHIPS[week], monday, eps="0.90", guidance=Guidance.LOWERED)
        market.step(CHIPS[week], monday + timedelta(days=2), "0.96")
        market.announce(SOFTWARE[week], monday)
        market.step(SOFTWARE[week], monday + timedelta(days=2), "1.02")
        for ticker in (SOFTWARE[week + 5], SOFTWARE[week + 10]):
            market.announce(ticker, monday, flagged=True)
            market.step(ticker, monday + timedelta(days=2), factor)


def test_signals_that_avoid_weaker_shares_improve_the_spread(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, ["0.98"] * 5)
    market.save_prices()

    assert validation.main([]) == 0

    # Each software Company is among the others' 24 peers: 2 + 4/24 = 2.1667 for the kept one
    # and -2 - (2 - 2)/24 = -2 for the flagged two. Baseline: kept (2.1667 - 4) / 3 = -0.6111
    # against -4, spread 3.3889. Combined: 2.1667 - (-4 - 4) / 3 = 4.8333. The change is 1.4444
    # in every week.
    found = improvement(latest_report(conn))
    assert found.newly_avoided == 10
    assert (found.spread_change, found.low, found.high) == pytest.approx((13 / 9,) * 3)
    lines = capsys.readouterr().out.splitlines()
    assert lines[2] == (
        "- Adding the signals changes the spread by +1.44, 95% interval +1.44 to +1.44 "
        "(avoided by the signals alone: 10)"
    )
    assert lines[3] == (
        "  In this sample the signals improved on the published numbers alone; an early "
        "indication only."
    )


@pytest.mark.parametrize(
    ("factors", "words"),
    [
        (["0.98", "1.10"] * 2 + ["0.98"], "The interval includes zero, so the change may be"),
        (["1.10"] * 5, "In this sample the signals made the result worse"),
    ],
)
def test_no_improvement_is_said_in_plain_words(conn, capsys, factors, words):
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, factors)
    market.save_prices()

    assert validation.main([]) == 0

    assert capsys.readouterr().out.splitlines()[3].strip().startswith(words)


def test_signals_that_avoid_nothing_new_changed_nothing(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    # Flagged, and avoided by the baseline already.
    market.announce("NVDA", MONDAYS[0], eps="0.90", guidance=Guidance.LOWERED, flagged=True)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    found = improvement(report)
    assert (found.newly_avoided, found.spread_change, found.low, found.high) == (0, 0, None, None)
    # NVDA's exit is 2026-04-14, after the CPI release on 04-10: no quiet week has a call.
    assert improvement(report, Weeks.QUIET).spread_change is None
    assert "  The signals changed nothing:" in capsys.readouterr().out


def card(report: ValidationReport) -> SignalCard:
    assert report.card is not None
    return report.card


def twenty_newly_avoided(
    market: Market, factor: str = "0.98", without_eps: Sequence[str] = ()
) -> None:
    """From January 2027, five software Companies a week that the baseline keeps: four flagged,
    which then move by `factor`, and one that rises 2%. All are read, and have EPS, a day later."""
    for week in range(5):
        monday = date(2027, 1, 4) + timedelta(weeks=week)
        for index, ticker in enumerate(SOFTWARE[5 * week : 5 * week + 5]):
            later = datetime.combine(monday + timedelta(days=1), time(12), UTC)
            eps = None if ticker in without_eps else "1.10"
            market.announce(ticker, monday, flagged=index > 0, eps=eps, read_at=later, eps_at=later)
            market.step(ticker, monday + timedelta(days=2), factor if index else "1.02")


@pytest.fixture
def run_on(monkeypatch) -> Callable[[date], None]:
    """Sets the day of the next runs; each of them is a minute after the one before."""

    def set_day(day: date) -> None:
        minutes = count()
        noon = datetime.combine(day, time(17), UTC)
        monkeypatch.setattr(validation, "_now", lambda: noon + timedelta(minutes=next(minutes)))

    set_day(date(2027, 3, 1))
    return set_day


@pytest.fixture(autouse=True)
def twenty_needed(monkeypatch) -> None:
    """A shorter season than the real rule asks for, which test_stopping_rule.py holds."""
    monkeypatch.setattr(stopping_rule, "NEEDED", 20)


@pytest.fixture
def confirmed(monkeypatch) -> None:
    monkeypatch.setattr(stopping_rule, "CONFIRMED_ON", date(2026, 12, 26))


# The fifth Trading Day after the entry of the last week's calls.
KNOWN_ON = date(2027, 2, 9)


def test_a_due_decision_is_not_stored_as_made_before_the_rule_is_confirmed(
    conn, capsys, run_on, monkeypatch
):
    monkeypatch.setattr(stopping_rule, "CONFIRMED_ON", None)
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    twenty_newly_avoided(market)
    market.save_prices()

    assert validation.main([]) == 0

    found = card(latest_report(conn))
    assert (found.decision, found.decided_on, found.decided_by) == (Decision.DUE, None, None)
    assert found.due_since == KNOWN_ON
    printed = capsys.readouterr().out
    assert (
        "- Decision: due since 2027-02-09, waits for the developer's confirmation of the rule."
        in printed
    )
    assert "PROPOSAL: the developer still has to confirm this stopping rule" in printed
    assert "- The rule as proposed: one decision" in printed
    assert "- Increment (interim, no decision): +" in printed

    # Confirmed long after the calls were known: decided then, and the card says so.
    monkeypatch.setattr(stopping_rule, "CONFIRMED_ON", date(2027, 6, 1))
    assert validation.main([]) == 0
    found = card(latest_report(conn))
    assert (found.decision, found.known_at_confirmation) == (Decision.KEEP, 20)
    said = "on 2027-06-01. Newly avoided calls known by then: 20, which weakens the test."
    assert said in capsys.readouterr().out


@pytest.mark.parametrize(
    ("factor", "decision", "words"),
    [
        ("0.98", Decision.KEEP, "the score stays as a filter"),
        ("1.05", Decision.RETIRE, "the score is retired and the quotes stay"),
    ],
)
def test_the_one_decision_is_stored_and_printed(
    conn, capsys, run_on, confirmed, factor, decision, words
):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    twenty_newly_avoided(market, factor)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    found = card(report)
    assert (found.decision, found.decided_by) == (decision, report.increment)
    assert found.decided_on == report.created_at.astimezone(EASTERN).date()
    assert (found.increment.flagged, found.increment.unflagged) == (20, 5)
    printed = capsys.readouterr().out
    assert (
        f"- Decision of {found.decided_on}, made once from the calls known on 2027-02-09: {words}."
        in printed
    )
    assert "on 2026-12-26. Newly avoided calls known by then: 0." in printed
    assert "PROPOSAL" not in printed
    assert "interim" not in printed


def test_the_decision_waits_until_every_whole_history_is_newer_than_the_last_measured_day(
    conn, capsys, run_on, confirmed
):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    twenty_newly_avoided(market)
    market.save_prices()
    conn.execute("DELETE FROM price_requests")
    # On the last day itself its close may be missing. The chip makers are no Peers of these calls.
    late = SOFTWARE[:2]
    for ticker in SOFTWARE:
        market.reload(ticker, KNOWN_ON + timedelta(days=ticker not in late))

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert (card(report).decision, card(report).decided_on) == (Decision.NOT_YET, None)
    assert note_starting(report, "The stopping rule could decide now, but waits") == (
        "The stopping rule could decide now, but waits until the whole price history of every "
        "share it uses was stored after 2027-02-09, the last day it measures. Run `uv run "
        f"stock-ingest-prices {' '.join(sorted(late))}`, at most 50 of them an hour, and then "
        "`uv run signals-validate`."
    )
    assert "- Decision: none yet." in capsys.readouterr().out

    for ticker in late:
        market.reload(ticker, date(2027, 2, 27))
    assert validation.main([]) == 0

    report = latest_report(conn)
    assert card(report).decision is Decision.KEEP
    assert not [note for note in report.notes if "could decide now" in note]


def test_the_report_says_how_old_the_oldest_whole_history_is(conn, run_on):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    twenty_newly_avoided(market)
    market.save_prices()
    conn.execute("DELETE FROM price_requests")
    for ticker in market.ciks:
        market.reload(ticker, date(2027, 2, 19 if ticker == "AMD" else 20))
    market.reload("NVDA", date(2027, 2, 21))

    def oldest() -> str:
        assert validation.main([]) == 0
        [found] = [n for n in latest_report(conn).notes if "A later correction of an older" in n]
        return found

    # The report is of 2027-03-01.
    assert oldest() == (
        "The oldest whole price history, of AMD, was stored on 2027-02-19, 10 days before this "
        "report. A later correction of an older day is not in these prices."
    )

    # As for prices stored before requests were logged.
    conn.execute("DROP TABLE price_requests")
    assert oldest() == (
        f"Of {len(market.ciks)} Companies it is not known when the whole history was last stored. "
        "A later correction of an older day is not in these prices."
    )


def test_the_decision_survives_late_eps_and_older_reports(conn, run_on, confirmed):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    twenty_newly_avoided(market)
    market.save_prices()
    assert validation.main([]) == 0
    first = latest_report(conn)
    decided = (card(first).decision, card(first).decided_on, card(first).decided_by)
    assert decided[0] is Decision.KEEP

    # Announced before the twenty, with EPS only after them: it would now be one of the first.
    announced_on = date(2026, 12, 28)
    market.announce(
        "NVDA",
        announced_on,
        flagged=True,
        read_at=datetime.combine(announced_on, time(22), UTC),
        eps_at=datetime(2027, 2, 20, tzinfo=UTC),
    )
    market.step("NVDA", date(2026, 12, 30), "3")
    market.save_prices()
    # Two reports stored since: by a version without a card, and in a form nobody can read.
    without_card = first.model_dump(mode="json", exclude={"card", "increment", "coverage"})
    for days, body in ((1, without_card), (2, {"made": "up"})):
        conn.execute(
            "INSERT INTO earnings.validation_reports VALUES (%s, %s)",
            (first.created_at + timedelta(microseconds=days), Jsonb(body)),
        )
    for _ in range(2):
        assert validation.main([]) == 0
        again = card(latest_report(conn))
        assert (again.decision, again.decided_on, again.decided_by) == decided
        assert again.increment.flagged == 21
        assert again.increment != again.decided_by


def test_a_call_waits_off_the_card_while_a_release_it_needs_is_not_read(
    conn, capsys, run_on, confirmed
):
    """Ten calls whose releases of the quarter before are unread would have made twenty, and a
    decision, before their misses were known and the baseline avoided them."""
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    late = [ticker for week in range(5) for ticker in SOFTWARE[5 * week + 1 : 5 * week + 3]]
    twenty_newly_avoided(market, without_eps=late)
    for week in range(5):  # A reaction below zero, the baseline's other warning.
        for ticker in late[2 * week : 2 * week + 2]:
            market.announce_before(ticker, "2026Q1")
            market.step(ticker, date(2027, 1, 5) + timedelta(weeks=week), "0.9")
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    found = card(report)
    assert (found.decision, len(found.waiting_for_release)) == (Decision.NOT_YET, 10)
    assert {(w.ticker, w.fiscal_quarter, w.release_of) for w in found.waiting_for_release} == {
        (ticker, "2026Q1", "2025Q4") for ticker in late
    }
    assert found.increment.flagged == 10
    # The main result and the increment of all calls take them as they stand.
    assert report.increment is not None
    assert (improvement(report).newly_avoided, report.increment.flagged) == (20, 20)
    printed = capsys.readouterr().out
    assert f"{late[0]} 2026Q1 for the release of 2025Q4" in printed

    arrived = {"read_at": datetime(2027, 3, 1, 12, tzinfo=UTC)}
    for ticker in late:
        market.read_release(ticker, expecting_eps(quarter="2026Q1") | arrived, "2025Q4")
    run_on(date(2027, 3, 20))
    assert validation.main([]) == 0
    # Now that there is an outlook, their own releases are needed too.
    found = card(latest_report(conn))
    assert {(w.fiscal_quarter, w.release_of) for w in found.waiting_for_release} == {
        ("2026Q1", "2026Q1")
    }
    assert len(found.waiting_for_release) == 10

    for ticker in late:
        market.read_release(ticker, own_eps(non_gaap="0.90") | arrived, "2026Q1")
    assert validation.main([]) == 0

    found = card(latest_report(conn))
    assert (found.decision, found.waiting_for_release) == (Decision.NOT_YET, [])
    assert (found.increment.flagged, found.increment.overlap) == (10, 10)


def after(days: int) -> datetime:
    """13:00 in New York, `days` after an announcement on 2027-01-04."""
    return datetime.combine(date(2027, 1, 4) + timedelta(days=days), time(17), UTC)


def versions(conn: psycopg.Connection) -> list[tuple[int, int | None, bool]]:
    """Of the one measured call: from which day after its announcement it counts, until which, and
    whether the baseline avoids it then."""
    stored = validation._load(conn)
    calls, _ = validation.measure(stored)
    [call] = [call.result for call in calls]
    known = validation.known_calls(stored, calls)
    # Without a day to end on, a version is the call as it is measured now.
    assert [one.call for one in known if one.replaced_on is None] in ([], [call])

    def days(day: date) -> int:
        return (day - date(2027, 1, 4)).days

    return [
        (
            days(one.known_on),
            None if one.replaced_on is None else days(one.replaced_on),
            Rule.BASELINE in one.call.avoided_by,
        )
        for one in known
    ]


@pytest.mark.parametrize(
    ("before_read", "own_read", "expected"),
    [
        # The fifth day after the entry is eight after the announcement.
        pytest.param(-60, 1, [(8, None, True)], id="both before the fifth day"),
        pytest.param(3, 20, [(20, None, True)], id="its own later"),
        pytest.param(90, 1, [(90, None, True)], id="the one before later"),
        pytest.param(None, 1, [], id="the one before never"),
        pytest.param(1, None, [], id="its own never"),
    ],
)
def test_a_call_counts_from_the_day_both_releases_are_read(conn, before_read, own_read, expected):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    market.announce("NVDA", date(2027, 1, 4), eps=None, read_at=after(1))
    market.announce_before("NVDA", "2026Q1")
    market.step("NVDA", date(2027, 1, 5), "0.9")
    if before_read is not None:
        read = {"read_at": after(before_read)}
        market.read_release("NVDA", expecting_eps(quarter="2026Q1") | read, "2025Q4")
    if own_read is not None:
        read = {"read_at": after(own_read)}
        market.read_release("NVDA", own_eps(non_gaap="0.90") | read, "2026Q1")
    market.save_prices()

    assert versions(conn) == expected


@pytest.mark.parametrize(
    "before",
    [
        pytest.param({}, id="gives no outlook"),
        pytest.param(
            {"gives_outlook": True, "refused": [FigureName.NEXT_QUARTER_EPS_NON_GAAP]},
            id="its outlook refused",
        ),
    ],
)
def test_a_call_does_not_wait_for_its_own_release_when_that_can_change_nothing(conn, before):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    market.announce("NVDA", date(2027, 1, 4), eps=None, read_at=after(1))
    market.announce_before("NVDA", "2026Q1")
    market.read_release("NVDA", before | {"read_at": after(-9)}, "2025Q4")
    market.save_prices()

    assert versions(conn) == [(8, None, False)]


def test_a_quarter_before_without_a_release_is_settled(conn):
    """Dated by its 10-Q, so stored with an empty text."""
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    market.announce("NVDA", date(2027, 1, 4), eps=None, read_at=after(1))
    market.announce_before("NVDA", "2026Q1", text="")
    market.save_prices()

    assert versions(conn) == [(8, None, False)]
    condition = validation.measure(validation._load(conn))[0][0].result.eps_condition
    assert condition.not_known is NoResults.NO_RELEASE_BEFORE


def test_an_announcement_of_the_quarter_before_that_arrives_late_does_not_rewrite_the_past(conn):
    """The call counted without it until then; from then on it waits for the reading."""
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    market.announce("NVDA", date(2027, 1, 4), read_at=after(1), eps="0.90", eps_at=after(1))
    market.step("NVDA", date(2027, 1, 5), "0.9")
    market.save_prices()
    change_history(conn, "2025Q4", after(30))
    change_log(
        conn,
        "UPDATE earnings.release_reading_log SET read_at = %s WHERE fiscal_quarter = '2025Q4'",
        [after(40)],
    )

    assert versions(conn) == [(8, 30, False), (40, None, True)]


def change_history(conn: psycopg.Connection, quarter: str, recorded_at: datetime) -> None:
    """As if the announcement of `quarter` had arrived then."""
    conn.execute("ALTER TABLE earnings.source_history DISABLE TRIGGER USER")
    conn.execute(
        "UPDATE earnings.source_history SET recorded_at = %s"
        " WHERE source = 'announcements' AND item = %s",
        [recorded_at, quarter],
    )
    conn.execute("ALTER TABLE earnings.source_history ENABLE TRIGGER USER")


def test_the_sources_eps_that_arrives_late_moves_the_reaction_from_that_day_on(conn):
    """It says the release came before the open, so the day's fall belongs to the reaction."""
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    market.announce(
        "NVDA",
        date(2027, 1, 4),
        at=time(21, 30),
        read_at=after(1),
        eps_at=after(20),
        pre_market=True,
    )
    market.step("NVDA", date(2027, 1, 4), "0.9")
    market.read_release("NVDA", own_eps(non_gaap="0.90") | {"read_at": after(1)}, "2026Q1")
    market.save_prices()
    change_log(
        conn,
        "UPDATE earnings.release_reading_log SET read_at = %s WHERE fiscal_quarter = '2025Q4'",
        [after(1)],
    )

    assert versions(conn) == [(8, 20, False), (20, None, True)]


def test_a_later_reading_of_a_release_changes_no_counted_call(conn, run_on):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    market.announce("NVDA", date(2027, 1, 4), read_at=after(1), eps="0.90", eps_at=after(1))
    market.step("NVDA", date(2027, 1, 5), "0.9")
    market.save_prices()
    assert validation.main([]) == 0
    before = latest_report(conn)

    # It finds a lower outlook, which the reported figure would meet.
    again = expecting_eps("0.80", "0.80", quarter="2026Q1") | {"read_at": after(30)}
    market.read_release("NVDA", again, "2025Q4")
    assert validation.main([]) == 0

    assert latest_report(conn).measured == before.measured
    assert card(latest_report(conn)).increment == card(before).increment
    assert versions(conn) == [(8, None, True)]


def test_a_condition_that_was_waiting_in_a_report_is_not_named_as_changed(conn, run_on):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    market.announce("NVDA", date(2027, 1, 4), eps=None, read_at=after(1))
    market.announce_before("NVDA", "2026Q1")
    market.save_prices()
    assert validation.main([]) == 0

    market.read_release("NVDA", {"read_at": after(30)}, "2025Q4")
    assert validation.main([]) == 0

    assert only_call(conn).eps_condition.waits_for is None
    assert not any("no longer what it was" in note for note in latest_report(conn).notes)


def test_a_condition_that_a_replaced_release_changed_is_named(conn, capsys, run_on):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    for ticker in ("NVDA", "AMD"):
        market.announce(ticker, date(2027, 1, 4), read_at=after(1), eps="0.90", eps_at=after(1))
        market.step(ticker, date(2027, 1, 5), "0.9")
    market.save_prices()
    assert validation.main([]) == 0
    named = "no longer what it was when a report first had it settled"
    assert named not in capsys.readouterr().out

    corrected = "0000000001-26-000002"
    conn.execute(
        "UPDATE earnings.announcements SET accession_number = %s"
        " WHERE cik = %s AND fiscal_quarter = '2025Q4'",
        [corrected, CIKS["NVDA"]],
    )
    # Until it is read the call waits; after that it counts from the day of the new reading.
    assert validation.main([]) == 0
    assert [w.ticker for w in card(latest_report(conn)).waiting_for_release] == ["NVDA"]
    read = {"read_at": after(30), "release_accession": corrected}
    market.read_release("NVDA", expecting_eps("0.80", quarter="2026Q1") | read, "2025Q4")
    for _ in range(2):  # Not only in the first report after it.
        assert validation.main([]) == 0
        [note] = [note for note in latest_report(conn).notes if named in note]
        assert note.endswith("NVDA 2026Q1 (settled in the report of 2027-03-01).")


def test_a_call_read_after_its_fifth_day_is_in_the_main_result_and_not_on_the_card(
    conn, capsys, run_on
):
    """Whoever reads it then has seen what it would show."""
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    twenty_newly_avoided(market)
    fifth_close = datetime(2027, 1, 12, 21, tzinfo=UTC)
    for ticker, minutes in (("NVDA", -1), ("AMD", 0)):
        read_at = fifth_close + timedelta(minutes=minutes)
        market.announce(ticker, date(2027, 1, 4), flagged=True, read_at=read_at, eps_at=read_at)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    found = card(report)
    assert improvement(report).newly_avoided == 22
    assert (found.increment.flagged, found.read_too_late, found.waiting_for_release) == (21, 1, [])
    assert (
        "- Measured but never counted, since they were read only after the close of their fifth "
        "Trading Day, or the time of the reading is not proven: 1."
    ) in capsys.readouterr().out


def test_a_reading_from_the_old_tables_is_never_in_time_nor_on_the_card(conn, run_on):
    """Anyone who can write to the database could give one an early time."""
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    at = datetime(2027, 1, 5, 12, tzinfo=UTC)
    market.announce("NVDA", date(2027, 1, 4), flagged=True, read_at=at, eps=None)
    market.save_prices()
    as_before_the_logs(conn)
    store.apply_schema(conn)

    assert validation.main([]) == 0

    call = only_call(conn)
    assert (call.read_at, call.migrated, call.in_time) == (at, True, False)
    report = latest_report(conn)
    found = card(report)
    assert improvement(report).newly_avoided == 1
    assert (found.in_time, found.increment.flagged, found.read_too_late) == (0, 0, 1)
    assert report.coverage is not None
    assert [(week.read, week.in_time) for week in report.coverage] == [(1, 0)]
    (listed,) = get("/signals/calls?group=validation").json()["calls"]
    (own,) = get("/signals/calls/NVDA").json()
    assert (listed["in_time"], own["in_time"]) == (False, False)


def test_a_decision_that_cannot_be_read_is_never_made_again(conn, capsys):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    twenty_newly_avoided(market)
    market.save_prices()
    stored = {"card": {"decision": "retire", "decided_on": None}}
    conn.execute("INSERT INTO earnings.validation_reports VALUES (now(), %s)", (Jsonb(stored),))

    assert validation.main([]) == 1

    assert "the decision on the Caution Score is stored in a form" in error_line(capsys)


def test_the_calls_seen_before_the_rule_are_in_the_increment_and_not_on_the_card(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, ["0.98"] * 5)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert report.increment is not None
    # 2.1667 for the kept one of each week and -2 for the flagged two.
    assert (report.increment.flagged, report.increment.unflagged) == (10, 5)
    assert report.increment.value == pytest.approx(25 / 6)
    found = card(report)
    assert (found.announced, found.in_time, found.increment.flagged) == (0, 0, 0)
    assert (found.decision, found.fixed_on) == (Decision.NOT_YET, date(2026, 12, 25))
    printed = capsys.readouterr().out
    assert (
        "- All measured calls: +4.17, 95% interval +4.17 to +4.17 (10 flagged (weeks: 5), 5 not "
        "flagged, overlap 0)"
    ) in printed
    assert (
        "- Definition fixed on 2026-12-25, its EPS condition on 2026-12-28. Comparisons in"
    ) in printed
    assert "- Newly avoided: 0 of the 20 calls needed. Not In Time among them" in printed
    assert "- Increment (interim, no decision): 0 flagged" in printed
    assert "no effect: 40 calls can only show a difference of about 4 points" in printed
    assert "the 20 of the stopping rule come from fewer seasons" in printed


def test_with_full_overlap_the_summary_says_there_is_nothing_to_measure(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], eps="0.90", guidance=Guidance.LOWERED, flagged=True)
    market.announce("AMD", MONDAYS[0])
    market.save_prices()

    assert validation.main([]) == 0

    increment = latest_report(conn).increment
    assert increment is not None
    assert (increment.overlap, increment.value) == (1, None)
    assert (
        "- All measured calls: 0 flagged (weeks: 0), 1 not flagged, overlap 1\n"
        "  There is no increment to measure, which is not an increment of 0:"
    ) in capsys.readouterr().out


def test_the_comparisons_are_every_interval_the_report_has(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    market.save_prices()

    assert validation.main([]) == 0

    # Each interval is stored as its lower end, known or not.
    text = latest_report(conn).model_dump_json()
    assert card(latest_report(conn)).comparisons == text.count('"low":') + text.count(
        '"spread_low":'
    )


def test_a_decision_adds_no_comparison(conn, run_on, confirmed):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    twenty_newly_avoided(market)
    market.save_prices()
    assert validation.main([]) == 0

    report = latest_report(conn)

    text = report.model_dump_json(exclude={"card": {"decided_by"}})
    assert card(report).decided_by is not None
    assert card(report).comparisons == text.count('"low":') + text.count('"spread_low":')


def test_the_coverage_counts_every_announced_call_by_week_and_industry(conn, capsys):
    market = Market(conn, last=date(2026, 12, 28), first=date(2026, 11, 2))
    sunday, monday, friday = date(2026, 12, 27), date(2026, 12, 28), date(2027, 1, 1)
    # Only the Sunday's entry day has a price yet. That of the Friday, a holiday, is 2027-01-04.
    market.announce("NVDA", sunday, eps=None, read_at=datetime(2026, 12, 28, 12, tzinfo=UTC))
    market.announce("AMD", monday, eps=None, read_at=datetime(2026, 12, 29, 20, 59, tzinfo=UTC))
    market.announce("AVGO", friday, eps=None, read_at=datetime(2027, 1, 4, 20, 59, tzinfo=UTC))
    market.announce("QCOM", friday, eps=None, model="another-model")
    market.announce("TXN", friday, eps=None, read_at=datetime(2027, 1, 4, 21, tzinfo=UTC))
    # Late on a Sunday in New York, but Monday in UTC.
    market.announce("MSFT", monday, at=time(3), eps=None, guidance=None)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    chips, software = "semiconductors", "software"
    assert report.coverage == [
        Coverage(industry=chips, week=date(2026, 12, 21), announced=1, read=1, in_time=1),
        Coverage(industry=software, week=date(2026, 12, 21), announced=1, read=0, in_time=0),
        Coverage(industry=chips, week=date(2026, 12, 28), announced=4, read=3, in_time=2),
    ]
    assert (card(report).announced, card(report).in_time) == (6, 3)
    lines = capsys.readouterr().out.splitlines()
    start = lines.index("week of      semiconductors         software")
    assert lines[start + 1 : start + 4] == [
        "2026-12-21       1 of 1 (1)       0 of 1 (0)",
        "2026-12-28       3 of 4 (2)                -",
        "all              4 of 5 (3)       0 of 1 (0)",
    ]


def test_under_the_minimum_sample_the_lagging_calls_are_counted(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    market.save_prices()

    assert validation.main([]) == 0

    lagging = {
        rule: line.split(rule)[1]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("   5 all ")
        for rule in ("published numbers", "numbers + signals", "signals only")
        if rule in line
    }
    assert lagging["published numbers"].endswith(" 100%")
    assert lagging["numbers + signals"].endswith(" none   5 of 6")
    assert lagging["signals only"].endswith(" none   0 of 1")


def only_call(conn: psycopg.Connection) -> CallResult:
    [call] = latest_report(conn).measured
    return call


def test_each_measured_call_is_listed_newest_first(conn):
    market = Market(conn, last=date(2026, 5, 12))
    read_at = datetime(2026, 4, 7, 12, tzinfo=UTC)
    market.announce(
        "NVDA",
        MONDAYS[0],
        eps="0.90",
        guidance=Guidance.LOWERED,
        flagged=True,
        read_at=read_at,
    )
    market.step("NVDA", date(2026, 4, 8), "1.24")
    market.step("NVDA", date(2026, 5, 4), "1.50")  # after 5 days, within 20: 1.24 * 1.5 = 1.86
    market.announce("AMD", date(2026, 4, 14))  # NVDA's exit day
    market.announce("QCOM", date(2026, 4, 15))  # the day after it
    market.announce("CDNS", date(2026, 4, 14))  # another industry
    market.missing.add(("TXN", date(2026, 4, 14)))
    market.save_prices()

    assert validation.main([]) == 0

    measured = latest_report(conn).measured
    assert [call.ticker for call in measured][0] == "QCOM"
    assert {call.ticker for call in measured[1:3]} == {"AMD", "CDNS"}
    nvda = measured[3]
    assert (nvda.ticker, nvda.fiscal_quarter) == ("NVDA", "2026Q2")
    assert nvda.announced_at == datetime(2026, 4, 6, 20, 30, tzinfo=UTC)
    assert (nvda.entry_day, nvda.main.exit_day) == (date(2026, 4, 7), date(2026, 4, 14))
    assert (nvda.main.trading_days, nvda.main.own) == (5, pytest.approx(24))
    assert (nvda.main.peers_mean, nvda.main.relative) == pytest.approx((0, 24))
    assert nvda.secondary is not None
    assert (nvda.secondary.trading_days, nvda.secondary.exit_day) == (20, date(2026, 5, 5))
    assert nvda.secondary.own == pytest.approx(86)
    assert {peer.ticker for peer in nvda.peers} == set(CHIPS) - {"NVDA", "TXN"}
    assert [peer.ticker for peer in nvda.peers if peer.announced] == ["AMD"]
    assert (nvda.caution_score, nvda.avoided_by) == (2, list(Rule))
    assert (nvda.read_at, nvda.in_time) == (read_at, True)

    amd = next(call for call in measured if call.ticker == "AMD")
    assert (amd.secondary, amd.caution_score, amd.avoided_by) == (None, 0, [])
    assert next(p.percent for p in amd.peers if p.ticker == "NVDA") == pytest.approx(0)


@pytest.mark.parametrize(
    ("announced", "close"),
    [
        # New York is four hours behind UTC in summer and five in winter.
        pytest.param(date(2026, 4, 6), datetime(2026, 4, 7, 20, tzinfo=UTC), id="summer"),
        pytest.param(date(2026, 12, 7), datetime(2026, 12, 8, 21, tzinfo=UTC), id="winter"),
    ],
)
@pytest.mark.parametrize(("minutes", "in_time"), [(-1, True), (0, False), (1, False)])
def test_in_time_means_read_before_the_entry_days_close(conn, announced, close, minutes, in_time):
    market = Market(conn, last=announced + timedelta(days=14))
    market.announce("NVDA", announced, read_at=close + timedelta(minutes=minutes))
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).in_time is in_time
    # The page says the same of the same call.
    (listed,) = get("/signals/calls?group=validation").json()["calls"]
    (own,) = get("/signals/calls/NVDA").json()
    assert (listed["in_time"], own["in_time"]) == (in_time, in_time)
    assert any(
        note.startswith("Not In Time") and note.endswith(f": {int(not in_time)} of 1.")
        for note in latest_report(conn).notes
    )


@pytest.mark.parametrize(("seconds", "in_time"), [(-1, False), (0, True)])
def test_a_reading_from_before_the_announcement_is_not_in_time(conn, seconds, in_time):
    announced_at = datetime(2026, 4, 6, 20, 30, tzinfo=UTC)
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], read_at=announced_at + timedelta(seconds=seconds))
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).in_time is in_time


def test_of_several_readings_of_a_call_the_first_that_counts_is_measured(conn):
    market = Market(conn, last=date(2026, 5, 12))
    announced = datetime.combine(MONDAYS[0], time(20, 30), UTC)
    for hours, flagged, model in [
        (1, False, "another-model"),
        (2, True, VALIDATED_MODEL),
        (3, False, VALIDATED_MODEL),
        (500, False, VALIDATED_MODEL),
    ]:
        read_at = announced + timedelta(hours=hours)
        market.announce("NVDA", MONDAYS[0], flagged=flagged, model=model, read_at=read_at)
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert (call.read_at, call.caution_score) == (announced + timedelta(hours=2), 2)
    assert call.in_time


def test_the_calls_in_time_are_also_reported_apart(conn):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    late = datetime(2026, 12, 1, tzinfo=UTC)
    change_log(
        conn,
        "UPDATE earnings.call_reading_log r SET read_at = a.announced_at + interval '1 hour'"
        " FROM earnings.announcements a"
        " WHERE (a.cik, a.fiscal_quarter) = (r.cik, r.fiscal_quarter)",
    )
    market.save_prices()

    assert validation.main([]) == 0
    report = latest_report(conn)
    assert report.in_time_results == [result(report, rule) for rule in Rule]
    assert report.in_time_improvement == improvement(report)

    # One chip maker less: four avoided calls are under the minimum for an interval.
    change_log(
        conn,
        "UPDATE earnings.call_reading_log SET read_at = %s WHERE cik = %s",
        (late, CIKS[CHIPS[0]]),
    )
    assert validation.main([]) == 0
    fewer = latest_report(conn)
    assert (fewer.results, fewer.improvements) == (report.results, report.improvements)
    baseline = fewer.in_time_results[0]
    assert (baseline.rule, baseline.weeks, baseline.trading_days) == (Rule.BASELINE, Weeks.ALL, 5)
    assert (baseline.avoided, baseline.kept, baseline.spread_low) == (4, 5, None)

    change_log(conn, "UPDATE earnings.call_reading_log SET read_at = %s", (late,))
    assert validation.main([]) == 0
    none = latest_report(conn)
    assert [(r.avoided, r.kept, r.spread) for r in none.in_time_results] == [(0, 0, None)] * 3
    assert none.in_time_improvement.spread_change is None


@pytest.mark.parametrize(
    ("at", "pre_market", "gap"),
    [
        # Closes: 100 on 04-06, 110 on 04-07. Opens: 104 on 04-07, 121 on 04-08.
        pytest.param(time(12), False, 4, id="before the open"),
        pytest.param(time(13, 29), False, 4, id="a minute before the open"),
        # Anyone could trade on it before the next open.
        pytest.param(time(13, 30), False, None, id="at the open"),
        pytest.param(time(16), False, None, id="midday"),
        pytest.param(time(19, 59), False, None, id="a minute before the close"),
        pytest.param(time(20), False, 21, id="at the close"),
        pytest.param(time(20, 30), False, 10, id="after the close"),
        pytest.param(time(14), True, 4, id="pre-market, accepted after the open"),
        pytest.param(time(20, 30), True, 4, id="pre-market, accepted after the close"),
    ],
)
def test_the_opening_gap_ends_at_the_first_open_after_the_release(conn, at, pre_market, gap):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 4, 7), at=at, pre_market=pre_market)
    market.step("NVDA", date(2026, 4, 7), "1.10")
    market.opens = {("NVDA", date(2026, 4, 7)): "104", ("NVDA", date(2026, 4, 8)): "121"}
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).opening_gap == (None if gap is None else pytest.approx(gap))
    # The page says the same of the same call.
    (own,) = get("/signals/calls/NVDA").json()
    assert own["published"]["opening_gap"] == only_call(conn).opening_gap


def test_midday_on_a_day_without_trading_has_a_gap(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 4, 3), at=time(16))  # Good Friday
    market.opens = {("NVDA", date(2026, 4, 6)): "104"}
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).opening_gap == pytest.approx(4)


def test_without_the_next_open_there_is_no_gap(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 4, 7))
    market.opens = {("NVDA", date(2026, 4, 9)): "121"}
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).opening_gap is None


@pytest.mark.parametrize(
    ("moved_on", "pre_market", "cost"),
    [
        # One return of 10 among 19 of zero: a mean of 0.5 and a sample variance of
        # (9.5^2 + 19 * 0.5^2) / 19 = 5. USD 1 of 100 million: 0.05 + 2 * sqrt(5) * 0.1.
        pytest.param(date(2026, 4, 6), False, 0.4972, id="the day before"),
        pytest.param(date(2026, 4, 7), False, 0.4972, id="the day itself, released after it"),
        pytest.param(date(2026, 4, 7), True, 0.05, id="the day itself, released before it"),
        pytest.param(date(2026, 4, 8), False, 0.05, id="the entry day"),
    ],
)
def test_nothing_after_the_news_reaches_the_cost(conn, moved_on, pre_market, cost):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 4, 7), pre_market=pre_market)
    market.step("NVDA", moved_on, "1.10")
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).cost_percent == pytest.approx(cost, abs=1e-4)


@pytest.mark.parametrize(
    ("moved_on", "cost"),
    [
        pytest.param(date(2026, 4, 6), 0.4972, id="the day before it was reported"),
        pytest.param(date(2026, 4, 7), 0.05, id="the day it was reported"),
        pytest.param(date(2026, 4, 8), 0.05, id="the day the SEC accepted it"),
    ],
)
def test_a_release_accepted_on_a_later_day_has_no_gap_and_a_cost_from_before_it(
    conn, moved_on, cost
):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 4, 8))
    conn.execute("UPDATE earnings.eps_results SET reported_on = reported_on - 1")
    market.step("NVDA", moved_on, "1.10")
    market.opens = {("NVDA", date(2026, 4, day)): "121" for day in (7, 8, 9)}
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.opening_gap is None
    assert call.cost_percent == pytest.approx(cost, abs=1e-4)


def test_the_first_announcement_has_twenty_days_of_prices_before_it(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 4, 1), pre_market=True)
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).cost_percent == pytest.approx(0.05)


def test_the_kept_mean_after_costs_takes_off_each_calls_own_cost(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    market.step("NVDA", date(2026, 3, 30), "1.10")  # a cost of 0.4972, as above
    market.announce("CDNS", MONDAYS[0])
    market.step("CDNS", date(2026, 4, 8), "1.02")
    market.save_prices()

    assert validation.main([]) == 0

    # Before costs (0 + 2) / 2 = 1; the costs' mean is (0.4972 + 0.05) / 2 = 0.2736.
    kept = result(latest_report(conn), Rule.BASELINE)
    assert kept.kept_mean == pytest.approx(1)
    assert kept.kept_mean_after_costs == pytest.approx(0.7264, abs=1e-4)
    assert kept.kept_mean_after_hedged_costs == pytest.approx(0.4528, abs=1e-4)
    assert latest_report(conn).position_usd == 1_000_000
    printed = capsys.readouterr().out
    assert "for a position of USD 1,000,000" in printed
    assert "+0.73   +0.45" in printed


def test_a_kept_call_without_a_cost_leaves_the_mean_after_costs_unknown(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], flagged=True)
    market.without_volume.add("NVDA")
    market.announce("CDNS", MONDAYS[0], guidance=Guidance.NONE)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    kept_both = result(report, Rule.BASELINE)
    assert (kept_both.kept, kept_both.kept_mean) == (2, pytest.approx(0))
    assert (kept_both.kept_mean_after_costs, kept_both.kept_mean_after_hedged_costs) == (None, None)
    # The avoided call's unknown cost does not matter.
    kept_one = result(report, Rule.SIGNALS_ONLY)
    assert kept_one.kept_mean_after_costs == pytest.approx(-0.05)
    assert kept_one.kept_mean_after_hedged_costs == pytest.approx(-0.1)

    notes = "\n".join(report.notes)
    assert "is not given: 1 of 2." in notes
    assert "so the baseline is weaker there: 1 of 2." in notes
    assert "rule of thumb for a position of USD 1,000,000" in notes
    assert "does not include the fee for borrowing the shares" in notes
    assert "The avoided mean, the spread and the improvement are before costs" in notes
    assert "Hedging is assumed to cost twice the share's own Trading Cost" in notes


# Early enough for the 121 closes a Beta needs.
BETA_FROM = date(2025, 9, 1)


def test_the_adjusted_returns_change_only_what_the_share_is_compared_with(conn):
    market = Market(conn, last=date(2026, 4, 14), first=BETA_FROM)
    market.announce("NVDA", MONDAYS[0])
    market.announce("AMD", date(2026, 4, 14), guidance=None)  # the exit day
    # One day on which the Peers' mean rises 24 / 24 = 1 and the share 2, and none besides.
    market.step("AMD", date(2026, 3, 30), "1.24")
    market.step("NVDA", date(2026, 3, 30), "1.02")
    # After entry the share rises 10, AMD 24 and QCOM 23, so the Peers' mean 47 / 24.
    market.step("NVDA", date(2026, 4, 8), "1.10")
    market.step("AMD", date(2026, 4, 8), "1.24")
    market.step("QCOM", date(2026, 4, 8), "1.23")
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.main.relative == pytest.approx(10 - 47 / 24)
    assert call.relative_without_announcing == pytest.approx(10 - 23 / 23)
    assert call.beta == pytest.approx(2)
    assert call.relative_beta_adjusted == pytest.approx(10 - 2 * 47 / 24)
    checks = latest_report(conn).checks
    assert [(found.check, found.calls) for found in checks] == [(check, 1) for check in Check]


@pytest.mark.parametrize(("announcing", "relative"), [(19, 10), (20, None)])
def test_without_announcing_peers_needs_five_that_are_left(conn, announcing, relative):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    market.step("NVDA", date(2026, 4, 8), "1.10")
    for ticker in CHIPS[1 : announcing + 1]:
        market.announce(ticker, MONDAYS[0], guidance=None)
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.relative_without_announcing == (
        None if relative is None else pytest.approx(relative)
    )
    # Too few prices for a Beta.
    assert (call.beta, call.relative_beta_adjusted) == (None, None)
    checks = latest_report(conn).checks
    assert [found.calls for found in checks][:3] == [1, int(announcing == 19), 0]


@pytest.mark.parametrize(
    ("moved_on", "pre_market", "days_late", "beta"),
    [
        # Two days on which the Peers' mean rises 1: the share rises 2 on the one, 10 on the
        # other, and stands still with them on the rest. The slope is (2 + 10) / 2 = 6, or 2
        # without the second day.
        pytest.param(date(2026, 4, 7), False, 0, 6, id="the last close before the release"),
        pytest.param(date(2026, 4, 8), False, 0, 2, id="the entry day"),
        pytest.param(date(2026, 4, 6), True, 0, 6, id="the day before a pre-market release"),
        pytest.param(date(2026, 4, 7), True, 0, 2, id="the day of a pre-market release"),
        pytest.param(date(2026, 4, 6), False, 1, 2, id="the day it was reported, a day earlier"),
        pytest.param(date(2026, 4, 2), False, 1, 6, id="the day before it was reported"),
    ],
)
def test_nothing_after_the_news_reaches_beta(conn, moved_on, pre_market, days_late, beta):
    market = Market(conn, last=date(2026, 4, 15), first=BETA_FROM)
    market.announce("NVDA", date(2026, 4, 7), pre_market=pre_market)
    conn.execute("UPDATE earnings.eps_results SET reported_on = reported_on - %s::int", [days_late])
    for day, factor in ((date(2026, 3, 30), "1.02"), (moved_on, "1.10")):
        market.step("NVDA", day, factor)
        market.step("AMD", day, "1.24")
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).beta == pytest.approx(beta)


def test_the_first_announcement_has_the_prices_its_beta_needs(conn, monkeypatch):
    # The exchange's other holidays in the window, so that it reaches as far back as it can.
    closed = {date(2025, 11, 27), date(2025, 12, 25), date(2026, 1, 1), date(2026, 1, 19)}
    monkeypatch.setitem(globals(), "HOLIDAYS", HOLIDAYS | closed | {date(2026, 2, 16)})
    market = Market(conn, last=date(2026, 4, 10), first=BETA_FROM)
    market.announce("NVDA", date(2026, 4, 1))
    # As early as a result can be and still match.
    conn.execute("UPDATE earnings.eps_results SET reported_on = reported_on - 3")
    market.step("AMD", date(2026, 3, 2), "1.24")
    market.save_prices()

    assert validation.main([]) == 0

    assert only_call(conn).beta == pytest.approx(0)


def next_quarter(low: int | None, high: int | None = None) -> dict[str, object]:
    """An outlook for the next quarter's revenue, or only one for the year's EPS."""
    if low is None:
        return {"gives_outlook": True, "year": Outlook(period="2026")}
    revenue = RevenueRange(low=Decimal(low), high=Decimal(high or low), quote="Made up.")
    return {"gives_outlook": True, "next_quarter": Outlook(period="2026Q3", revenue=revenue)}


REVENUE = {"revenue": RevenueAmount(value=Decimal(100), quote="Made up.")}
REFUSED_REVENUE = {"refused": [FigureName.REVENUE]}


@pytest.mark.parametrize(
    ("guidance", "fields", "outlook", "change", "avoided"),
    [
        pytest.param("none", REVENUE | next_quarter(80, 118), "new_period", -1, True, id="below"),
        pytest.param("none", REVENUE | next_quarter(90, 110), "new_period", 0, False, id="equal"),
        pytest.param("none", REVENUE | next_quarter(101), "new_period", 1, False, id="above"),
        # Known not to be given, so there is nothing to warn of.
        pytest.param("none", REVENUE | next_quarter(None), "new_period", None, False, id="year"),
        pytest.param(
            "none",
            next_quarter(None) | {"refused": [FigureName.REVENUE, FigureName.YEAR_REVENUE]},
            "new_period",
            None,
            False,
            id="year, with other figures refused",
        ),
        pytest.param(
            "none",
            REVENUE | next_quarter(None) | {"refused": [FigureName.NEXT_QUARTER_REVENUE]},
            "new_period",
            None,
            None,
            id="next quarter refused",
        ),
        pytest.param(
            "none",
            REFUSED_REVENUE | next_quarter(80),
            "new_period",
            None,
            None,
            id="reported revenue refused",
        ),
        pytest.param(
            "none", next_quarter(80), "new_period", None, None, id="reported revenue not given"
        ),
        pytest.param("none", REVENUE, "none", None, False, id="no outlook at all"),
        pytest.param(
            "none", {"gives_outlook": None}, "not_known", None, None, id="outlook refused"
        ),
        pytest.param("none", None, "not_known", None, None, id="release not read"),
        # A compared outlook counts as in the main baseline, whatever the figures say.
        pytest.param(
            "maintained", REVENUE | next_quarter(80), "maintained", -20, False, id="maintained"
        ),
        pytest.param("lowered", REVENUE | next_quarter(120), "lowered", 20, True, id="lowered"),
        pytest.param("lowered", None, "lowered", None, True, id="lowered, release not read"),
        # More than 40% away the scope has probably changed.
        pytest.param("none", REVENUE | next_quarter(60), "new_period", -40, True, id="40% below"),
        pytest.param("none", REVENUE | next_quarter(59), "new_period", None, None, id="beyond"),
        pytest.param("none", REVENUE | next_quarter(177), "new_period", None, None, id="merger"),
        pytest.param(
            "lowered", REVENUE | next_quarter(177), "lowered", None, True, id="lowered, merger"
        ),
    ],
)
def test_a_first_outlook_below_the_reported_quarter_counts_in_its_check_alone(
    conn, guidance, fields, outlook, change, avoided
):
    market = Market(conn, last=date(2026, 5, 12))
    # The EPS is not known and the share falls, so the outlook decides.
    market.announce("NVDA", MONDAYS[0], eps=None, guidance=Guidance(guidance))
    market.step("NVDA", date(2026, 4, 7), "0.90")
    if fields is not None:
        market.read_release("NVDA", fields)
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.outlook is OutlookState(outlook)
    assert call.next_quarter_change == (None if change is None else pytest.approx(change))
    assert call.avoided_with_new_period_outlook is avoided
    assert (Rule.BASELINE in call.avoided_by) == (guidance == "lowered")
    check = latest_report(conn).checks[list(Check).index(Check.NEW_PERIOD_OUTLOOK)]
    assert check.calls == int(avoided is not None)
    # Used only where a first outlook was compared, whichever way it pointed.
    assert check.used == int(outlook == "new_period" and change is not None)
    # The page says the same of the same call.
    (own,) = get("/signals/calls/NVDA").json()
    assert (own["release"]["outlook"], own["release"]["next_quarter_change"]) == (
        call.outlook,
        call.next_quarter_change,
    )


GAAP, NON_GAAP = "eps_gaap", "eps_non_gaap"


@pytest.mark.parametrize(
    ("before", "own", "avoided", "why"),
    [
        pytest.param(expecting_eps("1.00", "1.20"), own_eps("0.10", "0.99"), True, None, id="miss"),
        pytest.param(expecting_eps("1.00", "1.20"), own_eps(None, "1.00"), False, None, id="equal"),
        pytest.param(
            expecting_eps("-0.30", "-0.20"), own_eps(None, "-0.31"), True, None, id="a larger loss"
        ),
        pytest.param(
            expecting_eps("0.50", "0.60", basis=GAAP),
            own_eps("0.49", "1.50"),
            True,
            None,
            id="GAAP",
        ),
        pytest.param(
            expecting_eps(), own_eps("0.10"), False, "not_in_release", id="GAAP reported alone"
        ),
        pytest.param({}, own_eps("0.10", "0.10"), False, "no_outlook", id="no outlook"),
        pytest.param(
            expecting_eps(),
            own_eps("0.10") | {"refused": [FigureName.EPS_NON_GAAP]},
            False,
            "result_refused",
            id="refused",
        ),
    ],
)
def test_the_baseline_sets_the_companys_own_eps_against_its_own_outlook(
    conn, before, own, avoided, why
):
    """The source says the opposite each time, and that decides nothing."""
    market = Market(conn, last=date(2026, 5, 12))
    # The outlook is maintained and the share falls, so the EPS decides.
    market.announce("NVDA", MONDAYS[0], eps=None)
    save_source_eps(conn, "1.10" if avoided else "0.90")
    market.announce_before("NVDA", "2026Q2")
    market.read_release("NVDA", before, "2026Q1")
    market.read_release("NVDA", own)
    market.step("NVDA", date(2026, 4, 7), "0.90")
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert (Rule.BASELINE in call.avoided_by, call.eps_condition.not_known) == (avoided, why)
    # Up to 2026-12-28 the source's pair decided.
    assert call.avoided_by_old_definition is not avoided
    said = ("kept before, avoided now", "avoided before, kept now")
    [note] = [note for note in latest_report(conn).notes if "was changed on 2026-12-28" in note]
    assert note.endswith(f"under both definitions: NVDA 2026Q2 {said[not avoided]}.")
    assert "only calls announced after 2026-12-28 are an honest test" in note


def save_source_eps(
    conn: psycopg.Connection, reported: str, estimated: str = "1.00", ticker: str = "NVDA"
) -> None:
    """The outside source's pair for the call announced on MONDAYS[0]."""
    result = EpsResult(
        ticker=ticker,
        period_end=date(2026, 3, 31),
        reported_on=MONDAYS[0],
        report_time="post-market",
        reported_eps=Decimal(reported),
        estimated_eps=Decimal(estimated),
    )
    store.save_eps_results(conn, CIKS[ticker], [result], datetime.now(UTC))


def test_the_eps_condition_does_not_compare_across_a_split(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], eps="0.90")
    market.step("NVDA", date(2026, 4, 7), "0.90")
    market.save_prices()
    # Two for one: the days before it were traded at twice the price.
    conn.execute(
        "UPDATE share_prices SET share_price = share_price * 2 WHERE cik = %s AND trading_day < %s",
        [CIKS["NVDA"], date(2026, 3, 16)],
    )

    assert validation.main([]) == 0

    call = only_call(conn)
    assert (call.eps_condition.not_known, Rule.BASELINE in call.avoided_by) == (
        "share_split",
        False,
    )
    # Nor is the source's pair shown to be on one basis then.
    assert call.eps_pair_basis is PairBasis.NOT_SHOWN


def test_the_old_definition_is_shown_only_for_calls_known_when_it_changed(conn, run_on):
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    at = datetime(2026, 12, 29, 12, tzinfo=UTC)
    market.announce("NVDA", date(2026, 12, 28), read_at=at, eps_at=at)
    market.announce("AMD", date(2026, 12, 29), read_at=at, eps_at=at)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    found = {call.ticker: call.avoided_by_old_definition for call in report.measured}
    assert found == {"NVDA": False, "AMD": None}
    [note] = [note for note in report.notes if "was changed on 2026-12-28" in note]
    assert "NVDA 2026Q4 kept before, kept now." in note
    assert "AMD" not in note


@pytest.mark.parametrize(
    ("source", "own", "outlook", "basis", "avoided"),
    [
        # A miss of the estimate that still meets the Company's own range.
        pytest.param(("1.00", "1.04"), "1.00", ("0.95", "1.05"), "same", True, id="a miss"),
        pytest.param(("1.04", "1.04"), "1.04", ("0.95", "1.05"), "same", False, id="equal"),
        pytest.param(("0.40", "1.00"), "1.10", ("0.95", "1.05"), "different", False, id="reported"),
        pytest.param(
            ("1.10", "0.40"), "1.10", ("0.95", "1.05"), "different", False, id="estimated"
        ),
        pytest.param(("0.40", "0.50"), "1.10", ("0.95", "1.05"), "not_shown", False, id="both"),
        pytest.param(None, "1.10", ("0.95", "1.05"), None, False, id="no pair"),
    ],
)
def test_the_analysts_estimate_counts_only_on_the_companys_non_gaap_basis(
    conn, source, own, outlook, basis, avoided
):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], eps=None)
    if source is not None:
        save_source_eps(conn, *source)
    market.announce_before("NVDA", "2026Q2")
    market.read_release("NVDA", expecting_eps(*outlook), "2026Q1")
    market.read_release("NVDA", own_eps("0.40", own))
    market.step("NVDA", date(2026, 4, 7), "0.90")
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert (call.eps_pair_basis, call.avoided_with_analysts_estimate) == (basis, avoided)
    assert Rule.BASELINE not in call.avoided_by
    check = latest_report(conn).checks[list(Check).index(Check.ANALYSTS_ESTIMATE)]
    # A pair on another basis is not known, and the call stays in the Check.
    assert (check.calls, check.used) == (1, int(basis == "same"))


def test_the_notes_count_each_reason_and_name_the_calls(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], eps="0.90")
    market.announce("AMD", MONDAYS[0])
    market.announce("AVGO", MONDAYS[0], eps=None)
    for ticker in ("TXN", "INTC"):
        market.announce(ticker, MONDAYS[0], eps=None)
        market.announce_before(ticker, "2026Q2")
    market.read_release("AMD", own_eps("0.40"))
    market.read_release("INTC", expecting_eps(basis=GAAP), "2026Q1")
    market.read_release("INTC", own_eps("1.00"))
    # On another basis than the Company's own 1.10, which its estimate is on.
    save_source_eps(conn, "0.40", ticker="AMD")
    save_source_eps(conn, "0.40", ticker="TXN")
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert report.eps_basis_rule == EpsBasisRule(number=1, fixed_on=date(2026, 12, 28))
    notes = report.notes
    assert (
        "The EPS condition of the published numbers: the Company's own EPS below the low end of "
        "the outlook it gave one quarter before. It warned for 1 of 5 (NVDA 2026Q2); compared as "
        "GAAP, since the outlook gave no non-GAAP EPS: 1 of 5 (INTC 2026Q2)."
    ) in notes
    assert (
        "The EPS condition is not known, so it does not warn, where no release is stored for the "
        "quarter before: 1 of 5 (AVGO 2026Q2); the release before is not read yet: 1 of 5 "
        "(TXN 2026Q2)."
    ) in notes
    assert (
        "The outside source does not say on which basis its EPS figures are. Of the measured calls "
        "with both figures, the Company's own releases show reported and estimated to be on "
        "different bases for 1 of 3 (AMD 2026Q2), and do not show their basis for 1 of 3 "
        "(TXN 2026Q2). Only the Check with the analysts' estimate uses the source's figures, and "
        "of none of these."
    ) in notes
    [check] = [note for note in notes if note.startswith("Check Analysts' estimate: ")]
    assert "1 of its 5 calls used the source's EPS and estimate" in check
    assert "The rule for this is number 1, fixed on 2026-12-28." in check
    assert "EPS from the release" not in check
    assert all(note in capsys.readouterr().out for note in (check,))


def test_every_measured_pair_whose_basis_is_not_shown_is_named(conn):
    market = Market(conn, last=date(2026, 5, 12))
    tickers = CHIPS[:12]
    for ticker in tickers:
        market.announce(ticker, MONDAYS[0], eps=None)
        save_source_eps(conn, "0.40", ticker=ticker)
    market.save_prices()

    assert validation.main([]) == 0

    [note] = [note for note in latest_report(conn).notes if "do not show their basis" in note]
    names = ", ".join(sorted(f"{ticker} 2026Q2" for ticker in tickers))
    assert f"do not show their basis for 12 of 12 ({names})." in note


def test_every_reason_an_eps_condition_is_not_known_has_words():
    assert {*validation.EPS_NOT_KNOWN} == {*NoResult, *NoResults}


def test_the_notes_say_how_much_the_new_period_check_tested(conn):
    market = Market(conn, last=date(2026, 5, 12))
    # Of six calls: two first outlooks compared, one of the year alone, one compared by the
    # Company, one refused, one release not read.
    for ticker in ("NVDA", "AMD", "AVGO", "TXN", "INTC"):
        market.announce(ticker, MONDAYS[0], eps=None, guidance=Guidance.NONE)
    market.announce("QCOM", MONDAYS[0], eps=None)
    market.read_release("NVDA", REVENUE | next_quarter(80))
    market.read_release("AMD", REVENUE | next_quarter(120))
    market.read_release("AVGO", REVENUE | next_quarter(None))
    market.read_release("QCOM", {})
    market.read_release("TXN", REFUSED_REVENUE | next_quarter(80))
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert (report.checks[3].calls, report.checks[3].used) == (4, 2)
    assert (
        "Check New-period outlook: 2 of its 4 calls used a first outlook for the next quarter; the "
        "others are as in the main result. Left out because a figure is not known: 2. An outlook "
        "below the quarter just reported can be the season alone, which the Check cannot tell."
    ) in report.notes
    assert not any("more than 40%" in note for note in report.notes)
    assert (
        "A Check that measures fewer calls than the main result differs from it in its calls "
        "too, not only in its rule."
    ) in report.notes


UNSTATED_BASIS = "The release does not say whether an EPS figure of its own is GAAP or non-GAAP"


def test_the_notes_name_the_calls_whose_release_does_not_state_its_eps_basis(conn):
    market = Market(conn, last=date(2026, 5, 12))
    for ticker in ("NVDA", "AMD", "TXN", "INTC"):
        market.announce(ticker, MONDAYS[0], eps=None)
    market.read_release("NVDA", own_eps("0.90", "1.20"))
    market.read_release("AMD", own_eps("0.70", "1.20"))
    market.read_release("TXN", own_eps("0.70"))
    # Its release has a non-GAAP figure and does not say which one "0.90" is.
    conn.execute(
        "UPDATE earnings.announcements SET release_text = 'EPS was $0.90. Our non-GAAP measures.'"
        " WHERE cik = %s",
        (CIKS["INTC"],),
    )
    market.read_release("INTC", {"eps_gaap": Amount(value=Decimal("0.90"), quote="EPS was $0.90.")})
    market.save_prices()

    assert validation.main([]) == 0

    [not_stated] = [note for note in latest_report(conn).notes if note.startswith(UNSTATED_BASIS)]
    # NVDA's and AMD's releases never say non-GAAP, yet a non-GAAP figure was read in them.
    assert not_stated.endswith(": 3 of 4 (AMD 2026Q2, INTC 2026Q2, NVDA 2026Q2).")


def test_a_call_whose_scope_has_probably_changed_is_left_out_of_its_check_by_name(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    for ticker in ("NVDA", "AMD", "TXN"):
        market.announce(ticker, MONDAYS[0], guidance=Guidance.NONE)
    market.announce("AVGO", MONDAYS[0], guidance=Guidance.RAISED)
    market.read_release("NVDA", REVENUE | next_quarter(177))
    market.read_release("AMD", REVENUE | next_quarter(50))
    market.read_release("TXN", REFUSED_REVENUE | next_quarter(80))
    # The Company compared this one itself, so the Check does not need the difference.
    market.read_release("AVGO", REVENUE | next_quarter(177))
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    [note] = [note for note in report.notes if note.startswith("Check New-period outlook")]
    assert report.checks[3].calls == 1
    assert "Left out because a figure is not known: 1." in note
    assert (
        "Left out because the outlook is more than 40% above or below the quarter just reported, "
        "so the scope has probably changed, for example by a merger: AMD 2026Q2, NVDA 2026Q2."
    ) in note
    assert note in capsys.readouterr().out
    assert {call.ticker: call.next_quarter_not_compared for call in report.measured} == {
        "NVDA": NotCompared.SCOPE_CHANGED,
        "AMD": NotCompared.SCOPE_CHANGED,
        "AVGO": NotCompared.SCOPE_CHANGED,
        "TXN": None,
    }


def test_a_check_that_used_nothing_says_it_has_tested_nothing(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, ["0.98"] * 5)  # every outlook is compared
    market.save_prices()

    assert validation.main([]) == 0

    outlook, eps = latest_report(conn).checks[3:]
    assert [(c.calls, c.used) for c in (outlook, eps)] == [(20, 0), (20, 20)]
    # It has an interval, but it is the main result's own.
    assert outlook.improvement.low is not None
    lines = capsys.readouterr().out.splitlines()
    start = lines.index(
        "- New-period outlook (added on 2026-12-25; 20 calls, none used what the Check changes)"
    )
    assert lines[start + 1] == (
        "  This Check has tested nothing yet: in each of its calls it is the same as the main "
        "result."
    )


def test_the_checks_that_change_a_condition_still_need_two_of_three(conn):
    market = Market(conn, last=date(2026, 5, 12))
    # The share does not move: no second warning beside the one each Check adds.
    market.announce("NVDA", MONDAYS[0], eps="1.00", guidance=Guidance.NONE)
    market.read_release("NVDA", REVENUE | next_quarter(80))
    save_source_eps(conn, "1.00", "1.04")
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.eps_pair_basis is PairBasis.SAME
    # Never both changes at once: that would make two warnings.
    found = (call.avoided_with_new_period_outlook, call.avoided_with_analysts_estimate)
    assert found == (False, False)


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"model": "another-model"}, id="another model"),
        pytest.param({"instructions_hash": "older"}, id="other instructions"),
        pytest.param({"release_accession": "0000000001-26-000009"}, id="a release replaced since"),
        pytest.param({"revenue": "older format"}, id="an older format"),
    ],
)
def test_a_release_reading_that_does_not_count_is_not_known(conn, changes):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0], guidance=Guidance.NONE)
    market.read_release("NVDA", REVENUE | next_quarter(80))
    change_log(
        conn, "UPDATE earnings.release_reading_log SET reading = reading || %s", [Jsonb(changes)]
    )
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.outlook is OutlookState.NOT_KNOWN
    assert (call.next_quarter_change, call.avoided_with_new_period_outlook) == (None, None)
    assert call.eps_condition.waits_for == "2026Q1"


def other_notes(report: ValidationReport) -> list[str]:
    """Those that are not about the Checks."""
    return [note for note in report.notes if not note.startswith("Check ")]


def test_the_main_result_is_the_same_with_and_without_the_sources_eps(conn):
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, ["0.98", "1.10", "0.97", "1.03", "0.95"])
    for week, monday in enumerate(MONDAYS):  # the entry day, so a reaction below zero
        market.step(SOFTWARE[week], monday + timedelta(days=1), "0.99")
    market.save_prices()
    # Every pair a miss, on the Company's own basis.
    conn.execute("UPDATE earnings.eps_results SET estimated_eps = 1.04, reported_eps = 1.02")
    change_log(
        conn,
        "UPDATE earnings.release_reading_log SET reading ="
        """ jsonb_set(reading, '{eps_non_gaap,value}', '"1.02"')"""
        " WHERE reading->'eps_non_gaap'->>'value' IS NOT NULL",
    )
    assert validation.main([]) == 0
    with_pairs = latest_report(conn)
    conn.execute("DELETE FROM earnings.eps_results")
    assert validation.main([]) == 0
    without = latest_report(conn)

    assert [found.used for found in with_pairs.checks[3:]] == [0, 20]
    assert [found.used for found in without.checks[3:]] == [0, 0]
    assert with_pairs.checks[:4] == without.checks[:4]
    of_the_pair = {
        "eps",
        "eps_pair_basis",
        "avoided_by_old_definition",
        "avoided_with_analysts_estimate",
    }
    left_out = {
        "created_at": True,
        "checks": True,
        "notes": True,
        "measured": {"__all__": of_the_pair},
    }
    assert with_pairs.model_dump(exclude=left_out) == without.model_dump(exclude=left_out)
    changed = [call for call in with_pairs.measured if call.avoided_with_analysts_estimate]
    assert any(Rule.BASELINE not in call.avoided_by for call in changed)


def test_the_main_result_is_the_same_with_and_without_the_checks(conn, monkeypatch):
    market = Market(conn, last=date(2026, 5, 12), first=BETA_FROM)
    newly_avoided_weeks(market, ["0.98", "1.10", "0.97", "1.03", "0.95"])
    # Uneven moves of every share, before and after the calls, so no figure is a round number.
    rng = random.Random(1)
    for ticker in CIKS:
        for day in market.days:
            market.step(ticker, day, str(1 + rng.randint(-300, 300) / 10_000))
    market.save_prices()

    assert validation.main([]) == 0
    with_checks = latest_report(conn)
    assert [found.calls for found in with_checks.checks] == [20] * 5
    # As before the Checks: prices from 45 days before the first announcement, and no Check.
    monkeypatch.setattr(validation, "PRICES_FROM", date(2026, 2, 15))
    monkeypatch.setattr(validation, "check_results", lambda calls, horizon: [])
    assert validation.main([]) == 0
    without = latest_report(conn)

    assert improvement(without).low is not None
    assert {call.beta for call in without.measured} == {None}
    # Exactly equal, every float included.
    only_for_checks = {"relative_without_announcing", "beta", "relative_beta_adjusted"}
    left_out = {
        "created_at": True,
        "checks": True,
        "notes": True,
        "measured": {"__all__": only_for_checks},
        # The number of intervals counts those of the Checks.
        "card": {"comparisons"},
    }
    assert with_checks.model_dump(exclude=left_out) == without.model_dump(exclude=left_out)
    assert other_notes(with_checks) == other_notes(without)


def test_the_summary_shows_the_checks_after_the_main_answer(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, ["0.98"] * 5)
    market.save_prices()

    assert validation.main([]) == 0

    lines = capsys.readouterr().out.splitlines()
    start = lines.index(
        "Checks: the same question with one thing changed. Each was added after results had been "
        "seen, so only calls announced after the day it was added are an honest test of it, and "
        "none replaces the answer above."
    )
    assert start == 9
    # No share moved up to its entry day's close in the first week, but later calls react to
    # what the week before did to their Peers.
    assert lines[start + 1].startswith("- Reaction-only baseline (added on 2026-12-25; 20 calls, ")
    assert lines[start + 3].startswith(
        "- Without announcing Peers (added on 2026-12-25; 20 calls, 10 avoided by the signals "
        "alone): the signals change the spread by +"
    )
    assert lines[start + 4] == (
        "  In this sample the signals improved on the published numbers alone; an early "
        "indication only."
    )
    # No average under the minimum sample.
    assert lines[start + 5 : start + 7] == [
        "- Adjusted for Beta (added on 2026-12-25; 0 calls)",
        "  This Check has tested nothing yet: it can measure no call.",
    ]
    assert lines[start + 9].startswith("- Analysts' estimate (added on 2026-12-28; 20 calls, ")


def test_a_check_under_the_minimum_shows_its_counts_and_no_change(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    market.save_prices()

    assert validation.main([]) == 0

    # The change is known, but one newly avoided call is too few to show it.
    without = latest_report(conn).checks[1]
    assert without.improvement.spread_change is not None
    lines = capsys.readouterr().out.splitlines()
    start = lines.index(
        "- Without announcing Peers (added on 2026-12-25; 10 calls, 1 avoided by the signals alone)"
    )
    assert lines[start + 1] == f"  {validation.TOO_FEW_NEW}"


@pytest.mark.parametrize(
    ("newly_avoided", "low", "high", "words"),
    [
        (0, None, None, "avoided no call that {} alone had not already avoided."),
        (10, 0.5, 1.5, "the signals improved on {} alone; an early indication only."),
        (10, -1.5, -0.5, "the signals made the result worse than {} alone."),
    ],
)
def test_the_summary_names_the_baseline_each_check_compares_with(
    conn, newly_avoided, low, high, words
):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    market.save_prices()
    assert validation.main([]) == 0
    report = latest_report(conn)
    changed = {"newly_avoided": newly_avoided, "spread_change": 0.0, "low": low, "high": high}
    for found in report.checks:
        found.improvement = found.improvement.model_copy(update=changed)
        found.calls = found.used = 1

    lines = validation.summarize(report, date(2026, 5, 12)).splitlines()

    start = next(n for n, line in enumerate(lines) if line.startswith("- Reaction-only baseline"))
    for line, baseline in zip(
        lines[start + 1 : start + 6 : 2],
        ("the reaction", "the published numbers", "the published numbers"),
        strict=True,
    ):
        assert line.endswith(words.format(baseline))


def test_a_peer_accepted_after_the_exit_day_is_not_announcing_and_the_notes_say_so(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])  # exit 2026-04-14
    market.announce("AMD", date(2026, 4, 15), guidance=None)
    conn.execute(
        "UPDATE earnings.eps_results SET reported_on = reported_on - 1 WHERE cik = %s",
        [CIKS["AMD"]],
    )
    market.step("AMD", date(2026, 4, 8), "1.24")
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert not any(peer.announced for peer in call.peers)
    assert call.relative_without_announcing == pytest.approx(-1)
    assert (
        "A Peer counts as announcing on the day the SEC accepted its release. One that reported by "
        "the exit day but was accepted after it stays in the Check without announcing Peers."
    ) in latest_report(conn).notes


@pytest.mark.parametrize(
    ("warnings", "avoids"),
    [
        ((True, True, True), True),
        ((True, True, False), True),
        ((True, False, True), True),
        ((False, True, True), True),
        ((True, False, False), False),
        ((False, True, False), False),
        ((False, False, True), False),
    ],
)
def test_the_baseline_avoids_on_two_of_three(warnings, avoids):
    assert baseline_avoids(*warnings) is avoids


def test_the_combined_rule_avoids_when_either_does():
    both = Rule.BASELINE_PLUS_SIGNALS

    assert rules_avoiding(baseline=True, flagged=False) == {Rule.BASELINE, both}
    assert rules_avoiding(baseline=False, flagged=True) == {Rule.SIGNALS_ONLY, both}
    assert rules_avoiding(baseline=False, flagged=False) == set()


def error_line(capsys) -> str:
    captured = capsys.readouterr()
    assert captured.out == ""
    [line] = captured.err.splitlines()
    return line


def test_a_missing_database_url_is_a_setup_problem(monkeypatch, capsys):
    monkeypatch.delenv("DATABASE_URL")

    assert validation.main([]) == 2
    assert error_line(capsys).startswith("signals-validate: DATABASE_URL is not set.")


def test_an_unreachable_database_is_a_setup_problem(monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", "postgresql://stock:secret@localhost:1/stock")

    assert validation.main([]) == 2
    line = error_line(capsys)
    assert line.startswith("signals-validate: cannot connect to the database at localhost:1 (")
    assert "secret" not in line


def test_missing_tables_are_a_setup_problem(empty_database, capsys):
    assert validation.main([]) == 2
    assert error_line(capsys) == (
        "signals-validate: the earnings tables do not exist yet; run "
        "`uv run signals-ingest-announcements` first"
    )


def test_no_stored_announcement_fails_the_run(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", date(2026, 3, 31))

    assert validation.main([]) == 1
    assert error_line(capsys).startswith(
        "signals-validate: no Validation Group announcement from 2026-04-01 on is stored"
    )
    assert store.latest_report(conn) is None


def test_no_stored_price_fails_the_run(conn, capsys):
    Market(conn, last=date(2026, 5, 12)).announce("NVDA", MONDAYS[0])

    assert validation.main([]) == 1
    assert error_line(capsys).startswith("signals-validate: no Validation Group prices are stored")


def test_a_stored_reading_of_another_form_fails_without_quoting_it(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    change_log(
        conn,
        """UPDATE earnings.call_reading_log SET reading = '{"signals": "words of the call"}'""",
    )
    market.save_prices()

    assert validation.main([]) == 1
    assert error_line(capsys) == (
        "signals-validate: a stored CallReading does not have the expected form; run "
        "`uv run signals-read --redo`"
    )


def test_a_database_that_refuses_a_read_fails_the_run(conn, capsys):
    conn.execute("DROP TABLE earnings.eps_results")

    assert validation.main([]) == 1
    assert error_line(capsys) == (
        'signals-validate: the database failed (relation "earnings.eps_results" does not exist)'
    )


def test_a_window_past_the_listed_macro_dates_fails_the_run(conn, monkeypatch, capsys):
    monkeypatch.setattr(macro_events, "LISTED_UNTIL", date(2026, 4, 13))
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])  # exit 2026-04-14
    market.save_prices()

    assert validation.main([]) == 1
    assert "the FOMC and CPI dates in macro_events.py end on 2026-04-13" in error_line(capsys)


def test_prices_stored_before_the_volume_was_kept_name_the_command_to_run(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    market.save_prices()
    conn.execute("ALTER TABLE share_prices DROP COLUMN adjusted_open, DROP COLUMN volume")
    conn.commit()
    try:
        assert validation.main([]) == 2
    finally:
        store.apply_schema(conn)

    (line,) = capsys.readouterr().err.splitlines()
    assert line.startswith("signals-validate: ")
    assert line.endswith("run `uv run stock-ingest-prices` first")


def save_call(conn: psycopg.Connection, ticker: str, quarter: str, at: datetime, wrong: bool):
    words = OTHER_CALL if wrong else "Welcome (made up)."
    store.save_transcript(conn, CIKS[ticker], made_up_call(quarter, words, ticker=ticker), at)


def test_a_call_that_rests_on_another_calls_transcript_is_left_out_and_says_why(conn):
    market = Market(conn, last=date(2026, 5, 12))
    first, later, last = (datetime(2026, 5, day, tzinfo=UTC) for day in (1, 2, 3))
    for ticker in ("NVDA", "AMD", "AVGO", "QCOM", "TXN"):
        market.announce(ticker, MONDAYS[0], read_at=later)
    save_call(conn, "NVDA", "2026Q2", first, wrong=True)
    save_call(conn, "AMD", "2026Q2", first, wrong=True)
    save_call(conn, "AMD", "2026Q2", last, wrong=False)
    save_call(conn, "AVGO", "2026Q1", first, wrong=True)
    save_call(conn, "QCOM", "2026Q1", first, wrong=True)
    market.announce("QCOM", MONDAYS[0], read_at=last, had_previous_call=False)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert [call.ticker for call in report.measured] == ["TXN"]
    assert report.excluded == {
        "the transcript is held": 1,
        "read from a held transcript": 1,
        "read with a held transcript as the previous call": 1,
        "the previous call's transcript is held": 1,
    }


def test_the_validation_changes_no_table_and_names_the_command_that_checks_transcripts(
    conn, capsys
):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    save_call(conn, "NVDA", "2026Q2", datetime(2026, 4, 7, tzinfo=UTC), wrong=True)
    market.save_prices()
    as_before_the_logs(conn)
    conn.commit()

    assert validation.main([]) == 2

    assert capsys.readouterr().err == (
        "signals-validate: stored transcripts have not been checked by the present rule for held "
        "ones; run `uv run signals-update` first\n"
    )
    assert not store.has_verdicts(conn)


def test_a_transcript_stored_without_a_verdict_stops_the_validation(conn):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    market.save_prices()
    conn.execute(
        "INSERT INTO earnings.transcripts (cik, fiscal_quarter, turns, fetched_at)"
        """ VALUES (%s, '2026Q2', '[{"speaker": "", "title": "", "text": "Hi."}]', now())""",
        (CIKS["NVDA"],),
    )
    conn.commit()

    assert validation.main([]) == 2


def test_the_notes_name_the_held_and_the_doubted_transcripts(conn, monkeypatch):
    market = Market(conn, last=date(2026, 5, 12))
    read_at = datetime(2026, 5, 2, tzinfo=UTC)
    for ticker in ("NVDA", "AMD"):
        market.announce(ticker, MONDAYS[0], read_at=read_at)
        save_call(conn, ticker, "2026Q2", read_at - timedelta(days=1), wrong=ticker == "NVDA")
    market.save_prices()
    # The verdicts stand; a rule of 2027 would hold the other one too.
    too_short, rule = Verdict(HoldReason.TOO_SHORT), store.RULE + 1
    monkeypatch.setattr(store, "judge", lambda texts, _: [too_short for _ in texts])
    monkeypatch.setattr(store, "RULE", rule)
    monkeypatch.setattr(store, "RULES", {**store.RULES, rule: date(2027, 1, 1)})
    store.apply_schema(conn)

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert [call.ticker for call in report.measured] == ["AMD"]
    starts = ("Held Transcripts", "Used although")
    assert [note for note in report.notes if note.startswith(starts)] == [
        "Held Transcripts, which are never used: NVDA 2026Q2 (the source sent another call's "
        "transcript, as it calls itself a post-earnings or follow-up call).",
        "Used although something speaks against the transcript, too little to hold it or found "
        "only after its verdict, which stands: AMD 2026Q2 (the transcript is too short to be the "
        "whole call, as it has under 20,000 characters).",
    ]


def test_a_reading_from_a_good_version_still_counts_when_a_held_one_replaced_it(conn):
    market = Market(conn, last=date(2026, 5, 12))
    good, read, bad = (datetime(2026, 5, day, tzinfo=UTC) for day in (1, 2, 3))
    market.announce("NVDA", MONDAYS[0], read_at=read)
    save_call(conn, "NVDA", "2026Q2", good, wrong=False)
    save_call(conn, "NVDA", "2026Q2", bad, wrong=True)
    market.save_prices()

    assert validation.main([]) == 0

    assert [call.ticker for call in latest_report(conn).measured] == ["NVDA"]


@pytest.mark.parametrize(("minutes", "on_the_card"), [(-1, 1), (0, 0)])
def test_a_call_read_again_after_a_hold_counts_on_the_card_by_the_time_of_that_reading(
    conn, run_on, minutes, on_the_card
):
    """The first reading was early enough, but the one that counts may have been made by someone
    who knew the result."""
    market = Market(conn, last=date(2027, 2, 12), first=date(2026, 11, 2))
    early = datetime(2027, 1, 5, 12, tzinfo=UTC)
    fifth_close = datetime(2027, 1, 12, 21, tzinfo=UTC)
    again = fifth_close + timedelta(minutes=minutes)
    save_call(conn, "NVDA", "2025Q4", early - timedelta(days=1), wrong=True)
    save_call(conn, "NVDA", "2025Q4", again - timedelta(minutes=5), wrong=False)
    for read_at in (early, again):
        market.announce("NVDA", date(2027, 1, 4), flagged=True, read_at=read_at, eps_at=early)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert [call.read_at for call in report.measured] == [again]
    found = card(report)
    assert (found.increment.flagged, found.read_too_late) == (on_the_card, 1 - on_the_card)


def two_chip_calls(conn: psycopg.Connection, last: date = date(2026, 5, 12)) -> Market:
    market = Market(conn, last=last)
    market.announce("NVDA", MONDAYS[0])
    market.announce("AMD", MONDAYS[0])
    return market


def spike(market: Market, ticker: str, day: date) -> None:
    """The Adjusted Close is ten times too high on that day alone."""
    after = market.days[market.days.index(day) + 1]
    market.step(ticker, day, "10")
    market.step(ticker, after, "0.1")


@pytest.mark.parametrize(
    "day",
    [
        pytest.param(date(2026, 4, 6), id="the close its reaction starts from"),
        pytest.param(date(2026, 4, 7), id="its entry"),
        pytest.param(date(2026, 4, 14), id="its exit"),
    ],
)
def test_a_call_whose_return_needs_a_doubtful_price_is_left_out_with_the_reason(conn, day):
    market = two_chip_calls(conn)
    spike(market, "AMD", day)
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert [call.ticker for call in report.measured] == ["NVDA"]
    assert report.excluded == {"a stored price it needs looks wrong": 1}
    # Nor is it a Peer of the other over days that need that price.
    is_peer = "AMD" in [peer.ticker for peer in report.measured[0].peers]
    assert is_peer is (day == date(2026, 4, 6))


def test_a_doubtful_price_between_the_needed_days_changes_nothing_but_the_beta(conn):
    market = two_chip_calls(conn)
    spike(market, "AMD", date(2026, 4, 9))
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert (report.calls, report.excluded) == (2, {})


def test_a_doubtful_price_at_the_later_horizon_only_leaves_that_one_out(conn):
    market = two_chip_calls(conn)
    # 20 Trading Days after the entry on 04-07.
    spike(market, "AMD", date(2026, 5, 5))
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert report.calls == 2
    assert report.notes[0] == (
        "Measured at 5 days but not at 20: a stored price it needs looks wrong (1)."
    )


def test_a_trading_cost_is_not_known_with_a_doubtful_price_among_its_days(conn):
    market = two_chip_calls(conn)
    spike(market, "AMD", date(2026, 3, 25))
    market.save_prices()

    assert validation.main([]) == 0

    costs = {call.ticker: call.cost_percent for call in latest_report(conn).measured}
    assert costs["AMD"] is None
    assert costs["NVDA"] is not None


def test_an_unstated_eps_basis_is_not_known_without_a_release_reading(conn):
    market = Market(conn, last=date(2026, 5, 12))
    for ticker in ("NVDA", "AMD"):
        market.announce(ticker, MONDAYS[0], eps=None)
    market.save_prices()

    assert validation.main([]) == 0

    [not_stated] = [n for n in latest_report(conn).notes if n.startswith(UNSTATED_BASIS)]
    assert not_stated.endswith(": not known, as no call has a current Release Reading.")

    market.read_release("NVDA", own_eps("0.70", "1.20"))
    assert validation.main([]) == 0

    [not_stated] = [n for n in latest_report(conn).notes if n.startswith(UNSTATED_BASIS)]
    assert not_stated.endswith(
        ": 1 of 1 (NVDA 2026Q2), and not known for 1 without a current Release Reading."
    )


def changed_notes(conn: psycopg.Connection) -> list[str]:
    assert validation.main([]) == 0
    return [
        note.rsplit(": ", 1)[1]
        for note in latest_report(conn).notes
        if "after the call was read" in note
    ]


def test_calls_whose_sources_changed_after_their_reading_are_named(conn):
    market = two_chip_calls(conn)
    market.save_prices()
    unchanged = ["0 of 2."] * 2
    assert changed_notes(conn) == unchanged

    conn.execute(
        "UPDATE earnings.eps_results SET reported_eps = 1.2 WHERE cik = %s", (CIKS["AMD"],)
    )
    conn.execute(
        "UPDATE earnings.announcements SET announced_at = announced_at + interval '1 minute'"
        " WHERE cik = %s",
        (CIKS["NVDA"],),
    )
    assert changed_notes(conn) == ["1 of 2 (AMD 2026Q2).", "1 of 2 (NVDA 2026Q2)."]


def split_on(conn: psycopg.Connection, ticker: str, day: date, factor: int | None) -> None:
    """The source divides both closes by 10 from `day` on, and names the split or does not."""
    conn.execute(
        "UPDATE share_prices SET share_price = share_price / 10,"
        " adjusted_close = adjusted_close / 10 WHERE cik = %s AND trading_day >= %s",
        (CIKS[ticker], day),
    )
    conn.execute(
        "UPDATE share_prices SET split_factor = %s WHERE cik = %s AND trading_day = %s",
        (factor, CIKS[ticker], day),
    )


def large_move_note(report: ValidationReport) -> str:
    [note] = [note for note in report.notes if note.startswith("Both closes moved by more than")]
    return note.rsplit("nothing is left out for it: ", 1)[1]


def test_a_split_the_source_names_and_did_not_restate_leaves_the_call_out(conn):
    market = two_chip_calls(conn)
    market.save_prices()
    split_on(conn, "AMD", date(2026, 4, 10), 10)

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert [call.ticker for call in report.measured] == ["NVDA"]
    assert report.excluded == {"a stored price it needs looks wrong": 1}
    assert large_move_note(report) == "none."


@pytest.mark.parametrize(
    "day",
    [
        pytest.param(date(2026, 4, 7), id="in the reaction"),
        pytest.param(date(2026, 4, 10), id="in 5 days"),
        pytest.param(date(2026, 4, 28), id="in 20 days"),
    ],
)
def test_a_large_move_nobody_explains_is_kept_and_named_with_every_call_it_is_in(conn, day):
    market = two_chip_calls(conn)
    market.save_prices()
    split_on(conn, "AMD", day, None)

    assert validation.main([]) == 0

    report = latest_report(conn)
    assert report.calls == 2
    assert large_move_note(report) == f"AMD on {day} (in AMD 2026Q2, NVDA 2026Q2 as a Peer)."


def test_a_large_move_outside_the_returns_is_not_named(conn):
    market = two_chip_calls(conn)
    market.save_prices()
    # The close the reaction starts from is already divided.
    split_on(conn, "AMD", date(2026, 4, 6), None)

    assert validation.main([]) == 0

    assert large_move_note(latest_report(conn)) == "none."


def test_prices_from_before_the_split_factor_was_kept_can_be_validated(conn):
    market = two_chip_calls(conn)
    market.save_prices()
    conn.execute("ALTER TABLE share_prices DROP COLUMN split_factor")
    try:
        assert validation.main([]) == 0
        assert latest_report(conn).calls == 2
    finally:
        store.apply_schema(conn)


def wrong_on(conn: psycopg.Connection, ticker: str, day: date, factor: str) -> str:
    """Both closes are off by `factor` on that day alone. Returns what the note then names."""
    conn.execute(
        "UPDATE share_prices SET share_price = share_price * %(factor)s::numeric,"
        " adjusted_close = adjusted_close * %(factor)s::numeric"
        " WHERE cik = %(cik)s AND trading_day = %(day)s",
        {"factor": factor, "cik": CIKS[ticker], "day": day},
    )
    assert validation.main([]) == 0
    report = latest_report(conn)
    assert (report.calls, report.excluded) == (2, {})
    [note] = [n for n in report.notes if n.startswith("Both closes moved by a quarter")]
    return note.rsplit("nothing is left out for it: ", 1)[1]


@pytest.mark.parametrize("factor", ["1.3", "0.75"])
@pytest.mark.parametrize(
    "day",
    [
        pytest.param(date(2026, 4, 6), id="where the reaction starts"),
        pytest.param(date(2026, 4, 7), id="the entry"),
        pytest.param(date(2026, 4, 14), id="after 5 days"),
        pytest.param(date(2026, 5, 5), id="after 20 days"),
    ],
)
def test_a_swing_on_a_day_a_return_needs_is_kept_and_named(conn, day, factor):
    two_chip_calls(conn).save_prices()

    assert wrong_on(conn, "AMD", day, factor) == (
        f"AMD on {day} (in AMD 2026Q2, NVDA 2026Q2 as a Peer)."
    )


def test_a_swing_between_the_days_a_return_needs_is_not_named(conn):
    two_chip_calls(conn).save_prices()

    assert wrong_on(conn, "AMD", date(2026, 4, 9), "1.3") == "none."


def note_starting(report: ValidationReport, start: str) -> str:
    [note] = [note for note in report.notes if note.startswith(start)]
    return note


HELD_LATER = "Left out because of a Held Transcript only after"


@pytest.mark.parametrize(
    ("quarter", "read_again"), [("2026Q2", False), ("2026Q1", False), ("2026Q1", True)]
)
def test_a_call_held_after_a_report_measured_it_is_named_with_both_spreads(
    conn, run_on, capsys, quarter, read_again
):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    market.save_prices()
    for day in (date(2027, 2, 1), date(2027, 3, 1)):
        run_on(day)
        assert validation.main([]) == 0
    measured = latest_report(conn)
    assert not [note for note in measured.notes if note.startswith(HELD_LATER)]
    first = result(measured, Rule.BASELINE)

    run_on(date(2027, 3, 2))
    # The software Company that is flagged and rises 2%, or the transcript before it.
    save_call(conn, SOFTWARE[0], quarter, datetime(2026, 4, 5, tzinfo=UTC), wrong=True)
    if read_again:  # Without the previous call, which the validation cannot use.
        market.announce(SOFTWARE[0], MONDAYS[0], flagged=True, had_previous_call=False)
    for _ in range(2):  # A later report without the call changes nothing in what is said.
        assert validation.main([]) == 0

        report = latest_report(conn)
        # Kept +2 (5 or 4 calls) against avoided -4. With the flagged one avoided as well its
        # spread was +5: 2 - (5 * -4 + 2) / 6. By the signals alone the other 9 have -1.33.
        assert first.spread == pytest.approx(6)
        assert note_starting(report, HELD_LATER) == (
            f"{HELD_LATER} an earlier report had measured them, so when their return was already "
            f"known: {SOFTWARE[0]} 2026Q2 (last measured in the report of 2027-03-01). The 5-day "
            "spread, with their figures from that report: published numbers +6.00 with them and "
            "+6.00 without; numbers + signals +5.00 with them and +6.00 without; signals only "
            "-3.33 with them and - without."
        )
    assert HELD_LATER in capsys.readouterr().out
    # The result itself is without the call.
    report = latest_report(conn)
    assert (report.calls, result(report, Rule.BASELINE).kept) == (9, 4)


def test_a_held_call_that_no_report_measured_is_not_named_as_left_out_later(conn):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    save_call(conn, SOFTWARE[0], "2026Q2", datetime(2026, 4, 5, tzinfo=UTC), wrong=True)
    market.save_prices()

    for _ in range(2):
        assert validation.main([]) == 0

    assert not [n for n in latest_report(conn).notes if n.startswith(HELD_LATER)]


@pytest.mark.parametrize(
    ("results", "words"),
    [
        (True, "published numbers +6.00; numbers + signals +5.00; signals only -3.33."),
        (False, "not known."),
    ],
)
def test_a_held_call_of_an_old_report_without_its_return_gets_that_reports_spreads(
    conn, run_on, results, words
):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    market.save_prices()
    assert validation.main([]) == 0
    old = latest_report(conn).model_dump(mode="json")
    old["measured"] = [{"ticker": SOFTWARE[0], "fiscal_quarter": "2026Q2"}]
    if not results:
        del old["results"]
    change_log(conn, "UPDATE earnings.validation_reports SET report = %s", (Jsonb(old),))
    run_on(date(2027, 3, 2))
    save_call(conn, SOFTWARE[0], "2026Q2", datetime(2026, 4, 5, tzinfo=UTC), wrong=True)

    assert validation.main([]) == 0

    assert note_starting(latest_report(conn), HELD_LATER).endswith(
        "The result with them cannot be computed from that report. Its own 5-day spreads on "
        f"2027-03-01 were: {words}"
    )


def test_the_notes_say_that_the_calls_read_are_no_random_sample_and_give_both_counts(conn, capsys):
    market = two_chip_calls(conn)
    market.announce("AVGO", MONDAYS[0], guidance=None)
    market.save_prices()

    assert validation.main([]) == 0

    note = note_starting(latest_report(conn), "The calls read are no random sample")
    assert note.endswith("nothing about the unread ones. Read: 2 of 3 announced calls.")
    assert f"- {note}" in capsys.readouterr().out.splitlines()
    label = note_starting(latest_report(conn), "Since 2026-12-30 a lowered outlook")
    assert "only calls announced after that day are an honest test of it" in label


@pytest.mark.parametrize(
    ("day", "minutes", "named"),
    [
        # Entry at the close of 04-07, the fifth day's close on 04-14; 20:00 UTC is 16:00.
        (date(2026, 4, 7), -1, "0 of 1"),
        (date(2026, 4, 7), 0, "1 of 1 (NVDA 2026Q2)"),
        (date(2026, 4, 14), -1, "1 of 1 (NVDA 2026Q2)"),
        (date(2026, 4, 14), 0, "0 of 1"),
    ],
)
def test_a_call_read_while_its_first_days_could_be_seen_is_named(conn, day, minutes, named):
    market = Market(conn, last=date(2026, 5, 12))
    read_at = datetime.combine(day, time(20), UTC) + timedelta(minutes=minutes)
    market.announce("NVDA", MONDAYS[0], read_at=read_at)
    market.save_prices()

    assert validation.main([]) == 0

    note = note_starting(latest_report(conn), "Read after the close the validation enters at")
    assert note.endswith(f"on the signal card too: {named}.")


def idle_row(conn: psycopg.Connection, ticker: str, day: date) -> None:
    """A row as Tiingo sends for a closed day: the close of the day before, and no volume."""
    conn.execute(
        """
        INSERT INTO share_prices (cik, trading_day, share_price, adjusted_close, volume)
        SELECT cik, %(day)s, share_price, adjusted_close, 0 FROM share_prices
        WHERE cik = %(cik)s AND trading_day < %(day)s ORDER BY trading_day DESC LIMIT 1
        ON CONFLICT (cik, trading_day) DO UPDATE
        SET share_price = excluded.share_price, adjusted_close = excluded.adjusted_close, volume = 0
        """,
        {"cik": CIKS[ticker], "day": day},
    )


# Announced on Wednesday, entry on Thursday; the Monday after is Memorial Day.
BEFORE_MEMORIAL_DAY, MEMORIAL_DAY = date(2026, 5, 20), date(2026, 5, 25)


def exit_day(conn: psycopg.Connection) -> date:
    assert validation.main([]) == 0
    return only_call(conn).main.exit_day


def test_a_return_across_a_holiday_does_not_count_it_as_a_trading_day(conn):
    market = Market(conn, last=date(2026, 6, 5))
    market.announce("NVDA", BEFORE_MEMORIAL_DAY)
    market.save_prices()
    assert exit_day(conn) == date(2026, 5, 29)

    # Half of the Companies have a row for it.
    for ticker in [*CIKS][::2]:
        idle_row(conn, ticker, MEMORIAL_DAY)

    assert exit_day(conn) == date(2026, 5, 29)


def test_a_day_without_any_trade_at_all_is_no_trading_day(conn, capsys):
    market = Market(conn, last=date(2026, 6, 5))
    market.announce("NVDA", BEFORE_MEMORIAL_DAY)
    market.save_prices()
    closed = date(2026, 5, 27)
    halted = [*CIKS][1:]
    for ticker in halted:
        idle_row(conn, ticker, closed)
    # One share was traded, so the market was open.
    assert exit_day(conn) == date(2026, 5, 29)

    idle_row(conn, [*CIKS][0], closed)

    assert exit_day(conn) == date(2026, 6, 1)


def test_the_summary_ends_the_prices_before_a_holiday(conn, capsys):
    market = Market(conn, last=date(2026, 5, 22))
    market.announce("NVDA", MONDAYS[0])
    market.save_prices()
    for ticker in CIKS:
        idle_row(conn, ticker, MEMORIAL_DAY)

    assert validation.main([]) == 0

    printed = capsys.readouterr().out
    assert "2026-05-22" in printed
    assert "2026-05-25" not in printed
