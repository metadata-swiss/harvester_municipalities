import logging
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

from mappings import municipality_list_key
from schedule import date_for_version, i14y_datetimes_equal, to_i14y_datetime, version_for
from source import SourceRecord

logger = logging.getLogger("harvester")


class StuckVersionError(Exception):
    def __init__(self, version: str, concept_id: str):
        super().__init__(
            f"Version {version} exists as concept {concept_id} but is not public; "
            "resolve it manually before continuing"
        )
        self.version = version
        self.concept_id = concept_id


class LockedGapError(Exception):
    def __init__(self, version: str, locked_concept_id: str, locked_version: str):
        super().__init__(
            f"Creating version {version} would leave locked version {locked_version} (concept "
            f"{locked_concept_id}) with a wrong validTo; resolve it manually before continuing"
        )
        self.version = version
        self.concept_id = locked_concept_id
        self.locked_version = locked_version


@dataclass(frozen=True)
class ReconcileAction:
    concept_id: str
    version: str
    valid_to: Optional[str]
    set_status: bool
    lock: bool


@dataclass(frozen=True)
class ReconcileProblem:
    concept_id: str
    version: str
    reason: str


def _is_public(concept: dict) -> bool:
    return concept.get("publicationLevel") == "Public"


def index_by_version(existing: "list[dict]") -> "dict[str, dict]":
    """One concept per version; a public duplicate wins over a non-public one, so listing order doesn't matter."""
    by_version = {}
    for c in existing:
        other = by_version.get(c["version"])
        if other is None:
            by_version[c["version"]] = c
            continue
        if _is_public(c) and not _is_public(other):
            by_version[c["version"]] = c
        logger.warning("Concepts %s and %s share version %s; using %s",
                       other["id"], c["id"], c["version"], by_version[c["version"]]["id"])
    return by_version


def mutation_dates(snapshots: "dict[date, list[SourceRecord]]") -> "list[date]":
    """The first date plus every date whose municipality list differs from the previous date's."""
    dates, previous = [], None
    for d in sorted(snapshots):
        key = municipality_list_key(snapshots[d])
        if previous is None or key != previous:
            dates.append(d)
        previous = key
    return dates


def plan_versions(dates: "list[date]", existing: "list[dict]") -> "tuple[list[date], list[date]]":
    by_version = index_by_version(existing)
    to_create, already_public = [], []
    for d in sorted(dates):
        found = by_version.get(version_for(d))
        if found is None:
            to_create.append(d)
        elif _is_public(found):
            already_public.append(d)
        else:
            raise StuckVersionError(version_for(d), found["id"])
    _refuse_gaps_behind_locked(to_create, existing)
    return to_create, already_public


def _refuse_gaps_behind_locked(to_create: "list[date]", existing: "list[dict]") -> None:
    """A new version shortens its predecessor's validity, which a locked predecessor can't take."""
    public = [(d, c) for d, c in _quarter_versioned(existing) if _is_public(c)]
    for d in to_create:
        earlier = [c for existing_date, c in public if existing_date < d]
        if earlier and earlier[-1].get("isLocked") is True:
            raise LockedGapError(version_for(d), earlier[-1]["id"], earlier[-1]["version"])


def _quarter_versioned(existing: "list[dict]") -> "list[tuple[date, dict]]":
    series = []
    for version, concept in index_by_version(existing).items():
        try:
            series.append((date_for_version(version), concept))
        except ValueError:
            continue
    return sorted(series, key=lambda item: item[0])


def reconcile_actions(
    existing: "list[dict]",
) -> "tuple[list[ReconcileAction], list[ReconcileProblem]]":
    """Older public versions end the day before their successor, are Superseded and get locked."""
    series = _quarter_versioned(existing)
    actions, problems = [], []
    for (_, concept), (next_date, successor) in zip(series, series[1:]):
        if not _is_public(concept):
            continue
        # A non-public successor is a stuck version; don't close across it.
        if not _is_public(successor):
            problems.append(ReconcileProblem(concept["id"], concept["version"],
                                             f"Not finalised: successor {successor['id']} (version "
                                             f"{successor['version']}) is not public"))
            continue
        # I14Y's validTo is the last valid day: its own date picker stores that day's local midnight.
        expected_valid_to = to_i14y_datetime(next_date - timedelta(days=1))
        valid_to_ok = i14y_datetimes_equal(concept.get("validTo"), expected_valid_to)
        status_ok = concept.get("registrationStatus") == "Superseded"
        if concept.get("isLocked") is True:
            if not (valid_to_ok and status_ok):
                wrong = []
                if not valid_to_ok:
                    wrong.append(f"validTo is {concept.get('validTo')}, expected {expected_valid_to}")
                if not status_ok:
                    wrong.append(f"status is {concept.get('registrationStatus')}, expected Superseded")
                problems.append(ReconcileProblem(concept["id"], concept["version"],
                                                 "Locked but " + "; ".join(wrong)))
            continue
        actions.append(ReconcileAction(concept["id"], concept["version"],
                                       None if valid_to_ok else expected_valid_to, not status_ok, True))
    return actions, problems
