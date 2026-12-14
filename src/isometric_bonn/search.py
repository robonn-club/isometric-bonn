"""The map's search index: Bonn's named districts, streets, places and buildings.

Everything comes from data the render already has, so search needs no outside service:

- districts: the cadastre's 21 Gemarkungen (layer KatasterBezirk);
- streets, squares and paths, and named parks, cemeteries, waters and sports grounds: the names
  in the land-use layer (Nutzung);
- buildings: the names the cadastre gives public buildings (GebauedeBauwerk), such as churches,
  schools, museums and clinics. Homes are left out, even when named;
- the labels in areas/<area>.yaml.

Only the columns geometrie, name, nutzart, art and funktion are read. Addresses, parcels and
every other column never are, so the index holds names and positions only.

Each entry is [name, kind, district, x, y]: x and y are level-0 pixels of the Bonn tile grid
(as the viewer counts them), at the ground height LoD2 gives nearby.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
import shapely
from scipy.spatial import cKDTree

from . import citygml
from .landuse import _gpkg_path, _gpkg_wkb
from .projection import Camera, tile_origin

KINDS = ("district", "label", "building", "place", "street")  # the order results are listed in
STREET_USES = ("Straßenverkehr", "Weg", "Platz")
HOMES = ("Wohngebäude", "Gemischt genutztes Gebäude mit Wohnen", "Wohnheim", "Bauernhaus",
         "Wohn- und Geschäftsgebäude", "Wohn- und Bürogebäude", "Wohn- und Betriebsgebäude")
SAME_PLACE_M = 400.0  # pieces of one name closer than this are one place
DEFAULT_Z = 60.0      # metres above NHN, when no building is near


def build(data_dir: Path, area: dict, cam: Camera, key: str = "05314000") -> list[list]:
    """The index entries for one municipality, sorted by kind and name."""
    con = sqlite3.connect(f"file:{_gpkg_path(data_dir, key)}?mode=ro", uri=True)
    try:
        rows = _rows(con)
    finally:
        con.close()
    districts = [(name, geom) for kind, name, geom in rows if kind == "district"]
    places = [(kind, name, geom) for kind, name, geom in rows if kind != "district"]
    points = []  # (name, kind, e, n)
    for name, geom in districts:
        p = geom.point_on_surface()
        points.append((name, "district", p.x, p.y))
    for kind, name, pieces in _merge(places):
        # Put the point on the largest piece: the street itself, the park's main lawn.
        big = max(pieces, key=lambda g: (g.area, g.length))
        p = big.point_on_surface()
        points.append((name, kind, p.x, p.y))
    for lab in area.get("labels", []):
        if "at" in lab:
            e, n = lab["at"]
        else:
            from .geo import lonlat_to_utm32
            e, n = lonlat_to_utm32(*lab["lonlat"])
        points.append((lab["name"], "label", float(e), float(n)))
    if not points:
        return []
    e = np.array([p[2] for p in points])
    n = np.array([p[3] for p in points])
    z = ground_heights(data_dir, e, n)
    sx, sy = cam.screen(e, n, z)
    x0, y0 = tile_origin(cam)
    dist_geom = [g for _, g in districts]
    dist_name = [nm for nm, _ in districts]
    out = []
    for (name, kind, pe, pn), x, y in zip(points, np.rint(sx - x0), np.rint(sy - y0)):
        d = "" if kind == "district" else _district_of(pe, pn, dist_geom, dist_name)
        out.append([name, kind, d, int(x), int(y)])
    out.sort(key=lambda r: (KINDS.index(r[1]), r[0].casefold(), r[2], r[3], r[4]))
    return out


def write(entries: list[list], path: Path) -> Path:
    """The index as compact JSON, with the order of an entry's fields."""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {"fields": ["name", "kind", "district", "x", "y"], "kinds": list(KINDS), "entries": entries}
    path.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
    return path


def _rows(con) -> list[tuple[str, str, object]]:
    """(kind, name, geometry) for every named district, land use and public building."""
    out = []
    for name, blob in con.execute(
            "SELECT name, geometrie FROM KatasterBezirk WHERE art = 'Gemarkung' AND name IS NOT NULL"):
        out.append(("district", name.strip(), shapely.from_wkb(_gpkg_wkb(blob))))
    for name, use, blob in con.execute("SELECT name, nutzart, geometrie FROM Nutzung WHERE name IS NOT NULL"):
        kind = "street" if use in STREET_USES else "place"
        out.append((kind, name.strip(), shapely.from_wkb(_gpkg_wkb(blob))))
    for name, func, blob in con.execute(
            "SELECT name, funktion, geometrie FROM GebauedeBauwerk WHERE name IS NOT NULL"):
        if func in HOMES:
            continue
        out.append(("building", name.strip(), shapely.from_wkb(_gpkg_wkb(blob))))
    return [r for r in out if r[1] and r[2] is not None and not r[2].is_empty]


def _merge(rows) -> list[tuple[str, str, list]]:
    """Pieces of the same kind and name join when closer than SAME_PLACE_M; two streets of one
    name in different parts of the city stay two entries."""
    groups: dict[tuple[str, str], list] = {}
    for kind, name, geom in rows:
        groups.setdefault((kind, name), []).append(geom)
    out = []
    for (kind, name), geoms in sorted(groups.items()):
        parent = list(range(len(geoms)))
        if len(geoms) > 1:
            tree = shapely.STRtree(geoms)
            for i, j in zip(*tree.query(geoms, predicate="dwithin", distance=SAME_PLACE_M)):
                parent[_root(parent, int(i))] = _root(parent, int(j))
        clusters: dict[int, list] = {}
        for i, g in enumerate(geoms):
            clusters.setdefault(_root(parent, i), []).append(g)
        for pieces in clusters.values():
            out.append((kind, name, pieces))
    return out


def _root(parent: list[int], i: int) -> int:
    """The cluster that piece i belongs to (union-find, with path halving)."""
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def _district_of(e, n, geoms, names) -> str:
    for g, name in zip(geoms, names):
        if shapely.contains_xy(g, e, n):
            return name
    return ""


def ground_heights(data_dir: Path, e: np.ndarray, n: np.ndarray, k: int = 8) -> np.ndarray:
    """Ground height at each point: the median of the k nearest LoD2 ground triangles (the
    normalised LoD2 cache is all the site build has; raw terrain may be gone)."""
    pts, zs = [], []
    for f in sorted((data_dir / "norm").glob("lod2_*.npz")):
        with np.load(f) as z:
            t = {"tri": z["tri"], "tri_kind": z["tri_kind"]}
        g = t["tri_kind"] == citygml.KIND_GROUND
        if not g.any():
            continue
        c = t["tri"][g].mean(1)
        pts.append(c[:, :2])
        zs.append(c[:, 2])
    if not pts:
        return np.full(len(e), DEFAULT_Z)
    tree = cKDTree(np.concatenate(pts))
    z_all = np.concatenate(zs)
    dist, idx = tree.query(np.stack([e, n], 1), k=k)
    z = np.median(z_all[idx], axis=1)
    return np.where(dist[:, 0] < 1000, z, DEFAULT_Z)
