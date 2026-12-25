"""signals-validate on made-up calls and prices, with results worked out by hand."""

import random
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg.types.json import Jsonb
from signals_api_fixtures import get

from earnings_signals import macro_events, store, validation
from earnings_signals.calls import Announcement, EpsResult
from earnings_signals.groups import VALIDATION_GROUP
from earnings_signals.reading import instructions_hash
from earnings_signals.release_instructions import release_instructions_hash
from earnings_signals.release_numbers import OutlookState
from earnings_signals.release_reading import (
    Amount,
    FigureName,
    Outlook,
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
    Improvement,
    Rule,
    RuleResult,
    ValidationReport,
    Weeks,
)
from stock_agent import db
from stock_agent.db import Company, DailyPrice

CHIPS = VALIDATION_GROUP["semiconductors"]
SOFTWARE = VALIDATION_GROUP["software"]
HOLIDAYS = {date(2026, 4, 3), date(2026, 5, 25)}
# Mondays: five weeks in a row, one chip maker and one software Company announcing in each.
MONDAYS = [date(2026, 4, 6) + timedelta(weeks=week) for week in range(5)]
CIKS = {ticker: cik for cik, ticker in enumerate((*CHIPS, *SOFTWARE), start=1)}


def weekdays(first: date, last: date) -> list[date]:
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    return [day for day in days if day.weekday() < 5 and day not in HOLIDAYS]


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
        for ticker, cik in CIKS.items():
            store.add_company(conn, Company(cik=cik, ticker=ticker, name=f"{ticker} (made up)"))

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
        **reading_fields: object,
    ) -> None:
        """An announcement with its EPS (against 1.00) and reading; `at` is in UTC, by default
        16:30 in New York in summer."""
        cik, quarter = CIKS[ticker], f"2026Q{(day.month + 2) // 3}"
        store.save_announcement(
            self.conn,
            cik,
            Announcement(
                ticker=ticker,
                fiscal_quarter=quarter,
                period_end=date(2026, 3, 31),
                announced_at=datetime.combine(day, at, UTC),
                accession_number="0000000001-26-000001",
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
            store.save_eps_results(self.conn, cik, [result])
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
                release_accession="0000000001-26-000001",
            ).model_copy(update=reading_fields)
            store.save_reading(self.conn, cik, reading, read_at or datetime.now(UTC))

    def read_release(self, ticker: str, fields: dict[str, object], quarter: str = "2026Q2") -> None:
        """A Release Reading of the release `announce` stores; without fields it holds nothing."""
        reading = ReleaseReading(
            ticker=ticker,
            fiscal_quarter=quarter,
            gives_outlook=False,
            model=VALIDATED_MODEL,
            instructions_hash=release_instructions_hash(),
            release_accession="0000000001-26-000001",
            read_at=datetime.now(UTC),
        ).model_copy(update=fields)
        store.save_release_reading(self.conn, CIKS[ticker], reading)

    def save_prices(self) -> None:
        for ticker, cik in CIKS.items():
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
    market.announce("MRVL", MONDAYS[0], had_release=False)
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
        "no previous call to compare with": 1,
        "read with a release replaced since": 1,
        "no announcement for the reading": 1,
        "5 days not over yet": 1,
        "no price on a needed Trading Day": 2,
    }
    assert report.models == [VALIDATED_MODEL]
    assert "Without a matching EPS result, counted as not negative: 1 of 1." in report.notes
    # QCOM announced on the second day of MU's window.
    assert "With a Peer announcing between the announcement and the 5-day exit: 1 of 1." in (
        report.notes
    )
    printed = capsys.readouterr().out.splitlines()
    assert [line for line in printed if line in {f"- {note}" for note in report.notes}] == [
        f"- {note}" for note in report.notes
    ]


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


def test_the_calls_in_time_are_also_reported_apart(conn):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    late = datetime(2026, 12, 1, tzinfo=UTC)
    conn.execute(
        "UPDATE earnings.readings r SET read_at = a.announced_at + interval '1 hour'"
        " FROM earnings.announcements a WHERE (a.cik, a.fiscal_quarter) = (r.cik, r.fiscal_quarter)"
    )
    market.save_prices()

    assert validation.main([]) == 0
    report = latest_report(conn)
    assert report.in_time_results == [result(report, rule) for rule in Rule]
    assert report.in_time_improvement == improvement(report)

    # One chip maker less: four avoided calls are under the minimum for an interval.
    conn.execute("UPDATE earnings.readings SET read_at = %s WHERE cik = %s", (late, CIKS[CHIPS[0]]))
    assert validation.main([]) == 0
    fewer = latest_report(conn)
    assert (fewer.results, fewer.improvements) == (report.results, report.improvements)
    baseline = fewer.in_time_results[0]
    assert (baseline.rule, baseline.weeks, baseline.trading_days) == (Rule.BASELINE, Weeks.ALL, 5)
    assert (baseline.avoided, baseline.kept, baseline.spread_low) == (4, 5, None)

    conn.execute("UPDATE earnings.readings SET read_at = %s", (late,))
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
    # No Release Reading is stored: an outlook that is compared is known without one, the
    # Company's own EPS is not.
    assert [(found.check, found.calls) for found in checks] == list(
        zip(Check, (1, 1, 1, 1, 0), strict=True)
    )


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
    ],
)
def test_a_first_outlook_below_the_reported_quarter_counts_in_its_check_alone(
    conn, guidance, fields, outlook, change, avoided
):
    market = Market(conn, last=date(2026, 5, 12))
    # The EPS beats and the share falls, so the outlook decides.
    market.announce("NVDA", MONDAYS[0], guidance=Guidance(guidance))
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


def own_eps(gaap: str | None = None, non_gaap: str | None = None) -> dict[str, object]:
    figures = {"eps_gaap": gaap, "eps_non_gaap": non_gaap}
    return {
        name: Amount(value=Decimal(value), quote="Made up.")
        for name, value in figures.items()
        if value is not None
    }


@pytest.mark.parametrize(
    ("source", "fields", "used", "avoided"),
    [
        pytest.param("1.10", own_eps("1.50", "0.99"), "0.99", True, id="non-GAAP comes first"),
        pytest.param("1.10", own_eps("0.50", "1.00"), "1.00", False, id="equal is not below"),
        pytest.param("0.90", own_eps("0.50", "1.20"), "1.20", False, id="the source alone misses"),
        pytest.param("1.10", own_eps("-0.10"), "-0.10", True, id="GAAP when there is no other"),
        pytest.param(
            "0.90",
            own_eps("0.50") | {"refused": [FigureName.EPS_NON_GAAP]},
            None,
            None,
            id="non-GAAP refused",
        ),
        pytest.param("0.90", {}, None, None, id="no figure"),
        pytest.param("0.90", None, None, None, id="release not read"),
        # As in the main baseline: a missing estimate is no warning.
        pytest.param(None, own_eps("-9.00"), "-9.00", False, id="no estimate"),
        pytest.param(None, {}, None, None, id="no estimate and no figure"),
    ],
)
def test_the_releases_eps_replaces_the_sources_in_its_check_alone(
    conn, source, fields, used, avoided
):
    market = Market(conn, last=date(2026, 5, 12))
    # The outlook is maintained and the share falls, so the EPS decides.
    market.announce("NVDA", MONDAYS[0], eps=source)
    market.step("NVDA", date(2026, 4, 7), "0.90")
    if fields is not None:
        market.read_release("NVDA", fields)
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.release_eps == (None if used is None else Decimal(used))
    basis = "non_gaap" if fields and "eps_non_gaap" in fields else "gaap"
    assert call.release_eps_basis == (None if used is None else basis)
    assert call.avoided_with_release_eps is avoided
    assert (Rule.BASELINE in call.avoided_by) == (source == "0.90")
    # The source's figure stays the reported one.
    assert (None if call.eps is None else str(call.eps.reported)) == source
    check = latest_report(conn).checks[list(Check).index(Check.RELEASE_EPS)]
    assert check.calls == int(avoided is not None)
    assert check.used == int(avoided is not None and source is not None)


@pytest.mark.parametrize(("days_off", "avoided"), [(0, True), (3, True), (4, False)])
def test_the_estimate_counts_in_the_eps_check_without_the_sources_own_figure(
    conn, days_off, avoided
):
    market = Market(conn, last=date(2026, 5, 12))
    market.announce("NVDA", MONDAYS[0])
    conn.execute(
        "UPDATE earnings.eps_results SET reported_eps = NULL, reported_on = reported_on + %s::int",
        [days_off],
    )
    market.step("NVDA", date(2026, 4, 7), "0.90")
    market.read_release("NVDA", own_eps("0.99"))
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.avoided_with_release_eps is avoided
    assert Rule.BASELINE not in call.avoided_by
    if avoided:
        assert call.eps is not None
        assert (call.eps.reported, call.eps.estimated) == (None, Decimal("1.00"))
    else:
        assert call.eps is None
    report = latest_report(conn)
    assert report.checks[-1].used == int(avoided)
    # The main baseline still has no EPS.
    assert "Without a matching EPS result, counted as not negative: 1 of 1." in report.notes


def test_the_notes_say_how_much_each_check_on_the_release_tested(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    # Of six calls: two first outlooks compared, one of the year alone, one compared by the
    # Company, one refused, one release not read.
    for ticker in ("NVDA", "AMD", "AVGO", "TXN", "INTC"):
        market.announce(ticker, MONDAYS[0], guidance=Guidance.NONE)
    market.announce("QCOM", MONDAYS[0], eps=None)
    market.read_release("NVDA", REVENUE | next_quarter(80) | own_eps("0.50"))
    market.read_release("AMD", REVENUE | next_quarter(120) | own_eps("1.50"))
    market.read_release("AVGO", REVENUE | next_quarter(None) | own_eps("1.50"))
    market.read_release("QCOM", own_eps("1.50"))
    market.read_release("TXN", REFUSED_REVENUE | next_quarter(80))
    market.save_prices()

    assert validation.main([]) == 0

    report = latest_report(conn)
    outlook, eps = report.checks[3:]
    assert [(c.calls, c.used) for c in (outlook, eps)] == [(4, 2), (4, 3)]
    assert (
        "Check New-period outlook: 2 of its 4 calls used a first outlook for the next quarter; the "
        "others are as in the main result. Left out because a figure is not known: 2. An outlook "
        "below the quarter just reported can be the season alone, which the Check cannot tell."
    ) in report.notes
    assert (
        "Check EPS from the release: 3 of its 4 calls used the release's figure; the others have "
        "no estimate, which counts as not negative, as in the main result: 1. Left out because "
        "the release's figure is not known: 2."
    ) in report.notes
    assert (
        "A Check that measures fewer calls than the main result differs from it in its calls "
        "too, not only in its rule."
    ) in report.notes


def test_a_check_that_used_nothing_says_it_has_tested_nothing(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, ["0.98"] * 5)  # every outlook is compared
    market.save_prices()

    assert validation.main([]) == 0

    outlook, eps = latest_report(conn).checks[3:]
    assert [(c.calls, c.used) for c in (outlook, eps)] == [(20, 0), (0, 0)]
    # It has an interval, but it is the main result's own.
    assert outlook.improvement.low is not None
    lines = capsys.readouterr().out.splitlines()
    start = lines.index("- New-period outlook (20 calls, none used what the Check changes)")
    assert lines[start + 1] == (
        "  This Check has tested nothing yet: in each of its calls it is the same as the main "
        "result."
    )


def test_the_checks_on_the_release_still_need_two_of_three(conn):
    market = Market(conn, last=date(2026, 5, 12))
    # The share does not move: no second warning beside the one each Check adds.
    market.announce("NVDA", MONDAYS[0], guidance=Guidance.NONE)
    market.read_release("NVDA", REVENUE | next_quarter(80) | own_eps("0.50"))
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    # Never both changes at once: that would make two warnings.
    assert (call.avoided_with_new_period_outlook, call.avoided_with_release_eps) == (False, False)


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
    market.read_release("NVDA", REVENUE | next_quarter(80) | own_eps("0.50"))
    conn.execute("UPDATE earnings.release_readings SET reading = reading || %s", [Jsonb(changes)])
    market.save_prices()

    assert validation.main([]) == 0

    call = only_call(conn)
    assert call.outlook is OutlookState.NOT_KNOWN
    assert (call.next_quarter_change, call.release_eps) == (None, None)
    assert (call.avoided_with_new_period_outlook, call.avoided_with_release_eps) == (None, None)


def other_notes(report: ValidationReport) -> list[str]:
    """Those that do not count what a Check used."""
    return [note for note in report.notes if not note.startswith("Check ")]


def test_the_main_result_is_the_same_with_and_without_release_readings(conn):
    market = Market(conn, last=date(2026, 5, 12))
    newly_avoided_weeks(market, ["0.98", "1.10", "0.97", "1.03", "0.95"])
    conn.execute(
        """UPDATE earnings.readings SET reading = reading || '{"release_guidance": "none"}'"""
        " WHERE reading->>'release_guidance' = 'maintained'"
    )
    for week, monday in enumerate(MONDAYS):  # the entry day, so a reaction below zero
        market.step(SOFTWARE[week], monday + timedelta(days=1), "0.99")
    market.save_prices()
    assert validation.main([]) == 0
    without = latest_report(conn)

    # Under both Checks every call with a falling share is now avoided.
    for call in without.measured:
        market.read_release(
            call.ticker, REVENUE | next_quarter(80) | own_eps("0.50"), call.fiscal_quarter
        )
    assert validation.main([]) == 0
    with_readings = latest_report(conn)

    assert [found.calls for found in without.checks[3:]] == [5, 0]
    assert [found.calls for found in with_readings.checks[3:]] == [20, 20]
    assert with_readings.checks[:3] == without.checks[:3]
    from_the_release = {
        "outlook",
        "next_quarter_change",
        "release_eps",
        "release_eps_basis",
        "avoided_with_new_period_outlook",
        "avoided_with_release_eps",
    }
    left_out = {
        "created_at": True,
        "checks": True,
        "notes": True,
        "measured": {"__all__": from_the_release},
    }
    assert with_readings.model_dump(exclude=left_out) == without.model_dump(exclude=left_out)
    assert other_notes(with_readings) == other_notes(without)
    for field in ("avoided_with_new_period_outlook", "avoided_with_release_eps"):
        changed = [call for call in with_readings.measured if getattr(call, field)]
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
    assert [found.calls for found in with_checks.checks] == [20, 20, 20, 20, 0]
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
        "Checks: the same question with one thing changed. Added on 2026-12-25, after a first "
        "result had been seen: only calls announced after that date are an honest test of them, "
        "and none replaces the answer above."
    )
    assert start == 9
    # No share moved up to its entry day's close in the first week, but later calls react to
    # what the week before did to their Peers.
    assert lines[start + 1].startswith("- Reaction-only baseline (20 calls, ")
    assert lines[start + 3].startswith(
        "- Without announcing Peers (20 calls, 10 avoided by the signals alone): the signals "
        "change the spread by +"
    )
    assert lines[start + 4] == (
        "  In this sample the signals improved on the published numbers alone; an early "
        "indication only."
    )
    # No average under the minimum sample.
    assert lines[start + 5 : start + 7] == [
        "- Adjusted for Beta (0 calls)",
        "  This Check has tested nothing yet: it can measure no call.",
    ]
    assert lines[start + 9 : start + 11] == [
        "- EPS from the release (0 calls)",
        "  This Check has tested nothing yet: it can measure no call.",
    ]


def test_a_check_under_the_minimum_shows_its_counts_and_no_change(conn, capsys):
    market = Market(conn, last=date(2026, 5, 12))
    five_weeks(market)
    market.save_prices()

    assert validation.main([]) == 0

    # The change is known, but one newly avoided call is too few to show it.
    without = latest_report(conn).checks[1]
    assert without.improvement.spread_change is not None
    lines = capsys.readouterr().out.splitlines()
    start = lines.index("- Without announcing Peers (10 calls, 1 avoided by the signals alone)")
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


GOOD, BAD = (Decimal("1.1"), Decimal(1)), (Decimal("0.9"), Decimal(1))


@pytest.mark.parametrize(
    ("eps", "guidance", "reaction", "avoids"),
    [
        (BAD, Guidance.LOWERED, -1.0, True),
        (BAD, Guidance.LOWERED, 1.0, True),
        (BAD, Guidance.MAINTAINED, -1.0, True),
        (GOOD, Guidance.LOWERED, -1.0, True),
        (None, Guidance.LOWERED, -1.0, True),
        (BAD, Guidance.NONE, 1.0, False),
        (None, Guidance.LOWERED, 1.0, False),
        ((Decimal(1), Decimal(1)), Guidance.LOWERED, 0.0, False),
    ],
)
def test_the_baseline_avoids_on_two_of_three(eps, guidance, reaction, avoids):
    assert baseline_avoids(eps, guidance, reaction) is avoids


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
    conn.execute("""UPDATE earnings.readings SET reading = '{"signals": "words of the call"}'""")

    assert validation.main([]) == 1
    assert error_line(capsys) == (
        "signals-validate: a stored CallReading does not have the expected form; store it again"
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
