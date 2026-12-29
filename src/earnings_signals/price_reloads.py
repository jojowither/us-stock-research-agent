"""Whether the prices a decision rests on are the source's latest. From day to day only new prices
are added, so a late correction of an older one shows only once a Company's whole history is stored
again."""

from collections.abc import Collection, Mapping, Sequence
from datetime import date

import psycopg

from earnings_signals.calls import eastern_date
from earnings_signals.groups import DELISTED, Group, companies, peer_group
from earnings_signals.stopping_rule import KnownCall, counts
from stock_agent import db

# By ticker, the day in New York on which the whole price history was last stored; None when that
# was before requests were logged.
type Reloads = Mapping[str, date | None]


def find_reloads(conn: psycopg.Connection) -> Reloads:
    """Of the stored Companies of the Validation Group. Raises psycopg.Error."""
    is_logged = db.has_price_requests(conn)
    ciks = {company.ticker: company.cik for company in db.stored_companies(conn)}
    days: dict[str, date | None] = {}
    for ticker in companies(Group.VALIDATION):
        if ticker in ciks:
            at = db.whole_history(conn, ciks[ticker]).stored_at if is_logged else None
            days[ticker] = None if at is None else eastern_date(at)
    return days


def not_reloaded(
    known: Sequence[KnownCall], due_since: date, priced: Collection[str], reloads: Reloads
) -> tuple[date, list[str]]:
    """The last day a decision of `due_since` measures, and the `priced` Companies and Peers of its
    calls whose whole history was not stored on a later day. A delisted one is never waited for: the
    source may no longer serve it. `reload_note` names it."""
    used = [
        one.call
        for one in known
        if counts(eastern_date(one.call.announced_at)) and one.known_on <= due_since
    ]
    last_day = max((call.main.exit_day for call in used), default=due_since)
    peers = {t for call in used for t in peer_group(call.ticker, eastern_date(call.announced_at))}

    def is_reloaded(ticker: str) -> bool:
        day = reloads.get(ticker)
        return ticker in DELISTED or (day is not None and day > last_day)

    return last_day, sorted(t for t in peers if t in priced and not is_reloaded(t))


def reload_note(priced: Collection[str], reloads: Reloads, today: date) -> str:
    """How old the oldest whole history among the `priced` Companies is."""
    known = {ticker: day for ticker in priced if (day := reloads.get(ticker)) is not None}
    parts = []
    if known:
        oldest = min(sorted(known), key=lambda ticker: known[ticker])
        age = (today - known[oldest]).days
        parts.append(
            f"The oldest whole price history, of {oldest}, was stored on {known[oldest]}, {age} "
            f"{'day' if age == 1 else 'days'} before this report."
        )
    if unknown := len(set(priced) - known.keys()):
        parts.append(
            f"Of {unknown} {'Company' if unknown == 1 else 'Companies'} it is not known when the "
            "whole history was last stored."
        )
    gone = sorted(
        ticker
        for ticker in priced
        if ticker in DELISTED and (ticker not in known or known[ticker] <= DELISTED[ticker])
    )
    if gone:
        parts.append(
            f"The prices of {', '.join(gone)}, delisted, were not stored whole again after the "
            "last Trading Day; no decision waits for that."
        )
    parts.append("A later correction of an older day is not in these prices.")
    return " ".join(parts)


def waiting_note(last_day: date, tickers: Sequence[str]) -> str:
    return (
        "The stopping rule could decide now, but waits until the whole price history of every "
        f"share it uses was stored after {last_day}, the last day it measures. Run `uv run "
        f"stock-ingest-prices {' '.join(tickers)}`, at most 50 of them an hour, and then "
        "`uv run signals-validate`."
    )
