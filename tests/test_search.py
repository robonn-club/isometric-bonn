"""The search index: kinds, districts, merged pieces, no homes, and no address column read."""

import json
import sqlite3

import numpy as np
import shapely

from isometric_bonn import search
from isometric_bonn.projection import Camera, tile_origin

E0, N0 = 365000.0, 5620000.0  # inside Bonn's box


def _blob(geom) -> bytes:
    """A GeoPackage geometry: the 8-byte header without envelope, then WKB."""
    return b"GP\x00\x01" + (25832).to_bytes(4, "little") + shapely.to_wkb(geom)


def _box(e, n, w, h):
    return shapely.box(E0 + e, N0 + n, E0 + e + w, N0 + n + h)


def _gpkg(tmp_path):
    gru = tmp_path / "gru"
    gru.mkdir()
    con = sqlite3.connect(gru / "gru_vereinf_05314000_Test_EPSG25832.gpkg")
    con.execute("CREATE TABLE KatasterBezirk (art TEXT, name TEXT, geometrie BLOB)")
    con.execute("CREATE TABLE Nutzung (name TEXT, nutzart TEXT, geometrie BLOB)")
    con.execute("CREATE TABLE GebauedeBauwerk (name TEXT, funktion TEXT, lagebeztxt TEXT, geometrie BLOB)")
    con.executemany("INSERT INTO KatasterBezirk VALUES (?, ?, ?)", [
        ("Gemarkung", "West", _blob(_box(0, 0, 500, 1000))),
        ("Gemarkung", "Ost", _blob(_box(500, 0, 500, 1000))),
        ("Flur", "Flur 7", _blob(_box(0, 0, 100, 100))),
    ])
    con.executemany("INSERT INTO Nutzung VALUES (?, ?, ?)", [
        ("Lindenweg", "Straßenverkehr", _blob(_box(50, 100, 100, 10))),
        ("Lindenweg", "Straßenverkehr", _blob(_box(160, 100, 100, 10))),   # same street, 10 m on
        ("Lindenweg", "Straßenverkehr", _blob(_box(800, 900, 100, 10))),   # another, far east
        ("Stadtgarten", "Park", _blob(_box(600, 300, 80, 80))),
        (None, "Wald", _blob(_box(0, 500, 50, 50))),
    ])
    con.executemany("INSERT INTO GebauedeBauwerk VALUES (?, ?, ?, ?)", [
        ("St. Martin", "Kirche", "Geheimgasse 1", _blob(_box(300, 600, 20, 40))),
        ("Haus Sonne", "Wohngebäude", "Geheimgasse 2", _blob(_box(320, 600, 10, 10))),
    ])
    con.commit()
    con.close()


def _build(tmp_path, monkeypatch, area=None):
    """Build the index while sqlite refuses every column search must not read."""
    _gpkg(tmp_path)
    read = set()
    connect = sqlite3.connect

    def watched(*args, **kw):
        con = connect(*args, **kw)

        def guard(action, table, column, *_):
            if action == sqlite3.SQLITE_READ:
                read.add((table, column))
                if column == "lagebeztxt":
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        con.set_authorizer(guard)
        return con

    monkeypatch.setattr(search.sqlite3, "connect", watched)
    cam = Camera(2.8)
    return search.build(tmp_path, area or {}, cam), read, cam


def test_kinds_districts_and_merged_pieces(tmp_path, monkeypatch):
    area = {"labels": [{"name": "Zentrum", "at": [E0 + 250, N0 + 500]}]}
    entries, _, _ = _build(tmp_path, monkeypatch, area)
    got = [(name, kind, d) for name, kind, d, _, _ in entries]
    assert got == [
        ("Ost", "district", ""), ("West", "district", ""),
        ("Zentrum", "label", "West"),
        ("St. Martin", "building", "West"),
        ("Stadtgarten", "place", "Ost"),
        ("Lindenweg", "street", "Ost"), ("Lindenweg", "street", "West"),
    ]


def test_position_is_the_viewer_pixel(tmp_path, monkeypatch):
    e, n = E0 + 250, N0 + 500
    entries, _, cam = _build(tmp_path, monkeypatch, {"labels": [{"name": "Zentrum", "at": [e, n]}]})
    x, y = next(r[3:] for r in entries if r[1] == "label")
    sx, sy = cam.screen(np.array([e]), np.array([n]), np.array([search.DEFAULT_Z]))
    x0, y0 = tile_origin(cam)
    assert (x, y) == (int(np.rint(sx[0] - x0)), int(np.rint(sy[0] - y0)))


def test_homes_and_addresses_stay_out(tmp_path, monkeypatch):
    entries, read, _ = _build(tmp_path, monkeypatch)
    assert "Haus Sonne" not in {r[0] for r in entries}
    assert "Geheimgasse" not in json.dumps(entries)
    assert ("GebauedeBauwerk", "funktion") in read  # the guard saw the queries
    assert {c for _, c in read} <= {"name", "nutzart", "funktion", "art", "geometrie"}


def test_write_is_compact_json(tmp_path, monkeypatch):
    entries, _, _ = _build(tmp_path, monkeypatch)
    doc = json.loads(search.write(entries, tmp_path / "out" / "search.json").read_text())
    assert doc["fields"] == ["name", "kind", "district", "x", "y"]
    assert doc["kinds"] == list(search.KINDS)
    assert doc["entries"] == entries
