"""Roof corners at impossible heights come down; masts, spires and real towers stay."""

import numpy as np
import pytest

from isometric_bonn import mend
from isometric_bonn.rasters import Grid

ROOF, WALL, GROUND = mend.ROOF, mend.WALL, mend.GROUND


def quad(a, b, c, d):
    return [[a, b, c], [a, c, d]]


def house(top: float, side: float = 2.0):
    """A flat 12 m x 10 m roof at 70 m on ground at 60 m, with a small part of it at `top`."""
    s = side
    roof = quad((s, 0, 70), (12, 0, 70), (12, 10, 70), (s, 10, 70)) + quad((0, s, 70), (s, s, 70), (s, 10, 70), (0, 10, 70))
    small = quad((0, 0, top), (s, 0, top), (s, s, top), (0, s, top))
    wall = quad((0, 0, 60), (s, 0, 60), (s, 0, top), (0, 0, top))
    ground = quad((0, 0, 60), (12, 0, 60), (12, 10, 60), (0, 10, 60))
    tri = np.array(roof + small + wall + ground, dtype=float) + (365400.0, 5620400.0, 0.0)
    poly = np.repeat(np.arange(5), 2)
    kind = np.array([ROOF] * 6 + [WALL] * 2 + [GROUND] * 2, np.uint8)
    normal = np.array([(0, 0, 1), (0, 0, 1), (0.6, 0, 0.8), (0, -1, 0), (0, 0, -1)], np.float32)
    return tri, kind, poly, normal


def tile(top, function="31001_1000", side=2.0):
    tri, kind, poly, normal = house(top, side)
    return {"tri": tri, "tri_bld": np.zeros(len(tri), np.int32), "tri_kind": kind, "tri_poly": poly.astype(np.int32),
            "poly_normal": normal, "bld_gmlid": np.array(["A"]), "bld_function": np.array([function]),
            "bld_rooftype": np.array(["1000"]), "bld_height": np.array([70.0], np.float32)}


@pytest.fixture
def heights(monkeypatch):
    """Stand-in rasters: flat ground at 60 m, and the house as high as the test says."""
    seen = {"house": 10.0, "corner": 10.0}

    def mosaic(key, data_dir, e_min, n_min, e_max, n_max):
        if key == "dgm1":
            return Grid(np.full((60, 60), 60.0, np.float32), 365370.0, 5620430.0, 1.0)
        a = np.zeros((120, 120), np.float32)  # 0.5 m cells, the north edge at 5620430
        a[40:60, 60:84] = seen["house"]
        a[56:60, 60:64] = seen["corner"]
        return Grid(a, 365370.0, 5620430.0, 0.5)

    monkeypatch.setattr(mend, "mosaic", mosaic)
    return seen


def run(t, tmp_path):
    table, complete = mend.find(t, tmp_path)
    assert complete
    return mend.apply(t, table)


def test_spike_comes_down_with_its_walls(heights, tmp_path):
    t = tile(top=130.0)
    m = run(t, tmp_path)
    assert m["tri"][..., 2].max() == 70.0 and t["tri"][..., 2].max() == 130.0  # the input is left alone
    moved = (m["tri"] != t["tri"]).any(-1)
    assert (t["tri"][moved][:, 2] == 130.0).all()  # nothing else moved, and nothing moved sideways
    assert np.array_equal(m["tri"][..., :2], t["tri"][..., :2])
    assert np.allclose(m["poly_normal"][2], (0, 0, 1)) and np.allclose(m["poly_normal"][3], (0, -1, 0))
    assert m["bld_height"][0] == 10.0
    t["bld_height"][0] = np.nan  # no published height: citygml.fill_heights adds it
    assert np.isnan(run(t, tmp_path)["bld_height"][0])


@pytest.mark.parametrize("case", ["mast", "church", "seen", "new", "low", "large"])
def test_real_heights_stay(case, heights, tmp_path):
    t = tile(top=73.0 if case == "low" else 130.0, side=9.0 if case == "large" else 2.0,
             function={"mast": "51002_1251", "church": "31001_3041"}.get(case, "31001_1000"))
    if case == "seen":
        heights["corner"] = 69.0  # a tower the height model knows
    if case == "new":
        heights["house"] = heights["corner"] = 0.0  # built after the flight
    assert np.array_equal(run(t, tmp_path)["tri"], t["tri"])


def test_table_is_kept_only_when_the_height_model_was_there(heights, tmp_path, monkeypatch):
    source = tmp_path / "norm" / "lod2_32_365_5620_1.npz"
    source.parent.mkdir()
    t = tile(top=130.0)
    np.savez(source, **t)
    good = mend.mosaic

    def missing(*a):
        raise FileNotFoundError

    monkeypatch.setattr(mend, "mosaic", missing)
    assert mend.mended(t, tmp_path, source)["tri"].max(axis=(0, 1))[2] == 130.0
    assert not (source.parent / "mend").exists()
    monkeypatch.setattr(mend, "mosaic", good)
    assert mend.mended(t, tmp_path, source)["tri"].max(axis=(0, 1))[2] == 70.0
    monkeypatch.setattr(mend, "mosaic", missing)  # the table answers from now on
    assert mend.mended(t, tmp_path, source)["tri"].max(axis=(0, 1))[2] == 70.0
