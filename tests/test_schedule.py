from datetime import date

import pytest

from schedule import (
    is_snapshot_date,
    parse_snapshot_date,
    snapshot_dates,
    to_i14y_datetime,
    version_for,
)


def test_snapshot_dates_from_start_to_today():
    assert snapshot_dates(date(2025, 1, 1), date(2025, 7, 1)) == [date(2025, 1, 1), date(2025, 4, 1), date(2025, 7, 1)]
    assert snapshot_dates(date(2025, 1, 1), date(2025, 6, 30))[-1] == date(2025, 4, 1)
    assert len(snapshot_dates(date(2025, 1, 1), date(2026, 12, 1))) == 8


def test_is_snapshot_date():
    assert is_snapshot_date(date(2025, 10, 1))
    assert not is_snapshot_date(date(2025, 10, 2))
    assert not is_snapshot_date(date(2025, 3, 1))


def test_version_for():
    assert version_for(date(2025, 1, 1)) == "2025.1.0"
    assert version_for(date(2025, 4, 1)) == "2025.2.0"
    assert version_for(date(2026, 10, 1)) == "2026.4.0"
    with pytest.raises(ValueError):
        version_for(date(2025, 3, 1))


def test_parse_snapshot_date():
    assert parse_snapshot_date("01.04.2025") == date(2025, 4, 1)
    for bad in ["2025-04-01", "31.04.2025", "02.04.2025", "01.03.2025", ""]:
        with pytest.raises(ValueError):
            parse_snapshot_date(bad)


def test_to_i14y_datetime_is_swiss_midnight_in_utc():
    assert to_i14y_datetime(date(2024, 1, 1)) == "2023-12-31T23:00:00+00:00"
    assert to_i14y_datetime(date(2025, 7, 1)) == "2025-06-30T22:00:00+00:00"


def test_to_i14y_datetime_uses_fixed_offset_before_1894():
    assert to_i14y_datetime(date(1848, 9, 12)) == "1848-09-11T23:00:00+00:00"
    assert to_i14y_datetime(date(1894, 6, 2)) == "1894-06-01T23:00:00+00:00"


def test_parse_snapshot_date_rejects_future_dates():
    with pytest.raises(ValueError, match="future"):
        parse_snapshot_date("01.10.2027", today=date(2026, 12, 1))
    assert parse_snapshot_date("01.10.2026", today=date(2026, 12, 1)) == date(2026, 10, 1)


def test_i14y_datetimes_equal_ignores_notation():
    from schedule import i14y_datetimes_equal

    assert i14y_datetimes_equal("2025-03-30T22:00:00+00:00", "2025-03-30T22:00:00Z")
    assert i14y_datetimes_equal("2025-03-30T22:00:00+00:00", "2025-03-31T00:00:00.000+02:00")
    assert not i14y_datetimes_equal("2025-03-30T22:00:00+00:00", "2025-03-31T22:00:00+00:00")
    assert not i14y_datetimes_equal("2025-03-30T22:00:00+00:00", None)


@pytest.mark.parametrize("other", [
    "2025-03-30T22:00:00.000Z",
    "2025-03-30T22:00:00z",
    "2025-03-30T22:00:00.0000000+00:00",
    "2025-03-31T00:00:00.1+02:00",
])
def test_i14y_datetimes_equal_parses_api_notations(other):
    from schedule import i14y_datetimes_equal

    expected = not other.startswith("2025-03-31T00:00:00.1")
    assert i14y_datetimes_equal("2025-03-30T22:00:00+00:00", other) is expected



def test_i14y_datetimes_equal_treats_naive_timestamps_as_utc():
    from schedule import i14y_datetimes_equal

    assert i14y_datetimes_equal("2020-12-31T23:00:00", "2020-12-31T23:00:00+00:00")
    assert not i14y_datetimes_equal("2020-12-31T23:00:00", "2021-01-01T00:00:00+00:00")

def test_today_local_follows_zurich_not_utc():
    from datetime import datetime, timezone
    from schedule import today_local

    assert today_local(datetime(2025, 3, 31, 23, 30, tzinfo=timezone.utc)) == date(2025, 4, 1)
    assert today_local(datetime(2025, 3, 31, 21, 30, tzinfo=timezone.utc)) == date(2025, 3, 31)


def test_date_for_version_inverts_version_for():
    from schedule import date_for_version

    assert date_for_version("2000.1.0") == date(2000, 1, 1)
    assert date_for_version("2025.4.0") == date(2025, 10, 1)
    for bad in ("1.0.0", "2025.5.0", "2025.2", "x"):
        with pytest.raises(ValueError):
            date_for_version(bad)
