"""Read and unread Earnings Calls with everything stored around them, for each list the API serves.
Read from Postgres, without calling a model."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg
from pydantic import BaseModel, Field

from earnings_signals import store
from earnings_signals.call_state import (
    CallState,
    TranscriptRequests,
    transcript_requests,
    unread_state,
)
from earnings_signals.calls import (
    Announcement,
    EpsAgainstEstimate,
    FiscalQuarter,
    eastern_date,
    next_quarter,
    previous_quarter,
)
from earnings_signals.eps_basis import EpsPair, NotShown, PairBasis, judge_pair
from earnings_signals.groups import Group, group_of, industry_of
from earnings_signals.held_transcript import WHAT, WHY, Doubt, HoldReason
from earnings_signals.outlook_result import OutlookResult, outlook_result
from earnings_signals.published import PublishedNumbers, published_numbers
from earnings_signals.reading_log import (
    RESTS_ON_A_HELD_ONE,
    ChosenReading,
    Standing,
    was_in_time,
)
from earnings_signals.readings import (
    chosen_call_readings,
    chosen_release_readings,
    find_announcements,
)
from earnings_signals.release_numbers import ReleaseNumbers, release_numbers
from earnings_signals.release_reading import ReleaseReading, current_reading
from earnings_signals.share_split import was_split
from earnings_signals.signals import CallReading, CallSignal, Guidance, caution_score, is_flagged
from stock_agent.db import DailyPrice
from stock_agent.facts import Ticker

IN_TIME = (
    "Whether the reading was stored before the deadline, as the validation decides it; false: a "
    "backtest. Null when the call has no reading or no known deadline."
)
READ_AT = (
    "When the reading shown was made. Reading the call again moves it only when that reading does "
    "not count (`record.standing`)."
)

OUTLOOK_RESULT = (
    "What the Company reported against the outlook it gave one quarter before. It never "
    "enters the Caution Score; the published numbers of the validation use its EPS. Null when "
    "the call's announcement is not stored."
)

EPS_PAIR_BASIS = (
    "Whether the two figures of `published.eps` are on one basis, told from the Company's own "
    "releases of this quarter and the one before. `same`: both are on its non-GAAP basis. "
    "`different`: one is and the other is not. `not_shown`: anything else, also when neither is. "
    "Only with `same` may the reported EPS be called above or below the estimate. Null without "
    "`published.eps`."
)

EPS_PAIR_NOT_SHOWN = (
    "The first reason why `eps_pair_basis` is `not_shown`; null otherwise. `release_not_read` and "
    "`before_not_read`: no reading of the release of this quarter, or of the one before, counts. "
    "`no_non_gaap_eps` and `no_outlook`: no non-GAAP EPS is known from this release, or no "
    "non-GAAP EPS outlook from the one before. `may_be_split`: the shares were split in between, "
    "or the stored prices do not tell. `reported_not_settled`: the release does not tell which of "
    "its figures the reported one is. `estimate_away`: the estimate is too far from the outlook to "
    "tell. `neither`: neither figure is on the Company's non-GAAP basis."
)


class ReadingRecord(BaseModel):
    """Which of a call's stored readings is shown. None is ever overwritten: the earliest one by the
    validated model, under the current instructions and with the texts stored now, counts."""

    standing: Standing = Field(
        description="`counts`, or why no reading of the call does; the one shown is then outdated "
        "and shown only until the call is read again. `missed_a_text`: it was made without the "
        "previous call or the release, which is stored by now. A reading that rests on a held "
        "transcript (`held_transcript`, `held_previous_transcript`) is never shown."
    )
    readings_made: int = Field(description="Readings stored of the call, this one included.")
    migrated: bool = Field(
        description="Whether it was made by a version that kept only one reading of each call."
    )
    overwrote_an_earlier_one: bool = Field(
        description="Whether it is known to have overwritten an earlier reading then, whose time "
        "is no longer stored. False does not prove that there was none."
    )


class TranscriptDoubt(BaseModel):
    """What speaks against a call's transcript that is used all the same."""

    reason: HoldReason | Doubt
    what: str = Field(description="What may be wrong with it, to stand after a colon.")
    why: str = Field(description="How that shows.")


DOUBT = (
    "Set when the call's transcript is used although something speaks against it: too little to "
    "hold it, or found only since it was judged, which stands from 2027 on."
)


class ReadCall(BaseModel):
    """One Earnings Call with its Call Reading and Caution Score."""

    ticker: Ticker
    name: str
    industry: str
    group: Group
    fiscal_quarter: FiscalQuarter
    announced_at: datetime | None = Field(
        description="When the Earnings Release was public; null when none is stored."
    )
    caution_score: int
    flagged: bool
    signals: list[CallSignal]
    had_previous_call: bool
    had_release: bool
    release_guidance: Guidance = Field(
        description="What the Earnings Release does to the Company's own outlook. `none`: it gives "
        "no outlook, or only a first one for a new period, or the call was read without it."
    )
    earlier_outlook_asked: bool = Field(
        description="Whether the reading looked for the outlook before a guidance cut. False for "
        "one made before that was asked, whose signals then lack it without it being missing."
    )
    read_at: datetime = Field(description=READ_AT)
    model: str
    instructions_hash: str = Field(description="Changes with the reading instructions.")
    record: ReadingRecord
    doubt: TranscriptDoubt | None = Field(description=DOUBT)


class Hold(BaseModel):
    """Why a transcript is held: kept, but never used."""

    fiscal_quarter: FiscalQuarter = Field(description="The quarter it is stored for.")
    reason: HoldReason
    what: str = Field(description="What is wrong with it, to stand after a colon.")
    why: str = Field(description="How that shows.")


class HeldCall(BaseModel):
    """An announced call without a Call Reading that counts, as its transcript is held."""

    ticker: Ticker
    announced_at: datetime
    hold: Hold


class CompanyCall(ReadCall):
    """A read call with the published numbers around it."""

    in_time: bool | None = Field(description=IN_TIME)
    published: PublishedNumbers
    release: ReleaseNumbers
    outlook_result: OutlookResult | None = Field(description=OUTLOOK_RESULT)
    eps_pair_basis: PairBasis | None = Field(description=EPS_PAIR_BASIS)
    eps_pair_not_shown: NotShown | None = Field(description=EPS_PAIR_NOT_SHOWN)


class ListedCall(BaseModel):
    """One call of the list, read or not."""

    ticker: Ticker
    name: str
    industry: str
    group: Group
    fiscal_quarter: FiscalQuarter
    announced_at: datetime | None = Field(
        description="When the Earnings Release was public; null when none is stored, which only "
        "a read call can lack."
    )
    state: CallState = Field(
        description="Whether the call is read, and otherwise what it waits for. `older_format`: "
        "its reading must be made again. `left_out`: it is read only when its quarter is named. "
        "`held_transcript`: what the source sent is not this whole call, so it is held, and the "
        "source is asked again. `held_for_good`: it kept sending one and is not asked again. "
        "`transcript_not_checked`: `signals-update` has yet to check it. "
        "`held_previous_transcript`: the call was read, but with a held transcript as the previous "
        "call, so its score is not shown and it is read again."
    )
    hold: Hold | None = Field(
        description="The transcript that these last four states are about; null for the others."
    )
    caution_score: int | None = Field(description="Null, never 0, unless `state` is `read`.")
    flagged: bool | None = Field(description="Null unless `state` is `read`.")
    signals: list[CallSignal] | None = Field(description="Null unless `state` is `read`.")
    read_at: datetime | None = Field(description=f"Null unless `state` is `read`. {READ_AT}")
    in_time: bool | None = Field(description=IN_TIME)
    model: str | None = Field(description="Null unless `state` is `read`.")
    instructions_hash: str | None = Field(
        description="Null unless `state` is `read`. Changes with the reading instructions."
    )
    had_previous_call: bool | None = Field(
        description="Whether the call was read with the one before it; false: it was missing then, "
        "so what is new in the call was judged against less. Null unless `state` is `read`."
    )
    had_release: bool | None = Field(
        description="The same for its Earnings Release. Null unless `state` is `read`."
    )
    record: ReadingRecord | None = Field(description="Null unless `state` is `read`.")
    previous_score: int | None = Field(
        description="The previous fiscal quarter's Caution Score; null when that quarter has no "
        "readable Call Reading."
    )
    previous_flagged: bool | None = Field(description="Null when `previous_score` is.")
    next_score: int | None = Field(
        description="The next fiscal quarter's Caution Score, for a call that is not the newest; "
        "null when that quarter has no readable Call Reading."
    )
    next_flagged: bool | None = Field(description="Null when `next_score` is.")
    doubt: TranscriptDoubt | None = Field(description=DOUBT)
    transcript_requests: TranscriptRequests
    published: PublishedNumbers
    release: ReleaseNumbers
    outlook_result: OutlookResult | None = Field(description=OUTLOOK_RESULT)
    eps_pair_basis: PairBasis | None = Field(description=EPS_PAIR_BASIS)
    eps_pair_not_shown: NotShown | None = Field(description=EPS_PAIR_NOT_SHOWN)


@dataclass(frozen=True)
class StoredReadings:
    """What a query for some Companies' readings found."""

    calls: list[ReadCall]
    # By the Company's current ticker; also those in an older format, but none that rests on a
    # Held Transcript.
    chosen: dict[store.CallKey, ChosenReading[CallReading]]
    # Every quarter that is announced or read.
    rows: list[store.QuarterRow]
    # The Company of each reading whose stored shape is not this version's.
    unreadable: list[Ticker]
    # Each Company's newest quarter, read or not, so that no older one passes for it.
    newest: dict[Ticker, store.QuarterRow]
    # The Companies with at least one stored announcement.
    announced: set[Ticker]
    # The calls without a reading to show whose own transcript is held, and those read with the
    # one before it held.
    held: dict[store.CallKey, HoldReason]
    held_previous: dict[store.CallKey, HoldReason]
    # The calls whose transcript is used although something speaks against it.
    doubted: dict[store.CallKey, TranscriptDoubt]


def find_readings(conn: psycopg.Connection, tickers: list[str]) -> StoredReadings:
    """Every read call of `tickers`, by ticker, newest quarter first."""
    readings = chosen_call_readings(conn, tickers)
    chosen = {
        key: reading
        for key, reading in readings.items()
        if reading.standing not in RESTS_ON_A_HELD_ONE
    }
    rows = [
        row
        for row in store.announced_or_read_quarters(conn, tickers)
        if row.announced_at is not None or (row.ticker, row.fiscal_quarter) in chosen
    ]
    held = {
        key: reason
        for key, reason in store.held_transcripts(conn, tickers).items()
        if key not in chosen
    }
    held_previous = {
        key: reading.held
        for key, reading in readings.items()
        if reading.standing is Standing.HELD_PREVIOUS_TRANSCRIPT
        and reading.held is not None
        and key not in held
    }
    doubted = {
        key: TranscriptDoubt(reason=reason, what=WHAT[reason], why=WHY[reason])
        for key, reason in store.doubted_transcripts(conn, tickers).items()
    }
    found = StoredReadings([], chosen, rows, [], {}, set(), held, held_previous, doubted)
    for row in rows:
        found.newest.setdefault(row.ticker, row)
        if row.announced_at is not None:
            found.announced.add(row.ticker)
        reading = chosen.get((row.ticker, row.fiscal_quarter))
        if reading is None:
            continue
        if reading.reading is None:
            found.unreadable.append(row.ticker)
        else:
            found.calls.append(_read_call(row, reading, reading.reading, doubted))
    return found


def listed_calls(
    conn: psycopg.Connection,
    found: StoredReadings,
    rows: Sequence[store.QuarterRow],
    position_usd: int,
) -> list[ListedCall]:
    """The calls of `rows`, which are among `found.rows`, newest announcement first."""
    read = {(call.ticker, call.fiscal_quarter): call for call in found.calls}
    companies = {ticker: stored_company(conn, ticker) for ticker in {row.ticker for row in rows}}
    announced = [
        announcement
        for row in rows
        if (announcement := companies[row.ticker].announcement(row.fiscal_quarter)) is not None
    ]
    numbers = published_numbers(conn, announced, position_usd)
    listed = []
    for row in rows:
        ticker, quarter = row.ticker, row.fiscal_quarter
        group = group_of(ticker)
        if group is None:
            raise ValueError(f"{ticker} is in no group")
        company, call = companies[ticker], read.get((ticker, quarter))
        history = store.request_history(conn, ticker)
        announcement = company.announcement(quarter)
        if call is not None:
            state = CallState.READ
        elif (ticker, quarter) in found.chosen:
            state = CallState.OLDER_FORMAT
        elif announcement is None:
            raise ValueError(f"{ticker} {quarter} is neither announced nor read")
        else:
            state = unread_state(
                announcement,
                [a.fiscal_quarter for a in company.announcements],
                store.transcript_checks(conn, ticker),
                history,
                group,
                held=found.held.get((ticker, quarter)),
            )
            if (ticker, quarter) in found.held_previous:
                state = CallState.HELD_PREVIOUS_TRANSCRIPT
        chosen = found.chosen.get((ticker, quarter))
        previous = read.get((ticker, previous_quarter(quarter)))
        following = read.get((ticker, next_quarter(quarter)))
        published = numbers.get((ticker, quarter), PublishedNumbers())
        pair = company.eps_pair(quarter, published.eps)
        listed.append(
            ListedCall(
                ticker=ticker,
                name=row.name,
                industry=industry_of(ticker) or "",
                group=group,
                fiscal_quarter=quarter,
                announced_at=row.announced_at,
                state=state,
                hold=_hold(found, (ticker, quarter)),
                caution_score=None if call is None else call.caution_score,
                flagged=None if call is None else call.flagged,
                signals=None if call is None else call.signals,
                read_at=None if call is None else call.read_at,
                in_time=None if call is None else call_in_time(call, published),
                model=None if call is None else call.model,
                instructions_hash=None if call is None else call.instructions_hash,
                had_previous_call=None if call is None else call.had_previous_call,
                had_release=None if call is None else call.had_release,
                record=None if call is None else call.record,
                previous_score=None if previous is None else previous.caution_score,
                previous_flagged=None if previous is None else previous.flagged,
                next_score=None if following is None else following.caution_score,
                next_flagged=None if following is None else following.flagged,
                doubt=found.doubted.get((ticker, quarter)),
                transcript_requests=transcript_requests(history, quarter),
                published=published,
                release=company.release_numbers(
                    quarter, None if chosen is None else chosen.reading, published
                ),
                outlook_result=company.outlook_result(quarter),
                eps_pair_basis=pair.basis,
                eps_pair_not_shown=pair.why_not_shown,
            )
        )
    return sorted(listed, key=_rank)


def held_calls(found: StoredReadings) -> list[HeldCall]:
    """Every announced call without a reading to show whose own transcript is held, by ticker, the
    newest quarter first."""
    return [
        HeldCall(ticker=row.ticker, announced_at=row.announced_at, hold=hold)
        for row in found.rows
        if row.announced_at is not None
        and (row.ticker, row.fiscal_quarter) in found.held
        and (hold := _hold(found, (row.ticker, row.fiscal_quarter))) is not None
    ]


def _hold(found: StoredReadings, key: store.CallKey) -> Hold | None:
    ticker, quarter = key
    if reason := found.held.get(key):
        held = quarter
    elif reason := found.held_previous.get(key):
        held = previous_quarter(quarter)
    else:
        return None
    return Hold(fiscal_quarter=held, reason=reason, what=WHAT[reason], why=WHY[reason])


@dataclass(frozen=True)
class StoredCompany:
    """What is stored of one Company besides its Call Readings."""

    ticker: Ticker
    # Oldest first.
    announcements: list[Announcement]
    release_readings: dict[store.CallKey, ChosenReading[ReleaseReading]]
    # Oldest first, from before the first announcement on.
    prices: list[DailyPrice]

    def announcement(self, quarter: FiscalQuarter) -> Announcement | None:
        return next((a for a in self.announcements if a.fiscal_quarter == quarter), None)

    def release_numbers(
        self, quarter: FiscalQuarter, call: CallReading | None, published: PublishedNumbers
    ) -> ReleaseNumbers:
        """What is known of the quarter's release; `call` is None when it is not read."""
        announcement = self.announcement(quarter)
        accession = None if announcement is None else announcement.accession_number
        # Read without the release, or with one replaced since, it says nothing of this one; the
        # validation leaves such a call out.
        is_of_it = call is not None and call.had_release and call.release_accession == accession
        return release_numbers(
            self._release_reading(quarter),
            call.release_guidance if call is not None and is_of_it else None,
            None if published.eps is None else published.eps.reported,
            announcement,
            is_outdated=self._is_outdated(quarter),
        )

    def outlook_result(self, quarter: FiscalQuarter) -> OutlookResult | None:
        """What came against the outlook of the quarter before; None when `quarter` is not
        announced."""
        announced = self.announcement(quarter)
        if announced is None:
            return None
        before = previous_quarter(quarter)
        announced_before = self.announcement(before)
        return outlook_result(
            quarter,
            self._release_reading(before),
            self._release_reading(quarter),
            # A quarter dated by its 10-Q or 10-K is stored with an empty release.
            before_is_stored=announced_before is not None
            and bool(announced_before.release_text.strip()),
            was_split=self._was_split_before(quarter),
            before_is_outdated=self._is_outdated(before),
            now_is_outdated=self._is_outdated(quarter),
        )

    def eps_pair(self, quarter: FiscalQuarter, eps: EpsAgainstEstimate | None) -> EpsPair:
        """Whether the source's two figures for the quarter are on one basis."""
        if eps is None:
            return EpsPair()
        return judge_pair(
            eps.reported,
            eps.estimated,
            self._release_reading(quarter),
            self._release_reading(previous_quarter(quarter)),
            may_be_split=self._was_split_before(quarter) is not False,
        )

    def _was_split_before(self, quarter: FiscalQuarter) -> bool | None:
        """Whether the shares were split since the announcement of the quarter before; None when
        that is not known."""
        announced = self.announcement(quarter)
        before = self.announcement(previous_quarter(quarter))
        if announced is None or before is None:
            return None
        return was_split(
            self.prices, eastern_date(before.announced_at), eastern_date(announced.announced_at)
        )

    def _release_reading(self, quarter: FiscalQuarter) -> ReleaseReading | None:
        """The one that counts of the release stored now. Another would be shown as what the
        release says."""
        announcement = self.announcement(quarter)
        chosen = self.release_readings.get((self.ticker, quarter))
        return current_reading(
            chosen.reading if chosen is not None and chosen.counts else None,
            None if announcement is None else announcement.accession_number,
        )

    def _is_outdated(self, quarter: FiscalQuarter) -> bool:
        """Whether the release stored now was read, but no reading of it counts. One of a release
        replaced since is not of it; one in an older format no longer says of which it was."""
        announcement = self.announcement(quarter)
        chosen = self.release_readings.get((self.ticker, quarter))
        if announcement is None or chosen is None or chosen.counts:
            return False
        reading = chosen.reading
        return reading is None or reading.release_accession == announcement.accession_number


def stored_company(conn: psycopg.Connection, ticker: Ticker) -> StoredCompany:
    announcements = find_announcements(conn, ticker)
    first = min((eastern_date(a.announced_at) for a in announcements), default=None)
    return StoredCompany(
        ticker,
        announcements,
        chosen_release_readings(conn, [ticker]),
        # A few days more, for a first announcement on a day without trading.
        [] if first is None else store.daily_prices(conn, ticker, first - timedelta(days=7)),
    )


def call_in_time(call: ReadCall, published: PublishedNumbers) -> bool | None:
    if call.announced_at is None or published.entry_day is None:
        return None
    return was_in_time(
        call.read_at,
        announced_at=call.announced_at,
        entry=published.entry_day,
        migrated=call.record.migrated,
    )


def _read_call(
    row: store.QuarterRow,
    chosen: ChosenReading[CallReading],
    reading: CallReading,
    doubted: Mapping[store.CallKey, TranscriptDoubt],
) -> ReadCall:
    # The Company's current ticker; the reading keeps the one it was made under.
    ticker = row.ticker
    group, industry = group_of(ticker), industry_of(ticker)
    if group is None or industry is None:
        raise ValueError(f"{ticker} is in no group")
    return ReadCall(
        ticker=ticker,
        name=row.name,
        industry=industry,
        group=group,
        fiscal_quarter=reading.fiscal_quarter,
        announced_at=row.announced_at,
        caution_score=caution_score(reading),
        flagged=is_flagged(reading),
        signals=reading.signals,
        had_previous_call=reading.had_previous_call,
        had_release=reading.had_release,
        release_guidance=reading.release_guidance,
        earlier_outlook_asked=all(
            "earlier_outlook" in signal.model_fields_set for signal in reading.signals
        ),
        read_at=chosen.read_at,
        model=reading.model,
        instructions_hash=reading.instructions_hash,
        doubt=doubted.get((ticker, row.fiscal_quarter)),
        record=ReadingRecord(
            standing=chosen.standing,
            readings_made=chosen.made,
            migrated=chosen.logged.migrated,
            overwrote_an_earlier_one=chosen.logged.overwrote_instructions is not None,
        ),
    )


def _rank(call: ListedCall) -> tuple[float, float, str]:
    """Newest announcement first, then highest score and the unread after the read; a call with
    no announcement comes last."""
    announced = float("-inf") if call.announced_at is None else call.announced_at.timestamp()
    score = float("-inf") if call.caution_score is None else call.caution_score
    return -announced, -score, call.ticker
