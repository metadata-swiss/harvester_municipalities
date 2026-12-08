"""Mapping of source snapshots to the I14Y concept and code-list entries."""
from datetime import date
from typing import Optional
from zoneinfo import ZoneInfo

from config import (
    CATCH_UP_START,
    CODE_BFS_ANNOTATION,
    CODE_MAX_LENGTH,
    EXT_RESOURCE_URI,
    HISTORY_IDENTIFIER,
    HISTORY_VERSION,
    MAX_LIST_CHANGE_RATIO,
    NAME_LANGUAGES,
    ORGANIZATION_ID,
    SNAPSHOT_IDENTIFIER,
    TIMEZONE,
)
from schedule import parse_iso_datetime, to_i14y_datetime, version_for
from source import Mutation, SourceRecord


class SnapshotValidationError(Exception):
    def __init__(self, problems: "list[str]"):
        super().__init__("Invalid snapshot: " + "; ".join(problems))
        self.problems = problems


_SOURCE = {
    "de": "Quelle: BFS, Applikation der Schweizer Gemeinden (https://www.agvchapp.bfs.admin.ch).",
    "fr": "Source : OFS, Application des communes suisses (https://www.agvchapp.bfs.admin.ch).",
    "it": "Fonte: UST, Applicazione dei Comuni svizzeri (https://www.agvchapp.bfs.admin.ch).",
    "en": "Source: FSO, Swiss municipalities application (https://www.agvchapp.bfs.admin.ch).",
}

SNAPSHOT_NAME = {
    "de": "Gemeinden ({d})",
    "fr": "Communes ({d})",
    "it": "Comuni ({d})",
    "en": "Municipalities ({d})",
}

SNAPSHOT_DESCRIPTION = {
    "de": "Offizielles Verzeichnis der Schweizer Gemeinden, gültig am angegebenen Stichtag. " + _SOURCE["de"],
    "fr": "Liste officielle des communes suisses, valable à la date de référence indiquée. " + _SOURCE["fr"],
    "it": "Elenco ufficiale dei Comuni svizzeri, valido alla data di riferimento indicata. " + _SOURCE["it"],
    "en": "Official list of Swiss municipalities valid on the given reference date. " + _SOURCE["en"],
}

HISTORY_NAME = {
    "de": "Gemeinden, historisiert",
    "fr": "Communes, historisées",
    "it": "Comuni, storicizzati",
    "en": "Municipalities, historicised",
}

HISTORY_DESCRIPTION = {
    "de": "Alle Gemeinden der Schweiz seit dem 1.1.2000 mit ihrer historisierten Gemeindenummer und Gültigkeitsdauer. "
    + _SOURCE["de"],
    "fr": "Toutes les communes de Suisse depuis le 1.1.2000, avec leur numéro historisé et leur période de validité. "
    + _SOURCE["fr"],
    "it": "Tutti i Comuni della Svizzera dal 1.1.2000, con il loro numero storicizzato e il periodo di validità. "
    + _SOURCE["it"],
    "en": "All municipalities of Switzerland since 1 January 2000, with their historicised number and period of "
    "validity. " + _SOURCE["en"],
}


def municipalities(records: "list[SourceRecord]") -> "list[SourceRecord]":
    return [r for r in records if r.level == 3]


def municipality_list_key(records: "list[SourceRecord]") -> frozenset:
    return frozenset((r.bfs_code, r.name, r.historical_code) for r in municipalities(records))


def _ext_resource(record: SourceRecord) -> dict:
    return {
        "type": "EXT_RESOURCE",
        "title": "",
        "uri": EXT_RESOURCE_URI.format(historical_code=record.historical_code),
    }


def _municipality_name(record: SourceRecord) -> dict:
    return {lang: record.name for lang in NAME_LANGUAGES}


def _validate(records: "list[SourceRecord]", code_of) -> None:
    problems = []
    if not records:
        problems.append("No records at level 3")
    seen = set()
    for r in records:
        code = code_of(r)
        if len(code) > CODE_MAX_LENGTH:
            problems.append(f"Code {code!r} is longer than {CODE_MAX_LENGTH} characters")
        if code in seen:
            problems.append(f"Duplicate code {code!r} (record {r.historical_code})")
        seen.add(code)
        if not r.name.strip():
            problems.append(f"Record {r.historical_code} has an empty name")
    if problems:
        raise SnapshotValidationError(problems)


def check_list_change(old_date: date, old: "list[SourceRecord]", new_date: date,
                      new: "list[SourceRecord]") -> None:
    old_count, new_count = len(municipalities(old)), len(municipalities(new))
    if abs(new_count - old_count) > MAX_LIST_CHANGE_RATIO * old_count:
        raise SnapshotValidationError([
            f"Municipality count changes from {old_count} on {old_date:%d.%m.%Y} to {new_count} on "
            f"{new_date:%d.%m.%Y}, more than {MAX_LIST_CHANGE_RATIO:.0%}"])


def check_series(snapshots: "dict[date, list[SourceRecord]]") -> None:
    """check_list_change over every consecutive pair, collecting all problems."""
    ordered, problems = sorted(snapshots), []
    for old_date, new_date in zip(ordered, ordered[1:]):
        try:
            check_list_change(old_date, snapshots[old_date], new_date, snapshots[new_date])
        except SnapshotValidationError as e:
            problems += e.problems
    if problems:
        raise SnapshotValidationError(problems)


def build_snapshot_entries(records: "list[SourceRecord]") -> "list[dict]":
    munis = municipalities(records)
    _validate(munis, lambda r: r.bfs_code)
    return [
        {
            "code": r.bfs_code,
            "name": _municipality_name(r),
            "annotations": [{"type": "CODE_HISTORY", "title": r.historical_code}, _ext_resource(r)],
        }
        for r in munis
    ]


def codes_missing_from(snapshots: "dict[date, list[SourceRecord]]",
                       mutations: "list[Mutation]") -> "dict[str, date]":
    """Codes created by a mutation that no snapshot shows, with the date they became valid."""
    seen = {r.historical_code for records in snapshots.values() for r in municipalities(records)}
    return {m.terminal_historical_code: m.mutation_date for m in mutations if m.terminal_historical_code not in seen}


def build_history_entries(snapshots: "dict[date, list[SourceRecord]]") -> "list[dict]":
    newest = {}
    for snapshot_date in sorted(snapshots):
        for r in municipalities(snapshots[snapshot_date]):
            newest[r.historical_code] = r
    records = [newest[code] for code in sorted(newest)]
    _validate(records, lambda r: r.historical_code)
    return [
        {
            "code": r.historical_code,
            "name": _municipality_name(r),
            "validFrom": to_i14y_datetime(r.valid_from) if r.valid_from else None,
            "validTo": to_i14y_datetime(r.valid_to) if r.valid_to else None,
            "annotations": [_ext_resource(r), {"type": CODE_BFS_ANNOTATION, "title": r.bfs_code}],
        }
        for r in records
    ]


def _concept_payload(identifier, version, name, description, valid_from, responsible_email, tenant) -> dict:
    payload = {
        "identifiers": [identifier],
        "version": version,
        "name": name,
        "description": description,
        "validFrom": to_i14y_datetime(valid_from),
        "validTo": None,
        "conceptType": "CodeList",
        "codeListEntryValueType": "String",
        "codeListEntryValueMaxLength": CODE_MAX_LENGTH,
        "publisher": {"identifier": ORGANIZATION_ID},
        "responsiblePerson": {"email": responsible_email},
    }
    if tenant:
        payload["tenant"] = {"identifier": tenant}
    return payload


def build_snapshot_payload(snapshot_date: date, responsible_email: str, tenant: Optional[str] = None) -> dict:
    d = snapshot_date.strftime("%d.%m.%Y")
    return _concept_payload(
        SNAPSHOT_IDENTIFIER,
        version_for(snapshot_date),
        {lang: text.format(d=d) for lang, text in SNAPSHOT_NAME.items()},
        SNAPSHOT_DESCRIPTION,
        snapshot_date,
        responsible_email,
        tenant,
    )


def build_history_payload(responsible_email: str, tenant: Optional[str] = None) -> dict:
    return _concept_payload(
        HISTORY_IDENTIFIER,
        HISTORY_VERSION,
        HISTORY_NAME,
        HISTORY_DESCRIPTION,
        CATCH_UP_START,
        responsible_email,
        tenant,
    )


def _zurich_day(text: Optional[str]) -> Optional[date]:
    """Compare validity by Zurich calendar day, so re-serialised timestamps never look like changes."""
    if not text:
        return None
    return parse_iso_datetime(text).astimezone(ZoneInfo(TIMEZONE)).date()


def normalise_entries(entries: "list[dict]") -> "list[tuple]":
    return sorted(
        (
            e["code"],
            e["name"].get("de"),
            e["name"].get("fr"),
            e["name"].get("it"),
            _zurich_day(e.get("validFrom")),
            _zurich_day(e.get("validTo")),
            tuple(sorted((a["type"], a.get("title") or "", a.get("uri") or "") for a in e.get("annotations", []))),
        )
        for e in entries
    )
