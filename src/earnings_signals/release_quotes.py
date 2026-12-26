"""The checks a figure of a Release Reading has to pass. Two are proof: its quote stands in the
release word for word, and its number stands in the quote, from which code works out sign, unit and
range. The others only look for a clear contradiction near the figure: another period, the other
basis, basic instead of diluted, another measure. Where the release says nothing on one of these,
the model's word stands (ADR 0008).

A release is plain text here: a paragraph or a table row on each line, a table's headings above
its rows."""

import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from functools import cached_property
from itertools import pairwise

from earnings_signals.calls import FiscalQuarter, next_quarter
from earnings_signals.release_instructions import FoundFigure, FoundRevenue, Unit
from earnings_signals.release_reading import Amount, Range, RevenueRange
from earnings_signals.release_text import (
    FOOTNOTE,
    NUMBER,
    PLUS_MINUS,
    UNITS,
    Expression,
    Mention,
    Period,
    find_expressions,
    find_mentions,
)


class Refused(Exception):
    """A figure its quote does not prove, or the text beside it contradicts; the message is the
    reason, without the figure."""


# About, which `Period` allows for.
QUARTER = timedelta(days=91)
# How many lines above a row its heading or unit is looked for. The nearest one counts; a long
# reconciliation has more than a hundred rows.
HEADING_LINES = 150
# The same for a sentence or a bullet, whose heading is near.
NEAR_LINES = 15
SPAN_LINES = 5
RANGE_LINES = 30
# How far from a row another row of the same table can say what it is.
TABLE_LINES = 25
MIN_OUTLOOK_WORDS = 4


_SAME_LENGTH = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})
_DASHES = "-\u2010\u2011\u2012\u2013\u2014\u2015\u2212"
_NOT_SEEN = "\u00ad\u200b\u200c\u200d\u2060\ufeff"


# What the words around a figure say -----------------------------------------------------------

# A footnote's number can stand right behind a name: "EPS1".
_REVENUE = r"\b(?:revenues?|sales)\d?\b"
_PER_SHARE = r"\bper\s+(?:\w+\s+){0,3}share\d?\b|\bEPS\d?\b"
_EPS = rf"{_PER_SHARE}|\b(?:earnings|income|loss(?:es)?|profit|(?:un)?diluted|dilution|basic)\b"
# What a figure can be called that is neither: the nearest name counts.
_OTHER_THAN_REVENUE = (
    r"\bcosts?\s+of\s+(?:\w+\s+){0,3}(?:revenues?|sales)\b|\b(?:deferred|recurring|segment)\s+(?:\w+\s+)?revenues?\b"
    r"|\b(?:purchases|proceeds|maturities)\b[^.;]{0,40}\bsales\b|\bsales\s+of\s+(?:[\w-]+\s+)*(?:investments|securities)\b"
    r"|\bsales,?\s+(?:and\s+marketing|general|marketing)\b|\bmarketing\s+and\s+sales\b|\bEBITDA\b|\bbacklog\b|\bARR\b"
    r"|\bperformance\s+obligations?\b|\bbookings\b|\bbillings\b|\bdividends?\b|\bexpens\w+|\bexpenditures?\b"
    r"|\bper\s+(?:\w+\s+){0,3}share\b|\bEPS\b|\bmargins?\b|\bincome\b|\bloss(?:es)?\b|\bprofit\b|\bearnings\b|\bcash\b"
)
_OTHER_THAN_EPS = (
    # First, so that "per share" belongs to it: "cash dividends declared per share".
    r"\b(?:dividends?|price|value|cash\s+flows?|compensation|revenues?|sales)"
    r"(?:\s+(?:declared|paid|and))*\s+per\s+(?:\w+\s+){0,3}share\d?\b"
    r"|\bdividends?\b|\bcharges?\b|\bexpens\w+|\bbenefits?\b|\bimpact\w*|\beffects?\b|\badjustments?\b"
    r"|\bpar\s+value\b|\bcompensation\b|\bamortization\b|\bprice\b|\brepurchase\w*|\bshares\s+outstanding\b|\brevenues?\b|\bsales\b"
)


@dataclass(frozen=True)
class _Measure:
    """The names of the measure asked for, and of others that could be taken for it."""

    name: re.Pattern[str]
    other: re.Pattern[str]

    @staticmethod
    def of(name: str, other: str) -> _Measure:
        return _Measure(re.compile(name, re.I), re.compile(other, re.I))

    def names(self, text: str) -> list[tuple[int, bool]]:
        """Where each name in the text ends, and whether it is of another measure."""
        others = [m.span() for m in self.other.finditer(text)]
        own = [
            m.span()
            for m in self.name.finditer(text)
            if not any(start <= m.start() < end for start, end in others)
        ]
        return sorted([(end, True) for _, end in others] + [(end, False) for _, end in own])


_REVENUE_NAMES = _Measure.of(_REVENUE, _OTHER_THAN_REVENUE)
_EPS_NAMES = _Measure.of(_EPS, _OTHER_THAN_EPS)

_COMPARED = re.compile(
    r"\b(?:compare[ds]?\s+(?:to|with)|versus|vs\b\.?|relative\s+to|against|consensus)", re.I
)
_FROM = re.compile(
    r"(?:\bfrom|\bwas|\b(?:prior|previous(?:ly)?|earlier)\s+(?:\w+\s+){0,3}(?:of|was|were)"
    r"|\bguidance\s+(?:provided|given)\b.*|\b(?:year[\s-]ago|(?:prior|last)[\s-]year)\b.{0,40})\W*"
    r"(?:between|of|approximately|about)?\W*$",
    re.I,
)
# "GAAP EPS was $0.42; non-GAAP EPS was $0.91": the second is no figure to compare the first with.
# With "in the prior year" between, it is.
_OWN_STATEMENT = re.compile(
    r"\W*(?:and\s+)?(?:non-?)?gaap\s+(?:(?:diluted|net|income|earnings|loss|common|per|share|EPS)\s+)+was\W*",
    re.I,
)
_CHANGED_FROM = re.compile(
    r"\b(?:up|down|(?:in|de)creas\w*|improv\w*|rose|fell|grew)\b.*\bfrom\b", re.I
)
_CHANGE = (
    r"(?:gr[eo]w(?:n|ing|s)?|ris(?:e[ns]?|ing)|rose|climb\w*|advanc\w*|expand\w*|(?:in|de)creas\w*"
    r"|improv\w*|declin\w*|f[ae]ll(?:en|ing|s)?|drop\w*|gain\w*|up|down)"
)
_CHANGED_BY = re.compile(
    rf"\b(?:{_CHANGE}(?:\s+(?:of|by))?|growth\s+of)"
    r"(?:\s+(?:about|approximately|around|roughly|another|an\s+additional))?\W*$",
    re.I,
)
# "Expected to grow from $3.9 billion to $4.4 billion" gives the figure before and the new one;
# "to grow, ranging from" gives a range.
_CHANGES_FROM = re.compile(
    rf"\b(?:{_CHANGE}|growth|go(?:es|ing)?|mov(?:e[sd]?|ing)|rais(?:e[sd]?|ing)|lower(?:s|ed|ing)?"
    r"|lift\w*|cut(?:s|ting)?|narrow\w*|updat\w*|revis\w*|chang\w*)\b"
    r"(?:(?!\brang|\b(?:is|are|be|of)\s+from\b|;).)*\bfrom\W*"
    r"(?:about|approximately|around|roughly)?\W*$",
    re.I,
)
# Between the two ends of "$4.3 billion (up 12%) to $4.4 billion (up 14%)".
_BRACKETS_TO = re.compile(r"\s*\([^()]*\)\s*(?:to|through|[-\u2010-\u2014])\s*", re.I)
_A_YEAR_AGO = re.compile(
    r"\W*(?:(?:for|in)\s+)?(?:(?:the|a)\s+)?(?:same|year[\s-]ago|year\s+earlier|(?:prior|previous|last)"
    r"[\s-](?:fiscal\s+)?(?:year|quarter|period))\b",
    re.I,
)
_ONLY_A_PART = re.compile(r"\b(?:(?:in|ex)clud(?:es?|ed|ing)|of\s+which|by)\W*$", re.I)
_ONLY_A_LIMIT = re.compile(
    r"\b(?:at\s+least|at\s+most|(?:more|less|greater|higher|lower)\s+than|over|above|below|under"
    r"|up\s+to|exceed(?:s|ed|ing)?|in\s+excess\s+of|nearly|almost)\s*$"
    r"|\b(?:high|higher|low|lower|upper|top|bottom)\s+end\b",
    re.I,
)
_NEXT_THOUGHT = re.compile(
    r";|\b(?:and|up|down|an?\s+(?:in|de)crease|compare[ds]?|versus|vs)\b", re.I
)
# A sentence that ends in its figure, rather than a table row.
_SENTENCE_LIKE = re.compile(
    r"\b(?:was|were|is|be|of|by|to|from|with|includ(?:es|ed|ing))\W*$", re.I
)
_SENTENCE = re.compile(r"(?<=[a-z0-9)%\"][.;!?])\s+(?=[A-Z\"\u2022])")
_BASIS = re.compile(r"(?P<non>\bnon-?\s?gaap\b|\badjusted\b)|\bgaap\b", re.I)
_OTHER_BASIS = re.compile(
    r"\b(?:non-?gaap\s+)?adjusted\s+(?:ebitda|free|gross)\b"
    # "After non-GAAP tax adjustments" is what makes a figure non-GAAP.
    r"|(?<!\bafter )\bnon-?gaap\s+(?:effective\s+)?tax",
    re.I,
)
# "Weighted-average shares used to compute net income per share" is a number of shares.
_NO_MEASURE_ROW = re.compile(
    r"\W*(?:(?:less|add|plus|adjustments?|impact|effects?)\b"
    r"|(?:weighted[- ]average\s+)?(?:\w+\s+)?shares\s+used\b)",
    re.I,
)
_STATEMENT = re.compile(
    r"\bstatements?\s+of\s+(?:consolidated\s+|condensed\s+)*"
    r"(?:operations|income|earnings|net\s+(?:income|loss)|comprehensive)",
    re.I,
)
_TOTAL_OR_BASIS = re.compile(
    r"\W*total\b.*|\W*(?:as\s+)?(?:non-?)?(?:gaap|adjusted|reported)\W*", re.I
)
_TOTAL_REVENUE = re.compile(r"\W*(?:(?:total|net|consolidated)\s+)*(?:revenues?|sales)\W*", re.I)
_LOW_MID_HIGH = re.compile(r"\b(?:low|mid(?:[\s-]?point)?|high)\b", re.I)
_MIDPOINT = re.compile(r"\bmid(?:[\s-]?point)?\b", re.I)
_LOW_HIGH = re.compile(r"\blow\b.*\bhigh\b", re.I)
_VERSION = re.compile(
    r"\b(?P<old>prior|previous|old|actuals?|results|change)\b|\b(?:current|new|updated|revised)\b",
    re.I,
)
_UNIT = re.compile(
    r"(?:\bin|\$|\bdollars\s+in|\bamounts?\s+in)\s*(?:US\s*)?(?P<word>thousands|millions|billions)\b"
    r"|\((?:in\s+)?(?:US)?\$\s?(?:in\s+)?(?P<letter>[BMK])\b|\((?P<short>[bm]il)\b|^\s*\$(?P<alone>[BMK])\b"
    r"|\(?\$?(?P<zeros>000)'?s?\)",
    re.I,
)
_REPORTING = re.compile(
    r"\b(?:was|were|reported(?!\s+(?:diluted\s+)?(?:EPS|earnings))|achieved|posted|posts|delivered|generated|totaled)\b",
    re.I,
)
_FORWARD = re.compile(
    r"\b(?:expect|outlook|guidance|forecast|anticipat|target|project|plann?ing)", re.I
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
    expressions: tuple[Expression, ...]
    index: int

    @property
    def figure(self) -> Expression:
        return self.expressions[self.index]

    @cached_property
    def amounts(self) -> list[Expression]:
        """The line's figures without the percentages, which have columns of their own."""
        return [expression for expression in self.expressions if not expression.is_percent]

    @property
    def column(self) -> int:
        return self.amounts.index(self.figure)

    @cached_property
    def is_table_row(self) -> bool:
        """Whether nothing but figures and "up" or "down" follows the first figure, and the words
        before it are no sentence."""
        if _SENTENCE_LIKE.search(self.label) or self.line.rstrip().endswith("."):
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

    @property
    def behind(self) -> str:
        """The same without the "per share" of the figure itself."""
        return re.sub(rf"^\s*(?:{_PER_SHARE})", "", self.after, flags=re.I)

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
    """One release, and the checks of the figures copied out of it."""

    text: str
    fiscal_quarter: FiscalQuarter
    period_end: date

    @property
    def reported(self) -> Period:
        return Period(self.fiscal_quarter, self.period_end)

    @property
    def coming(self) -> Period:
        return Period(next_quarter(self.fiscal_quarter), self.period_end + QUARTER)

    def outlook_year(self, name: str) -> Period:
        """The Fiscal Year an outlook can be for. Raises Refused for one it cannot."""
        if match := re.fullmatch(
            r"(?:FY|fiscal)?\s*(?:year)?\s*(20\d\d)", name.strip(), re.I | re.A
        ):
            name = match[1]
        year, quarter = int(self.fiscal_quarter[:4]), int(self.fiscal_quarter[-1])
        # A year whose last quarter is reported has a result, not an outlook.
        possible = [str(year + 1)] if quarter == 4 else [str(year), str(year + 1)]
        if name not in possible:
            raise Refused("the year is neither this Fiscal Year nor the next one")
        return Period(name, self.period_end + (4 - quarter + 4 * (int(name) - year)) * QUARTER)

    # The checks. Each raises Refused.

    def revenue(self, found: FoundRevenue, period: Period) -> RevenueRange:
        def check(place: _Place) -> tuple[Decimal, Decimal]:
            self._check_measure(place, _REVENUE_NAMES)
            self._check_period(place, period)
            low, high = place.figure.bounds(self._unit(place, found.unit))
            if low < 0:
                raise Refused("revenue is below zero")
            rounding = place.figure.last_digit(found.unit)
            if any(total - off > high + rounding for total, off in self._total_revenues(period)):
                raise Refused("the release gives a larger total revenue for the period")
            return Decimal(round(low)), Decimal(round(high))

        quote, (low, high) = self._first_that_holds(found, check)
        return RevenueRange(low=low, high=high, quote=quote)

    def _total_revenues(self, period: Period) -> Iterator[tuple[Decimal, Decimal]]:
        """What the rows called total revenue give for the period, where a heading names it: a
        smaller figure is only a part, whatever a release calls it.
        Each with the size of its last digit."""
        for row, line in enumerate(self._lines):
            if not _TOTAL_REVENUE.fullmatch(FOOTNOTE.sub("", _row_label(line))):
                continue
            expressions = tuple(self._line_expressions(row))
            for index, figure in enumerate(expressions):
                place = _Place(row, line, expressions, index)
                if figure.is_percent or not figure.parts or not place.is_table_row:
                    continue
                try:
                    if self._mention_fits(place, period):
                        unit = self._stated_unit(place)
                        yield figure.bounds(unit)[0], figure.last_digit(unit)
                        break  # A second one can be of two Companies together, or adjusted.
                except Refused:
                    continue

    def eps(self, found: FoundFigure, period: Period, *, non_gaap: bool) -> Range:
        def check(place: _Place) -> tuple[Decimal, Decimal]:
            self._check_measure(place, _EPS_NAMES)
            self._check_period(place, period)
            self._check_basis(place, non_gaap=non_gaap)
            self._check_diluted(place)
            if place.figure.units:
                raise Refused("a figure per share has no unit like million")
            parts = place.figure.parts
            if parts and parts[0].value.as_tuple().exponent != -2:
                # "$0.911" is $0.91 with a footnote's number behind it, and "2,297" no EPS.
                raise Refused("the figure is not in dollars and cents")
            low, high = place.figure.bounds(Unit.DOLLARS)
            return (-high, -low) if low > 0 and _says_loss(place) else (low, high)

        quote, (low, high) = self._first_that_holds(found, check)
        return Range(low=low, high=high, quote=quote)

    def check_outlook(self, quote: str) -> None:
        """Whether the quote is there. What it says is the model's word."""
        if len(re.findall(r"\w+", quote)) < MIN_OUTLOOK_WORDS:
            raise Refused("the quote is too short")
        if next(self._quote_places(quote), None) is None:
            raise Refused("the quote is not in the release")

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
        digits = re.search(r"\d", figure)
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
                        inside
                        and not expression.is_percent
                        and (digits or figure.strip("$") == "-")
                        and _is_copy(figure, printed)
                    ):
                        quote = self.text[start:end]
                        yield quote, _Place(row, line, expressions, index)
        if not quoted:
            raise Refused("the quote is not in the release")

    def _holds_the_digits(
        self, expression: Expression, line_start: int, start: int, end: int
    ) -> bool:
        """Whether a quote that leaves out a mark at the figure's edge still has all its digits."""
        printed = self._plain[line_start + expression.start : line_start + expression.end]
        digits = [i for i, character in enumerate(printed) if character.isalnum()]
        first = line_start + expression.start + digits[0] if digits else -1
        last = line_start + expression.start + digits[-1] if digits else -1
        return bool(digits) and start <= first and last < end

    def _line_expressions(self, row: int) -> list[Expression]:
        """The line's figures. Cells below "Low High", or "Low Mid High", are one range, and so are
        two cells that hold a range the release prints in words elsewhere."""
        expressions = find_expressions(self._lines[row])
        if len(expressions) < 2 or any(len(e.parts) != 1 or e.is_percent for e in expressions):
            return expressions
        for text in reversed(self._lines[max(0, row - RANGE_LINES) : row]):
            if _LOW_HIGH.search(text):
                size = 3 if _MIDPOINT.search(text) else 2
                if len(_LOW_MID_HIGH.findall(text)) == len(expressions):
                    cells = range(0, len(expressions), size)
                    return [_one_range(expressions[i : i + size]) for i in cells]
                break
        joined = expressions[:1]
        for cell in expressions[1:]:
            ends = joined[-1].parts[0].value, cell.parts[0].value
            if len(joined[-1].parts) == 1 and ends in self._printed_ranges:
                joined[-1] = _one_range([joined[-1], cell])
            else:
                joined.append(cell)
        return joined

    @cached_property
    def _printed_ranges(self) -> set[tuple[Decimal, Decimal]]:
        return {
            (figure.parts[0].value, figure.parts[1].value)
            for line in self._lines
            for figure in find_expressions(line)
            if len(figure.parts) == 2 and not figure.is_plus_minus and not figure.is_percent
        }

    def _first_that_holds(
        self, found: FoundFigure, check: Callable[[_Place], tuple[Decimal, Decimal]]
    ) -> tuple[str, tuple[Decimal, Decimal]]:
        """The quote as the release has it and what `check` makes of the first place that passes;
        otherwise the first place's problem."""
        problem = Refused("the figure is not in the quote")
        for number, (quote, place) in enumerate(self._places(found)):
            try:
                self._check_is_the_one(place)
                return quote, check(place)
            except Refused as refused:
                if number == 0:
                    problem = refused
        raise problem

    # Contradictions near the figure.

    def _check_is_the_one(self, place: _Place) -> None:
        """Not a figure that is printed only to compare with, a change, a part or a limit."""
        below = next((line for line in self._lines[place.row + 1 :] if line.strip()), "")
        if not place.figure.is_plus_minus and re.match(rf"\W*{PLUS_MINUS.pattern}", below, re.I):
            raise Refused("the line below says what the figure may be off by")
        words = place.own_words
        if len(place.figure.parts) == 1 and _ONLY_A_LIMIT.search(words):
            raise Refused("the release gives only a limit, not the figure")
        if place.is_table_row:
            return
        if _ONLY_A_PART.search(words):
            raise Refused("the figure is only a part or a change of the one asked for")
        if (
            _COMPARED.search(words)
            or (place.index and _FROM.search(words) and not _OWN_STATEMENT.fullmatch(words))
            or (_CHANGED_FROM.search(words) and not re.search(r"\bto\W*$", words))
            or _A_YEAR_AGO.match(place.behind)
        ):
            raise Refused("the figure is one the release compares with")
        if _CHANGED_BY.search(words):
            raise Refused("the figure is a change")
        if len(place.figure.parts) == 2 and _CHANGES_FROM.search(place.before):
            raise Refused("the figure is a change from one amount to another, not a range")
        if self._is_an_end(place):
            raise Refused("the figure is only one end of a range")

    @staticmethod
    def _is_an_end(place: _Place) -> bool:
        """Whether brackets keep the figure apart from the other end of its range."""
        column = place.column
        for first, second in pairwise(place.amounts[max(0, column - 1) : column + 2]):
            before = place.line[: first.start]
            if (
                _BRACKETS_TO.fullmatch(place.line[first.end : second.start])
                # "Increased $0.5 billion (13 percent) to $4.4 billion".
                and not _CHANGED_BY.search(before)
                and not _CHANGES_FROM.search(before)
            ):
                return True
        return False

    def _check_measure(self, place: _Place, measure: _Measure) -> None:
        refused = Refused("the figure is of another measure")
        if place.is_table_row:
            names = measure.names(place.label)
            # A row's label says what it is, so one that names neither is something else.
            if (
                names[-1][1]
                if names
                else _letters(FOOTNOTE.sub("", place.label))
                and not _TOTAL_OR_BASIS.fullmatch(FOOTNOTE.sub("", place.label))
            ):
                raise refused
            if _NO_MEASURE_ROW.match(place.label):
                raise refused
            return
        # "$8.0 billion of backlog", "a $0.50 per share quarterly dividend".
        first = next(iter(measure.names(place.behind)), None)
        joined = re.match(
            r"\s*(?:(?:in|of)\s+(?:\S+\s+){0,3}|(?:[a-z-]+\s+){0,2})\S+", place.behind
        )
        if first is not None and joined is not None and first[0] <= joined.end():
            if first[1]:
                raise refused
            return
        names = measure.names(place.own_words) or measure.names(place.before)
        if names and names[-1][1]:
            raise refused

    def _check_diluted(self, place: _Place) -> None:
        words = place.label if place.is_table_row else place.own_words
        behind = re.match(r"\W*(?:per\s+)?(basic|diluted)\b", place.after, re.I)
        named = [behind[1].lower()] if behind else re.findall(r"\b(basic|diluted)\b", words.lower())
        if named and "diluted" not in named:
            raise Refused("the figure is basic, not diluted")
        if named or place.is_table_row:
            return
        # A sentence can give the basic figure without calling it so.
        rows = [
            (re.search(r"\bdiluted\b", _row_label(line), re.I) is not None, figures[0].parts)
            for line in self._lines
            if re.search(r"\b(?:basic|diluted)\b", _row_label(line), re.I)
            and (figures := find_expressions(line))
        ]
        if (False, place.figure.parts) in rows and (True, place.figure.parts) not in rows:
            raise Refused("the release's tables call the figure basic")

    def _unit(self, place: _Place, claimed: Unit) -> Unit:
        """What the figure is counted in. The model has to have read the same, but for a figure
        that says its unit itself."""
        unit = self._stated_unit(place)
        if not place.figure.units and claimed != unit:
            raise Refused("the unit is not the one the release gives")
        return unit

    def _stated_unit(self, place: _Place) -> Unit:
        """The figure's own unit, or the one of the nearest line above that says one."""
        if units := place.figure.units:
            # Two units ("$1 billion, plus or minus $50 million") each belong to their number.
            return min(units)
        # A sentence says its unit itself, or is a whole statement on one line.
        above: Sequence[str] = self._lines[max(0, place.row - HEADING_LINES) : place.row]
        for line in reversed((*(above if place.is_table_row else ()), place.line)):
            if match := _UNIT.search(line):
                word = match["word"] or match["letter"] or match["short"] or match["alone"] or "k"
                return UNITS[word[0].lower()]
        # Whole dollars are written out, which no number of millions is.
        if all(part.value >= 1_000_000 for part in place.figure.parts):
            return Unit.DOLLARS
        raise Refused("the release does not say the unit")

    # Whether it is GAAP.

    def _check_basis(self, place: _Place, *, non_gaap: bool) -> None:
        if non_gaap and True not in _bases(self.text):
            raise Refused("the release has no non-GAAP figures")
        said = self._row_basis(place) if place.is_table_row else self._sentence_basis(place)
        if said is not None and said != non_gaap:
            raise Refused("the figure is GAAP" if non_gaap else "the figure is non-GAAP")
        if said is None and non_gaap and place.is_table_row and self._has_non_gaap_row(place):
            raise Refused("another row of the table is the non-GAAP one")

    def states_basis(self, eps: Amount, *, non_gaap: bool) -> bool:
        """Whether the release says that a kept EPS of the reported quarter is GAAP, or non-GAAP:
        beside its quote, or in a table that gives the same figure. Where it does not, that is the
        model's word alone. This refuses no figure."""
        if True not in _bases(self.text):
            return not non_gaap  # Only one it can be.
        # The rows first: finding a quote takes ten times as long, and a page asks for many calls.
        return any(
            self._says_basis(place, non_gaap=non_gaap)
            for places in (self._eps_rows(eps.value), self._quoted_places(eps))
            for place in places
        )

    def _says_basis(self, place: _Place, *, non_gaap: bool) -> bool:
        said = self._row_basis(place) if place.is_table_row else self._sentence_basis(place)
        if said is None and not non_gaap and place.is_table_row:
            return self._has_non_gaap_row(place)
        return said is not None and said == non_gaap

    def _eps_rows(self, value: Decimal) -> Iterator[_Place]:
        """The table rows that give the value as the diluted EPS of the reported quarter."""
        for row, line in enumerate(self._lines):
            if f"{abs(value)}" not in line:
                continue
            for place in self._single_figures(row, value):
                # Nobody chose this row, so its label has to name EPS and nothing else.
                names = {other for _, other in _EPS_NAMES.names(place.label)}
                if not place.is_table_row or names != {False}:
                    continue
                with suppress(Refused):
                    self._check_period(place, self.reported)
                    self._check_diluted(place)
                    yield place

    def _quoted_places(self, eps: Amount) -> Iterator[_Place]:
        """Where a kept EPS stands in its quote. A Release Reading keeps its value, not the figure
        as it is printed."""
        for start, end in self._quote_places(eps.quote):
            for row in range(self._row_of(start), self._row_of(end - 1) + 1):
                line_start = self._line_starts[row]
                for place in self._single_figures(row, eps.value):
                    first, last = line_start + place.figure.start, line_start + place.figure.end
                    if start < last and first < end:
                        yield place

    def _single_figures(self, row: int, value: Decimal) -> Iterator[_Place]:
        """The figures of the line that are this value per share, or a loss of it. Two cells are
        never taken for one range: a reported figure is none."""
        line = self._lines[row]
        expressions = tuple(find_expressions(line))
        for index, figure in enumerate(expressions):
            if len(figure.parts) == 1 and not figure.is_percent:
                if abs(figure.bounds(Unit.DOLLARS)[0]) == abs(value):
                    yield _Place(row, line, expressions, index)

    def _sentence_basis(self, place: _Place) -> bool | None:
        bases = _bases(place.before)
        if len(set(bases)) == 2 and self._is_respective(place):
            start = place.sentence[0]
            ends = [m.end() for m in _BASIS.finditer(place.line, start, place.figure.start)]
            group = [e for e in place.amounts if ends[-1] <= e.start < place.sentence[1]]
            return bases[-2:][group.index(place.figure)] if len(group) == 2 else None
        # "$0.94 non-GAAP", but not "GAAP: $1.20 Non-GAAP: $1.35".
        behind = re.match(
            r"\s*(?:on\s+an?\s+)?((?:non-?gaap|gaap|adjusted)\b(?!\s*[:$(\d]).*)", place.after, re.I
        )
        if behind and (found := _bases(behind[1])):
            return found[0]
        for text in (place.own_words, place.before):
            if found := _bases(text):
                return found[-1]
        return None

    @staticmethod
    def _is_respective(place: _Place) -> bool:
        rest = place.line[place.figure.end : place.sentence[1]]
        return re.search(r"\brespectively\b", rest, re.I) is not None

    def _row_basis(self, place: _Place) -> bool | None:
        if own := set(_bases(place.label)):
            return own.pop() if len(own) == 1 else None
        for line in reversed(self._lines[max(0, place.row - HEADING_LINES) : place.row]):
            if _STATEMENT.search(line):
                return False
            bases = _bases(line)
            if not bases or _has_figures(line):
                continue
            if len(set(bases)) == 2 and _heads_columns(line):
                column = _column(place.column, len(place.amounts), len(bases))
                return None if column is None else bases[column]
            return None
        return None

    def _has_non_gaap_row(self, place: _Place) -> bool:
        """Whether the table has a row for non-GAAP EPS beside this one, which says nothing. A table
        with a heading that is only non-GAAP ends at the next heading that names a basis."""
        first, last = max(0, place.row - TABLE_LINES), place.row + TABLE_LINES
        headings = [
            row
            for row, line in enumerate(self._lines[:last])
            if _bases(line) and not _has_figures(line) and _is_column_line(line)
        ]
        above = [row for row in headings if row < place.row][-1:]
        if above and set(_bases(self._lines[above[0]])) == {True}:
            first = max(first, above[0])
            last = min([last, *(row for row in headings if row > place.row)])
        near = self._lines[first:last]
        labels = [_row_label(line) for line in near if _has_figures(line)]
        return any(
            set(_bases(label)) == {True} and _EPS_NAMES.name.search(label) for label in labels
        )

    # Which period it is of.

    def _check_period(self, place: _Place, period: Period) -> None:
        mentions = self._own_mentions(place) or self._heading_mentions(place)
        if mentions and all(mention.contradicts(period) for mention in mentions):
            raise Refused("the figure is of another period")
        if place.is_table_row:
            return
        is_forward = _FORWARD.search(place.own_words) is not None
        if period == self.reported and is_forward:
            raise Refused("the figure is an outlook, not a result")
        if (
            period != self.reported
            and not _FORWARD.search(place.line[slice(*place.sentence)])
            and _REPORTING.search(place.own_words)
        ):
            raise Refused("the figure is a result, not an outlook")

    def _mention_fits(self, place: _Place, period: Period) -> bool:
        """Whether the row or its column surely names the period."""
        mentions = self._own_mentions(place) or self._heading_mentions(place)
        return len(mentions) == 1 and (
            mentions[0].kind in ("quarter", "year") and not mentions[0].contradicts(period)
        )

    def _own_mentions(self, place: _Place) -> list[Mention]:
        """The period the figure's own sentence or row names, or several when it is not clear which
        of them."""
        if place.is_table_row:
            named = _lengths(place.label)
            return named[-1:]
        if after := _lengths(place.after):
            return after[:1]
        before = re.sub(r"\([^()]*\)", "", _without_comparison(place.before))
        if found := find_mentions(before):
            columns = _last_run(before, found)
            if len(columns) > 1:
                # A whole statement on one line: "2026 2025 Revenue $5,123 $4,270".
                column = 0
                for earlier in reversed(place.expressions[: place.index]):
                    if _letters(place.line[earlier.end : place.figure.start]):
                        break
                    column += 1
                return columns[column : column + 1] or columns
            if lengths := _lengths(before):
                return lengths[-1:]
        rest = _without_comparison(place.line[place.figure.end : place.sentence[1]])
        return _lengths(rest)[:1]

    def _heading_mentions(self, place: _Place) -> list[Mention]:
        """The period the nearest heading names, in the figure's column if there are columns; all
        its periods when the column is not clear."""
        lines = HEADING_LINES if place.is_table_row else NEAR_LINES
        for row in range(place.row - 1, max(-1, place.row - lines), -1):
            line = _without_comparison(self._lines[row])
            mentions = find_mentions(line)
            if not mentions or "\u00a9" in line or _has_figures(line):
                continue
            labels = [m for m in mentions if m.kind in ("quarter", "part", "year")]
            spelled = [m for m in mentions if m.kind in ("bare", "date")]
            if labels and spelled and len(labels) <= len(spelled) and place.is_table_row:
                # "Quarters Ended 2026 2025" on one line.
                labels = _spread(labels, _each_year(labels, spelled))
            elif labels and place.is_table_row and len(labels) > len(set(map(_unplaced, labels))):
                # "Q3 2026 Q3 2025" twice: for the quarter, and for the year so far.
                labels = self._with_parts(row, labels)
            elif not labels:
                # The years of "October 31," stand in a line below, already passed.
                has_no_year = all(m.month is not None and m.date_year is None for m in mentions)
                if not place.is_table_row or not _is_column_line(line) or has_no_year:
                    continue
                labels = self._with_lengths(row, mentions)
            return self._in_column(place, row, labels)
        return []

    def _with_lengths(self, row: int, labels: list[Mention]) -> list[Mention]:
        """Dates or years alone, with the length of the periods from the lines above them, if one
        says it."""
        above = [_without_comparison(line) for line in self._lines[:row] if line.strip()]
        for line in reversed(above[-SPAN_LINES:]):
            if _has_figures(line):
                break
            mentions = find_mentions(line)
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
        return labels

    def _with_parts(self, row: int, labels: list[Mention]) -> list[Mention]:
        """The labels, those under a heading like "Nine Months Ended" as such a part of a year."""
        above = [line for line in self._lines[:row] if line.strip()][-SPAN_LINES:]
        for line in reversed(above):
            spans = [m for m in find_mentions(line) if m.kind in ("quarter", "part", "year")]
            if spans and not _has_figures(line):
                # The nearest one that names a length decides: "Fourth Quarter Results" has no part.
                kinds = [m.kind for m in _spread(spans, labels)]
                return [replace(m, kind=k) for m, k in zip(labels, kinds, strict=True)]
        return labels

    def _in_column(self, place: _Place, row: int, labels: list[Mention]) -> list[Mention]:
        amounts = len(place.amounts) if place.is_table_row else 1
        column = place.column if place.is_table_row else 0
        self._check_is_not_prior(place, row, amounts, column)
        if len({_unplaced(label) for label in labels}) == 1:
            # Over several figures one date ("Current July 2026"), or one year printed twice, does
            # not say what each column is.
            is_each = len(labels) == amounts and labels[0].kind == "quarter"
            is_unclear = amounts > 1 and (len(labels) > 1 or labels[0].kind in ("date", "bare"))
            return [] if is_unclear and not is_each else labels[:1]
        if (index := _column(column, amounts, len(labels))) is not None:
            return [labels[index]]
        # More figures than periods: changes that are no percentages stand behind them.
        return [labels[column]] if amounts > len(labels) > column else labels

    def _check_is_not_prior(self, place: _Place, row: int, amounts: int, column: int) -> None:
        """A table can set the outlook given before beside the new one."""
        for line in self._lines[row : place.row]:
            versions = list(_VERSION.finditer(line))
            is_current = any(not version["old"] for version in versions)
            is_sentence = len(line) > 160 or line.rstrip().endswith(".")
            if not is_current or is_sentence or _has_figures(line):
                continue
            if len(versions) == 1:
                # "Current Update July 2026": the update, and the outlook of an earlier month.
                if column > 0 and [m.kind for m in find_mentions(line)] == ["date"]:
                    raise Refused("the figure is of an earlier outlook")
                continue
            index = _column(column, amounts, len(versions))
            if index is not None and versions[index]["old"]:
                raise Refused("the figure is of an earlier outlook")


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


def _one_range(cells: Sequence[Expression]) -> Expression:
    return Expression(cells[0].start, cells[-1].end, tuple(cell.parts[0] for cell in cells))


def _is_copy(figure: str, printed: str) -> bool:
    """Whether the figure is what is printed, some marks or words left out."""
    squeezed, _ = _squeeze(printed)
    numbers, copied = re.findall(NUMBER, squeezed), re.findall(NUMBER, figure)
    # Of a low, a middle and a high end, the middle can be left out.
    return copied == numbers or (len(numbers) == 3 and copied == [numbers[0], numbers[2]])


def _bases(text: str) -> list[bool]:
    """For each time the text says GAAP or non-GAAP: whether it is non-GAAP."""
    text = _OTHER_BASIS.sub(lambda match: " " * len(match.group()), text)
    text = re.sub(r"\breported(?=\s+(?:diluted\s+)?(?:EPS|earnings\s+per)\b)", "gaap    ", text)
    if re.search(r"\breported\b.*\badjusted\b", text, re.I):
        # The headings of two columns: "Reported Adjusted".
        text = re.sub(r"\breported\b", "gaap    ", text, flags=re.I)
    text = re.sub(r"\badjusted\s*\(\s*non-?gaap\s*\)", "adjusted", text, flags=re.I)
    return [match["non"] is not None for match in _BASIS.finditer(text)]


def _lengths(text: str) -> list[Mention]:
    """The quarters, years and parts of years a sentence names."""
    mentions = find_mentions(text)
    return [
        replace(m, kind="year") if m.kind == "bare" else m for m in mentions if m.kind != "date"
    ]


def _last_run(text: str, mentions: list[Mention]) -> list[Mention]:
    """The columns the last mentions head when nothing stands between them, or the last alone."""
    run = [mentions[-1]]
    for mention in reversed(mentions[:-1]):
        if _letters(re.sub(r"\bended\b", "", text[mention.end : run[0].start], flags=re.I)):
            break
        run.insert(0, mention)
    spans = [m for m in run if m.kind in ("quarter", "part", "year")]
    labels = [m for m in run if m.kind in ("bare", "date")]
    if not spans or not labels:
        return run
    if any(m.kind == "bare" for m in labels):
        # "September 30, 2026 2025": the first year is not of the day alone.
        labels = [replace(m, kind="bare", month=None, day=None) for m in labels]
    return _spread(spans, _each_year(spans, labels))


def _each_year(spans: list[Mention], labels: list[Mention]) -> list[Mention]:
    """The labels with the first year of "Three Months Ended March 31, 2026 2025", which was read
    as a part of the span."""
    labels = [m if m.kind == "date" else replace(m, year=m.year or m.date_year) for m in labels]
    if any(m.kind != "bare" for m in labels):
        return [m for m in labels if m.year or m.month]
    first = [
        Mention("bare", m.start, m.end, year=m.year or m.date_year)
        for m in spans
        if m.year or m.date_year
    ]
    return sorted([*first, *(m for m in labels if m.year)], key=lambda mention: mention.start)


def _has_figures(line: str) -> bool:
    """Whether the line has figures of its own, so that it is no heading."""
    # A page's number can end up in front of the first words of the next page.
    line = re.sub(r"^\d{1,2}\s+(?=[A-Z])", "", line)
    return any(e.parts for e in find_expressions(_UNIT.sub(" ", line)))


def _is_column_line(line: str) -> bool:
    """Whether the line is made of column headings rather than of a sentence."""
    rest = _hide(line, [(m.start, m.end) for m in find_mentions(line)])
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


def _unplaced(mention: Mention) -> Mention:
    return replace(mention, start=0, end=0)


def _row_label(line: str) -> str:
    expressions = find_expressions(line)
    return line[: expressions[0].start] if expressions else line


def _spread(spans: list[Mention], labels: list[Mention]) -> list[Mention]:
    """Each label with the length of the span above it, or as it is when that is not clear."""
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
            return labels
    return [_joined(spans[owner], label) for owner, label in zip(owners, labels, strict=True)]


def _joined(span: Mention, label: Mention) -> Mention:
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
