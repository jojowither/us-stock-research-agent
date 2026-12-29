"""Seam: which whole price histories have to be stored again before the one decision."""

from datetime import date

import pytest
from test_stopping_rule import call

from earnings_signals import price_reloads
from earnings_signals.groups import FIRST_VALIDATION_GROUP, VALIDATION_GROUP
from earnings_signals.price_reloads import not_reloaded, reload_note
from earnings_signals.stopping_rule import KnownCall

CHIPS = VALIDATION_GROUP["semiconductors"]
DUE = date(2027, 2, 9)


def known(announced_on: date, exit_day: date) -> KnownCall:
    made = call(announced_on, 0.0)
    main = made.main.model_copy(update={"exit_day": exit_day})
    return KnownCall(made.model_copy(update={"ticker": "NVDA", "main": main}), exit_day)


FEBRUARY = known(date(2027, 2, 1), DUE)


def test_every_peer_with_a_price_is_needed_and_no_other_share():
    priced = [*CHIPS[:5], "CRM"]

    last_day, missing = not_reloaded([FEBRUARY], DUE, priced, {CHIPS[1]: date(2027, 2, 10)})

    assert last_day == DUE
    assert missing == sorted({*CHIPS[:5]} - {CHIPS[1]})


def test_a_call_known_only_after_the_day_that_decides_needs_nothing():
    later = known(date(2027, 2, 8), date(2027, 2, 17))
    on_the_10th = dict.fromkeys(CHIPS, date(2027, 2, 10))

    assert not_reloaded([FEBRUARY, later], DUE, CHIPS, on_the_10th) == (DUE, [])


def test_a_call_from_before_the_larger_group_needs_the_first_companies_alone():
    december = known(date(2026, 12, 28), date(2027, 1, 6))

    _, missing = not_reloaded([december], DUE, CHIPS, {})

    assert missing == sorted(FIRST_VALIDATION_GROUP["semiconductors"])


@pytest.mark.parametrize("stored_on", [None, date(2027, 1, 4)])
def test_a_delisted_company_is_named_but_never_waited_for(monkeypatch, stored_on):
    """The source may no longer serve its prices, and then the decision would wait forever."""
    monkeypatch.setitem(price_reloads.DELISTED, CHIPS[1], date(2027, 2, 2))
    reloads = {CHIPS[1]: stored_on}

    _, missing = not_reloaded([FEBRUARY], DUE, [CHIPS[1]], reloads)

    assert missing == []
    note = reload_note([CHIPS[1]], reloads, DUE)
    assert f"The prices of {CHIPS[1]}, delisted, were not stored whole again" in note


def test_a_delisted_company_stored_whole_after_its_last_day_is_not_named(monkeypatch):
    monkeypatch.setitem(price_reloads.DELISTED, CHIPS[1], date(2027, 2, 2))

    assert "delisted" not in reload_note([CHIPS[1]], {CHIPS[1]: date(2027, 2, 3)}, DUE)
