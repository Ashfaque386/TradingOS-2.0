"""Reading NSE's, RBI's and MOSPI's own calendars (src/data/official_calendars.py).

The fixtures are what the three sites sent on 25 December 2026 (MOSPI's as the PDF reader gives its
text), and RBI's new website on 2 January 2027. A list is taken whole or not at all, so most of
these are about lists that must be refused.
"""

import json
from datetime import date
from pathlib import Path

import pytest

from src.data.official_calendars import (
    CalendarFormatError,
    holiday_circular_file,
    pdf_text,
    read_holiday_circular,
    read_holiday_master,
    read_mospi_calendar,
    read_rbi_schedule,
)

SAVED = Path(__file__).parent / "fixtures" / "calendars"
MASTER = json.loads((SAVED / "nse_holiday_master_2026.json").read_text(encoding="utf-8"))
CIRCULARS = json.loads((SAVED / "nse_circulars_december_2026.json").read_text(encoding="utf-8"))
CIRCULAR_PDF = (SAVED / "nse_holiday_circular_2027.pdf").read_bytes()
RBI_PAGE = (SAVED / "rbi_monetary_policy_overview.html").read_text(encoding="utf-8")
MOSPI_TEXT = (SAVED / "mospi_release_calendar_2026_27.txt").read_text(encoding="utf-8")


def _master(**changed: str) -> dict:
    """NSE's real answer with its first row changed."""
    rows = [dict(row) for row in MASTER["CM"]]
    rows[0].update(changed)
    return {"CM": rows}


# ---- NSE, this year ----


def test_nses_page_gives_the_whole_year_weekends_included():
    listed = read_holiday_master(MASTER)

    assert listed.year == 2026 and len(listed.holidays) == 20
    assert [h.day for h in listed.holidays] == sorted(h.day for h in listed.holidays)
    assert listed.holidays[-1].name == "Christmas"
    assert listed.muhurat == date(2026, 11, 8)  # NSE stars the Muhurat day; the star is not kept
    assert not any("*" in h.name for h in listed.holidays)


@pytest.mark.parametrize(
    ("payload", "words"),
    [
        (_master(weekDay="Monday"), "as a Monday; it is a Thursday"),
        (_master(tradingDate="15-Jan-2027", weekDay="Friday"), "has a date in"),
        (_master(tradingDate="26-Jan-2026", weekDay="Monday"), "twice"),
        (_master(tradingDate="soon"), "a row that cannot be read"),
        (_master(description=" * "), "no name"),
        ({"CM": MASTER["CM"][:5]}, "5 holidays, which cannot be right"),
        ({"CM": []}, "no CM list"),
        ({"error": "denied"}, "no CM list"),
        ("<html>", "no CM list"),
    ],
)
def test_a_page_that_does_not_hold_together_is_refused_whole(payload, words):
    with pytest.raises(CalendarFormatError, match=words):
        read_holiday_master(payload)


# ---- NSE, next year ----


def test_the_circular_is_found_by_its_subject_and_only_its_file_name_is_taken():
    assert holiday_circular_file(CIRCULARS, year=2027) == "CMTR78111.pdf"
    assert holiday_circular_file(CIRCULARS, year=2028) is None  # not out yet


@pytest.mark.parametrize(
    "name", ["../CMTR1.pdf", "CMTR78111.pdf.exe", "https://x/CMTR78111.pdf", ""]
)
def test_a_file_name_that_is_not_a_circulars_is_not_taken(name):
    rows = {"data": [{"sub": "Trading holidays for the calendar year 2027", "circFilename": name}]}

    assert holiday_circular_file(rows, year=2027) is None


def test_a_list_of_circulars_that_cannot_be_read_is_refused():
    with pytest.raises(CalendarFormatError, match="list of circulars"):
        holiday_circular_file({"message": "denied"}, year=2027)


def test_the_circular_gives_next_years_holidays_and_the_muhurat_day():
    listed = read_holiday_circular(pdf_text(CIRCULAR_PDF), year=2027)

    named = {h.day: h.name for h in listed.holidays}
    assert len(named) == 19
    assert named[date(2027, 3, 22)] == "Holi"
    assert named[date(2027, 10, 29)] == "Diwali Laxmi Pujan"
    assert named[date(2027, 11, 14)] == "Prakash Gurpurb Sri Guru Nanak Dev"  # a Sunday, page 2
    assert listed.muhurat == date(2027, 10, 29)


def test_a_circular_with_a_line_missing_a_wrong_weekday_or_another_year_is_refused():
    text = pdf_text(CIRCULAR_PDF)
    third = next(line for line in text.splitlines() if line.strip().startswith("3 "))

    with pytest.raises(CalendarFormatError, match="a line that could not be read"):
        read_holiday_circular(text.replace(third, ""), year=2027)
    with pytest.raises(CalendarFormatError, match="it is a Monday"):
        read_holiday_circular(
            text.replace("March 22,2027 Monday", "March 22,2027 Tuesday"), year=2027
        )
    with pytest.raises(CalendarFormatError, match="for 2028 has a date in 2027"):
        read_holiday_circular(text, year=2028)
    with pytest.raises(CalendarFormatError, match="0 holidays"):
        read_holiday_circular("Mock trading on Saturday", year=2027)


def test_a_file_that_is_not_a_pdf_is_refused_in_words():
    with pytest.raises(CalendarFormatError, match="the PDF cannot be read"):
        pdf_text(b"<html>Access denied</html>")


# ---- RBI ----


def test_a_policy_decision_is_dated_the_last_day_of_its_meeting():
    coming = read_rbi_schedule(RBI_PAGE)

    assert [c.day for c in coming] == [
        date(2026, 4, 8),
        date(2026, 6, 5),
        date(2026, 8, 5),
        date(2026, 10, 7),
        date(2026, 12, 4),
        date(2027, 2, 5),
    ]
    assert coming[-1].title == "RBI policy decision (meeting from February 3)"
    assert {c.kind for c in coming} == {"rbi_policy"}


@pytest.mark.parametrize(
    ("meeting", "day", "first"),
    [
        ("September 29, 30 and October 1, 2025", date(2025, 10, 1), "September 29"),
        ("September 30, October 1 and 2, 2025", date(2025, 10, 2), "September 30"),
        ("Feb. 3 to 5, 2027", date(2027, 2, 5), "February 3"),
        ("February&nbsp;3&nbsp;&ndash;&nbsp;5, 2027", date(2027, 2, 5), "February 3"),
    ],
)
def test_a_meeting_may_run_into_the_next_month_or_be_written_as_a_range(meeting, day, first):
    page = RBI_PAGE.replace("<td>April 6, 7 and 8, 2026</td>", f"<td>{meeting}</td>", 1)

    titles = {c.day: c.title for c in read_rbi_schedule(page)}

    assert titles[day] == f"RBI policy decision (meeting from {first})"


@pytest.mark.parametrize(
    ("meeting", "words"),
    [
        ("February 4, 5 and 6, 2027", "a weekend"),
        ("February 25, 4 and 5, 2027", "cannot be read"),
        ("February 3, 4 and 25, 2027", "cannot be read"),
        ("February 3, 4 and 5", "cannot be read"),
        ("To be announced in week 3, 2027", "cannot be read"),
        ("3, 4 and 5, 2027", "names no month"),
        ("February 29, 2027", "is not a date"),
    ],
)
def test_one_meeting_that_does_not_read_refuses_the_whole_schedule(meeting, words):
    page = RBI_PAGE.replace("<td>February 3, 4 and 5, 2027</td>", f"<td>{meeting}</td>")
    with pytest.raises(CalendarFormatError, match=words):
        read_rbi_schedule(page)


def test_only_the_table_under_the_headings_own_words_is_the_schedule():
    """Another item's table is not the schedule, and nor is the copy in the page's own data."""
    table = RBI_PAGE[RBI_PAGE.index("<table") : RBI_PAGE.index("</table>") + len("</table>")]
    emptied = RBI_PAGE.replace(table, "")
    elsewhere = emptied.replace("as amended from time to time.", table)
    for page in (emptied, elsewhere, "<html>Resolutions</html>"):
        with pytest.raises(CalendarFormatError, match="no meeting that can be read"):
            read_rbi_schedule(page)


# ---- MOSPI ----


def test_mospis_calendar_gives_the_coming_cpi_iip_and_gdp_releases():
    coming = read_mospi_calendar(MOSPI_TEXT, today=date(2026, 12, 25))

    assert [(c.day, c.kind) for c in coming] == [
        (date(2026, 12, 28), "iip"),
        (date(2027, 1, 7), "gdp"),
        (date(2027, 1, 12), "cpi"),
        (date(2027, 1, 28), "iip"),
        (date(2027, 2, 12), "cpi"),
        (date(2027, 2, 26), "gdp"),
        (date(2027, 3, 1), "iip"),  # 28 February is a Sunday
        (date(2027, 3, 12), "cpi"),
        (date(2027, 3, 29), "iip"),  # 28 March is a Sunday
    ]


def test_every_month_of_the_year_has_its_cpi_and_iip_release():
    coming = read_mospi_calendar(MOSPI_TEXT, today=date(2026, 4, 1))

    assert sum(1 for c in coming if c.kind == "cpi") == 12
    assert sum(1 for c in coming if c.kind == "iip") == 12
    # MOSPI's own page says the December CPI came out on Monday the 14th: the 12th was a Saturday.
    assert date(2026, 12, 14) in [c.day for c in coming if c.kind == "cpi"]


def test_a_release_on_a_holiday_moves_to_the_next_working_day():
    shut = {date(2027, 1, 12), date(2027, 1, 13)}
    coming = read_mospi_calendar(
        MOSPI_TEXT,
        today=date(2027, 1, 8),
        is_working_day=lambda d: d.weekday() < 5 and d not in shut,
    )

    assert coming[0].day == date(2027, 1, 14) and coming[0].kind == "cpi"


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("Monthly bulletin", "no year on it"),
        (MOSPI_TEXT.replace("(2026-27)", "(2026-29)"), "a year that cannot be right"),
        (MOSPI_TEXT.replace("12th Jan", "42th Jan"), "is not a date"),
    ],
)
def test_a_release_calendar_that_does_not_hold_together_is_refused(text, words):
    with pytest.raises(CalendarFormatError, match=words):
        read_mospi_calendar(text, today=date(2026, 12, 25))
