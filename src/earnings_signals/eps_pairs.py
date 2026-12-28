"""How many of the outside source's newest EPS pairs are on different bases, and of how many the
basis is not shown: the first sign that the source changed what it sends."""

from datetime import datetime, timedelta

import psycopg

from earnings_signals.calls import EpsAgainstEstimate, eastern_date, matching_result
from earnings_signals.eps_basis import PairBasis
from earnings_signals.groups import Group, companies
from earnings_signals.listed_calls import stored_company
from earnings_signals.published import stored_eps_results

# A quarter and a little more, so that each Company has its newest pair in it.
RECENT_DAYS = 100


def describe_recent(conn: psycopg.Connection, now: datetime) -> list[str]:
    """One line on the pairs of the Validation Group, the only one with EPS results, whose release
    was announced in the last RECENT_DAYS; none without such a pair. Raises Failure."""
    since = eastern_date(now) - timedelta(days=RECENT_DAYS)
    found: dict[PairBasis, list[str]] = {basis: [] for basis in PairBasis}
    for ticker in companies(Group.VALIDATION):
        results = stored_eps_results(conn, ticker)
        if not results:
            continue
        company = stored_company(conn, ticker)
        for announcement in company.announcements:
            announced_on = eastern_date(announcement.announced_at)
            result = matching_result(results, announced_on)
            if announced_on < since or result is None or result.numbers is None:
                continue
            reported, estimated = result.numbers
            quarter = announcement.fiscal_quarter
            pair = company.eps_pair(
                quarter, EpsAgainstEstimate(reported=reported, estimated=estimated)
            )
            if pair.basis is not None:
                found[pair.basis].append(f"{ticker} {quarter}")
    pairs = sum(map(len, found.values()))
    if not pairs:
        return []
    same = len(found[PairBasis.SAME])
    line = (
        f"all {pairs} on the same basis"
        if same == pairs
        else f"{same} of {pairs} on the same basis; "
        f"{_named(found[PairBasis.DIFFERENT], 'on different bases')}; "
        f"{_named(found[PairBasis.NOT_SHOWN], 'with a basis not shown')}"
    )
    return [f"Reported EPS and estimate of the last {RECENT_DAYS} days: {line}."]


def _named(calls: list[str], what: str) -> str:
    return f"{len(calls)} {what}{f': {", ".join(calls)}' if calls else ''}"
