"""The checks a figure of a Release Reading has to pass: its quote stands in the release word for
word, its number stands in the quote, and the lines around it give the unit, the period and the
kind of figure it was read as. What cannot be shown is refused, never guessed (ADR 0008).

A release is plain text here: a paragraph or a table row on each line, a table's headings above
its rows."""

import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property

from earnings_signals.calls import FiscalQuarter, next_quarter
from earnings_signals.release_instructions import FoundFigure, FoundRevenue, Unit
from earnings_signals.release_reading import Range, RevenueRange


class Refused(Exception):
    """A figure that is not shown by its quote; the message is the reason, without the figure."""


# A quarter has 12 to 14 weeks, so the days worked out below can be some weeks off a Company's own;
# two quarters' ends are never this near.
DAYS_OFF = 20
QUARTER = timedelta(days=91)
# How many lines above a row its heading, unit or statement title is looked for.
# The nearest one counts; a long reconciliation has more than a hundred rows.
HEADING_LINES = 150
SPAN_LINES = 5
MIN_OUTLOOK_WORDS = 4
# Figures rounded to billions and to thousands differ by less.
LOOK_BACK = 15
PART = Decimal("1.02")


@dataclass(frozen=True)
class Period:
    """The period a figure has to be of."""

    # "2027Q3" or "2027".
    name: str
    end: date
    # Whether "the full year" without a number can only mean this one.
    without_number: bool = False

    @property
    def is_year(self) -> bool:
        return "Q" not in self.name

    @property
    def year(self) -> int:
        return int(self.name[:4])


# Reading the release's lines ----------------------------------------------------------------

_SAME_LENGTH = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})
_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_NOT_SEEN = "\u00ad\u200b\u200c\u200d\u2060\ufeff"

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = r"(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATE = _MONTH + r"\s+(?P<day>\d{1,2})(?!\d)(?:\s*,?\s*(?P<date_year>20\d\d))?"
_ENDED = r"(?:\s*[,(]?\s*(?:which\s+)?(?:ended|ending|ends)\s+(?:on\s+)?" + _DATE + r")?"
_NTH = r"(?P<nth>first|second|third|fourth|1st|2nd|3rd|4th)"
_YEAR_WORDS = r"(?:(?:full|fiscal|calendar|year|fy|cy|of|for|the|in|its)[\s-]+)*(?:fy|cy)?"
_YEAR = r"'?(?P<year>20\d\d|\d\d)(?![\d%]|[.,]\d|-\d)"
_NUMBERS = {"first": 1, "second": 2, "third": 3, "fourth": 4}

# In this order: a match hides its words from the patterns after it.
_PERIOD_PATTERNS = [
    ("quarter", rf"(?:(?:fiscal|fy)\s*(?:year\s+)?(?P<before>20\d\d)(?:'s)?\s+)?"
     rf"(?:fiscal\s+)?{_NTH}[\s-]+(?:fiscal\s+)?(?:quarter|qtr)\b\.?(?:'s)?"
     rf"(?:\s*,?\s*{_YEAR_WORDS}\s*{_YEAR})?{_ENDED}"),
    ("quarter", rf"\bf?q(?P<q>[1-4])(?:[\s-]*{_YEAR_WORDS}\s*{_YEAR})?(?!\w){_ENDED}"),
    ("quarter", rf"\b(?P<q>[1-4])q\s*(?:fy)?{_YEAR}(?!\w){_ENDED}"),
    ("quarter", rf"\b{_MONTH}\s+(?:fiscal\s+)?quarter\b(?:\s+(?:of\s+)?(?:fiscal\s+)?"
     rf"(?P<date_year>20\d\d))?"),
    ("part", r"\b(?:(?:first|last)\s+)?(?:six|nine|6|9)[\s-]+months\b|\byear[\s-]to[\s-]date\b"
     r"|\bytd\b|\b(?:twenty|thirty)[\s-](?:six|seven|nine)\s+weeks\b|\b(?:26|27|39|40)\s+weeks\b"
     r"|\b(?:first|second)\s+half\b"
     r"|\b(?:two|three|2|3)\s+(?:fiscal\s+)?quarters\s+(?:ended|ending)\b"),
    ("quarter", rf"\b(?:three|3)[\s-]+months\s+(?:ended|ending)(?:\s+{_DATE})?"
     rf"|\b(?:thirteen|fourteen|13|14)\s+weeks\s+(?:ended|ending)"),
    ("quarter", rf"\bquarter(?:s|ly\s+period)?\s+(?:ended|ending)(?:\s+{_DATE})?"),
    ("year", rf"\b(?:twelve|12)[\s-]+months\s+(?:ended|ending)(?:\s+{_DATE})?"),
    ("year", rf"\b(?:fiscal\s+)?years?\s+(?:ended|ending)(?:\s+{_DATE})?"),
    ("year", rf"\b(?P<year>20\d\d)\s+(?:full|fiscal)[\s-]+year\b{_ENDED}"),
    ("year", rf"\b(?:(?:full|fiscal|calendar)[\s-]+)+(?:year\s+)?(?:of\s+)?(?:(?:fiscal|fy)\s*)?"
     rf"{_YEAR}(?:\s+full[\s-]+year)?{_ENDED}"),
    ("year", rf"\b(?:full[\s-]+year\s+)?fy\s*{_YEAR}(?!\w){_ENDED}"),
    ("year", rf"\b(?:full|fiscal)[\s-]+(?:fiscal[\s-]+)?year\b{_ENDED}"),
    ("date", rf"\b{_DATE}"),
    ("date", rf"\b{_MONTH}\s+(?P<date_year>20\d\d)"),
    ("bare", r"(?<![\w$.,/])(?P<year>20[12]\d)(?![\w]|[.,]\d)"),
]  # fmt: skip
_PERIODS = [(kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in _PERIOD_PATTERNS]


@dataclass(frozen=True)
class _Mention:
    """Words that name a period: a quarter, a year, a part of a year of another length, or, still
    without its length, a date or a year's number alone."""

    kind: str
    start: int
    end: int
    number: int | None = None
    year: int | None = None
    month: int | None = None
    day: int | None = None
    date_year: int | None = None

    def fits(self, period: Period) -> bool:
        if self.kind != ("year" if period.is_year else "quarter"):
            return False
        if self.number is not None and self.number != int(period.name[-1]):
            return False
        if self.year is not None and self.year != period.year:
            # "Three months ended / 2026": a calendar year, whatever the Company's Fiscal Year is.
            by_calendar = self.number is None and self.month is None and not period.is_year
            if not by_calendar or self.year != period.end.year:
                return False
        if self.month is not None:
            return self._is_near(period.end)
        if period.is_year:
            return self.year is not None or period.without_number
        return self.number is not None or self.year is not None

    def _is_near(self, end: date) -> bool:
        years = [self.date_year] if self.date_year else [end.year - 1, end.year, end.year + 1]
        month, day = self.month or 1, min(self.day or 28, 28)
        return any(abs(date(year, month, day) - end).days <= DAYS_OFF for year in years)


def _mentions(text: str) -> list[_Mention]:
    found: list[_Mention] = []
    hidden = text
    for kind, pattern in _PERIODS:
        for match in pattern.finditer(hidden):
            if match.start() == match.end():
                continue
            found.append(_mention(kind, match))
        for mention in found:
            blank = " " * (mention.end - mention.start)
            hidden = hidden[: mention.start] + blank + hidden[mention.end :]
    return sorted(found, key=lambda mention: mention.start)


def _mention(kind: str, match: re.Match[str]) -> _Mention:
    groups = match.groupdict()
    year = groups.get("year") or groups.get("before")
    nth, month = groups.get("nth"), groups.get("month")
    number = int(groups["q"]) if groups.get("q") else None
    if nth:
        number = _NUMBERS.get(nth.lower()) or int(nth[0])
    return _Mention(
        kind,
        match.start(),
        match.end(),
        number=number,
        year=None if year is None else int(year) + (2000 if len(year) == 2 else 0),
        month=None if month is None else _MONTHS.index(month.lower()) + 1,
        day=int(groups["day"]) if groups.get("day") else None,
        date_year=int(groups["date_year"]) if groups.get("date_year") else None,
    )


_NUMBER = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
_AMOUNT = (
    r"(?:US)?(?P<sign>[($\s]*[-\u2010-\u2013\u2212]?[($\s]*)"
    rf"(?P<number>{_NUMBER})(?!\d|[.,]\d)\s?(?P<closed>\))?"
    r"(?:\s?(?P<unit>billions?|millions?|thousands?|bn|[BMK])\b)?\)?"
    r"(?P<percent>\s?(?:%|percent\b|pts?\b|bps\b|basis\s+points|points\b|x\b|GW\b|MW\b))?"
)
_FIRST = re.compile(r"(?<![\w.,)/])(?<!\w[-\u2010-\u2013])" + _AMOUNT, re.I)
_SECOND = re.compile(_AMOUNT, re.I)
_PLUS_MINUS = re.compile(
    r"\s*,?\s*(?:plus\s+or\s+minus|plus/minus|\u00b1|\+\s?/\s?[-\u2010-\u2013\u2212])\s*", re.I
)
_TO = re.compile(r"\s*(?:to|through|[-\u2010-\u2013])\s*(?=[($\d.\u2212-])", re.I)
_AND = re.compile(r"\s*and\s*", re.I)
# A cell without a number. Only a long dash that stands alone: a short one can be a range's.
_EMPTY = re.compile(r"(?<!\S)\$?\s?(?:\u2014|N/A|NM)(?!\S)")
_FOOTNOTE = re.compile(r"\(\d{1,2}\)")
_UNITS = {"b": Unit.BILLIONS, "m": Unit.MILLIONS, "k": Unit.THOUSANDS, "t": Unit.THOUSANDS}
_SIZES = {
    Unit.DOLLARS: Decimal(1),
    Unit.THOUSANDS: Decimal(1_000),
    Unit.MILLIONS: Decimal(1_000_000),
    Unit.BILLIONS: Decimal(1_000_000_000),
}


@dataclass(frozen=True)
class _Part:
    """One printed number."""

    value: Decimal
    unit: Unit | None
    is_percent: bool

    def dollars(self, unit: Unit) -> Decimal:
        return self.value * _SIZES[self.unit or unit]


@dataclass(frozen=True)
class _Expression:
    """One figure as printed: a number, a range, or a number with what it may be off by. No parts
    for a table's empty cell."""

    start: int
    end: int
    parts: tuple[_Part, ...] = ()
    is_plus_minus: bool = False

    @property
    def is_percent(self) -> bool:
        return bool(self.parts) and self.parts[0].is_percent

    @property
    def units(self) -> set[Unit]:
        return {part.unit for part in self.parts if part.unit is not None}

    def bounds(self, unit: Unit) -> tuple[Decimal, Decimal]:
        """The lowest and the highest value, in dollars."""
        first, last = self.parts[0], self.parts[-1]
        value = first.dollars(unit)
        if self.is_plus_minus:
            off = abs(value) * last.value / 100 if last.is_percent else last.dollars(unit)
            return value - abs(off), value + abs(off)
        # "$12.1 to $12.3 billion": the unit is said once, for both.
        if first.unit is None and last.unit is not None:
            value = first.dollars(last.unit)
        return min(value, last.dollars(unit)), max(value, last.dollars(unit))


def _expressions(line: str) -> list[_Expression]:
    """The figures of a line in order; the numbers of dates, periods and footnotes are none."""
    hidden = line
    for start, end in [
        *((m.start, m.end) for m in _mentions(line)),
        *(m.span() for m in _FOOTNOTE.finditer(line) if m.start() and line[m.start() - 1] != "$"),
    ]:
        hidden = hidden[:start] + "\n" * (end - start) + hidden[end:]
    found = [_Expression(*match.span()) for match in _EMPTY.finditer(hidden)]
    position = 0
    while (match := _FIRST.search(hidden, position)) is not None:
        parts, end, is_plus_minus = [_part(match)], match.end(), False
        joined = _PLUS_MINUS.match(hidden, end)
        is_plus_minus = joined is not None
        if joined is None:
            joined = _TO.match(hidden, end)
        if joined is None and re.search(r"\bbetween\W*$", hidden[: match.start()], re.I):
            joined = _AND.match(hidden, end)
        if joined and (second := _SECOND.match(hidden, joined.end())):
            parts, end = [*parts, _part(second)], second.end()
        else:
            is_plus_minus = False
        position = end
        if not re.match(r"-[a-z]", hidden[end : end + 2], re.I):  # "a 53-week year"
            start = match.start() + len(match.group()) - len(match.group().lstrip())
            found.append(_Expression(start, end, tuple(parts), is_plus_minus))
    return sorted(found, key=lambda expression: expression.start)


def _part(match: re.Match[str]) -> _Part:
    value = Decimal(match["number"].replace(",", ""))
    sign = match["sign"]
    is_loss = re.search(r"[-\u2010-\u2013\u2212]", sign) or (
        "(" in sign and match.group().count(")") > 0
    )
    unit = match["unit"]
    return _Part(
        -value if is_loss else value,
        None if unit is None else _UNITS[unit[0].lower()],
        match["percent"] is not None,
    )


# What the words around a figure say -----------------------------------------------------------

_COMPARED = re.compile(r"\b(?:compare[ds]?\s+(?:to|with)|versus|vs\b\.?|relative\s+to)", re.I)
_FROM = re.compile(
    r"(?:\bfrom|\b(?:prior|previous|earlier)\s+(?:\w+\s+){0,3}(?:of|was|were)"
    r"|\bguidance\s+(?:provided|given)\b.*|\b(?:year[\s-]ago|prior[\s-]year)\b.{0,40})\W*"
    r"(?:between|of|approximately|about)?\W*$",
    re.I,
)
_NEXT_THOUGHT = re.compile(
    r";|\b(?:and|up|down|an?\s+(?:in|de)crease|compare[ds]?|versus|vs)\b", re.I
)
_CHANGED_FROM = re.compile(
    r"\b(?:up|down|(?:in|de)creas\w*|improv\w*|rose|fell|grew|compare[ds]?)\b.*\bfrom\b", re.I
)
_CHANGED_BY = re.compile(
    r"\b(?:(?:in|de)creas(?:e|ed)|rose|fell|grew|improve[dm]\w*|up|down)(?:\s+(?:of|by))?\W*$", re.I
)
_NOT_EXACT = re.compile(
    r"\b(?:at\s+least|at\s+most|(?:more|less|greater|higher|lower)\s+than|over|above|below|under"
    r"|up\s+to|exceed(?:s|ed|ing)?|in\s+excess\s+of|nearly|almost)\s*$",
    re.I,
)
# A sentence that ends in its figure, rather than a table row.
_SENTENCE_LIKE = re.compile(
    r"\b(?:was|were|is|be|of|by|to|from|with|includ(?:es|ed|ing))\W*$", re.I
)
_SENTENCE = re.compile(r"(?<=[a-z0-9)%\"][.;!?])\s+(?=[A-Z\"\u2022])")
_BASIS = re.compile(r"(?P<non>\bnon-?\s?gaap\b|\badjusted\b)|\bgaap\b", re.I)
_BASIS_HEADING = re.compile(
    r"\b(?:non-?gaap|(?:u\.s\.\s)?gaap|adjusted|summary|key|of|the|quarterly|financial|results?"
    r"|information|metrics|measures|unaudited|highlights)\b",
    re.I,
)
_OTHER_MEASURE = re.compile(
    r"\b(?:non-?gaap\s+)?adjusted\s+(?:ebitda|free|gross)\b"
    r"|\bnon-?gaap\s+(?:effective\s+)?tax",
    re.I,
)
_PER_SHARE = re.compile(
    r"\bper\s+(?:\w+\s+){0,3}share\b|\bEPS\b|\bearnings\s+(?:\([^)]*\)\s+)?per\b", re.I
)
_EPS_ROW = re.compile(r"\b(?:non-?gaap|gaap|adjusted|basic|and|assuming|dilut(?:ed|ion))\b", re.I)
_NOT_THE_EPS = re.compile(
    r"\b(?:dividends?|adjustments?|impact\w*|effects?|offering|charges?|benefits?|compensation"
    r"|amortization|tax(?:es)?|exclud\w+|includ\w+|shares?\s+used|weighted|number\s+of)\b",
    re.I,
)
_DILUTED = re.compile(r"\bdiluted\b", re.I)
_REVENUE = re.compile(r"\b(?:revenues?|sales)\b", re.I)
# What may stand before "revenue" without making it a part of the whole, and what may start it.
_WHOLE = re.compile(
    r"(?:^|\W)(?:total|net|consolidated|record|gaap|non-?gaap|adjusted|reported|company|company's"
    r"|overall|quarterly|quarter|quarter's|full|fiscal|calendar|year|annual|first|second|third"
    r"|fourth|1st|2nd|3rd|4th|operating|strong|expected|all-time|highest|q[1-4]|[1-4]q\d\d"
    r"|(?:fy)?'?(?:20)?\d\d)[\s-]*$",
    re.I,
)
_STARTS = re.compile(
    r"(?:^|[^\w\s)]\s*|\b(?:of|the|our|its|for|with|in|to|that|we|now|expects?|expected|expecting"
    r"|forecast(?:s|ing)?|report(?:s|ed)?|deliver(?:s|ed)?|generated?|achieved?|rais(?:es|ed|ing)"
    r"|provid(?:es|ed|ing)|initiat(?:es|ed|ing)|updat(?:es|ed|ing)|project(?:s|ed|ing)?"
    r"|anticipat(?:es|ed|ing)?|reaffirm(?:s|ed|ing)?|maintain(?:s|ed|ing)?|reiterat(?:es|ed|ing)"
    r"|tighten(?:s|ed|ing)?|narrow(?:s|ed|ing)?|increas(?:es|ed|ing)|lower(?:s|ed|ing)?|a|an))\s*$",
    re.I,
)
_PART_OF = re.compile(r"(?:\b(?:costs?|percent(?:age)?|part|portion|share)|%)\s+of\s*$", re.I)
# "Sales of investments", "revenue growth": something else than the revenue itself.
_NOT_REVENUE = re.compile(
    r"^\s*(?:(?:and|by|from|on|in|per)\s+(?!the\s+range\b|a\s+range\b|line\b|excess\b)[a-z]"
    r"|of\s+(?!(?:approximately|about|around|between|roughly|up|more|over|at)\b)[a-z]"
    r"|growth|contribution|mix|performance\s+obligation|backlog|\w*\s*to\s+be\s+recognized)",
    re.I,
)
_STATEMENT = re.compile(
    r"\bstatements?\s+of\s+(?:consolidated\s+|condensed\s+)*"
    r"(?:operations|income|earnings|net\s+(?:income|loss)|comprehensive)",
    re.I,
)
_LOW_OR_HIGH = re.compile(r"\b(?:low|high)\b", re.I)
_LOW_HIGH = re.compile(r"\blow\b.*\bhigh\b", re.I)
_VERSION = re.compile(
    r"\b(?P<old>prior|previous|old|actuals?|results)\b|\b(?:current|new|updated|revised)\b", re.I
)
_UNIT = re.compile(
    r"(?:\bin|\$|\bdollars\s+in|\bamounts?\s+in)\s*(?:US\s*)?(?P<word>thousands|millions|billions)\b"
    r"|\((?:in\s+)?(?:US)?\$\s?(?:in\s+)?(?P<letter>[BMK])\b|^\s*\$(?P<alone>[BMK])\b"
    r"|\(?\$?(?P<zeros>000)'?s?\)",
    re.I,
)
_FORWARD = re.compile(
    r"\b(?:expect|ending\b|range\b|outlook|guidance|forecast|anticipat|target|project|reaffirm"
    r"|reiterat|estimate|on\s+track|will\b|plan(?:s|ned|ning)?\b)",
    re.I,
)
_LOSS_OR_INCOME = re.compile(r"\b(?:(?P<loss>loss(?:es)?)|income|earnings|EPS|profit)\b", re.I)


def _letters(text: str) -> int:
    return sum(character.isalpha() for character in text)


def _hide(text: str, spans: Sequence[tuple[int, int]]) -> str:
    for start, end in spans:
        text = text[:start] + " " * (end - start) + text[end:]
    return text


def _without_comparison(line: str) -> str:
    """The line up to where it starts to compare; a column headed "vs. Q3 2025" is no comparison
    of the line."""
    match = _COMPARED.search(line)
    return line[: match.start()] if match and match.group().lower().startswith("comp") else line


@dataclass(frozen=True)
class _Place:
    """Where a figure stands: the line, which of its figures it is, and what is around it."""

    row: int
    line: str
    expressions: tuple[_Expression, ...]
    index: int

    @property
    def figure(self) -> _Expression:
        return self.expressions[self.index]

    @cached_property
    def amounts(self) -> list[_Expression]:
        """The line's figures without the percentages, which have columns of their own."""
        return [expression for expression in self.expressions if not expression.is_percent]

    @property
    def column(self) -> int:
        return self.amounts.index(self.figure)

    @cached_property
    def is_table_row(self) -> bool:
        """Whether nothing but figures and "up" or "down" follows the first figure, and the words
        before it are no sentence."""
        if _SENTENCE_LIKE.search(self.label):
            return False
        after = _hide(self.line, [(e.start, e.end) for e in self.expressions])
        after = after[self.expressions[0].start :]
        return _letters(re.sub(r"\b(?:up|down|flat|nm|n/a)\b", "", after, flags=re.I)) == 0

    @cached_property
    def label(self) -> str:
        """A row's words before its first figure."""
        return self.line[: self.expressions[0].start]

    @cached_property
    def sentence(self) -> tuple[int, int]:
        start, end = 0, len(self.line)
        for match in _SENTENCE.finditer(self.line):
            if match.end() <= self.figure.start:
                start = match.end()
            elif match.start() >= self.figure.end:
                return start, match.start()
        return start, end

    @cached_property
    def before(self) -> str:
        """The sentence up to the figure."""
        return self.line[self.sentence[0] : self.figure.start]

    @cached_property
    def after(self) -> str:
        """The words that can still belong to the figure behind it."""
        end = self.sentence[1]
        if self.index + 1 < len(self.expressions):
            end = min(end, max(self.expressions[self.index + 1].start, self.figure.end))
        text = self.line[self.figure.end : end]
        cut = _NEXT_THOUGHT.search(text)
        return text[: cut.start()] if cut else text

    @cached_property
    def own_words(self) -> str:
        """The words since the figure before it, or since the one before that in "net income was
        $5 million, or $0.10 per share"."""
        start = self.sentence[0]
        for previous in reversed(self.expressions[: self.index]):
            words = self.line[max(start, previous.end) : self.figure.start]
            if previous.end <= start:
                break
            if not re.match(r"[\s,]*or\b", words):
                return words
        return self.line[start : self.figure.start]


@dataclass(frozen=True)
class ReleaseText:
    """One Earnings Release, and the quarter it reports."""

    text: str
    fiscal_quarter: FiscalQuarter
    period_end: date

    # The periods a Release Reading has figures of.

    @property
    def reported(self) -> Period:
        return Period(self.fiscal_quarter, self.period_end)

    @property
    def coming(self) -> Period:
        return Period(next_quarter(self.fiscal_quarter), self.period_end + QUARTER)

    def outlook_year(self, name: str) -> Period:
        """The Fiscal Year an outlook can be for. Raises Refused for one it cannot."""
        if match := re.fullmatch(r"(?:FY|fiscal)?\s*(?:year)?\s*(20\d\d)", name.strip(), re.I):
            name = match[1]
        year, quarter = int(self.fiscal_quarter[:4]), int(self.fiscal_quarter[-1])
        # A year whose last quarter is reported has a result, not an outlook.
        possible = [str(year + 1)] if quarter == 4 else [str(year), str(year + 1)]
        if name not in possible:
            raise Refused("the year is neither this Fiscal Year nor the next one")
        end = self.period_end + (4 - quarter + 4 * (int(name) - year)) * QUARTER
        return Period(name, end, without_number=name == str(year))

    # The checks. Each raises Refused.

    def revenue(self, found: FoundRevenue, period: Period) -> RevenueRange:
        def check(place: _Place) -> tuple[Decimal, Decimal]:
            self._check_is_revenue(place)
            self._check_period(place, period)
            self._check_looks_ahead(place, period)
            if period == self.reported and place.is_table_row:
                self._check_basis(place, non_gaap=False)
            low, high = place.figure.bounds(self._unit(place, found.unit))
            if low < 0:
                raise Refused("revenue is below zero")
            return Decimal(round(low)), Decimal(round(high))

        quote, (low, high) = self._first_that_holds(found, check)
        if any(value > high * PART for value in self._other_revenues(period)):
            raise Refused("the release gives a larger revenue for the period")
        return RevenueRange(low=low, high=high, quote=quote)

    def eps(self, found: FoundFigure, period: Period, *, non_gaap: bool) -> Range:
        quote, (low, high) = self._first_that_holds(
            found, lambda place: self._eps_bounds(place, period, non_gaap=non_gaap)
        )
        if period == self.reported:
            # A text can give the basic figure without calling it so.
            rows = set(self._diluted_rows(non_gaap=non_gaap))
            if rows and low not in rows:
                raise Refused("the release's tables give another diluted figure")
        return Range(low=low, high=high, quote=quote)

    def _eps_bounds(
        self, place: _Place, period: Period, *, non_gaap: bool
    ) -> tuple[Decimal, Decimal]:
        self._check_is_eps(place)
        self._check_period(place, period)
        self._check_looks_ahead(place, period)
        self._check_basis(place, non_gaap=non_gaap)
        if place.figure.units:
            raise Refused("a figure per share has no unit like million")
        if place.figure.parts[0].value.as_tuple().exponent != -2:
            # "$0.911" is $0.91 with a footnote's number behind it, and "2,297" no EPS.
            raise Refused("the figure is not in dollars and cents")
        low, high = place.figure.bounds(Unit.DOLLARS)
        if low > 0 and _says_loss(place):
            low, high = -high, -low
        return low, high

    def check_outlook(self, quote: str) -> None:
        """Whether the quote is there and, with the lines above it, looks ahead."""
        if len(re.findall(r"\w+", quote)) < MIN_OUTLOOK_WORDS:
            raise Refused("the quote is too short")
        for start, end in self._quote_places(quote):
            if _FORWARD.search(self._plain[start:end]) or self._is_under_outlook(
                self._row_of(start)
            ):
                return
        raise Refused("the quote is not in the release, or does not look ahead")

    def _is_under_outlook(self, row: int) -> bool:
        """Whether a line not far above looks ahead, and none in between heads results."""
        for line in reversed([line for line in self._lines[:row] if line.strip()][-LOOK_BACK:]):
            if _FORWARD.search(line):
                return True
            if _STATEMENT.search(line) or re.search(r"\bended\b", line, re.I):
                return False
        return False

    # Finding the quote.

    @cached_property
    def _plain(self) -> str:
        # Character for character, so that a place in it is a place in the release.
        return re.sub(r"[^\S\n]", " ", self.text.translate(_SAME_LENGTH))

    @cached_property
    def _lines(self) -> list[str]:
        return self._plain.split("\n")

    @cached_property
    def _line_starts(self) -> list[int]:
        starts = [0]
        for line in self._lines:
            starts.append(starts[-1] + len(line) + 1)
        return starts[:-1]

    def _row_of(self, position: int) -> int:
        return self._plain.count("\n", 0, position)

    @cached_property
    def _squeezed(self) -> tuple[str, list[int]]:
        return _squeeze(self._plain)

    def _quote_places(self, quote: str) -> Iterator[tuple[int, int]]:
        """Every place where the quote stands word for word; spaces, line ends and the shape of
        quotation marks and dashes do not matter."""
        wanted, _ = _squeeze(_unmarked(quote).translate(_SAME_LENGTH))
        squeezed, places = self._squeezed
        position = squeezed.find(wanted) if wanted else -1
        while position >= 0:
            start, end = places[position], places[position + len(wanted) - 1] + 1
            if self._cuts_nothing(start, end):
                yield start, end
            position = squeezed.find(wanted, position + 1)

    def _cuts_nothing(self, start: int, end: int) -> bool:
        text = self._plain
        before, after = text[max(0, start - 2) : start], text[end : end + 2]
        if text[start].isalnum() and re.search(r"\w\Z|\d[.,]\Z", before):
            return False
        return not (text[end - 1].isalnum() and re.match(r"\w|[.,]\d", after))

    def _places(self, found: FoundFigure) -> Iterator[tuple[str, _Place]]:
        """Every place of the figure in every place of its quote."""
        figure, _ = _squeeze(found.figure.translate(_SAME_LENGTH))
        digits = re.sub(r"\D", "", figure)
        quoted = False
        for start, end in self._quote_places(found.quote):
            quoted = True
            for row in range(self._row_of(start), self._row_of(end - 1) + 1):
                line, line_start = self._lines[row], self._line_starts[row]
                expressions = tuple(self._line_expressions(row))
                for index, expression in enumerate(expressions):
                    inside = (
                        start <= line_start + expression.start
                        and line_start + expression.end <= end
                    ) or self._holds_the_digits(expression, line_start, start, end)
                    printed = line[expression.start : expression.end]
                    if (
                        expression.parts
                        and inside
                        and not expression.is_percent
                        and digits == re.sub(r"\D", "", printed)
                        and digits
                        and _contains_all(figure, printed)
                    ):
                        quote = self.text[start:end]
                        yield quote, _Place(row, line, expressions, index)
        if not quoted:
            raise Refused("the quote is not in the release")

    def _holds_the_digits(
        self, expression: _Expression, line_start: int, start: int, end: int
    ) -> bool:
        """Whether a quote that leaves out a mark at the figure's edge still has all its digits."""
        printed = self._plain[line_start + expression.start : line_start + expression.end]
        digits = [i for i, character in enumerate(printed) if character.isalnum()]
        first = line_start + expression.start + digits[0] if digits else -1
        last = line_start + expression.start + digits[-1] if digits else -1
        return bool(digits) and start <= first and last < end

    def _line_expressions(self, row: int) -> list[_Expression]:
        line = self._lines[row]
        expressions = _expressions(line)
        amounts = [e for e in expressions if not e.is_percent]
        above = (text for text in self._lines[max(0, row - 30) : row])
        # "Low High Low High" above a row: each two cells are one range.
        if len(amounts) % 2 == 0 and len(amounts) == len(expressions) > 0:
            headings = [text for text in above if _LOW_HIGH.search(text)]
            if headings and len(_LOW_OR_HIGH.findall(headings[-1])) == len(amounts):
                pairs = zip(amounts[::2], amounts[1::2], strict=True)
                if all(len(e.parts) == 1 for e in amounts):
                    return [_Expression(a.start, b.end, a.parts + b.parts) for a, b in pairs]
        return expressions

    def _first_that_holds(
        self, found: FoundFigure, check: Callable[[_Place], tuple[Decimal, Decimal]]
    ) -> tuple[str, tuple[Decimal, Decimal]]:
        """The quote as the release has it and what `check` makes of the first place that passes;
        otherwise the first place's problem."""
        problem = Refused("the figure is not in the quote")
        for number, (quote, place) in enumerate(self._places(found)):
            try:
                self._check_is_not_compared(place)
                return quote, check(place)
            except Refused as refused:
                if number == 0:
                    problem = refused
        raise problem

    # The single checks.

    def _check_is_not_compared(self, place: _Place) -> None:
        if re.search(rf"(?:{_PLUS_MINUS.pattern})\W*$", place.line[: place.figure.start], re.I):
            raise Refused("the figure is what another one may be off by")
        below = next((line for line in self._lines[place.row + 1 :] if line.strip()), "")
        if not place.figure.is_plus_minus and re.match(rf"\W*{_PLUS_MINUS.pattern}", below, re.I):
            raise Refused("the line below says what the figure may be off by")
        if _NOT_EXACT.search(place.before):
            raise Refused("the release gives only a limit, not the figure")
        if place.is_table_row:
            return
        if re.search(r"\b(?:includ(?:es|ed|ing)|by)\W*$", place.before, re.I):
            raise Refused("the figure is only a part or a change of the one asked for")
        words = place.own_words
        if (
            _COMPARED.search(place.before)
            or _FROM.search(words)
            or (_CHANGED_FROM.search(words) and not re.search(r"\bto\W*$", words))
        ):
            raise Refused("the figure is one the release compares with")
        if _CHANGED_BY.search(words):
            raise Refused("the figure is a change")
        if self._is_respective(place) and len(set(_bases(place.before))) < 2:
            raise Refused("the quote gives several figures, and not which is of what")

    @staticmethod
    def _is_respective(place: _Place) -> bool:
        rest = place.line[place.figure.end : place.sentence[1]]
        return re.search(r"\brespectively\b", rest, re.I) is not None

    def _check_is_revenue(self, place: _Place) -> None:
        words = place.label if place.is_table_row else place.own_words
        words = _FOOTNOTE.sub("", words)
        if (last := next(reversed(list(_REVENUE.finditer(words))), None)) is None:
            if re.match(rf"\s*in\s+(?:{_REVENUE.pattern})", place.after, re.I):
                return
            raise Refused("the quote does not say that it is revenue")
        before = words[: last.start()]
        while match := _WHOLE.search(before):
            before = before[: match.start()]
        if (
            _PART_OF.search(before)
            or not _STARTS.search(before)
            or _NOT_REVENUE.search(words[last.end() :])
        ):
            raise Refused("the quote is about something else than the whole revenue")

    def _all_places(self, words: re.Pattern[str]) -> Iterator[_Place]:
        """The figures of every line in which the words stand."""
        for row, line in enumerate(self._lines):
            if words.search(line):
                expressions = tuple(self._line_expressions(row))
                for index, expression in enumerate(expressions):
                    if expression.parts and not expression.is_percent:
                        yield _Place(row, line, expressions, index)

    def _other_revenues(self, period: Period) -> Iterator[Decimal]:
        """Everything the release gives as revenue of the period. A segment's can be called
        "Revenue" too, and only a larger one shows that it is not the company's."""
        for place in self._all_places(_REVENUE):
            with suppress(Refused):
                self._check_is_revenue(place)
                self._check_is_not_compared(place)
                self._check_period(place, period)
                self._check_looks_ahead(place, period)
                yield max(place.figure.bounds(self._stated_unit(place)))

    def _diluted_rows(self, *, non_gaap: bool) -> Iterator[Decimal]:
        """The diluted EPS of the reported quarter in the release's tables."""
        for place in self._all_places(_DILUTED):
            if place.is_table_row:
                with suppress(Refused):
                    self._check_is_not_compared(place)
                    yield self._eps_bounds(place, self.reported, non_gaap=non_gaap)[0]

    def _check_is_eps(self, place: _Place) -> None:
        words = place.label if place.is_table_row else place.own_words + place.after[:60]
        if self._is_respective(place):
            words = place.before
        if not _PER_SHARE.search(words):
            if not place.is_table_row or not _is_kind_of_eps(words):
                raise Refused("the quote does not say that it is per share")
            # "Diluted" alone, under "Net income per share:".
            above = (line for line in reversed(self._lines[: place.row]) if line.strip())
            heading = next((line for line in above if not _is_kind_of_eps(_row_label(line))), "")
            if not _PER_SHARE.search(heading):
                raise Refused("the line above does not say that it is per share")
            words += heading
        if _NOT_THE_EPS.search(words if place.is_table_row else place.own_words):
            raise Refused("the quote is about something else than earnings per share")
        if re.search(r"\bbasic\b", place.label + place.own_words, re.I) and not re.search(
            r"\bdiluted\b", words, re.I
        ):
            raise Refused("the figure is basic, not diluted")

    def _unit(self, place: _Place, claimed: Unit) -> Unit:
        """What the figure is counted in. The model has to have read the same."""
        unit = self._stated_unit(place)
        if claimed not in (place.figure.units or {unit}):
            raise Refused("the unit is not the one the release gives")
        return unit

    def _stated_unit(self, place: _Place) -> Unit:
        """The figure's own unit, or the one of the nearest line above that says one."""
        if units := place.figure.units:
            # Two units ("$1 billion, plus or minus $50 million") each belong to their number.
            return min(units)
        for line in reversed(self._lines[max(0, place.row - HEADING_LINES) : place.row + 1]):
            if match := _UNIT.search(line):
                word = match["word"] or match["letter"] or match["alone"] or "k"
                return _UNITS[word[0].lower()]
        # Whole dollars are written out, which no number of millions is.
        if all(part.value >= 1_000_000 for part in place.figure.parts):
            return Unit.DOLLARS
        raise Refused("the release does not say the unit")

    def _check_basis(self, place: _Place, *, non_gaap: bool) -> None:
        said = self._row_basis(place) if place.is_table_row else self._sentence_basis(place)
        if said is None and non_gaap:
            raise Refused("nothing says that the figure is non-GAAP")
        if said is not None and said != non_gaap:
            raise Refused("the figure is GAAP" if non_gaap else "the figure is non-GAAP")

    def _sentence_basis(self, place: _Place) -> bool | None:
        if match := re.search(r"\bon\s+an?\s+(\S+)\s+basis", place.after, re.I):
            bases = _bases(match.group())
            if bases:
                return bases[0]
        if behind := re.match(r"\s*(?:non-?gaap|gaap|adjusted)\b", place.after, re.I):
            return _bases(behind.group())[0]
        bases = _bases(place.before)
        if len(set(bases)) == 2 and self._is_respective(place):
            return self._respective_basis(place, bases)
        if own := _bases(place.own_words):
            return own[-1]
        if bases:
            return bases[-1]
        return self._heading_basis(place)

    def _respective_basis(self, place: _Place, bases: list[bool]) -> bool | None:
        """For "GAAP and non-GAAP EPS were $2.70 and $2.68, respectively"."""
        start = place.sentence[0]
        ends = [m.end() + start for m in _BASIS.finditer(place.line[start : place.figure.start])]
        group = [e for e in place.amounts if e.start >= ends[-1] and e.end <= place.sentence[1]]
        if len(group) != 2:
            raise Refused("the quote does not say which figure is GAAP")
        return bases[-2:][group.index(place.figure)]

    def _row_basis(self, place: _Place) -> bool | None:
        if own := _bases(place.label):
            if len(set(own)) > 1:
                raise Refused("the quote does not say whether the figure is GAAP")
            return own[-1]
        return self._heading_basis(place)

    def _heading_basis(self, place: _Place) -> bool | None:
        for row in range(place.row - 1, max(-1, place.row - HEADING_LINES), -1):
            line = self._lines[row]
            if _STATEMENT.search(line):
                return False
            bases = _bases(line)
            if not bases or any(e.parts for e in _expressions(line)):
                continue
            if len(set(bases)) == 1:
                # A sentence about non-GAAP measures is no heading, and under "Non-GAAP net income
                # per share:" the first row is the GAAP figure the others lead away from.
                if len(line) > 160:
                    continue
                if _letters(_BASIS_HEADING.sub("", line)) <= 10:
                    return bases[0]
            elif place.is_table_row and _heads_columns(line):
                column = _column(place.column, len(place.amounts), len(bases))
                if column is not None:
                    return bases[column]
            raise Refused("the headings do not say whether the figure is GAAP")
        return None

    def _check_looks_ahead(self, place: _Place, period: Period) -> None:
        """Tells an outlook from a result, which both can stand under "2026"."""
        if period == self.reported:
            if not place.is_table_row and _FORWARD.search(place.own_words):
                raise Refused("the figure is an outlook, not a result")
            return
        if not _FORWARD.search(place.line) and not self._is_under_outlook(place.row):
            raise Refused("nothing says that the figure is an outlook")

    def _check_period(self, place: _Place, period: Period) -> None:
        mention = self._own_mention(place) or self._heading_mention(place)
        if mention is None:
            raise Refused("nothing says which period the figure is of")
        if not mention.fits(period):
            raise Refused("the figure is of another period")

    def _own_mention(self, place: _Place) -> _Mention | None:
        """The period the figure's own line names."""
        if place.is_table_row and len(place.amounts) > 1:
            return None
        if after := _lengths(re.split(r"[;.]\s", place.after)[0]):
            return after[0]
        for text in (place.before, place.line[: place.figure.start]):
            if mentions := _lengths(_without_comparison(text)):
                return mentions[-1]
        return None

    def _heading_mention(self, place: _Place) -> _Mention | None:
        """The period the lines above name, in the figure's column if there are columns."""
        for row in range(place.row - 1, max(-1, place.row - HEADING_LINES), -1):
            line = _without_comparison(self._lines[row])
            mentions = _mentions(line)
            if not mentions or "\u00a9" in line or _expressions_beside(line):
                continue
            if any(m.kind in ("quarter", "part", "year") for m in mentions):
                labels = [m for m in mentions if m.kind in ("quarter", "part", "year")]
                spelled = [m for m in mentions if m.kind in ("bare", "date")]
                if spelled and len(labels) <= len(spelled) and place.is_table_row:
                    # "Quarters Ended 2026 2025" on one line.
                    return self._in_column(place, row, _spread(labels, spelled))
                if place.is_table_row and len(labels) > len(set(map(_unplaced, labels))):
                    # "Q3 2026 Q3 2025" twice: for the quarter, and for the year so far.
                    labels = self._with_parts(row, labels)
                return self._in_column(place, row, self._with_years(row, labels))
            if not _is_column_line(line):
                if _FORWARD.search(line) and (years := [m for m in mentions if m.kind == "bare"]):
                    return self._in_column(place, row, [replace(m, kind="year") for m in years])
                continue
            if all(m.month is not None and m.date_year is None for m in mentions):
                # "October 31," of which the years stand in a line below, already passed.
                continue
            return self._in_column(place, row, self._with_lengths(row, mentions))
        return None

    def _with_lengths(self, row: int, labels: list[_Mention]) -> list[_Mention]:
        """Dates or years alone, with the length of the periods from the lines above them."""
        seen = 0
        for above in range(row - 1, -1, -1):
            line = _without_comparison(self._lines[above])
            if not line.strip():
                continue
            seen += 1
            if seen > SPAN_LINES or _expressions_beside(line):
                break
            mentions = _mentions(line)
            if spans := [m for m in mentions if m.kind in ("quarter", "part", "year")]:
                return _spread(spans, labels)
            days = [m for m in mentions if m.month is not None]
            if days and all(m.kind == "bare" for m in labels) and len(labels) % len(days) == 0:
                each = len(labels) // len(days)
                labels = [
                    replace(m, kind="date", month=days[i // each].month, day=days[i // each].day,
                            date_year=m.year, year=None)
                    for i, m in enumerate(labels)
                ]  # fmt: skip
        if all(m.kind == "bare" for m in labels):
            return [replace(m, kind="year") for m in labels]
        raise Refused("the headings do not say how long the period is")

    def _with_years(self, row: int, labels: list[_Mention]) -> list[_Mention]:
        """ "Q1 Q2 Q3 Q4" with the year of a line above, if there is one."""
        if any(m.year or m.month for m in labels):
            return labels
        for line in reversed([line for line in self._lines[:row] if line.strip()][-SPAN_LINES:]):
            years = [m for m in _mentions(line) if m.kind in ("year", "bare") and m.year]
            if years and _is_column_line(line) and not _expressions_beside(line):
                if len(labels) % len(years):
                    raise Refused("the headings do not say which year the quarter is of")
                each = len(labels) // len(years)
                return [replace(m, year=years[i // each].year) for i, m in enumerate(labels)]
        return labels

    def _with_parts(self, row: int, labels: list[_Mention]) -> list[_Mention]:
        """The labels, those under a heading like "Nine Months Ended" as such a part of a year."""
        above = [line for line in self._lines[:row] if line.strip()][-SPAN_LINES:]
        for line in reversed(above):
            spans = [m for m in _mentions(line) if m.kind in ("quarter", "part", "year")]
            if any(m.kind != "quarter" for m in spans) and not _expressions_beside(line):
                kinds = [m.kind for m in _spread(spans, labels)]
                return [replace(m, kind=k) for m, k in zip(labels, kinds, strict=True)]
        return labels

    def _in_column(self, place: _Place, row: int, labels: list[_Mention]) -> _Mention:
        amounts = len(place.amounts) if place.is_table_row else 1
        column = place.column if place.is_table_row else 0
        has_versions = self._has_versions(place, row, amounts, column)
        distinct = {_unplaced(label) for label in labels}
        if len(distinct) == 1:
            if amounts == 1 or has_versions or self._has_basis_columns(place, row):
                return labels[0]
            # In a table of results the quarter itself comes first; in an outlook two figures
            # without headings can be the ends of a range.
            if column == 0 and labels[0].fits(self.reported):
                return labels[0]
            raise Refused("the headings do not say which period the column is of")
        for kept in (labels, *self._without_changes(row, labels)):
            if (index := _column(column, amounts, len(kept))) is not None:
                return kept[index]
        # More figures than periods: changes that are no percentages stand behind them.
        if column == 0 and amounts > len(labels):
            return labels[0]
        raise Refused("the headings do not say which period the figure is of")

    def _without_changes(self, row: int, labels: list[_Mention]) -> Iterator[list[_Mention]]:
        """The labels without those of a column like "vs. Q3 2025" or "Q3 2026 vs. Q3 2025"."""
        line = self._lines[row]
        behind = [m for m in labels if re.search(r"\bvs\.?\s*$", line[: m.start], re.I)]
        if behind:
            yield [m for m in labels if m not in behind]
            before = [m for m in labels if re.match(r"\s*vs\b", line[m.end :], re.I)]
            yield [m for m in labels if m not in behind and m not in before]

    def _has_basis_columns(self, place: _Place, row: int) -> bool:
        lines = self._lines[max(0, row - 2) : place.row]
        return any(
            _heads_columns(line)
            and not _expressions_beside(line)
            and len(_bases(line)) == len(place.amounts)
            for line in lines
        )

    def _has_versions(self, place: _Place, row: int, amounts: int, column: int) -> bool:
        """Whether the table sets an earlier outlook beside the new one. Raises Refused when the
        figure is the earlier one."""
        for line in self._lines[row : place.row]:
            versions = list(_VERSION.finditer(line))
            if len(versions) < 2 or _expressions_beside(line) or len(line) > 160:
                continue
            index = _column(column, amounts, len(versions))
            if index is None or versions[index]["old"]:
                raise Refused("the figure is of an earlier outlook")
            return True
        return False


def _squeeze(text: str) -> tuple[str, list[int]]:
    """The text without spaces and with one kind of dash, and where each character stood."""
    kept = [
        ("-" if character in _DASHES else character, place)
        for place, character in enumerate(text)
        if not character.isspace() and character not in _NOT_SEEN
    ]
    return "".join(character for character, _ in kept), [place for _, place in kept]


def _unmarked(quote: str) -> str:
    text = quote.strip()
    marks = {'"': '"', "\u201c": "\u201d"}
    return text[1:-1] if len(text) > 2 and marks.get(text[0]) == text[-1] else text


def _contains_all(figure: str, printed: str) -> bool:
    """Whether the figure is copied from what is printed, some marks or words left out."""
    squeezed, _ = _squeeze(printed)
    # The decimal points too: "115.8" and "11.58" have the same digits.
    return re.findall(_NUMBER, figure) == re.findall(_NUMBER, squeezed)


def _bases(text: str) -> list[bool]:
    """For each time the text says GAAP or non-GAAP: whether it is non-GAAP."""
    text = _OTHER_MEASURE.sub(lambda match: " " * len(match.group()), text)
    text = re.sub(r"\breported(?=\s+(?:diluted\s+)?(?:EPS|earnings\s+per)\b)", "gaap    ", text)
    if re.search(r"\breported\b.*\badjusted\b", text, re.I):
        # The headings of two columns: "Reported Adjusted".
        text = re.sub(r"\breported\b", "gaap    ", text, flags=re.I)
    text = re.sub(r"\badjusted\s*\(\s*non-?gaap\s*\)", "adjusted", text, flags=re.I)
    return [match["non"] is not None for match in _BASIS.finditer(text)]


def _lengths(text: str) -> list[_Mention]:
    """The quarters, years and parts of years a sentence names."""
    mentions = _mentions(text)
    return [
        replace(m, kind="year") if m.kind == "bare" else m for m in mentions if m.kind != "date"
    ]


def _expressions_beside(line: str) -> bool:
    """Whether the line has figures of its own, so that it is no heading."""
    # A page's number can end up in front of the first words of the next page.
    line = re.sub(r"^\d{1,2}\s+(?=[A-Z])", "", line)
    return any(e.parts for e in _expressions(_UNIT.sub(" ", line)))


def _is_column_line(line: str) -> bool:
    """Whether the line is made of column headings rather than of a sentence."""
    rest = _hide(line, [(m.start, m.end) for m in _mentions(line)])
    rest = re.sub(r"\([^)]*\)", "", _BASIS.sub("", rest))
    return _letters(_UNIT.sub("", rest)) <= 60 and not re.search(r"[a-z]\.\s*$", rest)


def _heads_columns(line: str) -> bool:
    """Not "Reconciliation of GAAP to non-GAAP results", whose two words are no two columns."""
    return _is_column_line(line) and not re.search("reconcil", line, re.I)


def _column(index: int, figures: int, labels: int) -> int | None:
    """Which of the labels stands over a figure, or None when the numbers do not match."""
    if labels == 0 or figures % labels:
        return None
    return index // (figures // labels)


def _unplaced(mention: _Mention) -> _Mention:
    return replace(mention, start=0, end=0)


def _row_label(line: str) -> str:
    expressions = _expressions(line)
    return line[: expressions[0].start] if expressions else line


def _is_kind_of_eps(label: str) -> bool:
    """Whether a row's label is only "Diluted", "GAAP" or the like."""
    return _letters(label) > 0 and _letters(_EPS_ROW.sub("", label)) == 0


def _spread(spans: list[_Mention], labels: list[_Mention]) -> list[_Mention]:
    """Each label with the length of the span above it. Raises Refused when that is not clear."""
    if len(spans) == 1:
        owners = [0] * len(labels)
    elif len(spans) == len(labels):
        owners = list(range(len(labels)))
    else:
        # "October 2026, October 2025, October 2026, October 2025": a span starts again.
        first = _unplaced(labels[0])
        starts = [i for i, m in enumerate(labels) if _unplaced(m) == first]
        if len(starts) == len(spans):
            owners = [sum(start <= i for start in starts) - 1 for i in range(len(labels))]
        elif len(labels) % len(spans) == 0:
            owners = [i // (len(labels) // len(spans)) for i in range(len(labels))]
        else:
            raise Refused("the headings do not say how long the period is")
    return [_joined(spans[owner], label) for owner, label in zip(owners, labels, strict=True)]


def _joined(span: _Mention, label: _Mention) -> _Mention:
    if label.kind == "bare":
        if span.month is not None:
            return replace(span, date_year=label.year)
        return replace(span, year=label.year)
    return replace(span, month=label.month, day=label.day, date_year=label.date_year)


def _says_loss(place: _Place) -> bool:
    """Whether a figure without brackets or a minus is called a loss, as in "a loss of $0.03";
    "income (loss)" says nothing."""
    words = place.label if place.is_table_row else place.own_words
    words = re.sub(r"\([^)]*\)|\bincome\s+or\s+loss\b", "", words, flags=re.I)
    matches = list(_LOSS_OR_INCOME.finditer(words))
    return bool(matches) and matches[-1]["loss"] is not None
