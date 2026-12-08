import json
import logging
from datetime import date
from unittest.mock import Mock

import pytest
import requests

import harvester
from config import CATCH_UP_START
from common import ConceptIdMissingError
from harvester import Harvester
from mappings import SnapshotValidationError, build_history_entries
from schedule import to_i14y_datetime
from series import LockedGapError, StuckVersionError
from source import Mutation, SourceRecord

JAN, APR, JUL, OCT = date(2000, 1, 1), date(2000, 4, 1), date(2000, 7, 1), date(2000, 10, 1)
JAN_END = to_i14y_datetime(date(2000, 6, 30))


def rec(hist, bfs, name, level=3):
    return SourceRecord(hist, bfs, level, None, name, "", date(1848, 9, 12), None)


A = [rec("1", "1", "Zürich", level=1), rec("11742", "2", "Affoltern am Albis")]
B = [rec("1", "1", "Zürich", level=1), rec("11742", "2", "Affoltern a.A.")]


def concept(version, level="Public", id=None, status="Recorded", locked=False, valid_to=None):
    return {"id": id or f"id-{version}", "version": version, "publicationLevel": level,
            "registrationStatus": status, "isLocked": locked, "validTo": valid_to}


class FakeClient:
    def __init__(self, existing=()):
        self.existing = list(existing)
        self.history_existing = []
        self.exports = {}
        self.frozen_exports = False
        self.history_failure = None
        self.calls = []
        self.valid_to_failures = set()
        self.add_entries_failure = None
        self.delete_failure = False
        self.orphan_on_create = False
        self.create_error = None
        self.publication_level_failures = 0
        self.publication_level_applied_despite_failure = False
        self.levels = {}
        self.get_concept_failure = False

    def list_concepts(self, identifier, publisher, page_size=100):
        self.calls.append(("list_concepts", identifier, publisher))
        return self.history_existing if identifier == "DV_GDE_HIST" else self.existing

    def create_concept(self, payload):
        self.calls.append(("create_concept", payload["version"]))
        if self.orphan_on_create:
            self.existing.append({"id": f"orphan-{payload['version']}", "version": payload["version"],
                                  "publicationLevel": "Private"})
            raise self.create_error or ConceptIdMissingError("no id in response")
        return f"new-{payload['version']}"

    def delete_concept(self, concept_id):
        self.calls.append(("delete_concept", concept_id))
        if self.delete_failure:
            raise RuntimeError("delete failed")

    def add_codelist_entries(self, concept_id, entries, batch_size=500):
        self.calls.append(("add_codelist_entries", concept_id, len(entries)))
        if self.history_failure == "add" and concept_id in ("hist", "new-1.0.0"):
            raise RuntimeError("entries failed")
        if concept_id == self.add_entries_failure:
            raise RuntimeError("entries failed")
        if not self.frozen_exports:
            self.exports[concept_id] = self.exports.get(concept_id, []) + list(entries)

    def export_codelist_entries(self, concept_id):
        self.calls.append(("export_codelist_entries", concept_id))
        if self.history_failure == "export":
            raise RuntimeError("export failed")
        return self.exports.get(concept_id, [])

    def delete_codelist_entries(self, concept_id):
        self.calls.append(("delete_codelist_entries", concept_id))
        if not self.frozen_exports:
            self.exports[concept_id] = []

    def set_registration_status(self, concept_id, status):
        self.calls.append(("set_registration_status", concept_id, status))

    def set_publication_level(self, concept_id, level):
        self.calls.append(("set_publication_level", concept_id, level))
        if not self.publication_level_failures or self.publication_level_applied_despite_failure:
            self.levels[concept_id] = level
        if self.publication_level_failures:
            self.publication_level_failures -= 1
            raise RuntimeError("500 from publication level")

    def get_concept(self, concept_id):
        self.calls.append(("get_concept", concept_id))
        if self.get_concept_failure:
            raise RuntimeError("read failed")
        return {"id": concept_id, "publicationLevel": self.levels.get(concept_id, "Private")}

    def set_locked(self, concept_id, locked):
        self.calls.append(("set_locked", concept_id, locked))

    def set_valid_to(self, concept_id, valid_to):
        self.calls.append(("set_valid_to", concept_id, valid_to))
        if concept_id in self.valid_to_failures:
            raise RuntimeError("403 forbidden")


@pytest.fixture(autouse=True)
def frozen_today(monkeypatch):
    monkeypatch.setattr(harvester, "today_local", lambda: date(2000, 10, 15))


class Mutations(list):
    fetch: Mock


@pytest.fixture(autouse=True)
def source_mutations(monkeypatch):
    """The source mutations; tests append to the list."""
    mutations = Mutations()
    fetch = Mock(side_effect=lambda session, start, end: mutations)
    monkeypatch.setattr(harvester, "fetch_mutations", fetch)
    mutations.fetch = fetch
    return mutations


@pytest.fixture
def patched_fetch(monkeypatch):
    """Snapshots A, A, B, B for the four quarters of 2000; tests may replace entries."""
    snapshots = {JAN: A, APR: A, JUL: B, OCT: B}
    monkeypatch.setattr(harvester, "fetch_snapshots", lambda session, dates: {d: snapshots[d] for d in dates})
    return snapshots


def make(client, tmp_path, dry_run=False):
    return Harvester(client, None, "a@b.ch", dry_run, output_dir=str(tmp_path))


def calls_of(client, name):
    return [c for c in client.calls if c[0] == name]


def is_history_call(call):
    return any(part in str(call) for part in ("DV_GDE_HIST", "1.0.0"))


def finalise_calls(client, concept_id):
    return [c for c in client.calls
            if c[1] == concept_id and c[0] in ("set_valid_to", "set_registration_status", "set_locked")]


def test_creates_only_mutation_quarters_without_lock(patched_fetch, tmp_path):
    client = FakeClient()
    result = make(client, tmp_path).run()
    assert result.created == ["2000.1.0", "2000.3.0"] and result.no_mutations == ["2000.2.0", "2000.4.0"]
    assert ("set_locked", "new-2000.3.0", True) not in client.calls
    assert finalise_calls(client, "new-2000.1.0") == [
        ("set_registration_status", "new-2000.1.0", "Recorded"),
        ("set_valid_to", "new-2000.1.0", JAN_END),
        ("set_registration_status", "new-2000.1.0", "Superseded"),
        ("set_locked", "new-2000.1.0", True),
    ]
    assert result.reconcile_failures == []


def test_publishes_each_version_in_order(patched_fetch, tmp_path):
    client = FakeClient()
    make(client, tmp_path).run(until=APR)

    cid = "new-2000.1.0"
    assert [c for c in client.calls if not is_history_call(c)] == [
        ("list_concepts", "DV_GDE_SNAP", "CH1"),
        ("create_concept", "2000.1.0"),
        ("add_codelist_entries", cid, 1),
        ("set_registration_status", cid, "Recorded"),
        ("set_publication_level", cid, "Public"),
    ]


def test_until_date_limits_creation(patched_fetch, tmp_path):
    result = make(FakeClient(), tmp_path).run(until=APR)
    assert result.created == ["2000.1.0"] and result.no_mutations == ["2000.2.0"]


def test_already_public_versions_are_skipped(patched_fetch, tmp_path):
    client = FakeClient([concept("2000.1.0", id="jan")])
    result = make(client, tmp_path).run()
    assert result.skipped == ["2000.1.0"] and result.created == ["2000.3.0"]
    assert finalise_calls(client, "jan") == [
        ("set_valid_to", "jan", JAN_END), ("set_registration_status", "jan", "Superseded"),
        ("set_locked", "jan", True)]


def test_source_failure_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(harvester, "fetch_snapshots", Mock(side_effect=requests.HTTPError("down")))
    client = FakeClient([concept("2000.1.0"), concept("2000.3.0")])
    with pytest.raises(requests.HTTPError):
        make(client, tmp_path).run()
    assert [c[0] for c in client.calls] == ["list_concepts"]


def test_fetches_every_quarter_from_catch_up_start(monkeypatch, tmp_path):
    fetch = Mock(return_value={JAN: A})
    monkeypatch.setattr(harvester, "fetch_snapshots", fetch)
    make(FakeClient(), tmp_path).run()
    assert fetch.call_args.args[1] == [JAN, APR, JUL, OCT]
    assert fetch.call_count == 1


def test_locked_wrong_version_is_reported_not_written(patched_fetch, tmp_path, caplog):
    jan = concept("2000.1.0", id="jan", status="Superseded", locked=True,
                  valid_to=to_i14y_datetime(date(2000, 3, 31)))
    client = FakeClient([jan, concept("2000.3.0", id="jul")])
    with caplog.at_level(logging.ERROR, logger="harvester"):
        result = make(client, tmp_path).run()
    assert len(result.reconcile_failures) == 1 and "jan" in result.reconcile_failures[0]
    assert not calls_of(client, "set_valid_to") and not calls_of(client, "set_locked")
    assert "Locked but validTo" in caplog.text


def test_failed_reconcile_step_skips_the_rest_of_that_action_only(patched_fetch, tmp_path):
    patched_fetch[OCT] = A
    client = FakeClient([concept("2000.1.0", id="jan"), concept("2000.3.0", id="jul")])
    client.valid_to_failures = {"jan"}
    result = make(client, tmp_path).run()
    assert finalise_calls(client, "jan") == [("set_valid_to", "jan", JAN_END)]
    assert finalise_calls(client, "jul")[-1] == ("set_locked", "jul", True)
    assert len(result.reconcile_failures) == 1 and "jan" in result.reconcile_failures[0]


def test_dry_run_writes_versions_and_reconcile_plan(patched_fetch, tmp_path):
    client = FakeClient()
    result = make(client, tmp_path, dry_run=True).run()
    assert {"2000.1.0.json", "2000.3.0.json", "reconcile.json"} <= {p.name for p in tmp_path.iterdir()}
    assert all(c[0] in ("list_concepts", "export_codelist_entries") for c in client.calls)
    assert result.dry_run == ["2000.1.0", "2000.3.0"] and result.created == []

    data = json.loads((tmp_path / "2000.1.0.json").read_text())
    assert set(data) == {"concept", "entries"} and data["concept"]["version"] == "2000.1.0"
    plan = json.loads((tmp_path / "reconcile.json").read_text())
    assert plan == {"actions": [{"concept_id": "dry-run-2000.1.0", "version": "2000.1.0", "valid_to": JAN_END,
                                 "set_status": True, "lock": True}], "problems": []}


def test_validation_error_writes_nothing(patched_fetch, tmp_path):
    patched_fetch[JUL] = [rec("11742", "2", "A"), rec("11743", "2", "B")]
    client = FakeClient()
    with pytest.raises(SnapshotValidationError):
        make(client, tmp_path).run()
    assert [c[0] for c in client.calls] == ["list_concepts"]


def test_publish_failure_still_reconciles_earlier_versions(patched_fetch, tmp_path):
    client = FakeClient([concept("2000.1.0", id="jan")])
    patched_fetch[OCT] = A
    client.add_entries_failure = "new-2000.4.0"
    with pytest.raises(RuntimeError, match="entries failed"):
        make(client, tmp_path).run()
    assert ("delete_concept", "new-2000.4.0") in client.calls
    assert finalise_calls(client, "jan") == [
        ("set_valid_to", "jan", JAN_END), ("set_registration_status", "jan", "Superseded"),
        ("set_locked", "jan", True)]
    assert ("set_locked", "new-2000.3.0", True) not in client.calls


def test_reconcile_failure_on_abort_does_not_mask_original_error(patched_fetch, tmp_path):
    client = FakeClient([concept("2000.1.0", id="jan")])
    client.add_entries_failure = "new-2000.3.0"
    client.valid_to_failures = {"jan"}
    with pytest.raises(RuntimeError, match="entries failed"):
        make(client, tmp_path).run()


def test_failed_publish_deletes_half_created_concept(patched_fetch, tmp_path):
    client = FakeClient()
    client.add_entries_failure = "new-2000.1.0"
    with pytest.raises(RuntimeError, match="entries failed"):
        make(client, tmp_path).run()
    assert ("delete_concept", "new-2000.1.0") in client.calls
    assert not [c for c in calls_of(client, "set_publication_level") if not is_history_call(c)]


def test_failed_cleanup_does_not_mask_publish_error(patched_fetch, tmp_path, caplog):
    client = FakeClient()
    client.add_entries_failure = "new-2000.1.0"
    client.delete_failure = True
    with pytest.raises(RuntimeError, match="entries failed"):
        make(client, tmp_path).run()
    assert "new-2000.1.0" in caplog.text


def test_unusable_create_response_deletes_the_orphan_concept(patched_fetch, tmp_path):
    client = FakeClient([concept("1999.4.0", id="old")])
    client.orphan_on_create = True
    with pytest.raises(ConceptIdMissingError):
        make(client, tmp_path).run()
    assert ("delete_concept", "orphan-2000.1.0") in client.calls
    assert ("delete_concept", "old") not in client.calls


def _http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(f"{status}", response=response)


@pytest.mark.parametrize("error", [requests.ReadTimeout("timed out"), requests.ConnectionError("reset"),
                                   _http_error(503)])
def test_ambiguous_create_failure_deletes_the_orphan_concept(patched_fetch, tmp_path, error):
    client = FakeClient([concept("1999.4.0", id="old")])
    client.orphan_on_create = True
    client.create_error = error
    with pytest.raises(type(error)):
        make(client, tmp_path).run()
    assert ("delete_concept", "orphan-2000.1.0") in client.calls
    assert ("delete_concept", "old") not in client.calls


def test_rejected_create_leaves_nothing_to_clean_up(patched_fetch, tmp_path):
    client = FakeClient()
    client.orphan_on_create = True
    client.create_error = _http_error(400)
    with pytest.raises(requests.HTTPError):
        make(client, tmp_path).run()
    assert not calls_of(client, "delete_concept")


def test_transient_publication_level_failure_is_retried(patched_fetch, tmp_path):
    client = FakeClient()
    client.publication_level_failures = 1
    result = make(client, tmp_path).run(until=APR)
    assert result.created == ["2000.1.0"]
    assert not calls_of(client, "delete_concept")


def test_persistent_publication_level_failure_deletes_the_concept(patched_fetch, tmp_path):
    client = FakeClient()
    client.publication_level_failures = 2
    with pytest.raises(RuntimeError, match="publication level"):
        make(client, tmp_path).run()
    assert ("delete_concept", "new-2000.1.0") in client.calls


def test_publication_level_applied_despite_failures_keeps_the_concept(patched_fetch, tmp_path, caplog):
    client = FakeClient()
    client.publication_level_failures = 2
    client.publication_level_applied_despite_failure = True
    with pytest.raises(RuntimeError, match="publication level"):
        make(client, tmp_path).run()
    assert ("delete_concept", "new-2000.1.0") not in client.calls
    assert "new-2000.1.0" in caplog.text and "is public" in caplog.text


def test_unreadable_concept_is_not_deleted(patched_fetch, tmp_path, caplog):
    client = FakeClient()
    client.publication_level_failures = 2
    client.get_concept_failure = True
    with pytest.raises(RuntimeError, match="publication level"):
        make(client, tmp_path).run()
    assert not calls_of(client, "delete_concept")
    assert "new-2000.1.0" in caplog.text and "manually" in caplog.text


def hist_client(patched_fetch, **kw):
    """A client whose historical concept `hist` exists with the given state."""
    client = FakeClient()
    client.history_existing = [concept("1.0.0", id="hist", **kw)]
    return client


def wanted(patched_fetch):
    return build_history_entries(patched_fetch)


def hist_writes(client, concept_id="hist"):
    return [c[0] for c in client.calls
            if c[1:2] == (concept_id,) and c[0] in ("delete_codelist_entries", "add_codelist_entries")]


def test_history_created_when_missing_and_not_locked(patched_fetch, tmp_path):
    client = FakeClient()
    result = make(client, tmp_path).run()
    assert result.history == "created"
    hist_id = "new-1.0.0"
    assert ("set_registration_status", hist_id, "Recorded") in client.calls
    assert ("set_publication_level", hist_id, "Public") in client.calls
    assert not [c for c in client.calls if c[0] == "set_locked" and c[1] == hist_id]
    assert ("add_codelist_entries", hist_id, 1) in client.calls


def test_history_payload_carries_tenant(patched_fetch, tmp_path):
    client = FakeClient()
    payloads = []
    create = client.create_concept
    client.create_concept = lambda payload: payloads.append(payload) or create(payload)
    Harvester(client, None, "a@b.ch", False, output_dir=str(tmp_path), tenant="CH1").run()
    hist = [p for p in payloads if p["version"] == "1.0.0"]
    assert [p["tenant"] for p in hist] == [{"identifier": "CH1"}]


def test_history_unchanged_makes_no_writes(patched_fetch, tmp_path):
    client = hist_client(patched_fetch)
    client.exports["hist"] = wanted(patched_fetch)
    assert make(client, tmp_path).run().history == "unchanged"
    assert hist_writes(client) == []


def test_history_rebuilt_when_different(patched_fetch, tmp_path):
    client = hist_client(patched_fetch)
    client.exports["hist"] = wanted(patched_fetch)[:-1]
    result = make(client, tmp_path).run()
    assert result.history == "rebuilt"
    assert hist_writes(client) == ["delete_codelist_entries", "add_codelist_entries"]
    assert not [c for c in client.calls if c[0] == "set_locked" and c[1] == "hist"]


def test_history_still_different_after_rebuild_is_reported(patched_fetch, tmp_path, caplog):
    client = hist_client(patched_fetch)
    client.frozen_exports = True
    with caplog.at_level(logging.ERROR, logger="harvester"):
        result = make(client, tmp_path).run()
    assert hist_writes(client) == ["delete_codelist_entries", "add_codelist_entries"]
    assert result.history == "failed"
    assert len(result.reconcile_failures) == 1 and result.reconcile_failures[0].startswith("history hist")
    assert "hist" in caplog.text and "after" in caplog.text


@pytest.fixture
def no_retry_wait(monkeypatch):
    sleeps = []
    monkeypatch.setattr(harvester.time, "sleep", sleeps.append)
    return sleeps


def test_history_rebuild_failing_every_attempt_asks_for_a_manual_rerun(patched_fetch, tmp_path, caplog,
                                                                        no_retry_wait):
    client = hist_client(patched_fetch)
    client.history_failure = "add"
    result = make(client, tmp_path).run()
    attempts = harvester.HISTORY_REBUILD_ATTEMPTS
    assert hist_writes(client) == ["delete_codelist_entries", "add_codelist_entries"] * attempts
    assert no_retry_wait == [harvester.HISTORY_REBUILD_RETRY_SECONDS] * (attempts - 1)
    assert result.history == "failed" and len(result.reconcile_failures) == 1
    assert result.reconcile_failures[0].startswith("history hist") and "re-run" in result.reconcile_failures[0]
    assert "re-run" in caplog.text


def test_history_rebuild_recovers_on_a_later_attempt(patched_fetch, tmp_path, no_retry_wait):
    client = hist_client(patched_fetch)
    add = client.add_codelist_entries
    failures = [RuntimeError("batch 2 timed out")]

    def flaky_add(concept_id, entries, batch_size=500):
        if concept_id != "hist" or not failures:
            return add(concept_id, entries)
        add(concept_id, entries[:1])
        raise failures.pop()

    client.add_codelist_entries = flaky_add
    result = make(client, tmp_path).run()
    assert result.history == "rebuilt" and result.reconcile_failures == []
    assert client.exports["hist"] == wanted(patched_fetch)
    assert len(no_retry_wait) == 1


def test_history_locked_and_different_is_reported(patched_fetch, tmp_path):
    client = hist_client(patched_fetch, locked=True)
    result = make(client, tmp_path).run()
    assert result.history == "failed" and result.reconcile_failures
    assert not calls_of(client, "delete_codelist_entries")
    assert not [c for c in calls_of(client, "set_locked") if c[1] == "hist"]


def test_history_locked_and_equal_is_unchanged(patched_fetch, tmp_path):
    client = hist_client(patched_fetch, locked=True)
    client.exports["hist"] = wanted(patched_fetch)
    assert make(client, tmp_path).run().history == "unchanged"


def test_history_not_public_is_reported_and_left_alone(patched_fetch, tmp_path):
    client = hist_client(patched_fetch, level="Internal")
    result = make(client, tmp_path).run()
    assert result.history == "failed" and result.reconcile_failures
    assert hist_writes(client) == [] and not calls_of(client, "delete_concept")


def test_history_failed_creation_is_discarded(patched_fetch, tmp_path):
    client = FakeClient()
    client.history_failure = "add"
    result = make(client, tmp_path).run()
    assert result.history == "failed"
    assert ("delete_concept", "new-1.0.0") in client.calls
    assert ("set_publication_level", "new-1.0.0", "Public") not in client.calls


def test_history_ambiguous_create_failure_deletes_the_orphan(patched_fetch, tmp_path):
    client = FakeClient()
    create = client.create_concept

    def create_concept(payload):
        if payload["version"] != "1.0.0":
            return create(payload)
        client.history_existing.append({"id": "orphan-hist", "version": "1.0.0", "publicationLevel": "Private"})
        raise requests.ReadTimeout("timed out")

    client.create_concept = create_concept
    result = make(client, tmp_path).run()
    assert result.history == "failed"
    assert ("delete_concept", "orphan-hist") in client.calls


def test_history_list_failure_is_recorded_not_raised(patched_fetch, tmp_path):
    client = FakeClient()
    list_concepts = client.list_concepts

    def failing(identifier, publisher, page_size=100):
        if identifier == "DV_GDE_HIST":
            raise RuntimeError("list failed")
        return list_concepts(identifier, publisher, page_size)

    client.list_concepts = failing
    result = make(client, tmp_path).run()
    assert result.history == "failed" and result.reconcile_failures


def test_history_export_failure_is_recorded_not_raised(patched_fetch, tmp_path):
    client = hist_client(patched_fetch)
    client.history_failure = "export"
    result = make(client, tmp_path).run()
    assert result.history == "failed" and result.reconcile_failures == ["history hist"]


def test_history_is_synced_even_when_snapshot_step_raised(patched_fetch, tmp_path):
    client = FakeClient()
    client.add_entries_failure = "new-2000.1.0"
    with pytest.raises(RuntimeError, match="entries failed"):
        make(client, tmp_path).run()
    assert ("set_publication_level", "new-1.0.0", "Public") in client.calls


def test_history_ignores_until_date(patched_fetch, tmp_path):
    client = hist_client(patched_fetch)
    client.exports["hist"] = wanted(patched_fetch)
    assert make(client, tmp_path).run(until=JAN).history == "unchanged"


def test_second_run_after_success_writes_nothing(patched_fetch, tmp_path):
    client = FakeClient([concept("2000.1.0", id="jan", status="Superseded", locked=True, valid_to=JAN_END),
                         concept("2000.3.0", id="jul")])
    client.history_existing = [concept("1.0.0", id="hist")]
    client.exports["hist"] = wanted(patched_fetch)
    result = make(client, tmp_path).run()
    assert result.history == "unchanged" and result.reconcile_failures == []
    assert {c[0] for c in client.calls} <= {"list_concepts", "export_codelist_entries"}


def test_history_dry_run_file(patched_fetch, tmp_path):
    client = FakeClient()
    result = make(client, tmp_path, dry_run=True).run()
    data = json.loads((tmp_path / "DV_GDE_HIST.json").read_text())
    assert data["action"] == "create" and data["concept"]["identifiers"] == ["DV_GDE_HIST"]
    assert data["entries"] == wanted(patched_fetch) and result.history == "would create"
    assert {c[0] for c in client.calls} <= {"list_concepts", "export_codelist_entries"}


@pytest.mark.parametrize("export_ok, action, history", [(True, "unchanged", "unchanged"),
                                                         (False, "rebuild", "would rebuild")])
def test_history_dry_run_actions_for_existing_concept(patched_fetch, tmp_path, export_ok, action, history):
    client = hist_client(patched_fetch)
    client.exports["hist"] = wanted(patched_fetch) if export_ok else []
    assert make(client, tmp_path, dry_run=True).run().history == history
    assert json.loads((tmp_path / "DV_GDE_HIST.json").read_text())["action"] == action
    assert {c[0] for c in client.calls} <= {"list_concepts", "export_codelist_entries"}


def test_main_exits_1_when_history_failed(monkeypatch, tmp_path, patched_fetch):
    client = hist_client(patched_fetch, level="Internal")
    monkeypatch.setattr(harvester, "CommonI14YAPI", lambda p: client)
    _set_env(monkeypatch, tmp_path, **LIVE_ENV)
    assert harvester.main() == 1


def _set_env(monkeypatch, tmp_path, **env):
    monkeypatch.chdir(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)


LIVE_ENV = {"DRY_RUN": "false", "UNTIL_DATE": "", "I14Y_RESPONSIBLE_EMAIL": "a@b.ch", "CLIENT_KEY": "k",
            "CLIENT_SECRET": "s", "GET_TOKEN_URL": "u", "API_BASE_URL": "b"}


def test_stuck_version_still_reconciles_and_main_exits_1(monkeypatch, tmp_path, patched_fetch):
    existing = [concept("2000.1.0", id="jan"), concept("2000.3.0", "Internal", id="jul"),
                concept("2000.4.0", id="oct")]
    patched_fetch[OCT] = A
    client = FakeClient(existing)
    with pytest.raises(StuckVersionError):
        make(client, tmp_path).run()
    assert finalise_calls(client, "jan") == []

    client = FakeClient(existing)
    monkeypatch.setattr(harvester, "CommonI14YAPI", lambda p: client)
    _set_env(monkeypatch, tmp_path, **LIVE_ENV)
    assert harvester.main() == 1
    assert [c[0] for c in client.calls if not is_history_call(c)] == ["list_concepts"]


def test_main_exits_1_when_reconcile_fails(monkeypatch, tmp_path, patched_fetch):
    client = FakeClient([concept("2000.1.0", id="jan"), concept("2000.3.0", id="jul")])
    client.valid_to_failures = {"jan"}
    monkeypatch.setattr(harvester, "CommonI14YAPI", lambda p: client)
    _set_env(monkeypatch, tmp_path, **LIVE_ENV)
    assert harvester.main() == 1
    assert calls_of(client, "set_valid_to")[0][1] == "jan"


def test_main_passes_until_date(monkeypatch, tmp_path, patched_fetch):
    client = FakeClient()
    monkeypatch.setattr(harvester, "CommonI14YAPI", lambda p: client)
    _set_env(monkeypatch, tmp_path, **{**LIVE_ENV, "UNTIL_DATE": "01.04.2000"})
    assert harvester.main() == 0
    assert [c[1] for c in calls_of(client, "create_concept")] == ["2000.1.0", "1.0.0"]


def test_main_live_without_email_fails_before_writes(monkeypatch, tmp_path):
    constructed = []
    monkeypatch.setattr(harvester, "CommonI14YAPI", lambda p: constructed.append(p))
    _set_env(monkeypatch, tmp_path, DRY_RUN="false", UNTIL_DATE="", I14Y_RESPONSIBLE_EMAIL="")
    assert harvester.main() == 1
    assert constructed == []


@pytest.mark.parametrize("until", ["01.10.1999", "2000-04-01"])
def test_main_rejects_bad_until_date(monkeypatch, tmp_path, until):
    constructed = []
    monkeypatch.setattr(harvester, "CommonI14YAPI", lambda p: constructed.append(p))
    _set_env(monkeypatch, tmp_path, UNTIL_DATE=until, I14Y_RESPONSIBLE_EMAIL="a@b.ch")
    assert harvester.main() == 1
    assert constructed == []


def test_main_logs_and_exits_1_on_unexpected_error(monkeypatch, tmp_path):
    for k in ("CLIENT_KEY", "CLIENT_SECRET", "GET_TOKEN_URL", "API_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    _set_env(monkeypatch, tmp_path, UNTIL_DATE="", I14Y_RESPONSIBLE_EMAIL="a@b.ch")
    assert harvester.main() == 1
    assert "CLIENT_KEY" in (tmp_path / "harvest_log.txt").read_text()


@pytest.mark.parametrize("flag, expected", [("true", {"identifier": "CH1"}), ("false", None)])
def test_main_sends_tenant_only_when_enabled(monkeypatch, tmp_path, patched_fetch, flag, expected):
    payloads = []
    client = FakeClient()
    create = client.create_concept
    client.create_concept = lambda payload: payloads.append(payload) or create(payload)
    monkeypatch.setattr(harvester, "CommonI14YAPI", lambda p: client)
    _set_env(monkeypatch, tmp_path, **{**LIVE_ENV, "UNTIL_DATE": "01.01.2000", "I14Y_SEND_TENANT": flag})
    harvester.main()
    assert [p.get("tenant") for p in payloads] == [expected, expected]


def test_source_session_retries_transient_server_errors():
    retry = harvester.build_source_session().get_adapter("https://x").max_retries
    assert 503 in retry.status_forcelist and retry.total >= 3 and retry.backoff_factor > 0


def test_source_session_uses_local_debug_proxy(monkeypatch):
    monkeypatch.setattr("common.DEBUG_LOCAL_TEST", True)
    session = harvester.build_source_session()
    assert session.verify is False and session.proxies


def munis(n):
    return [rec(str(10000 + i), str(i + 1), f"M{i}") for i in range(n)]


def test_implausible_list_change_writes_nothing(patched_fetch, tmp_path):
    patched_fetch.update({JAN: munis(100), APR: munis(100), JUL: munis(85), OCT: munis(85)})
    client = FakeClient()
    with pytest.raises(SnapshotValidationError) as e:
        make(client, tmp_path).run()
    assert all(text in str(e.value) for text in ("01.04.2000", "01.07.2000", "100", "85"))
    assert [c[0] for c in client.calls] == ["list_concepts"]


def test_plausible_list_change_is_created(patched_fetch, tmp_path):
    patched_fetch.update({JAN: munis(100), APR: munis(100), JUL: munis(97), OCT: munis(97)})
    assert make(FakeClient(), tmp_path).run().created == ["2000.1.0", "2000.3.0"]


def test_implausible_change_against_an_already_public_quarter_is_refused(patched_fetch, tmp_path):
    patched_fetch.update({JAN: munis(100), APR: munis(100), JUL: munis(85), OCT: munis(85)})
    with pytest.raises(SnapshotValidationError):
        make(FakeClient([concept("2000.1.0", id="jan")]), tmp_path).run()



def test_implausible_quarter_beyond_until_date_does_not_feed_history(patched_fetch, tmp_path):
    patched_fetch.update({JAN: munis(100), APR: munis(100), JUL: munis(85), OCT: munis(85)})
    client = FakeClient()
    result = make(client, tmp_path).run(until=APR)
    assert result.created == ["2000.1.0"]
    assert result.history == "failed"
    assert any("DV_GDE_HIST" in f for f in result.reconcile_failures)
    assert not [c for c in client.calls if is_history_call(c)]


def test_aborted_run_still_logs_its_summary(patched_fetch, tmp_path, caplog):
    client = FakeClient([concept("2000.1.0", id="jan"), concept("2000.3.0", "Internal", id="jul")])
    with caplog.at_level(logging.INFO, logger="harvester"), pytest.raises(StuckVersionError):
        make(client, tmp_path).run()
    assert "Summary:" in caplog.text and "history=created" in caplog.text

def test_gap_behind_a_locked_version_creates_nothing_and_main_exits_1(monkeypatch, tmp_path, patched_fetch):
    patched_fetch[OCT] = A
    jan = concept("2000.1.0", id="jan", status="Superseded", locked=True,
                  valid_to=to_i14y_datetime(date(2000, 9, 30)))

    def client_with_history():
        client = FakeClient([jan, concept("2000.4.0", id="oct")])
        client.history_existing = [concept("1.0.0", id="hist")]
        client.exports["hist"] = wanted(patched_fetch)
        return client

    client = client_with_history()
    with pytest.raises(LockedGapError):
        make(client, tmp_path).run()
    assert not calls_of(client, "create_concept")

    client = client_with_history()
    monkeypatch.setattr(harvester, "CommonI14YAPI", lambda p: client)
    _set_env(monkeypatch, tmp_path, **LIVE_ENV)
    assert harvester.main() == 1
    assert not calls_of(client, "create_concept")
    assert "LockedGapError" not in (tmp_path / "harvest_log.txt").read_text()
    assert "Run aborted" in (tmp_path / "harvest_log.txt").read_text()


def test_published_is_logged_once_per_version(patched_fetch, tmp_path, caplog):
    with caplog.at_level(logging.INFO, logger="harvester"):
        make(FakeClient(), tmp_path).run(until=JAN)
    assert caplog.text.count("Published 2000.1.0 as concept") == 1


def test_pipeline_never_unlocks(patched_fetch, tmp_path):
    full = FakeClient()
    make(full, tmp_path).run()

    failing = FakeClient([concept("2000.1.0", id="jan")])
    failing.valid_to_failures = {"jan"}
    assert make(failing, tmp_path).run().reconcile_failures

    rebuild = hist_client(patched_fetch)
    assert make(rebuild, tmp_path).run().history == "rebuilt"

    assert calls_of(full, "set_locked") and calls_of(rebuild, "set_locked")
    for client in (full, failing, rebuild):
        assert all(locked is True for _, _, locked in calls_of(client, "set_locked"))


SHORT_LIVED = date(2000, 5, 15)


def test_history_includes_a_code_valid_only_between_two_quarters(patched_fetch, source_mutations, tmp_path):
    patched_fetch.update({JAN: munis(20), APR: munis(20), JUL: munis(20), OCT: munis(20),
                          SHORT_LIVED: munis(20) + [rec("16072", "99", "Kurz")]})
    source_mutations.append(Mutation(SHORT_LIVED, "16072"))
    client = FakeClient()
    assert make(client, tmp_path).run().history == "created"
    assert "16072" in {e["code"] for e in client.exports["new-1.0.0"]}
    assert source_mutations.fetch.call_args.args[1:] == (CATCH_UP_START, OCT)


def test_history_not_synced_when_a_created_code_is_still_missing(patched_fetch, source_mutations, tmp_path, caplog):
    patched_fetch[SHORT_LIVED] = A
    source_mutations.append(Mutation(SHORT_LIVED, "16072"))
    client = FakeClient()
    result = make(client, tmp_path).run()
    assert result.history == "failed"
    assert any("16072" in f for f in result.reconcile_failures)
    assert not [c for c in client.calls if is_history_call(c)]
