"""The periods and the figures the lines of an Earnings Release name, as they are printed."""

import re
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from earnings_signals.release_instructions import Unit

# A quarter has 12 to 14 weeks, so the days worked out below can be some weeks off a Company's own;
# two quarters' ends are never this near.
DAYS_OFF = 20


@dataclass(frozen=True)
class Period:
    """The period a figure has to be of."""

    # "2027Q3" or "2027".
    name: str
    end: date

    @property
    def is_year(self) -> bool:
        return "Q" not in self.name

    @property
    def year(self) -> int:
        return int(self.name[:4])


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
     r"|\b(?:trailing|last|past)\s+(?:twelve|12)\s+months\b|\b[tl]tm\b"
     r"|\bytd\b|\b(?:twenty|thirty)[\s-](?:six|seven|nine)\s+weeks\b|\b(?:26|27|39|40)\s+weeks\b"
     r"|\b(?:first|second)\s+half\b(?:\s+of\s+(?:(?:the|fiscal|calendar|year|fy)\s*)*(?:20\d\d)?)?"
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
class Mention:
    """Words that name a period: a quarter, a year, another length ("part"), or, without its
    length, a date or a year's number alone ("bare")."""

    kind: str
    start: int
    end: int
    number: int | None = None
    year: int | None = None
    month: int | None = None
    day: int | None = None
    date_year: int | None = None

    def contradicts(self, period: Period) -> bool:
        """Whether it can only be another period."""
        if self.kind == "part":
            return True
        if self.kind in ("quarter", "year") and (self.kind == "year") != period.is_year:
            return True
        if self.number is not None and self.number != int(period.name[-1]):
            return True
        # A year beside no quarter's number can be a calendar year, whatever the Fiscal Year is.
        years = (
            {period.year} if self.number or self.kind == "year" else {period.year, period.end.year}
        )
        if self.month is not None:
            return not self._is_near(period.end)
        return self.year is not None and self.year not in years

    def _is_near(self, end: date) -> bool:
        years = [self.date_year] if self.date_year else [end.year - 1, end.year, end.year + 1]
        month, day = self.month or 1, min(self.day or 28, 28)
        return any(abs(date(year, month, day) - end).days <= DAYS_OFF for year in years)


def find_mentions(text: str) -> list[Mention]:
    found: list[Mention] = []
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


def _mention(kind: str, match: re.Match[str]) -> Mention:
    groups = match.groupdict()
    year = groups.get("year") or groups.get("before")
    nth, month = groups.get("nth"), groups.get("month")
    number = int(groups["q"]) if groups.get("q") else None
    if nth:
        number = _NUMBERS.get(nth.lower()) or int(nth[0])
    return Mention(
        kind,
        match.start(),
        match.end(),
        number=number,
        year=None if year is None else int(year) + (2000 if len(year) == 2 else 0),
        month=None if month is None else _MONTHS.index(month.lower()) + 1,
        day=int(groups["day"]) if groups.get("day") else None,
        date_year=int(groups["date_year"]) if groups.get("date_year") else None,
    )


NUMBER = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?|\.\d+)"
_AMOUNT = (
    r"(?:US)?(?P<sign>[($\s]*[-\u2010-\u2013\u2212]?[($\s]*)"
    rf"(?P<number>{NUMBER})(?!\d|[.,]\d)\s?(?P<closed>\))?"
    r"(?:\s?(?P<unit>billions?|millions?|thousands?|bn|[BMK])\b)?\)?"
    r"(?P<percent>\s?(?:%|per\s?cent\b|(?:percentage[\s-]+)?(?:pts?|points?)\b|bps\b|basis[\s-]+points?\b|x\b|GW\b|MW\b))?"
)
_FIRST = re.compile(r"(?<![\w.,)/%])(?<!\w[-\u2010-\u2013])" + _AMOUNT, re.I)
_SECOND = re.compile(_AMOUNT, re.I)
PLUS_MINUS = re.compile(
    r"\s*,?\s*(?:plus\s+or\s+minus|plus/minus|\u00b1|\+\s?/\s?[-\u2010-\u2013\u2212])\s*", re.I
)
_TO = re.compile(r"\s*(?:to|through|[-\u2010-\u2014])\s*(?=[($\d.\u2212-])", re.I)
_AND = re.compile(r"\s*and\s*", re.I)
# Between a higher and a lower figure an empty cell: "$92.1 - $77.6". Ranges printed from high to
# low have no spaces around their dash, or are losses.
_LONE_DASH = re.compile(r"\s[-\u2010-\u2014]\s+$")
# Not the "(loss)" of "Net income (loss)", under which a figure above zero is no loss.
_LOSS = re.compile(r"(?<!\()\bloss(?:es)?\b", re.I)
# A cell without a number. Only a long dash that stands alone: a short one can be a range's.
_EMPTY = re.compile(r"(?<!\S)\$?\s?(?:\u2014|N/A|NM)(?!\S)(?!\s[A-Za-z])")
FOOTNOTE = re.compile(r"\(\d{1,2}\)")
UNITS = {"b": Unit.BILLIONS, "m": Unit.MILLIONS, "k": Unit.THOUSANDS, "t": Unit.THOUSANDS}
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
class Expression:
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
        """The lowest and the highest value, in dollars. An empty cell of a table is zero."""
        if not self.parts:
            return Decimal(0), Decimal(0)
        first, last = self.parts[0], self.parts[-1]
        value = first.dollars(unit)
        if self.is_plus_minus:
            off = abs(value) * last.value / 100 if last.is_percent else last.dollars(unit)
            return value - abs(off), value + abs(off)
        # "$12.1 to $12.3 billion": the unit is said once, for both.
        if first.unit is None and last.unit is not None:
            value = first.dollars(last.unit)
        return min(value, last.dollars(unit)), max(value, last.dollars(unit))

    def last_digit(self, unit: Unit) -> Decimal:
        """How much one step of the last printed digit is, in dollars."""
        last = self.parts[-1]
        exponent = int(last.value.as_tuple().exponent)
        return _SIZES[last.unit or unit].scaleb(exponent)


def find_expressions(line: str) -> list[Expression]:
    """The figures of a line in order; the numbers of dates, periods and footnotes are none."""
    hidden = line
    for start, end in [
        *((m.start, m.end) for m in find_mentions(line)),
        *(m.span() for m in FOOTNOTE.finditer(line) if m.start() and line[m.start() - 1] != "$"),
    ]:
        hidden = hidden[:start] + "\n" * (end - start) + hidden[end:]
    found = [Expression(*match.span()) for match in _EMPTY.finditer(hidden)]
    position = 0
    while (match := _FIRST.search(hidden, position)) is not None:
        parts, end, is_plus_minus = [_part(match)], match.end(), False
        joined = PLUS_MINUS.match(hidden, end)
        is_plus_minus = joined is not None
        if joined is None:
            joined = _TO.match(hidden, end)
        if joined is None and re.search(r"\bbetween\W*$", hidden[: match.start()], re.I):
            joined = _AND.match(hidden, end)
        second = _SECOND.match(hidden, joined.end()) if joined else None
        if (
            second
            and not (
                _LONE_DASH.search(hidden, match.start(), joined.end() if joined else end)
                and _falls(match, second)
                and not _LOSS.search(hidden)
            )
            and (is_plus_minus or not _mixes_percent_and_money(match, second))
        ):
            parts, end = [*parts, _part(second)], second.end()
            if not is_plus_minus and parts[1].is_percent:
                # "12 to 14 percent" says it once, for both.
                parts[0] = replace(parts[0], is_percent=True)
        else:
            is_plus_minus = False
        position = end
        if not re.match(r"-[a-z]", hidden[end : end + 2], re.I):  # "a 53-week year"
            start = match.start() + len(match.group()) - len(match.group().lstrip())
            found.append(Expression(start, end, tuple(parts), is_plus_minus))
    return sorted(found, key=lambda expression: expression.start)


def _mixes_percent_and_money(first: re.Match[str], second: re.Match[str]) -> bool:
    """Whether one of two figures is a percentage and the other an amount of money, as in "grew 14
    percent to $4.4 billion"."""
    is_percent = [match["percent"] is not None for match in (first, second)]
    is_money = [match["unit"] is not None or "$" in match["sign"] for match in (first, second)]
    return is_percent == [not money for money in is_money] and any(is_money) and any(is_percent)


def _falls(first: re.Match[str], second: re.Match[str]) -> bool:
    """Whether two figures above zero go from high to low."""
    low, high = _part(second), _part(first)
    unit = low.unit or high.unit or Unit.DOLLARS
    return low.value > 0 and high.dollars(unit) > low.dollars(unit)


def _part(match: re.Match[str]) -> _Part:
    value = Decimal(match["number"].replace(",", ""))
    sign = match["sign"]
    is_loss = re.search(r"[-\u2010-\u2013\u2212]", sign) or (
        "(" in sign and match.group().count(")") > 0
    )
    unit = match["unit"]
    return _Part(
        -value if is_loss else value,
        None if unit is None else UNITS[unit[0].lower()],
        match["percent"] is not None,
    )
