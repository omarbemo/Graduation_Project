"""Finds the dates in a text, in the ways that tags and models write them."""
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date

NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
YEAR = r"((?:19|20)\d\d)"
MONTH = (r"\b((?i:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
         r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?))\b\.?")
ONE_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
DAYS = rf"{ONE_DAY}(?:\s*(?:[-\u2013\u2014]|to|through|until|and)\s*{ONE_DAY})?"         # 7 to 14
END = r"(?!\w|\.\d)"
IN_WORDS = [
    re.compile(rf"(?<![\w.]){DAYS}(?:\s+of)?[\s-]+{MONTH}(?:,?[\s-]+{YEAR})?{END}"),
    re.compile(rf"{MONTH}[\s-]+{DAYS}(?!\d)(?:,?\s+{YEAR})?{END}"),
    re.compile(rf"{MONTH},?[\s-]+{YEAR}{END}"),
]
IN_FIGURES = [
    re.compile(rf"(?<![\w-]){YEAR}([-/])(\d{{1,2}})\2(\d{{1,2}})(?!\d)"),
    re.compile(rf"(?<![\w.-]){YEAR}()(\d\d)(\d\d)(?![\w-]|\.\d)"),
    re.compile(rf"(?<![\w-]){YEAR}(-)(\d\d)()(?![\w-])"),
]
DAY_FIRST = re.compile(rf"(?<![\w./-])(\d{{1,2}})([-/.])(\d{{1,2}})\2{YEAR}(?!\d)")
# In small letters they are ordinary words too: "the 3 may differ".
ALSO_WORDS = {"may", "mar", "march"}


@dataclass(frozen=True)
class Day:
    """A date of which the year or the day may be missing."""
    year: int | None
    month: int
    day: int | None

    def gives(self, other: "Day") -> bool:
        """Whether everything that `other` says is in this one."""
        return (other.month == self.month and other.year in (None, self.year)
                and other.day in (None, self.day))


def dates(text: str) -> list[tuple[list[Day], str]]:
    """Each date as it can be read, and as it is written. 03/04/2027 can be read in two
    ways, and "7 to 14 December" is two dates."""
    return [(readings, match[0]) for match, found in _found(text) for readings in found]


def without_dates(text: str) -> str:
    parts, last = [], 0
    for match, _ in _found(text):
        parts.append(text[last:match.start()])
        last = match.end()
    return " ".join([*parts, text[last:]])


def _found(text: str) -> Iterator[tuple[re.Match, list[list[Day]]]]:
    """In the order of the text, none inside another."""
    matches = [(match, _in_words(match)) for match in IN_WORDS[0].finditer(text)]
    matches += [(match, _in_words(match, 2)) for match in IN_WORDS[1].finditer(text)]
    matches += [(match, [_real(match[2], match[1], None)]) for match in IN_WORDS[2].finditer(text)]
    matches += [(match, [_real(match[1], match[3], match[4])]) for pattern in IN_FIGURES
                for match in pattern.finditer(text)]
    matches += [(match, [_real(match[4], match[3], match[1]) + _real(match[4], match[1], match[3])])
                for match in DAY_FIRST.finditer(text)]
    last = 0
    for match, found in sorted(matches, key=lambda m: (m[0].start(), -m[0].end())):
        if all(found) and match.start() >= last:
            last = match.end()
            yield match, found


def _in_words(match: re.Match, first_day: int = 1) -> list[list[Day]]:
    month = match[1 if first_day == 2 else 3]
    if month in ALSO_WORDS and not match[4]:
        return [[]]
    return [_real(match[4], month, day) for day in (match[first_day], match[first_day + 1]) if day]


def _real(year: str | None, month: str, day: str | None) -> list[Day]:
    """The date, or nothing when there is no such day."""
    number = int(month) if month.isdigit() else NAMES.index(month[:3].lower()) + 1
    try:
        date(int(year or 2000), number, int(day or 1))
    except ValueError:
        return []
    return [Day(int(year) if year else None, number, int(day) if day else None)]
