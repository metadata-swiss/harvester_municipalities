from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

import source
from source import Mutation, SourceRecord, fetch_mutations, fetch_snapshot, fetch_snapshots, parse_snapshot_csv

FIXTURE = Path(__file__).parent / "fixtures" / "snapshot_sample.csv"


def test_parse_snapshot_csv_reads_fixture():
    records = parse_snapshot_csv(FIXTURE.read_bytes().decode("utf-8"))  # BOM still present
    assert len(records) == 6
    bargen = next(r for r in records if r.bfs_code == "302")
    assert bargen == SourceRecord("14996", "302", 3, "10285", "Bargen (BE)", "Bargen (BE)",
                                  date(2010, 1, 1), None)
    be = next(r for r in records if r.historical_code == "2")
    assert be.level == 1 and be.parent_historical_code is None and be.short_name == "BE"


def test_parse_reads_validity_dates():
    text = ("HistoricalCode,BfsCode,ValidFrom,ValidTo,Level,Parent,Name,ShortName,Inscription,Radiation,Rec_Type_fr,Rec_Type_de\n"
            "10279,229,12.09.1848,31.12.2013,3,10053,Wiesendangen,Wiesendangen,,3410,,\n"
            "14996,302,01.01.2010,,3,10285,Bargen (BE),Bargen (BE),2845,,,\n")
    a, b = parse_snapshot_csv(text)
    assert (a.valid_from, a.valid_to) == (date(1848, 9, 12), date(2013, 12, 31))
    assert (b.valid_from, b.valid_to) == (date(2010, 1, 1), None)


def test_fetch_snapshot_sends_date_param():
    session = Mock()
    session.get.return_value.content = FIXTURE.read_bytes()
    records = fetch_snapshot(session, date(2026, 1, 1))
    assert session.get.call_args.kwargs["params"] == {"date": "01-01-2026"}
    assert len(records) == 6


def test_fetch_snapshots_keeps_order_and_propagates_errors(monkeypatch):
    calls = []
    monkeypatch.setattr(source, "fetch_snapshot", lambda s, d: calls.append(d) or [d])
    assert source.fetch_snapshots(None, [date(2000, 1, 1), date(2000, 4, 1)]) == {
        date(2000, 1, 1): [date(2000, 1, 1)], date(2000, 4, 1): [date(2000, 4, 1)]}
    assert calls == [date(2000, 1, 1), date(2000, 4, 1)]
    monkeypatch.setattr(source, "fetch_snapshot", Mock(side_effect=requests.HTTPError("boom")))
    with pytest.raises(requests.HTTPError):
        source.fetch_snapshots(None, [date(2000, 1, 1)])


MUTATIONS = (
    "\ufeffMutationNumber,MutationDate,InitialHistoricalCode,InitialCode,InitialName,InitialParentHistoricalCode,"
    "InitialParentName,InitialStep,TerminalHistoricalCode,TerminalCode,TerminalName,TerminalParentHistoricalCode,"
    "TerminalParentName,TerminalStep\n"
    "3931,17.10.2020,10404,5135,Vogorno,10004,Distretto di Locarno,29,16072,5399,Verzasca,10004,"
    "Distretto di Locarno,21\n"
)


def test_fetch_mutations_reads_date_and_created_code():
    session = Mock()
    session.get.return_value.content = MUTATIONS.encode("utf-8")
    assert fetch_mutations(session, date(2000, 1, 1), date(2026, 10, 1)) == [Mutation(date(2020, 10, 17), "16072")]
    assert session.get.call_args.args[0].endswith("/mutations")
    assert session.get.call_args.kwargs["params"] == {"startPeriod": "01-01-2000", "endPeriod": "01-10-2026"}


def test_fetch_mutations_skips_rows_without_date_or_created_code(caplog):
    session = Mock()
    session.get.return_value.content = (MUTATIONS
                                        + "3932,,1,1,A,,,,16073,1,A,,,\n"
                                        + "3933,01.01.2021,10405,5136,B,,,,,,,,,\n").encode("utf-8")
    assert fetch_mutations(session, date(2000, 1, 1), date(2026, 10, 1)) == [Mutation(date(2020, 10, 17), "16072")]
    assert "3932" in caplog.text and "3933" in caplog.text
