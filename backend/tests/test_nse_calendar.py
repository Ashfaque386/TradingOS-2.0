import json
from datetime import date
from pathlib import Path

from src.core.config import get_settings
from src.data.nse_calendar import (
    SOURCE_CALENDAR_FILE,
    SOURCE_FIXED,
    calendar_file_covers_year,
    holidays_for_year,
    is_nse_trading_day,
    load_extra_holiday_entries,
    load_extra_holidays,
    previous_nse_trading_day,
    resolve_calendar_file,
)

_SHIPPED = Path(__file__).resolve().parents[2] / "config" / "nse_holidays.json"
_BACKEND = Path(__file__).resolve().parents[1]


def test_weekend_is_never_a_trading_day():
    assert is_nse_trading_day(date(2026, 9, 19)) is False  # Saturday
    assert is_nse_trading_day(date(2026, 9, 20)) is False  # Sunday


def test_ordinary_weekday_is_a_trading_day():
    assert is_nse_trading_day(date(2026, 9, 16)) is True  # Wednesday


def test_fixed_date_holiday_is_never_a_trading_day():
    assert is_nse_trading_day(date(2026, 8, 15)) is False  # Independence Day
    assert is_nse_trading_day(date(2026, 1, 26)) is False  # Republic Day


def test_extra_holiday_override_excludes_that_date():
    extra = frozenset({date(2026, 9, 16)})
    assert is_nse_trading_day(date(2026, 9, 16), extra_holidays=extra) is False
    assert is_nse_trading_day(date(2026, 9, 16), extra_holidays=frozenset()) is True


def test_previous_nse_trading_day_skips_weekend():
    # Monday 2026-09-21 -> previous trading day is Friday 2026-09-18
    assert previous_nse_trading_day(date(2026, 9, 21)) == date(2026, 9, 18)


def test_previous_nse_trading_day_skips_fixed_holiday_and_weekend():
    # 2026-08-17 is a Monday; 2026-08-15 (Sat) is Independence Day AND a
    # weekend already, 2026-08-16 is Sunday -- previous trading day is
    # Friday 2026-08-14.
    assert previous_nse_trading_day(date(2026, 8, 17)) == date(2026, 8, 14)


def test_ambedkar_jayanti_is_a_fixed_holiday_every_year():
    assert is_nse_trading_day(date(2026, 4, 14), extra_holidays=frozenset()) is False  # Tuesday
    assert is_nse_trading_day(date(2025, 4, 14), extra_holidays=frozenset()) is False  # Monday


def test_fixed_holidays_are_generated_well_past_2030():
    # The range used to stop at 2030, after which Republic Day was silently a trading day.
    assert is_nse_trading_day(date(2035, 1, 26), extra_holidays=frozenset()) is False  # Friday
    assert is_nse_trading_day(date(2040, 12, 25), extra_holidays=frozenset()) is False  # Tuesday


def _write(path, holidays):
    path.write_text(json.dumps({"holidays": holidays}), encoding="utf-8")


def test_the_calendar_file_takes_bare_dates_and_named_entries(tmp_path):
    calendar = tmp_path / "holidays.json"
    _write(calendar, ["2027-03-22", {"date": "2027-11-09", "name": "Diwali-Balipratipada"}])

    assert load_extra_holiday_entries(calendar) == {
        date(2027, 3, 22): None,
        date(2027, 11, 9): "Diwali-Balipratipada",
    }
    assert load_extra_holidays(calendar) == frozenset({date(2027, 3, 22), date(2027, 11, 9)})


def test_a_missing_calendar_file_is_an_empty_calendar_not_an_error(tmp_path):
    assert load_extra_holiday_entries(tmp_path / "absent.json") == {}
    assert calendar_file_covers_year(2027, path=tmp_path / "absent.json") is False


def test_calendar_file_covers_year_says_which_years_the_file_has_anything_for(tmp_path):
    calendar = tmp_path / "holidays.json"
    _write(calendar, ["2026-03-03", "2026-11-10"])

    assert calendar_file_covers_year(2026, path=calendar) is True
    assert calendar_file_covers_year(2027, path=calendar) is False


def test_holidays_for_year_lists_fixed_and_file_holidays_by_date_with_their_source(tmp_path):
    calendar = tmp_path / "holidays.json"
    _write(calendar, [{"date": "2026-03-03", "name": "Holi"}, "2026-11-10"])

    listed = holidays_for_year(2026, path=calendar)

    assert [holiday.day for holiday in listed] == sorted(holiday.day for holiday in listed)
    by_day = {holiday.day: holiday for holiday in listed}
    assert by_day[date(2026, 3, 3)].name == "Holi"
    assert by_day[date(2026, 3, 3)].source == SOURCE_CALENDAR_FILE
    assert by_day[date(2026, 11, 10)].name is None
    assert by_day[date(2026, 1, 26)].name == "Republic Day"
    assert by_day[date(2026, 1, 26)].source == SOURCE_FIXED
    assert by_day[date(2026, 8, 15)].on_weekend is True  # a Saturday: listed, flagged
    assert by_day[date(2026, 1, 26)].on_weekend is False
    assert all(holiday.day.year == 2026 for holiday in listed)


def test_a_date_in_both_the_fixed_list_and_the_file_is_listed_once(tmp_path):
    calendar = tmp_path / "holidays.json"
    _write(calendar, [{"date": "2026-05-01", "name": "Maharashtra Day (from the file)"}])

    listed = [h for h in holidays_for_year(2026, path=calendar) if h.day == date(2026, 5, 1)]

    assert len(listed) == 1
    assert listed[0].source == SOURCE_FIXED


def test_the_shipped_calendar_file_knows_the_2026_movable_holidays():
    # config/nse_holidays.json itself, not a temporary copy: a year the file has nothing for treats
    # Holi, Eid and Diwali as trading days (see calendar_file_covers_year).
    shipped = Path(__file__).resolve().parents[2] / "config" / "nse_holidays.json"

    assert calendar_file_covers_year(2026, path=shipped)
    days = load_extra_holidays(shipped)
    assert date(2026, 3, 3) in days  # Holi
    assert date(2026, 11, 10) in days  # Diwali-Balipratipada
    assert all(day.weekday() < 5 for day in days if day.year == 2026)  # weekdays only


def test_holidays_entered_in_settings_join_the_file_and_are_labelled_as_such(tmp_path):
    from src.data.nse_calendar import SOURCE_SETTINGS, set_settings_holidays

    calendar = tmp_path / "holidays.json"
    _write(calendar, [{"date": "2027-11-09", "name": "Diwali-Balipratipada"}])
    set_settings_holidays({date(2027, 3, 22): "Holi", date(2027, 11, 9): "Balipratipada"})

    assert load_extra_holiday_entries(calendar) == {
        date(2027, 3, 22): "Holi",
        date(2027, 11, 9): "Balipratipada",  # the name entered in Settings wins
    }
    sources = {h.day: h.source for h in holidays_for_year(2027, path=calendar)}
    assert sources[date(2027, 3, 22)] == SOURCE_SETTINGS
    assert sources[date(2027, 11, 9)] == SOURCE_SETTINGS
    assert sources[date(2027, 1, 26)] == SOURCE_FIXED
    assert calendar_file_covers_year(2028, path=calendar) is False
    assert is_nse_trading_day(date(2027, 3, 22)) is False


def test_the_default_path_finds_the_shipped_file_from_backend_and_from_the_repository_root(
    monkeypatch,
):
    # The default `config/nse_holidays.json` is only right from the repository root, and the
    # `../config/...` form in .env.example and CI only from backend/. A process started in the other
    # place (an e2e seed script runs from backend/) used to find no file and treat every movable
    # holiday as a trading day, so it disagreed with the backend: 24 November 2026 (Guru Nanak
    # Jayanti) was a trading day to one and a holiday to the other.
    for setting in ("config/nse_holidays.json", "../config/nse_holidays.json"):
        monkeypatch.setattr(get_settings(), "nse_holidays_path", setting)
        for cwd in (_BACKEND, _BACKEND.parent):
            monkeypatch.chdir(cwd)
            found = resolve_calendar_file(setting)
            # CI copies config/ into backend/config, so from backend/ the copy may be the one found
            assert found is not None, (setting, cwd)
            assert found.read_bytes() == _SHIPPED.read_bytes(), (setting, cwd, found)
            assert not is_nse_trading_day(date(2026, 11, 24)), (setting, cwd)


def test_a_relative_path_that_is_nowhere_is_still_an_empty_calendar(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert resolve_calendar_file("config/no-such-calendar.json") is None
    assert load_extra_holiday_entries("config/no-such-calendar.json") == {}


def test_the_working_directory_still_wins_over_the_fallbacks(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    own = tmp_path / "config" / "nse_holidays.json"
    own.write_text(json.dumps({"holidays": ["2026-06-01"]}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert resolve_calendar_file("config/nse_holidays.json") == own
    assert set(load_extra_holiday_entries("config/nse_holidays.json")) == {date(2026, 6, 1)}
