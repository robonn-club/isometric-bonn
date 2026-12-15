"""Roof corners that stand far above their own house come back down to it.

A few buildings in the state's LoD2 data have a roof corner at the wrong height, up to 68 m
above the rest of the roof, and their walls follow it up as a tall tower. This module finds
them and brings those corners, and the wall corners that meet them, down to the nearest
sound corner of the same roof.

A corner counts as wrong only when all of these hold:
  - it belongs to a small part of the roof, with a gap of more than GAP_M below that part;
  - it stands more than GAP_M above everything the height model nDOM50 saw around it;
  - nDOM50 did see the rest of the roof, so the building itself is neither new nor gone.
Power masts are too thin for the height model and churches have real spires: both stay.

`citygml.load_tile` applies it, so every part of the renderer sees the same house. The
decision uses the building and the rasters around it only, never a render window.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from scipy.ndimage import maximum_filter

from .rasters import mosaic

VERSION = 1
GAP_M = 5.0  # between the rest of the roof and the part above it, and above the height model
AREA_M2 = 20.0  # the part above is at most this large ...
SHARE = 0.35  # ... or this share of the roof
SEEN_M = 2.5  # the rest of the roof lies at most this far above the height model (median)
REACH_M = 3.0  # how far around a corner the height model may have seen something as high
MASTS = "51002"  # ALKIS function group of masts and chimneys

ROOF, WALL, GROUND = 1, 2, 3  # citygml.KIND_*; that module imports this one


def splits(z: np.ndarray, area: np.ndarray):
    """Heights below which a small top part of a roof ends, lowest first.

    `z` is (k, 3), the corner heights of the roof triangles, and `area` (k,) their size on the
    ground. Each result is the height of the highest corner that still belongs to the rest."""
    levels = np.unique(z)
    for i in np.flatnonzero(np.diff(levels) > GAP_M):
        top = float((area * (z > levels[i]).mean(1)).sum())
        if top <= AREA_M2 or top <= SHARE * float(area.sum()):
            yield float(levels[i])


def wrong_above(roof: np.ndarray, seen) -> float | None:
    """The height above which a roof (k, 3, 3) is wrong, or None.

    `seen(e, n)` gives the highest surface the height model saw around each position."""
    p, q = roof[:, 1, :2] - roof[:, 0, :2], roof[:, 2, :2] - roof[:, 0, :2]
    area = np.abs(p[:, 0] * q[:, 1] - p[:, 1] * q[:, 0]) / 2
    z = roof[..., 2]
    limits = list(splits(z, area))
    if not limits:
        return None
    over = z - seen(roof[..., 0], roof[..., 1])
    for limit in limits:
        top = z > limit
        if (over[top] > GAP_M).all() and np.median(over[~top]) <= SEEN_M:
            return limit
    return None


def lower(tri: np.ndarray, kind: np.ndarray, limit: float) -> np.ndarray:
    """One building's triangles with every corner above `limit` at the height of the nearest
    roof corner that is not above it."""
    out = tri.copy()
    good = tri[kind == ROOF].reshape(-1, 3)
    good = good[good[:, 2] <= limit]
    high = tri[..., 2] > limit
    for i, c in zip(*np.nonzero(high)):
        d = np.hypot(good[:, 0] - tri[i, c, 0], good[:, 1] - tri[i, c, 1])
        out[i, c, 2] = good[d <= d.min() + 0.01, 2].max()  # the higher one where two meet
    return out


def _seen(data_dir: Path, roof: np.ndarray):
    """The `seen` of wrong_above, read from nDOM50 and DGM1 around one roof."""
    pad = REACH_M + 2
    box = (roof[..., 0].min() - pad, roof[..., 1].min() - pad, roof[..., 0].max() + pad, roof[..., 1].max() + pad)
    above, ground = mosaic("ndom50", data_dir, *box), mosaic("dgm1", data_dir, *box)
    above.data = maximum_filter(above.data, size=2 * round(REACH_M / above.res) + 1)
    return lambda e, n: above.nearest(e, n) + ground.nearest(e, n)


def find(t: dict[str, np.ndarray], data_dir: Path) -> tuple[dict[str, np.ndarray], bool]:
    """The buildings of one tile with wrong corners: {"bld", "limit"}, and whether the height
    model was there for every building that needed a look."""
    from .churches import is_church
    bld, limit, complete = [], [], True
    roofs = np.flatnonzero(t["tri_kind"] == ROOF)
    roofs = roofs[np.argsort(t["tri_bld"][roofs], kind="stable")]
    ids, start = np.unique(t["tri_bld"][roofs], return_index=True)
    for b, own in zip(ids, np.split(roofs, start[1:])):
        roof = t["tri"][own]
        if np.ptp(roof[..., 2]) <= GAP_M:
            continue
        function = str(t["bld_function"][b])
        if function.startswith(MASTS) or is_church(function):
            continue
        try:
            z = wrong_above(roof, lambda e, n: _seen(data_dir, roof)(e, n))
        except FileNotFoundError:  # beyond the area that was fetched
            complete = False
            continue
        if z is not None:
            bld.append(int(b))
            limit.append(z)
    return {"bld": np.array(bld, np.int32), "limit": np.array(limit, np.float64)}, complete


def apply(t: dict[str, np.ndarray], table: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """The tile with the buildings of `table` put right: corners, roof normals and heights."""
    if len(table["bld"]) == 0:
        return t
    t = {**t, "tri": t["tri"].copy(), "poly_normal": t["poly_normal"].copy(), "bld_height": t["bld_height"].copy()}
    for b, limit in zip(table["bld"], table["limit"]):
        own = np.flatnonzero(t["tri_bld"] == b)
        old, kind = t["tri"][own], t["tri_kind"][own]
        new = lower(old, kind, limit)
        t["tri"][own] = new
        for poly in np.unique(t["tri_poly"][own][(new != old).any((1, 2)) & (kind == ROOF)]):
            part = t["tri"][(t["tri_poly"] == poly)]
            normal = np.cross(part[:, 1] - part[:, 0], part[:, 2] - part[:, 0])
            normal = (normal * np.where(normal[:, 2:] < 0, -1, 1)).sum(0)  # roofs face up
            length = np.linalg.norm(normal)
            t["poly_normal"][poly] = normal / length if length > 1e-9 else (0, 0, 1)
        if not np.isnan(t["bld_height"][b]):  # citygml.fill_heights adds a missing one
            t["bld_height"][b] = new[kind == ROOF][..., 2].max() - new[..., 2].min()
    return t


def mended(t: dict[str, np.ndarray], data_dir: Path, source: Path) -> dict[str, np.ndarray]:
    """`apply` with the table of `find`, which is kept next to `source`, the tile's cache."""
    if len(t["tri"]) == 0:
        return t
    path = source.parent / "mend" / f"{source.stem}_v{VERSION}.npz"
    if path.exists() and path.stat().st_mtime >= source.stat().st_mtime:
        with np.load(path) as z:
            return apply(t, {k: z[k] for k in z.files})
    table, complete = find(t, data_dir)
    if complete:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")  # parallel workers never clash
        np.savez(tmp, **table)
        tmp.replace(path)
    return apply(t, table)
