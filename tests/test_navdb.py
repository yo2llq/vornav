"""Navigation database: store, OpenAIP importer, service and client."""

from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest
import zmq

from helpers import TEST_STATIONS, make_db
from vornav.navdb.__main__ import NavDbService
from vornav.navdb.client import NavDbClient
from vornav.navdb.importers import openaip
from vornav.navdb.importers.build import build_from_openaip
from vornav.navdb.importers.cli import main as cli_main
from vornav.navdb.store import NavDb


# ------------------------------------------------------------------- store
def test_store_queries(tmp_path):
    p = make_db(str(tmp_path / "n.sqlite"))
    db = NavDb(p)
    assert db.count() == len(TEST_STATIONS)
    assert db.meta()["source"] == "test"
    # same frequency in two places
    both = db.by_freq(112600)
    assert {s.ident for s in both} == {"ALF", "FXT"}
    near = db.by_freq(112600, 45.5, 21.5, 100.0)
    assert [s.ident for s in near] == ["ALF"]
    # near(): nearest first, radius respected
    res = db.near(45.5, 21.5, 120.0)
    idents = [s.ident for s in res]
    assert idents[0] == "ALF" and "FXT" not in idents and "DLT" in idents
    assert db.near(45.5, 21.5, 5.0) == []
    # get()
    got = db.get([res[0].id])
    assert got[0].ident == "ALF" and got[0].var_deg == pytest.approx(5.2) and got[0].aligned_true_north is False
    assert 112600 in db.all_frequencies()


def test_database_is_opened_read_only(tmp_path):
    p = make_db(str(tmp_path / "n.sqlite"))
    db = NavDb(p)
    with pytest.raises(sqlite3.OperationalError):
        db.con.execute("DELETE FROM stations")


def test_missing_database_is_a_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        NavDb(str(tmp_path / "nope.sqlite"))


# ---------------------------------------------------------- OpenAIP import
V2 = [
    {"_id": "a1", "name": "Alfa", "type": 7, "identifier": "ALF", "country": "RO",
     "geometry": {"type": "Point", "coordinates": [21.30, 45.80]},
     "elevation": {"value": 90, "unit": 0}, "frequency": {"value": "112.600", "unit": 2},
     "range": {"value": 100, "unit": 0}, "magneticDeclination": 5.2, "alignedTrueNorth": False},
    {"_id": "a2", "name": "Bravo", "type": 6, "identifier": "brv", "country": "RO",
     "geometry": {"type": "Point", "coordinates": [22.5, 46.6]}, "elevation": {"value": 300, "unit": 0},
     "frequency": {"value": 114.3, "unit": 2}, "magneticDeclination": 5.5, "alignedTrueNorth": False},
    {"_id": "a3", "name": "An NDB", "type": 2, "identifier": "NDB", "geometry": {"type": "Point", "coordinates": [21.0, 45.0]},
     "frequency": {"value": 380, "unit": 1}},
    {"_id": "a4", "name": "A TACAN", "type": 1, "identifier": "TAC", "geometry": {"type": "Point", "coordinates": [21.0, 45.0]},
     "frequency": {"value": 112.0}},
    {"_id": "a5", "name": "No decl", "type": 3, "identifier": "NOD", "geometry": {"type": "Point", "coordinates": [20.0, 45.4]},
     "frequency": {"value": 115.4}},
    {"_id": "a6", "name": "True north", "type": 4, "identifier": "TRU", "geometry": {"type": "Point", "coordinates": [19.0, 44.0]},
     "frequency": {"value": 115.0}, "alignedTrueNorth": True},
    {"_id": "a7", "name": "Bad freq", "type": 3, "identifier": "BAD", "geometry": {"type": "Point", "coordinates": [19.0, 44.0]},
     "frequency": {"value": 123.45}},
    {"_id": "a8", "name": "Bad pos", "type": 3, "identifier": "BPO", "frequency": {"value": 112.5}},
    {"_id": "a1dup", "name": "Alfa again", "type": 7, "identifier": "ALF", "geometry": {"type": "Point", "coordinates": [21.30, 45.80]},
     "frequency": {"value": 112.6}, "magneticDeclination": 5.2},
]

LEGACY = {
    "type": "FeatureCollection",
    "features": [
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [1.8547, 50.1353]},
         "properties": {"guid": "g1", "aeronautical": "navaid", "type": "VOR-DME", "country": "FR", "id": "ABB", "elev": 68,
                        "radios": [{"frequency": 108.45, "channel": "21Y"}],
                        "params": {"range": 60, "declination": -0.31475, "alignedtotruenorth": False}}},
        {"type": "Feature", "geometry": {"type": "Point", "coordinates": [2.0, 50.0]},
         "properties": {"type": "NDB", "id": "XYZ", "radios": [{"frequency": 350}]}},
    ],
}


def test_importer_v2_layout():
    rep = openaip.ImportReport()
    out = openaip.parse_records(openaip._iter_records({"items": V2}), rep)
    by = {s["ident"]: s for s in out}
    assert set(by) == {"ALF", "BRV", "NOD", "TRU"}
    alf = by["ALF"]
    assert alf["freq_khz"] == 112600 and alf["type"] == "DVOR-DME" and alf["var_deg"] == 5.2
    assert alf["lat"] == 45.80 and alf["lon"] == 21.30  # GeoJSON order is [lon, lat]
    assert alf["elev_ft"] == pytest.approx(90 / 0.3048, abs=0.1)
    assert by["BRV"]["ident"] == "BRV"  # upper-cased
    assert by["NOD"]["var_deg"] is None and by["TRU"]["aligned_true_north"] is True
    # accounting: nothing silently lost
    assert rep.read == len(V2) and rep.kept == 4
    assert rep.skipped["not a VOR type"] == 2
    assert rep.skipped["frequency outside 108-118 MHz"] == 1
    assert rep.skipped["no valid position"] == 1
    assert rep.skipped["duplicate"] == 1
    assert rep.missing_variation == 1  # NOD has neither a variation nor true-north alignment
    assert rep.raw_types[7] == 2  # raw codes are reported so a wrong mapping is visible
    assert "stations without a usable magnetic variation: 1" in rep.summary()


def test_importer_legacy_geojson_layout():
    rep = openaip.ImportReport()
    out = openaip.parse_records(openaip._iter_records(LEGACY), rep)
    assert len(out) == 1
    s = out[0]
    assert s["ident"] == "ABB" and s["freq_khz"] == 108450 and s["type"] == "VOR-DME"
    assert s["var_deg"] == pytest.approx(-0.31475) and s["country"] == "FR"
    assert s["lat"] == pytest.approx(50.1353) and s["lon"] == pytest.approx(1.8547)


def test_importer_country_filter():
    rep = openaip.ImportReport()
    out = openaip.parse_records(openaip._iter_records(V2), rep, {"HU"})
    assert [s["ident"] for s in out if s["country"]] == []
    assert rep.skipped["country filtered"] >= 2


def test_type_normalisation():
    assert openaip.normalize_type(3) == "VOR" and openaip.normalize_type("DVOR_DME") == "DVOR-DME"
    assert openaip.normalize_type("vor dme") == "VOR-DME" and openaip.normalize_type("4") == "VOR-DME"
    assert openaip.normalize_type(99) is None and openaip.normalize_type(None) is None


def test_build_database_and_cli(tmp_path, capsys):
    f = tmp_path / "ro_nav.json"
    f.write_text(json.dumps({"items": V2}))
    g = tmp_path / "fr_nav.json"
    g.write_text(json.dumps(LEGACY))
    out = tmp_path / "navdb.sqlite"
    assert cli_main(["--openaip", str(f), str(g), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "VOR stations kept" in text and "wrote" in text
    db = NavDb(str(out))
    assert db.count() == 5
    meta = db.meta()
    assert meta["source"] == "openaip" and "openaip.net" in meta["license"] and int(meta["missing_variation"]) == 1
    # ALF ~35 nm, NOD ~63 nm, BRV ~80 nm away; TRU (~170 nm) and the French station are outside
    assert {s.ident for s in db.near(45.5, 21.5, 120.0)} == {"ALF", "NOD", "BRV"}
    assert {s.ident for s in db.near(45.5, 21.5, 50.0)} == {"ALF"}


def test_failed_build_leaves_the_old_database_untouched(tmp_path):
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"items": V2}))
    out = tmp_path / "navdb.sqlite"
    build_from_openaip([str(good)], str(out))
    before = out.read_bytes()
    bad = tmp_path / "bad.json"
    bad.write_text("{ this is not json")
    with pytest.raises(ValueError):
        build_from_openaip([str(bad)], str(out))
    assert out.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".navdb-")] == []  # no temp litter


def test_cli_reports_empty_import(tmp_path, capsys):
    f = tmp_path / "x.json"
    f.write_text(json.dumps({"items": [V2[2]]}))  # only an NDB
    assert cli_main(["--openaip", str(f), "--out", str(tmp_path / "o.sqlite")]) == 2


# ------------------------------------------------------- service + client
def test_service_and_client(cfg):
    make_db(cfg.nav.db_path)
    ctx = zmq.Context()
    svc = NavDbService(cfg, ctx=ctx)
    th = threading.Thread(target=svc.run, daemon=True)
    th.start()
    time.sleep(0.3)
    cli = NavDbClient(ctx, cfg.general.run_dir, timeout_ms=2000)
    try:
        info = cli.info()
        assert info["stations"] == len(TEST_STATIONS) and info["source"] == "test"
        st = cli.by_freq(112600)
        assert {s.ident for s in st} == {"ALF", "FXT"}
        near = cli.by_freq(112600, 45.5, 21.5, 100.0)
        assert [s.ident for s in near] == ["ALF"] and near[0].var_deg == pytest.approx(5.2)
        assert cli.by_freq(100000) == []  # unknown frequency: an empty list, not None
        around = cli.near(45.5, 21.5, 120.0)
        assert around[0].ident == "ALF"
        assert 114300 in cli.frequencies()
        assert cli.rpc.call({"op": "bogus"})["ok"] is False
    finally:
        svc.stop()
        th.join(5)
        cli.close()
        ctx.term()


def test_service_without_database_answers_with_an_error(cfg):
    ctx = zmq.Context()
    svc = NavDbService(cfg, ctx=ctx)  # no database file was created
    th = threading.Thread(target=svc.run, daemon=True)
    th.start()
    time.sleep(0.3)
    cli = NavDbClient(ctx, cfg.general.run_dir, timeout_ms=2000)
    try:
        assert cli.by_freq(112600) is None  # error reply -> None, never a crash
        assert svc.status == "error"
    finally:
        svc.stop()
        th.join(5)
        cli.close()
        ctx.term()
