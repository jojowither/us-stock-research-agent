"""How many of the outside source's newest EPS pairs are not shown to be on one basis: the first
sign that the source changed what it sends."""

from datetime import datetime, timedelta

import psycopg

from earnings_signals.calls import EpsAgainstEstimate, eastern_date, matching_result
from earnings_signals.eps_basis import PairBasis
from earnings_signals.groups import Group, companies
from earnings_signals.listed_calls import stored_company
from earnings_signals.published import stored_eps_results

# A quarter and a little more, so that each Company has its newest pair in it.
RECENT_DAYS = 100
IN_WORDS = {PairBasis.DIFFERENT: "different bases", PairBasis.NOT_SHOWN: "basis not shown"}


def describe_recent(conn: psycopg.Connection, now: datetime) -> list[str]:
    """One line on the pairs of the Validation Group, the only one with EPS results, whose release
    was announced in the last RECENT_DAYS; none without such a pair. Raises Failure."""
    since = eastern_date(now) - timedelta(days=RECENT_DAYS)
    pairs = 0
    others = []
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
            basis = company.eps_pair_basis(
                quarter, EpsAgainstEstimate(reported=reported, estimated=estimated)
            )
            pairs += 1
            if basis is not None and basis is not PairBasis.SAME:
                others.append(f"{ticker} {quarter} ({IN_WORDS[basis]})")
    if not pairs:
        return []
    found = (
        f"{len(others)} of {pairs} not shown to be on the same basis: {', '.join(others)}"
        if others
        else f"all {pairs} on the same basis"
    )
    return [f"Reported EPS and estimate of the last {RECENT_DAYS} days: {found}."]
