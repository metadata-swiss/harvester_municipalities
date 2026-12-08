import csv
import io
import logging
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

import requests

from config import I14Y_USER_AGENT, SOURCE_MUTATIONS_URL, SOURCE_SNAPSHOT_URL

logger = logging.getLogger("harvester.source")


@dataclass(frozen=True)
class SourceRecord:
    historical_code: str
    bfs_code: str
    level: int
    parent_historical_code: Optional[str]
    name: str
    short_name: str
    valid_from: Optional[date] = None
    valid_to: Optional[date] = None


@dataclass(frozen=True)
class Mutation:
    mutation_date: date
    terminal_historical_code: str


def _parse_validity(text: str) -> Optional[date]:
    return datetime.strptime(text, "%d.%m.%Y").date() if text else None


def parse_snapshot_csv(text: str) -> "list[SourceRecord]":
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    return [
        SourceRecord(
            historical_code=row["HistoricalCode"],
            bfs_code=row["BfsCode"],
            level=int(row["Level"]),
            parent_historical_code=row["Parent"] or None,
            name=row["Name"],
            short_name=row["ShortName"],
            valid_from=_parse_validity(row["ValidFrom"]),
            valid_to=_parse_validity(row["ValidTo"]),
        )
        for row in reader
    ]


def _get_csv(session: requests.Session, url: str, params: dict) -> str:
    response = session.get(url, params=params, headers={"User-Agent": I14Y_USER_AGENT}, timeout=60)
    response.raise_for_status()
    return response.content.decode("utf-8-sig")


def fetch_mutations(session: requests.Session, start: date, end: date) -> "list[Mutation]":
    """Every mutation from start to end, each with the historical code it created."""
    text = _get_csv(session, SOURCE_MUTATIONS_URL,
                    {"startPeriod": start.strftime("%d-%m-%Y"), "endPeriod": end.strftime("%d-%m-%Y")})
    mutations = []
    for row in csv.DictReader(io.StringIO(text)):
        mutation_date, code = row["MutationDate"].strip(), row["TerminalHistoricalCode"].strip()
        # Such a row names no code a snapshot could show, so it would block the history for good.
        if not mutation_date or not code:
            logger.warning("Skipping mutation %s without a date or created code", row.get("MutationNumber"))
            continue
        mutations.append(Mutation(_parse_validity(mutation_date), code))
    return mutations


def fetch_snapshot(session: requests.Session, snapshot_date: date) -> "list[SourceRecord]":
    return parse_snapshot_csv(_get_csv(session, SOURCE_SNAPSHOT_URL, {"date": snapshot_date.strftime("%d-%m-%Y")}))


def fetch_snapshots(session: requests.Session, dates: "list[date]") -> "dict[date, list[SourceRecord]]":
    """Fetch every date in order; one failure fails the whole run, so no partial result is returned."""
    return {d: fetch_snapshot(session, d) for d in dates}
