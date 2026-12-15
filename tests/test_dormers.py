"""Dormers: the small roof boxes LoD2 lacks come back from the height model."""

import numpy as np
import yaml

from isometric_bonn import citygml, dormers
from isometric_bonn.cli import ROOT
from isometric_bonn.rasters import Grid
from isometric_bonn.style import _windows

CFG = yaml.safe_load((ROOT / "style" / "style.yaml").read_text())["render"]
GROUND = 50.0


def _house(bump=None, nir=60.0, flat=False):
    """A 12 x 10 m house, ground at 50 m, eaves 6 m and ridge 10 m above ground along the
    east-west axis (a gable roof: a south face and a north face), or a flat roof at 6 m.
    `bump` is (e0, n0, e1, n1, height above the roof) added to the height model; `nir` is
    the photo's infrared there (high = a plant)."""
    e0, e1, n0, n1, ridge_n = 1000.0, 1012.0, 2000.0, 2010.0, 2005.0
    eave, top = GROUND + 6.0, GROUND + (6.0 if flat else 10.0)
    sw, se, nw, ne = (e0, n0, eave), (e1, n0, eave), (e0, n1, eave), (e1, n1, eave)
    rw, re = (e0, ridge_n, top), (e1, ridge_n, top)
    tri = np.array([[sw, se, re], [sw, re, rw], [rw, re, ne], [rw, ne, nw]], np.float64)
    poly = np.array([0, 0, 1, 1])
    slope = 4.0 / 5.0 if not flat else 0.0
    ns = np.array([0.0, -slope, 1.0]) / np.hypot(slope, 1.0)
    nn = np.array([0.0, slope, 1.0]) / np.hypot(slope, 1.0)
    normal = np.array([ns, ns, nn, nn])
    res = 0.5
    ge, gn = 995.0, 2015.0
    rows, cols = int(20 / res), int(22 / res)
    rr, cc = np.mgrid[0:rows, 0:cols]
    e, n = ge + (cc + 0.5) * res, gn - (rr + 0.5) * res
    inside = (e > e0) & (e < e1) & (n > n0) & (n < n1)
    roof_h = 6.0 + (0.0 if flat else 4.0) * (1 - np.abs(n - ridge_n) / 5.0)
    ndom = np.where(inside, roof_h, 0.0).astype(np.float32)
    photo = np.zeros((rows, cols, 4), np.uint8)
    photo[...] = (100, 100, 100, 60)
    if bump is not None:
        b0, m0, b1, m1, h = bump
        on = (e > b0) & (e < b1) & (n > m0) & (n < m1)
        ndom[on] = roof_h[on] + h
        photo[on, 3] = nir
    nd = Grid(ndom, ge, gn, res)
    dg = Grid(np.full((22, 24), GROUND, np.float32), ge - 1, gn + 1, 1.0)
    dop = Grid(photo, ge, gn, res)
    kinds = np.full(4, citygml.KIND_ROOF, np.uint8)
    return dormers.find(tri, np.zeros(4, np.int64), kinds, poly, normal, nd, dg, dop, CFG)


def test_a_rise_on_the_roof_becomes_one_dormer():
    bld, tris, kinds, normals, faces = _house(bump=(1004, 2001.0, 1007, 2003.5, 1.8))
    assert len(bld) == 1 and bld[0] == 0
    t, k, nrm = tris[0], kinds[0], normals[0]
    front = t[k == citygml.KIND_WALL]
    assert len(front) == 2 and np.allclose(nrm[k == citygml.KIND_WALL], [0, -1, 0], atol=1e-6)  # faces down the slope
    # It stands on the south face, inside the house, and below the ridge.
    assert t[..., 0].min() >= 1000.3 - 1e-6 and t[..., 0].max() <= 1011.7 + 1e-6
    assert t[..., 1].min() >= 2000.3 - 1e-6 and t[..., 1].max() <= 2005.0
    assert t[..., 2].max() <= GROUND + 10.0 - dormers.RIDGE_GAP_M + 1e-6
    roof = t[(k == citygml.KIND_ROOF) & (nrm[:, 2] > 0.5)]
    assert len(roof) == 2  # the shed roof on top


def test_a_tree_over_the_roof_is_no_dormer():
    assert len(_house(bump=(1004, 2001.0, 1007, 2003.5, 1.8), nir=200.0)[0]) == 0


def test_a_chimney_is_no_dormer():
    assert len(_house(bump=(1005, 2002.0, 1006, 2003.0, 1.8))[0]) == 0


def test_a_stairwell_on_a_flat_roof_is_no_dormer():
    assert len(_house(bump=(1004, 2002.0, 1007, 2005.0, 2.5), flat=True)[0]) == 0


def test_a_plain_roof_has_no_dormers():
    assert len(_house()[0]) == 0


def _tab(gid="x"):
    bld, tris, kinds, normals, faces = _house(bump=(1004, 2001.0, 1007, 2003.5, 1.8))
    return {"gid": np.repeat(np.array([gid]), dormers.TRIS), "tri": tris.reshape(-1, 3, 3),
            "kind": kinds.reshape(-1), "normal": normals.reshape(-1, 3), "face": faces.reshape(-1)}


def test_tables_join_the_window_buildings_once():
    b = {"bld_gmlid": np.array(["w", "x"]), "tri": np.zeros((2, 3, 3)), "tri_bld": np.array([0, 1], np.int32),
         "tri_kind": np.full(2, citygml.KIND_ROOF, np.uint8), "tri_normal": np.zeros((2, 3), np.float32),
         "tri_poly": np.array([0, 1], np.int64)}
    # The same building listed in two LoD2 tiles: its dormer joins once; "z" is not here.
    out = dormers.apply(b, [((367, 5618), _tab()), ((367, 5619), _tab()), ((368, 5618), _tab("z"))])
    assert len(out["tri"]) == 2 + dormers.TRIS
    assert (out["tri_bld"][2:] == 1).all() and (out["tri_poly"][2:] <= dormers.POLY_TOP).all()
    assert len(np.unique(out["tri_poly"][2:])) == dormers.FACES
    assert out["tri_normal"].dtype == np.float32


def test_a_dormer_front_gets_one_window():
    # A 2 m wide, 1.6 m high front (scene.wall_coords negates a dormer front's length).
    u = np.tile(np.linspace(0.05, 1.95, 20), (16, 1))
    h = np.repeat(np.linspace(0.65, 2.15, 16)[:, None], 20, 1)  # 0.6 m below the roof line up to the top
    walls = np.ones_like(u, bool)
    layers = {"wall_u": u, "wall_h": h, "wall_len": np.full_like(u, -2.0)}
    win, sill, row, col = _windows(layers, walls, np.full(u.shape, "home"))
    assert win.any() and not sill.any()
    cols = np.flatnonzero(win.any(0))
    assert abs((u[0, cols].min() + u[0, cols].max()) / 2 - 1.0) < 0.15  # centred
    assert h[win].min() >= 0.85
    assert (row[win] == row[win][0]).all() and (col[win] == col[win][0]).all()  # one window
