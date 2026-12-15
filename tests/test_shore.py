"""The Rhine: gravel is bank, ships are boats, bridges stay, and the bank line survives zooming out."""

from pathlib import Path

import numpy as np
import shapely
import yaml
from scipy import ndimage

from isometric_bonn import shore
from isometric_bonn.cli import ROOT
from isometric_bonn.landuse import BUILT, PEDESTRIAN, WATER, classify
from isometric_bonn.style import Palette, kept, lines
from isometric_bonn.tiles import halve

CFG = yaml.safe_load((ROOT / "style" / "style.yaml").read_text())["render"]
RAMPS = yaml.safe_load((ROOT / "style" / "palette.yaml").read_text())["ramps"]

N = 400  # 200 m of river bank at 0.5 m: land in the first 100 rows, then the cadastre's river
NO = np.zeros((N, N), bool)


def _river():
    river = NO.copy()
    river[100:] = True
    return river


def _line(wet, bank=NO, plant=NO, bridge=NO, boat=NO, isle=NO):
    return shore.waterline(_river(), wet, bank, plant, bridge, boat, isle, CFG)


def test_gravel_by_the_bank_is_shore_and_the_water_starts_behind_it():
    wet = NO.copy()
    wet[160:] = True  # 30 m of gravel lie dry
    code = _line(wet)
    assert (code[:100] == shore.LAND).all()
    assert (code[104:156, 20:-20] == shore.SHORE).all()
    assert (code[162:164, 20:-20] == shore.SHALLOW).all()
    assert (code[200:] == shore.OPEN).all()


def test_dry_ground_in_mid_river_is_not_bank():
    wet = _river()
    wet[250:270, 100:200] = False  # something dry, joined to nothing
    assert not (_line(wet)[220:300] == shore.SHORE).any()


def test_a_gangway_does_not_make_land():
    wet = _river()
    wet[100:180, 200:203] = False  # 1.5 m wide
    assert not (_line(wet)[110:] == shore.SHORE).any()


def test_a_bridge_stays_over_water():
    wet, bridge = _river(), NO.copy()
    wet[:, 180:220] = False  # the photo shows the deck
    bridge[:, 180:220] = True
    code = _line(wet, bridge=bridge)
    assert np.isin(code[110:, 180:220], (shore.OPEN, shore.SHALLOW)).all()


def test_shaded_gravel_is_bank_by_its_height():
    """Deep shade is as dark as water in infrared; the terrain tells them apart."""
    z = np.full((N, N), 45.0)
    z[:140] = 45 + (140 - np.arange(140))[:, None] * 0.1  # a slope of 1 in 5 down to the water
    wet = _river()  # the photo takes the whole river area for water
    bank = shore.risen(_river(), wet, z, np.zeros((N, N)), CFG)
    assert bank[100:130].all()
    assert not bank[142:].any()


def test_a_ship_is_a_boat_with_its_size_and_heading():
    river = _river()
    r, c = np.mgrid[:N, :N]
    u, v = (c - 200) * 0.5, (250 - r) * 0.5  # metres east and north of the ship's middle
    a = np.radians(20)
    ship = (np.abs(u * np.cos(a) + v * np.sin(a)) < 20) & (np.abs(-u * np.sin(a) + v * np.cos(a)) < 4)
    nir = np.where(river, 20.0, 150.0)
    nir[ship] = 160
    wet = shore.wet_cells(nir, CFG)
    rise = np.where(ship, 2.5, 0.0)
    px = np.full((N, N, 4), 120.0)
    fleet, cells, isle = shore.boats(river, nir, wet, NO, rise, np.full((N, N), 45.0), NO, NO, np.zeros((N, N)),
                                     px, 0.0, 200.0, CFG)
    assert len(fleet) == 1 and not isle.any()
    b = fleet[0]
    assert abs(b["length"] - 40) < 3 and abs(b["width"] - 8) < 2
    assert abs(np.sin(b["heading"] - a)) < 0.05  # bow at either end
    assert abs(b["e"] - 100) < 1 and abs(b["n"] - 75) < 1
    assert cells[ship].mean() > 0.95


def _boat():
    b = np.zeros(1, shore.BOAT)
    for k, v in dict(e=10, n=20, z=45, heading=0.4, length=30, width=6, hull=2, cabin_at=-5, cabin_length=12,
                     cabin_height=2.5).items():
        b[k] = v
    return b


def test_a_boat_is_closed_and_stands_in_the_water():
    tri, sub = shore.boat_geometry(_boat())
    assert len(tri) == len(sub) == shore.BOAT_TRIS
    assert tri[..., 2].min() < 45 < tri[..., 2].max()
    # The hull is the triangles before the cabin: each edge above the keel belongs to two.
    hull = np.round(tri[: shore.BOAT_TRIS - 10], 6)
    edges = {}
    for t in hull:
        for i in range(3):
            key = frozenset((tuple(t[i]), tuple(t[(i + 1) % 3])))
            if max(p[2] for p in key) > 45:
                edges[key] = edges.get(key, 0) + 1
    assert set(edges.values()) == {2}
    assert len(shore.boat_geometry(np.zeros(0, shore.BOAT))[0]) == 0


def test_bridge_lamps_stand_on_both_edges_over_the_river():
    river, bridge = _river(), NO.copy()
    bridge[:, 180:220] = True  # 20 m wide, across
    lamp = shore.bridge_lamps(bridge, river, NO, 0.0, 200.0, CFG)
    assert len(lamp) >= 8
    assert (lamp[:, 1] <= 150).all()
    sides = np.unique(np.round(lamp[:, 0]))
    assert len(sides) == 2 and 15 < np.ptp(sides) < 19
    assert len(shore.bridge_lamps(bridge, river, bridge, 0.0, 200.0, CFG)) == 0  # a motorway has none


def test_bridges_by_their_function():
    assert shore.is_bridge(["53001_1800", "53001_1830", "53001_1870", "31001_2000"]).tolist() == [True, True, False, False]


def test_the_harbour_is_land():
    assert classify("Schiffsverkehr", "Hafenanlage (Landfläche)") == BUILT
    assert classify("Hafenbecken", None) == WATER
    assert classify("Straßenverkehr", "Fußgängerzone") == PEDESTRIAN


def test_bank_line_and_track_survive_zooming_out():
    pal = Palette.from_ramps(RAMPS)
    one = lambda name, i=0: pal.rgb[pal.offsets[pal.rid(name)] + i]  # noqa: E731
    for name in ("bank", "track"):
        img = np.empty((64, 64, 3), np.uint8)
        img[:] = one("ballast", 1)
        yy, xx = np.mgrid[:64, :64]
        img[yy == 20 + xx // 4] = one(name)
        for level in range(4):
            img = halve(img, kept(RAMPS, level))
            line = (img == one(name)).all(-1)
            assert line.any(0).all(), (name, level)  # no gap in any column
    assert len(lines(RAMPS)) == 2


def test_window_places_the_tiles(tmp_path, monkeypatch):
    """Two neighbouring tables come out side by side, and the clip drops boats outside."""
    def table(data_dir, te, tn, cfg):
        b = _boat()
        b["e"], b["n"] = te * 1000 + 500, tn * 1000 + 500
        return {"cells": np.full((shore.SIZE, shore.SIZE), te, np.uint8), "boats": b, "lamps": np.zeros((0, 3))}
    monkeypatch.setattr(shore, "cached_table", table)
    cells, fleet, _ = shore.window(Path("."), [(1, 1), (2, 1)], CFG, 1400.0, 2000.0, (2000, 2400))
    assert (cells[:, :1200] == 1).all() and (cells[:, 1200:] == 2).all()
    assert len(fleet) == 2
    clip = shapely.box(0, 0, 2000, 3000)
    assert len(shore.window(Path("."), [(1, 1), (2, 1)], CFG, 1400.0, 2000.0, (2000, 2400), clip)[1]) == 1


def test_disc_is_round():
    d = shore.disc(4)
    assert d.shape == (9, 9) and d[4, 0] and not d[0, 0]
    assert ndimage.label(d)[1] == 1
