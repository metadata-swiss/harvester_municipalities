import logging
from datetime import date

import pytest

from schedule import to_i14y_datetime
from series import (LockedGapError, ReconcileAction, StuckVersionError, mutation_dates, plan_versions,
                    reconcile_actions)
from source import SourceRecord


def rec(hist, bfs, name, level=3, valid_from=date(1848, 9, 12), valid_to=None):
    return SourceRecord(hist, bfs, level, None, name, "", valid_from, valid_to)


def pub(version, valid_to=None, status="Recorded", locked=False):
    return {"id": f"id-{version}", "version": version, "publicationLevel": "Public",
            "registrationStatus": status, "isLocked": locked, "validTo": valid_to}


def test_mutation_dates_keep_first_and_changes_only():
    a, b = [rec("11742", "2", "A")], [rec("11742", "2", "A2")]
    snaps = {date(2000, 1, 1): a, date(2000, 4, 1): a, date(2000, 7, 1): b, date(2000, 10, 1): b}
    assert mutation_dates(snaps) == [date(2000, 1, 1), date(2000, 7, 1)]


def test_plan_versions_fills_a_gap_in_the_middle():
    assert plan_versions([date(2000, 1, 1), date(2000, 7, 1), date(2001, 1, 1)],
                         [pub("2000.1.0"), pub("2001.1.0")]) == ([date(2000, 7, 1)], [date(2000, 1, 1), date(2001, 1, 1)])


def test_plan_versions_stops_on_non_public():
    with pytest.raises(StuckVersionError):
        plan_versions([date(2000, 1, 1)], [{"id": "x", "version": "2000.1.0", "publicationLevel": "Internal"}])


def test_reconcile_supersedes_and_locks_older_versions_only():
    actions, problems = reconcile_actions([pub("2000.1.0"), pub("2000.3.0")])
    assert actions == [ReconcileAction("id-2000.1.0", "2000.1.0", to_i14y_datetime(date(2000, 6, 30)), True, True)]
    assert problems == []


def test_reconcile_nothing_when_final():
    final = pub("2000.1.0", to_i14y_datetime(date(2000, 6, 30)), "Superseded", True)
    assert reconcile_actions([final, pub("2000.3.0")]) == ([], [])


def test_reconcile_reports_locked_with_wrong_valid_to():
    wrong = pub("2000.1.0", to_i14y_datetime(date(2000, 3, 31)), "Superseded", True)
    actions, problems = reconcile_actions([wrong, pub("2000.3.0")])
    assert actions == [] and [p.concept_id for p in problems] == ["id-2000.1.0"]
    assert "validTo" in problems[0].reason


def test_reconcile_only_sets_what_differs_on_unlocked():
    ok_valid_to = pub("2000.1.0", to_i14y_datetime(date(2000, 6, 30)), "Recorded")
    actions, _ = reconcile_actions([ok_valid_to, pub("2000.3.0")])
    assert actions == [ReconcileAction("id-2000.1.0", "2000.1.0", None, True, True)]


def test_reconcile_ignores_non_public_and_foreign_versions():
    assert reconcile_actions([{"id": "n", "version": "2000.1.0", "publicationLevel": "Internal"},
                              pub("1.0.0"), pub("2000.3.0")]) == ([], [])


def test_reconcile_does_not_close_across_a_non_public_successor():
    internal = {"id": "jul", "version": "2000.3.0", "publicationLevel": "Internal"}
    actions, problems = reconcile_actions([pub("2000.1.0"), internal, pub("2000.4.0")])
    assert actions == [] and [p.concept_id for p in problems] == ["id-2000.1.0"]
    assert "jul" in problems[0].reason and "not public" in problems[0].reason


LOCKED_JAN = pub("2000.1.0", to_i14y_datetime(date(2000, 9, 30)), "Superseded", True)


def test_plan_versions_refuses_a_gap_behind_a_locked_version():
    with pytest.raises(LockedGapError) as e:
        plan_versions([date(2000, 1, 1), date(2000, 7, 1), date(2000, 10, 1)], [LOCKED_JAN, pub("2000.4.0")])
    assert (e.value.version, e.value.concept_id) == ("2000.3.0", "id-2000.1.0")
    assert "2000.1.0" in str(e.value) and "validTo" in str(e.value)


def test_plan_versions_refuses_a_new_version_after_a_hand_locked_newest():
    with pytest.raises(LockedGapError):
        plan_versions([date(2000, 1, 1), date(2000, 7, 1)], [pub("2000.1.0", locked=True)])


def test_plan_versions_only_looks_at_the_nearest_earlier_public_version():
    existing = [LOCKED_JAN, {"id": "n", "version": "2000.2.0", "publicationLevel": "Internal"}, pub("2000.3.0")]
    assert plan_versions([date(2000, 1, 1), date(2000, 7, 1), date(2000, 10, 1)], existing) == (
        [date(2000, 10, 1)], [date(2000, 1, 1), date(2000, 7, 1)])
    with pytest.raises(LockedGapError):
        plan_versions([date(2000, 4, 1)], [LOCKED_JAN, pub("2000.3.0")])


def _duplicates(order):
    return [pub("2000.1.0") | {"id": "pub"},
            {"id": "left", "version": "2000.1.0", "publicationLevel": "Internal"}][::order]


@pytest.mark.parametrize("order", [1, -1])
def test_plan_versions_prefers_public_duplicate_whatever_the_order(order):
    assert plan_versions([date(2000, 1, 1)], _duplicates(order)) == ([], [date(2000, 1, 1)])


@pytest.mark.parametrize("order", [1, -1])
def test_reconcile_prefers_public_duplicate_whatever_the_order(order):
    actions, problems = reconcile_actions(_duplicates(order) + [pub("2000.3.0")])
    assert [a.concept_id for a in actions] == ["pub"] and problems == []


def test_duplicate_version_is_warned_about(caplog):
    with caplog.at_level(logging.WARNING, logger="harvester"):
        plan_versions([date(2000, 1, 1)], _duplicates(1))
    assert "pub" in caplog.text and "left" in caplog.text
