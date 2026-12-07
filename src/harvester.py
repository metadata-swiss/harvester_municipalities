import json
import logging
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from common import CommonI14YAPI, apply_local_debug_settings
from config import (
    CATCH_UP_START,
    HISTORY_IDENTIFIER,
    HISTORY_VERSION,
    I14Y_USER_AGENT,
    LOG_FILE,
    ORGANIZATION_ID,
    OUTPUT_DIR,
    PUBLISH_LEVEL,
    PUBLISH_REGISTRATION_STATUS,
    SNAPSHOT_IDENTIFIER,
    SUPERSEDED_STATUS,
)
from mappings import (
    SnapshotValidationError,
    build_history_entries,
    build_history_payload,
    build_snapshot_entries,
    build_snapshot_payload,
    check_list_change,
    check_series,
    codes_missing_from,
    normalise_entries,
)
from schedule import parse_snapshot_date, snapshot_dates, today_local, version_for
from series import (
    LockedGapError,
    ReconcileAction,
    StuckVersionError,
    _is_public,
    index_by_version,
    mutation_dates,
    plan_versions,
    reconcile_actions,
)
from source import Mutation, SourceRecord, fetch_mutations, fetch_snapshots

logger = logging.getLogger("harvester")

UNSET_EMAIL = "unset@example.invalid"

HISTORY_REBUILD_ATTEMPTS = 3
HISTORY_REBUILD_RETRY_SECONDS = 30


def _is_client_rejection(e: Exception) -> bool:
    """A 4xx answer means the server refused the request, so nothing was created."""
    return isinstance(e, requests.HTTPError) and e.response is not None and 400 <= e.response.status_code < 500


class HistoryRebuildError(RuntimeError):
    """The public historical concept may be left with only part of its entries."""


@dataclass
class RunResult:
    created: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    no_mutations: list = field(default_factory=list)
    dry_run: list = field(default_factory=list)
    reconcile_failures: list = field(default_factory=list)
    history: str = ""  # created, rebuilt, unchanged, failed; in a dry run would create or would rebuild


def _listing_entry(concept_id: str, version: str) -> dict:
    """What the listing would show for a version this run just published."""
    return {"id": concept_id, "version": version, "publicationLevel": PUBLISH_LEVEL,
            "registrationStatus": PUBLISH_REGISTRATION_STATUS, "isLocked": False, "validTo": None}


class Harvester:
    def __init__(
        self,
        client: CommonI14YAPI,
        source_session: requests.Session,
        responsible_email: str,
        dry_run: bool,
        output_dir: str = OUTPUT_DIR,
        tenant: Optional[str] = None,
    ):
        self.client = client
        self.source_session = source_session
        self.responsible_email = responsible_email
        self.dry_run = dry_run
        self.output_dir = output_dir
        self.tenant = tenant

    def run(self, until: Optional[date] = None) -> RunResult:
        existing = list(self.client.list_concepts(SNAPSHOT_IDENTIFIER, ORGANIZATION_ID))
        # Fetch everything before the first write, so a source error leaves I14Y untouched.
        snapshots = fetch_snapshots(self.source_session, snapshot_dates(CATCH_UP_START, today_local()))
        history_snapshots, mutations = self._fetch_between_quarters(snapshots)
        result = RunResult()
        sync_history = True
        try:
            try:
                self._publish_snapshots(snapshots, existing, until, result)
            except Exception as e:
                # Suspect source data must not feed the historical concept either.
                sync_history = not isinstance(e, SnapshotValidationError)
                # Finalise the versions already published; the original error must still win.
                try:
                    self._reconcile(existing, result)
                except Exception:
                    logger.error("Reconcile after aborted run failed", exc_info=True)
                raise
            self._reconcile(existing, result)
        finally:
            if sync_history:
                self._sync_history(history_snapshots, mutations, result)
            _log_summary(result)
        return result

    def _publish_snapshots(self, snapshots: "dict[date, list[SourceRecord]]", existing: "list[dict]",
                           until: Optional[date], result: RunResult) -> None:
        in_range = [d for d in sorted(snapshots) if until is None or d <= until]
        dates = [d for d in mutation_dates(snapshots) if d in in_range]
        result.no_mutations = [version_for(d) for d in in_range if d not in dates]
        to_create, public = plan_versions(dates, existing)
        result.skipped = [version_for(d) for d in public]
        logger.info("To create: %s; already public: %s; no mutations: %s",
                    [version_for(d) for d in to_create], result.skipped, result.no_mutations)
        entries = self._validate_all(snapshots, to_create)
        for d in to_create:
            self._harvest_one(d, entries[d], existing, result)

    def _fetch_between_quarters(self, snapshots: "dict[date, list[SourceRecord]]") \
            -> "tuple[dict[date, list[SourceRecord]], list[Mutation]]":
        """Add the snapshots that show the codes valid only between two quarters, for the history."""
        mutations = fetch_mutations(self.source_session, CATCH_UP_START, max(snapshots))
        # A code's mutation date is its first valid day, so that day's snapshot shows it.
        extra_dates = sorted(set(codes_missing_from(snapshots, mutations).values()))
        if not extra_dates:
            return snapshots, mutations
        logger.info("Fetching snapshots between quarters for the history: %s",
                    [d.strftime("%d.%m.%Y") for d in extra_dates])
        return {**snapshots, **fetch_snapshots(self.source_session, extra_dates)}, mutations

    def _sync_history(self, snapshots: "dict[date, list[SourceRecord]]", mutations: "list[Mutation]",
                      result: RunResult) -> None:
        """Never raises: a failure is recorded so the snapshot outcome and its exception stay visible."""
        concept_id = None
        try:
            check_series(snapshots)
        except SnapshotValidationError as e:
            # _validate_all only checks the quarters being created; the history is built from all of them.
            self._history_failed(result, HISTORY_IDENTIFIER, f"not synced, source is implausible: {e}")
            return
        missing = codes_missing_from(snapshots, mutations)
        if missing:
            self._history_failed(result, HISTORY_IDENTIFIER, "not synced, no source snapshot shows the codes "
                                                             f"{sorted(missing)} that mutations created")
            return
        try:
            wanted = build_history_entries(snapshots)
            payload = build_history_payload(self.responsible_email, self.tenant)
            listing = self.client.list_concepts(HISTORY_IDENTIFIER, ORGANIZATION_ID)
            found = index_by_version(listing).get(HISTORY_VERSION)
            if found is None:
                known_ids = {c["id"] for c in listing}
                result.history = self._create_history(payload, wanted, known_ids)
                return
            concept_id = found["id"]
            if not _is_public(found):
                self._history_failed(result, concept_id, "is not public; clean it up manually in I14Y")
                return
            if self._history_matches(concept_id, wanted):
                result.history = "unchanged"
                self._write_history_dry_run(payload, wanted, "unchanged")
            elif found.get("isLocked"):
                self._history_failed(result, concept_id, "is locked and differs from the source; repair it manually")
            else:
                self._write_history_dry_run(payload, wanted, "rebuild")
                try:
                    result.history = self._rebuild_history(concept_id, wanted)
                except HistoryRebuildError as e:
                    self._history_failed(result, concept_id, str(e))
                    return
                if not self.dry_run and not self._history_matches(concept_id, wanted):
                    self._history_failed(result, concept_id, "still differs from the source after a rebuild; "
                                                             "check its entries in I14Y")
        except Exception:
            logger.error("Historical concept %s sync failed", concept_id or HISTORY_IDENTIFIER, exc_info=True)
            result.history = "failed"
            result.reconcile_failures.append(f"history {concept_id or HISTORY_IDENTIFIER}")

    def _history_matches(self, concept_id: str, wanted: "list[dict]") -> bool:
        return normalise_entries(self.client.export_codelist_entries(concept_id)) == normalise_entries(wanted)

    @staticmethod
    def _history_failed(result: RunResult, concept_id: str, reason: str) -> None:
        logger.error("Historical concept %s %s", concept_id, reason)
        result.history = "failed"
        result.reconcile_failures.append(f"history {concept_id}: {reason}")

    def _write_history_dry_run(self, payload: dict, entries: "list[dict]", action: str) -> None:
        if self.dry_run:
            self._write_json(f"{HISTORY_IDENTIFIER}.json", {"concept": payload, "entries": entries, "action": action})

    def _create_history(self, payload: dict, entries: "list[dict]", known_ids: "set[str]") -> str:
        if self.dry_run:
            self._write_history_dry_run(payload, entries, "create")
            return "would create"
        self._create_published(HISTORY_IDENTIFIER, HISTORY_VERSION, payload, entries, known_ids)
        return "created"

    def _rebuild_history(self, concept_id: str, entries: "list[dict]") -> str:
        if self.dry_run:
            return "would rebuild"
        # Not atomic and the concept is public, so retry now rather than leave it truncated until next quarter.
        for attempt in range(1, HISTORY_REBUILD_ATTEMPTS + 1):
            try:
                self.client.delete_codelist_entries(concept_id)
                self.client.add_codelist_entries(concept_id, entries)
            except Exception:
                logger.warning("Rebuild of historical concept %s failed (attempt %d of %d)", concept_id, attempt,
                               HISTORY_REBUILD_ATTEMPTS, exc_info=True)
                if attempt < HISTORY_REBUILD_ATTEMPTS:
                    time.sleep(HISTORY_REBUILD_RETRY_SECONDS)
                continue
            logger.info("Rebuilt entries of historical concept %s", concept_id)
            return "rebuilt"
        raise HistoryRebuildError(f"rebuild failed {HISTORY_REBUILD_ATTEMPTS} times and its public entries may be "
                                  "incomplete; re-run the workflow manually now")

    def _reconcile(self, existing: "list[dict]", result: RunResult) -> None:
        # Failures are collected so one bad concept neither stops publishing nor the other fixes;
        # the next run retries them.
        actions, problems = reconcile_actions(existing)
        for problem in problems:
            logger.error("Reconcile: concept %s (version %s): %s", problem.concept_id, problem.version,
                         problem.reason)
            result.reconcile_failures.append(f"{problem.concept_id} ({problem.version}): {problem.reason}")
        if self.dry_run:
            for action in actions:
                logger.info("Dry run: would finalise %s", action)
            self._write_json("reconcile.json", {"actions": [asdict(a) for a in actions],
                                                "problems": [asdict(p) for p in problems]})
            return
        for action in actions:
            logger.info("Finalising %s", action)
            self._attempt(result, "finalise", action.concept_id, action.version, lambda: self._apply(action))

    def _apply(self, action: ReconcileAction) -> None:
        if action.valid_to:
            self.client.set_valid_to(action.concept_id, action.valid_to)
        if action.set_status:
            self.client.set_registration_status(action.concept_id, SUPERSEDED_STATUS)
        if action.lock:
            self.client.set_locked(action.concept_id, True)

    def _attempt(self, result: RunResult, what: str, concept_id: str, version: str, action) -> None:
        try:
            action()
        except Exception as e:
            logger.error("Reconcile failed to %s concept %s (version %s): %s", what, concept_id, version, e)
            result.reconcile_failures.append(f"{what} {concept_id} ({version})")

    @staticmethod
    def _validate_all(snapshots: "dict[date, list[SourceRecord]]", to_create: "list[date]") -> "dict[date, list[dict]]":
        """Validate every version before the first write, so a bad snapshot leaves I14Y untouched."""
        ordered, entries = sorted(snapshots), {}
        for d in to_create:
            try:
                entries[d] = build_snapshot_entries(snapshots[d])
                previous = ordered.index(d) - 1
                if previous >= 0:
                    check_list_change(ordered[previous], snapshots[ordered[previous]], d, snapshots[d])
            except SnapshotValidationError as e:
                for problem in e.problems:
                    logger.error("Snapshot %s invalid: %s", version_for(d), problem)
                raise
        return entries

    def _harvest_one(self, d: date, entries: "list[dict]", existing: "list[dict]", result: RunResult) -> None:
        version = version_for(d)
        payload = build_snapshot_payload(d, self.responsible_email, self.tenant)

        if self.dry_run:
            self._write_json(f"{version}.json", {"concept": payload, "entries": entries})
            existing.append(_listing_entry(f"dry-run-{version}", version))
            result.dry_run.append(version)
            return

        concept_id = self._create_published(SNAPSHOT_IDENTIFIER, version, payload, entries,
                                            {c["id"] for c in existing})
        existing.append(_listing_entry(concept_id, version))
        result.created.append(version)

    def _create_published(self, identifier: str, version: str, payload: dict, entries: "list[dict]",
                          known_ids: "set[str]") -> str:
        """Create a concept and publish it; a concept that cannot be published is deleted again."""
        try:
            concept_id = self.client.create_concept(payload)
        except Exception as e:
            if not _is_client_rejection(e):
                # The server may have created the concept before the call failed.
                logger.error("Creating version %s failed; looking for an orphan concept", version, exc_info=True)
                self._discard_orphans(identifier, version, known_ids)
            raise
        try:
            self.client.add_codelist_entries(concept_id, entries)
            self.client.set_registration_status(concept_id, PUBLISH_REGISTRATION_STATUS)
            self._set_publication_level_with_retry(concept_id)
        except Exception:
            logger.error("Version %s failed after creating concept %s", version, concept_id, exc_info=True)
            self._discard_unpublished(concept_id, version)
            raise
        logger.info("Published %s as concept %s", version, concept_id)
        return concept_id

    def _set_publication_level_with_retry(self, concept_id: str) -> None:
        # The concept is already Recorded here, which may make it undeletable, so retry before giving up.
        try:
            self.client.set_publication_level(concept_id, PUBLISH_LEVEL)
        except Exception:
            logger.warning("Setting publication level of %s failed; retrying once", concept_id, exc_info=True)
            self.client.set_publication_level(concept_id, PUBLISH_LEVEL)

    def _discard_orphans(self, identifier: str, version: str, known_ids: "set[str]") -> None:
        try:
            orphans = [c for c in self.client.list_concepts(identifier, ORGANIZATION_ID)
                       if c.get("version") == version and c["id"] not in known_ids]
        except Exception:
            logger.error("Could not look for an orphan concept of version %s; check I14Y manually", version,
                         exc_info=True)
            return
        if not orphans:
            logger.error("No orphan concept found for version %s; check I14Y manually", version)
        for c in orphans:
            self._discard_unpublished(c["id"], version)

    def _discard_unpublished(self, concept_id: str, version: str) -> None:
        # A leftover non-public concept would make every later run abort with StuckVersionError.
        try:
            # A failed call may still have been applied, so the concept may be public after all.
            if _is_public(self.client.get_concept(concept_id)):
                logger.error("Concept %s (%s) is public despite the failure; kept", concept_id, version)
                return
        except Exception:
            logger.error("Could not check concept %s (%s) before deleting it; check it manually in I14Y",
                         concept_id, version, exc_info=True)
            return
        try:
            self.client.delete_concept(concept_id)
            logger.info("Deleted unpublished concept %s (%s)", concept_id, version)
        except Exception:
            logger.error("Could not delete unpublished concept %s (%s); delete it manually in I14Y",
                         concept_id, version, exc_info=True)

    def _write_json(self, name: str, data: dict) -> None:
        os.makedirs(self.output_dir, exist_ok=True)
        path = os.path.join(self.output_dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.info("Dry run: wrote %s", path)


def _log_summary(result: RunResult) -> None:
    logger.info(
        "Summary: created=%s skipped=%s no_mutations=%s dry_run=%s history=%s",
        result.created, result.skipped, result.no_mutations, result.dry_run, result.history,
    )
    if result.reconcile_failures:
        logger.error("Reconcile failures: %s", result.reconcile_failures)


def _setup_logging() -> None:
    logger.setLevel(logging.INFO)
    for old in list(logger.handlers):
        old.close()
        logger.removeHandler(old)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    for handler in (logging.StreamHandler(sys.stdout), logging.FileHandler(LOG_FILE, encoding="utf-8")):
        handler.setFormatter(fmt)
        logger.addHandler(handler)


def build_source_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(total=4, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504), allowed_methods=["GET"])
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = I14Y_USER_AGENT
    apply_local_debug_settings(session)
    return session


def main() -> int:
    _setup_logging()
    dry_run = os.environ.get("DRY_RUN", "false").lower() == "true"

    until_text = os.environ.get("UNTIL_DATE", "").strip()
    try:
        until = parse_snapshot_date(until_text) if until_text else None
    except ValueError as e:
        logger.error("%s", e)
        return 1
    if until is not None and until < CATCH_UP_START:
        logger.error("Until date %s is before the catch-up start %s", until_text, CATCH_UP_START)
        return 1

    email = os.environ.get("I14Y_RESPONSIBLE_EMAIL", "").strip()
    if not email:
        if not dry_run:
            logger.error("I14Y_RESPONSIBLE_EMAIL is required for live runs")
            return 1
        logger.warning("I14Y_RESPONSIBLE_EMAIL is not set; using %s in payloads", UNSET_EMAIL)
        email = UNSET_EMAIL

    # DEV's API already requires a tenant on concepts; ABN and PROD reject unknown fields until they catch up.
    tenant = ORGANIZATION_ID if os.environ.get("I14Y_SEND_TENANT", "false").lower() == "true" else None

    try:
        client = CommonI14YAPI(
            {
                "client_key": os.environ["CLIENT_KEY"],
                "client_secret": os.environ["CLIENT_SECRET"],
                "api_get_token_url": os.environ["GET_TOKEN_URL"],
                "api_base_url": os.environ["API_BASE_URL"],
                "organization_id": ORGANIZATION_ID,
            }
        )
        result = Harvester(client, build_source_session(), email, dry_run, tenant=tenant).run(until)
    except (StuckVersionError, LockedGapError, SnapshotValidationError) as e:
        logger.error("Run aborted: %s", e)
        return 1
    except requests.RequestException as e:
        logger.error("HTTP error: %s", e)
        return 1
    except Exception:
        logger.error("Unexpected error", exc_info=True)
        return 1

    return 1 if result.reconcile_failures else 0


if __name__ == "__main__":
    sys.exit(main())
