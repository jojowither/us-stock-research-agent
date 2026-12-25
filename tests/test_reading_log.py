"""Which of several readings of one call or release counts."""

from datetime import UTC, datetime, timedelta

import pytest

from earnings_signals.reading_log import LoggedReading, Standing, choose_reading

DEADLINE = datetime(2026, 11, 18, 21, tzinfo=UTC)
ACCESSION = "0000000001-26-000001"


def at(hours: float) -> datetime:
    return DEADLINE + timedelta(hours=hours)


@pytest.fixture
def made(reading):
    """A Call Reading that counts, unless told otherwise."""

    def make(read_at: datetime, **changes) -> LoggedReading:
        fields = {"release_accession": ACCESSION} | changes
        return LoggedReading(reading.model_copy(update=fields), read_at)

    return make


def choose(
    *readings: LoggedReading, accession: str | None = ACCESSION, previous_call_stored: bool = True
):
    chosen = choose_reading(
        readings,
        model="test-model",
        instructions="test",
        release_accession=accession,
        previous_call_stored=previous_call_stored,
    )
    assert chosen is not None
    return chosen


def test_of_two_readings_before_the_deadline_and_one_after_the_first_counts(made):
    readings = [made(at(1)), made(at(-2)), made(at(-1))]

    chosen = choose(*readings)

    assert chosen.logged is readings[1]
    assert (chosen.standing, chosen.counts, chosen.made) == (Standing.COUNTS, True, 3)


def test_without_one_in_time_the_earliest_backtest_counts(made):
    assert choose(made(at(30)), made(at(1)), made(at(2))).read_at == at(1)


@pytest.mark.parametrize(
    ("changes", "standing"),
    [
        ({"model": "other"}, Standing.OTHER_MODEL),
        ({"instructions_hash": "other"}, Standing.OTHER_INSTRUCTIONS),
        ({"release_accession": "0000000001-26-000009"}, Standing.RELEASE_REPLACED),
    ],
)
def test_an_earlier_reading_that_does_not_count_makes_way_for_one_that_does(
    made, changes, standing
):
    early = made(at(-2), **changes)

    assert choose(early, made(at(5))).read_at == at(5)
    alone = choose(early)
    assert (alone.logged, alone.standing, alone.counts) == (early, standing, False)


def test_a_reading_in_an_older_format_counts_only_as_such(made):
    old = LoggedReading(None, at(-2))

    assert choose(old, made(at(5))).read_at == at(5)
    assert choose(old).standing is Standing.OLDER_FORMAT


NO_RELEASE = {"had_release": False, "release_accession": None}
NO_PREVIOUS = {"had_previous_call": False}


@pytest.mark.parametrize(
    ("missed", "stored"),
    [
        (NO_RELEASE, {"accession": None}),
        (NO_PREVIOUS, {"previous_call_stored": False}),
        (NO_RELEASE | NO_PREVIOUS, {"accession": None, "previous_call_stored": False}),
    ],
    ids=["release", "previous-call", "both"],
)
def test_a_reading_made_without_a_text_counts_until_that_text_is_stored(made, missed, stored):
    without = made(at(-2), **missed)

    alone = choose(without, **stored)
    assert (alone.logged, alone.counts) == (without, True)

    late = choose(without)
    assert (late.logged, late.standing) == (without, Standing.MISSED_A_TEXT)
    # An incomplete reading in time gives way to the earliest complete one, here a backtest.
    read_again = choose(without, made(at(9)), made(at(5)))
    assert (read_again.read_at, read_again.counts) == (at(5), True)


def test_a_reading_without_one_text_still_counts_when_only_the_other_one_arrives(made):
    """Read again with the release, but still without the previous call."""
    readings = [made(at(-2), **NO_RELEASE, **NO_PREVIOUS), made(at(-1), **NO_PREVIOUS)]

    assert choose(*readings, previous_call_stored=False).read_at == at(-1)
    assert choose(*readings).standing is Standing.MISSED_A_TEXT


def test_a_reading_that_only_missed_a_text_is_shown_before_one_made_otherwise(made):
    readings = [made(at(1), **NO_PREVIOUS), made(at(2), model="other")]

    chosen = choose(*readings)

    assert (chosen.read_at, chosen.standing) == (at(1), Standing.MISSED_A_TEXT)


def test_when_none_counts_the_latest_is_shown_that_a_reader_can_use(made):
    replaced = {"release_accession": "0000000001-26-000009"}
    readings = [
        made(at(1), model="other"),
        made(at(2), model="other"),
        made(at(3), model="other", **replaced),
        LoggedReading(None, at(4)),
    ]

    assert choose(*readings).read_at == at(2)
    assert choose(readings[2], readings[3]).read_at == at(3)


def test_a_release_reading_counts_only_for_the_release_stored_now(release_reading):
    replaced = release_reading.model_copy(update={"release_accession": "0000000001-26-000009"})
    readings = [LoggedReading(replaced, at(-2)), LoggedReading(release_reading, at(1))]

    assert choose(*readings).read_at == at(1)
    assert not choose(*readings, accession=None).counts


def test_a_call_never_read_has_none():
    assert (
        choose_reading([], model="test-model", instructions="test", release_accession=None) is None
    )
