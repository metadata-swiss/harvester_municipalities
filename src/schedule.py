import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from config import SNAPSHOT_MONTHS, TIMEZONE

_DATE_FORMAT = "%d.%m.%Y"
_CET_ADOPTED = date(1894, 6, 2)  # midnight of 1 June 1894 is still local mean time


def today_local(now: Optional[datetime] = None) -> date:
    """Today in TIMEZONE, so quarter boundaries agree with the I14Y timestamps whatever the runner's clock."""
    return (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(TIMEZONE)).date()


def is_snapshot_date(d: date) -> bool:
    return d.day == 1 and d.month in SNAPSHOT_MONTHS


def snapshot_dates(start: date, today: date) -> list[date]:
    """All snapshot dates from start up to and including today."""
    dates = []
    for year in range(start.year, today.year + 1):
        for month in SNAPSHOT_MONTHS:
            d = date(year, month, 1)
            if start <= d <= today:
                dates.append(d)
    return dates


def parse_snapshot_date(text: str, today: Optional[date] = None) -> date:
    try:
        d = datetime.strptime(text, _DATE_FORMAT).date()
    except ValueError:
        raise ValueError(f"Invalid snapshot date {text!r}, expected DD.MM.YYYY") from None
    # strptime accepts unpadded values such as 1.4.2025
    if d.strftime(_DATE_FORMAT) != text:
        raise ValueError(f"Invalid snapshot date {text!r}, expected DD.MM.YYYY")
    if not is_snapshot_date(d):
        raise ValueError(f"{text} is not a snapshot date (1st of month {SNAPSHOT_MONTHS})")
    if d > (today or today_local()):
        raise ValueError(f"Snapshot date {text} is in the future")
    return d


def version_for(d: date) -> str:
    if not is_snapshot_date(d):
        raise ValueError(f"{d.isoformat()} is not a snapshot date")
    return f"{d.year}.{SNAPSHOT_MONTHS.index(d.month) + 1}.0"


def date_for_version(version: str) -> date:
    match = re.fullmatch(r"(\d{4})\.([1-4])\.0", version)
    if not match:
        raise ValueError(f"Invalid snapshot version {version!r}, expected YYYY.Q.0")
    return date(int(match.group(1)), SNAPSHOT_MONTHS[int(match.group(2)) - 1], 1)


def to_i14y_datetime(d: date) -> str:
    """Local midnight of d in TIMEZONE, as a UTC ISO string."""
    # Before CET was adopted tzdata has Bern local mean time (+00:30:14); use the CET offset instead.
    tz = timezone(timedelta(hours=1)) if d < _CET_ADOPTED else ZoneInfo(TIMEZONE)
    local = datetime(d.year, d.month, d.day, tzinfo=tz)
    return local.astimezone(timezone.utc).isoformat()


def i14y_datetimes_equal(a: Optional[str], b: Optional[str]) -> bool:
    """Compare two ISO timestamps as instants, whatever their notation (Z, offsets, fractions)."""
    if a is None or b is None:
        return a == b
    return parse_iso_datetime(a) == parse_iso_datetime(b)


_FRACTION = re.compile(r"\.(\d+)")


def parse_iso_datetime(text: str) -> datetime:
    # Python 3.10's fromisoformat rejects "Z" and fractions other than 3 or 6 digits (.NET emits 7).
    text = re.sub(r"[zZ]$", "+00:00", text.strip())
    text = _FRACTION.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), text, count=1)
    parsed = datetime.fromisoformat(text)
    # I14Y may omit the offset; naive and aware datetimes never compare equal.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
