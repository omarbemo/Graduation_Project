"""Dates in a text, in the ways that tags and models write them."""
import pytest

from optimizer.dates import Day, dates


@pytest.mark.parametrize("text, day", [
    ("2027-01-15", (2027, 1, 15)), ("2027-1-5T10:00:00Z", (2027, 1, 5)),
    ("20270115", (2027, 1, 15)),
    ("2027/01/15", (2027, 1, 15)), ("2027-01", (2027, 1, None)),
    ("15 January 2027", (2027, 1, 15)), ("15 Jan. 2027", (2027, 1, 15)),
    ("15 january", (None, 1, 15)), ("15 march 2027", (2027, 3, 15)), ("may 2027", (2027, 5, None)),
    ("the 15th of January, 2027", (2027, 1, 15)), ("15-Jan-2027", (2027, 1, 15)),
    ("January 15, 2027", (2027, 1, 15)), ("JAN 15th 2027", (2027, 1, 15)),
    ("January 2027", (2027, 1, None)), ("Sept 3", (None, 9, 3)), ("3 May", (None, 5, 3)),
    ("15/01/2027", (2027, 1, 15)), ("15.1.2027", (2027, 1, 15)),
])
def test_a_date_is_read(text, day):
    [(found, written)] = dates(f"It starts on {text}, or later.")
    assert found == [Day(*day)] and written.strip() and written in f"It starts on {text}, or"


def test_a_date_that_can_be_read_two_ways():
    assert dates("on 03/04/2027")[0][0] == [Day(2027, 4, 3), Day(2027, 3, 4)]


@pytest.mark.parametrize("text, days", [
    ("from 2026-12-07 to 2026-12-14", [7, 14]), ("7 to 14 December 2026", [7, 14]),
    ("7\u201314 December 2026", [7, 14]), ("between December 7 and 14, 2026", [7, 14]),
    ("December 7 through 14, 2026", [7, 14]), ("7 through 14 December 2026", [7, 14]),
    ("from 7 December to 14 December 2026", [7, 14])])
def test_both_ends_of_a_period(text, days):
    assert [day.day for found, _ in dates(text) for day in found] == days


@pytest.mark.parametrize("text", [
    "it may 5 times", "in march 15 users", "2026-13-40", "40 January", "12345678", "1.2.3", "3/4",
    "50 decimals", "7 marches", "2 CPUs", "99 December users"])
def test_what_is_no_date(text):
    assert dates(text) == []


@pytest.mark.parametrize("given, said, covered", [
    ("2027-01-15", "2027-01-15", True), ("2027-01-15", "15 January", True),
    ("2027-01-15", "January 2027", True), ("2027-01", "January 2027", True),
    ("2027-01", "15 January 2027", False), ("2027-01-15", "16 January 2027", False),
    ("2027-01-15", "15 January 2026", False), ("15 January", "15 January 2027", False)])
def test_whether_one_date_gives_another(given, said, covered):
    [[[one], _]], [[[other], _]] = dates(given), dates(said)
    assert one.gives(other) is covered
