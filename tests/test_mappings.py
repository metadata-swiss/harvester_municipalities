import time
from datetime import date

import pytest

from mappings import (
    SnapshotValidationError,
    build_history_entries,
    build_history_payload,
    build_snapshot_entries,
    build_snapshot_payload,
    codes_missing_from,
    municipality_list_key,
    normalise_entries,
)
from schedule import to_i14y_datetime
from source import Mutation, SourceRecord


def rec(hist, bfs, name, level=3, valid_from=date(1848, 9, 12), valid_to=None):
    return SourceRecord(hist, bfs, level, None, name, "", valid_from, valid_to)


def test_snapshot_entries_are_flat_municipalities():
    records = [rec("1", "1", "Zürich", level=1), rec("11742", "2", "Affoltern am Albis")]
    assert build_snapshot_entries(records) == [{
        "code": "2", "name": {"de": "Affoltern am Albis", "fr": "Affoltern am Albis", "it": "Affoltern am Albis"},
        "annotations": [{"type": "CODE_HISTORY", "title": "11742"},
                        {"type": "EXT_RESOURCE", "title": "", "uri": "https://ld.admin.ch/municipality/version/11742"}]}]


def test_snapshot_duplicate_bfs_code_is_rejected():
    with pytest.raises(SnapshotValidationError) as e:
        build_snapshot_entries([rec("11742", "2", "A"), rec("11743", "2", "B")])
    assert any("'2'" in p for p in e.value.problems)


def test_snapshot_without_municipalities_is_rejected():
    with pytest.raises(SnapshotValidationError):
        build_snapshot_entries([rec("1", "1", "Zürich", level=1)])


def test_snapshot_collects_all_problems():
    with pytest.raises(SnapshotValidationError) as e:
        build_snapshot_entries([rec("1", "1234567", "A"), rec("2", "3", "")])
    assert len(e.value.problems) == 2


def test_list_key_ignores_other_levels_and_detects_renames():
    a = [rec("1", "1", "Zürich", level=1), rec("11742", "2", "Affoltern")]
    assert municipality_list_key(a) == frozenset({("2", "Affoltern", "11742")})
    assert municipality_list_key(a) != municipality_list_key([rec("11742", "2", "Affoltern a.A.")])


def test_history_entries_take_newest_record_and_validity():
    old = rec("10279", "229", "Wiesendangen", valid_to=date(2013, 12, 31))
    snapshots = {date(2000, 1, 1): [rec("10279", "229", "Wiesendangen")], date(2013, 10, 1): [old],
                 date(2014, 1, 1): [rec("15000", "298", "Wiesendangen", valid_from=date(2014, 1, 1))]}
    entries = {e["code"]: e for e in build_history_entries(snapshots)}
    assert list(entries) == ["10279", "15000"]
    assert entries["10279"]["validFrom"] == "1848-09-11T23:00:00+00:00"
    assert entries["10279"]["validTo"] == to_i14y_datetime(date(2013, 12, 31))
    assert entries["15000"]["validTo"] is None
    assert entries["10279"]["annotations"] == [
        {"type": "EXT_RESOURCE", "title": "", "uri": "https://ld.admin.ch/municipality/version/10279"},
        {"type": "CODE_BFS", "title": "229"}]


def test_payloads():
    s = build_snapshot_payload(date(2000, 4, 1), "a@b.ch", tenant="CH1")
    assert s["identifiers"] == ["DV_GDE_SNAP"] and s["version"] == "2000.2.0"
    assert s["name"]["de"] == "Gemeinden (01.04.2000)" and s["tenant"] == {"identifier": "CH1"}
    h = build_history_payload("a@b.ch")
    assert h["identifiers"] == ["DV_GDE_HIST"] and h["version"] == "1.0.0" and "tenant" not in h
    assert h["validFrom"] == to_i14y_datetime(date(2000, 1, 1)) and h["validTo"] is None


def test_normalise_ignores_export_shape():
    built = build_history_entries({date(2014, 1, 1): [rec("10279", "229", "W", valid_to=date(2013, 12, 31))]})
    exported = [{"id": "x", "conceptId": "c", "code": "10279", "name": {"de": "W", "fr": "W", "it": "W"},
                 "validFrom": built[0]["validFrom"].replace("+00:00", "Z"), "validTo": built[0]["validTo"],
                 "annotations": [{"type": "CODE_BFS", "title": "229", "id": "a1"},
                                 {"type": "EXT_RESOURCE", "uri": built[0]["annotations"][0]["uri"]}]}]
    assert normalise_entries(exported) == normalise_entries(built)
    exported[0]["name"]["de"] = "V"
    assert normalise_entries(exported) != normalise_entries(built)


def test_normalise_compares_zurich_days_not_instants():
    built = build_history_entries({date(2014, 1, 1): [rec("10279", "229", "W", valid_to=date(2013, 12, 31))]})
    shifted = [{**built[0], "validTo": "2013-12-30T23:00:07.123+00:00"}]
    assert normalise_entries(shifted) == normalise_entries(built)


def test_normalise_treats_naive_timestamps_as_utc(monkeypatch):
    # A local zone far from UTC, so reading the naive value as local time would land on another day.
    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    time.tzset()
    try:
        built = build_history_entries({date(2014, 1, 1): [rec("10279", "229", "W", valid_to=date(2013, 12, 31))]})
        naive = [{**built[0], "validTo": "2013-12-30T23:30:00"}]
        assert normalise_entries(naive) == normalise_entries(built)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_codes_missing_from_snapshots_are_those_no_snapshot_shows():
    snapshots = {date(2020, 10, 1): [rec("10404", "5135", "Vogorno")],
                 date(2021, 1, 1): [rec("16589", "5399", "Verzasca")]}
    mutations = [Mutation(date(2020, 10, 17), "16072"), Mutation(date(2020, 10, 18), "16589")]
    assert codes_missing_from(snapshots, mutations) == {"16072": date(2020, 10, 17)}
