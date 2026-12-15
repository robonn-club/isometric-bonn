"""The comparison page for an area: out/<area>/demo/.

The page template is viewer/demo.html. Its {{placeholders}} are filled with the area's
numbers, label positions and the two self-hosted fonts (inlined, so the page makes no
third-party requests). Two files come out: index.html to open locally, and page.html,
the same content without the document wrapper, for publishing as a preview.
"""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path

import numpy as np
from PIL import Image

from .projection import Camera
from .rasters import mosaic

IMAGES = ("ramp", "flat", "photo")
# One small file on this repository's branch `weather`, renewed every 15 minutes (weather/README.md).
WEATHER_URL = "https://raw.githubusercontent.com/robonn-club/isometric-bonn/weather/weather.json"
# GitHub's form for a new issue, which the page can fill with a visitor's comment and drawing.
# Empty: "Suggest a change" is switched off. On: "https://github.com/robonn-club/isometric-bonn/issues/new"
ISSUES_URL = ""


def _font(path: Path) -> str:
    return "data:font/woff2;base64," + base64.b64encode(path.read_bytes()).decode()


def build_demo(area: dict, style: dict, ramps: dict, root: Path, out: Path) -> Path:
    meta = json.loads((out / "layers.json").read_text())
    cam = Camera(meta["px_per_m"])
    ox, oy = meta["origin_px"]
    data = root / "data"
    labels = []
    for lab in area.get("labels", []):
        e, n = lab["at"]
        z = float(mosaic("dgm1", data, e - 2, n - 2, e + 2, n + 2).bilinear(e, n)) + lab.get("up", 0)
        x, y = cam.screen(e, n, z)
        labels.append({"name": lab["name"], "x": round(float(x) - ox), "y": round(float(y) - oy)})

    demo = out / "demo"
    demo.mkdir(parents=True, exist_ok=True)
    for look in IMAGES:
        for suffix in ("", "-half"):
            shutil.copy(out / f"{look}{suffix}.png", demo / f"{look}{suffix}.png")
    ramp = np.asarray(Image.open(out / "ramp.png").convert("RGB"))
    tiles = sorted((out / "tiles" / "ramp").glob("*.webp"))
    tile_kb = sum(p.stat().st_size for p in tiles) / max(len(tiles), 1) / 1024
    manifest = json.loads((data / "manifest.json").read_text())
    data_mb = sum(f["size"] for f in manifest["files"].values()) / 1e6

    w, h = meta["size_px"]
    values = {
        "title": area.get("title", area["name"]),
        "width": w, "height": h,
        "area_km2": f"{w * h / (cam.px_per_m ** 2) / 1e6:.2f}".rstrip("0").rstrip("."),
        "px_per_m": f"{cam.px_per_m:g}",
        "metres_per_px": f"{1 / cam.px_per_m:g}",
        "buildings": f"{meta['buildings']:,}",
        "triangles": f"{meta['triangles'] / 1e6:.1f}",
        "render_s": f"{meta['render_seconds']:.0f}",
        "colours": len(np.unique(ramp.reshape(-1, 3), axis=0)),
        "palette": sum(len(v) for v in ramps.values()),
        "tiles": len(tiles), "tile_kb": f"{tile_kb:.0f}",
        "bonn_mb": f"{2150 * 4 / 3 * tile_kb / 1024:.0f}",
        "data_files": len(manifest["files"]), "data_mb": f"{data_mb:.0f}",
        "sun_az": f"{style['sun']['azimuth']:g}", "sun_el": f"{style['sun']['elevation']:g}",
        "labels": json.dumps(labels, ensure_ascii=False),
        # The comparison crops show the first label (the Schloss) at 2x, a little above centre.
        "crop_x": 2 * labels[0]["x"] if labels else w,
        "crop_y": 2 * labels[0]["y"] + 50 if labels else h,
        "crop_w": 2 * w, "crop_h": 2 * h,
        "font_display": _font(root / "viewer" / "fonts" / "outfit-var.woff2"),
        "font_body": _font(root / "viewer" / "fonts" / "manrope-var.woff2"),
    }
    page = (root / "viewer" / "demo.html").read_text()
    for k, v in values.items():
        page = page.replace("{{" + k + "}}", str(v))
    if "{{" in page:
        raise ValueError("unfilled placeholder in viewer/demo.html: " + page[page.index("{{"):][:40])
    (demo / "page.html").write_text(page)
    doc = ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
           '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
           '</head>\n<body>\n' + page + '\n</body>\n</html>\n')
    (demo / "index.html").write_text(doc)
    return demo / "index.html"


def _fill(template: str, values: dict) -> str:
    for k, v in values.items():
        template = template.replace("{{" + k + "}}", str(v))
    if "{{" in template:
        raise ValueError("unfilled placeholder: " + template[template.index("{{"):][:40])
    return template


def _wrap(page: str) -> str:
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
            '</head>\n<body>\n' + page + '\n</body>\n</html>\n')


def city_buildings(data_dir: Path, poly, tiles) -> int:
    """Buildings whose footprint centre lies in the city (counted once, from LoD2)."""
    import shapely

    from . import citygml
    from .fetch import local_file
    seen = set()
    for te, tn in tiles:
        try:
            t = citygml.load_tile(data_dir, local_file(data_dir, "lod2", te, tn))
        except FileNotFoundError:
            continue
        g = t["tri_kind"] == citygml.KIND_GROUND
        nb = len(t["bld_gmlid"])
        c = t["tri"][g].mean(1)
        cnt = np.bincount(t["tri_bld"][g], minlength=nb)
        ce = np.bincount(t["tri_bld"][g], weights=c[:, 0], minlength=nb) / np.maximum(cnt, 1)
        cn = np.bincount(t["tri_bld"][g], weights=c[:, 1], minlength=nb) / np.maximum(cnt, 1)
        inside = (cnt > 0) & shapely.contains_xy(poly, ce, cn)
        seen.update(t["bld_gmlid"][inside].tolist())
    return len(seen)


def build_city_viewer(area: dict, style: dict, root: Path, out: Path, look: str = "ramp",
                      pack_preview: bool = True) -> dict:
    """The city viewer: out/<area>/viewer/index.html over the 512 px tiles, and
    out/<area>/preview/page.html over 2048 px sheets (fewer files, for a hosted preview)."""
    import datetime as dt

    import yaml

    from . import city, night, search
    from .projection import TILE, Camera, tile_origin
    from .tiles import pack, tile_names

    data = root / "data"
    cam = Camera(float(style["camera"]["px_per_m"]))
    poly = city.boundary(data, area.get("municipality", "05314000"))
    tiles_root = out / "tiles" / look
    levels = {int(d.name): sorted(tile_names(d)) for d in tiles_root.iterdir() if d.name.isdigit()}
    xs = [x for x, _ in levels[0]]
    ys = [y for _, y in levels[0]]
    bounds = [min(xs) * TILE, min(ys) * TILE, (max(xs) + 1) * TILE, (max(ys) + 1) * TILE]
    # The page is the map alone, so a label only places the opening view. Only that one is
    # computed: it needs data around one point, so the site rebuilds without the full download.
    labs = area.get("labels", [])
    first = next((lab for lab in labs if lab["name"] == "Zentrum"), labs[0] if labs else None)
    start_label = city.label_points({"labels": [first]}, cam, data)[0] if first else None
    start = {"x": start_label["x"] if start_label else (bounds[0] + bounds[2]) // 2,
             "y": start_label["y"] + 300 if start_label else (bounds[1] + bounds[3]) // 2, "scale": 0.5}
    prog = city.load_progress(out)
    wins = prog["done"]
    manifest = json.loads((data / "manifest.json").read_text())
    lod2 = [(int(n.split("_")[2]), int(n.split("_")[3])) for n, f in manifest["files"].items() if f["product"] == "lod2"]
    size = sum(f.stat().st_size for f in tiles_root.rglob("*.webp"))
    values = {
        "area_km2": f"{poly.area / 1e6:.0f}",
        "buildings": f"{city_buildings(data, poly, lod2):,}",
        "windows": len(wins),
        "hours": f"{sum(w['seconds'] for w in wins.values()) / 3600:.1f}",
        "tiles": f"{len(levels[0]):,}",
        "size_mb": f"{size / 1e6:.0f}",
        "data_gb": f"{sum(f['size'] for f in manifest['files'].values()) / 1e9:.1f}",
        "date": dt.date.today().isoformat(),
        "bounds": json.dumps(bounds),
        "start": json.dumps(start),
        "px_per_m": f"{cam.px_per_m:g}",
        "origin": json.dumps([int(v) for v in tile_origin(cam)]),
    }
    template = (root / "viewer" / "city.html").read_text()  # the map, one menu button, one Impressum link

    # The search index sits next to the page; the viewer fetches it when the menu first opens.
    (out / "viewer").mkdir(parents=True, exist_ok=True)
    search.write(search.build(data, area, cam, area.get("municipality", "05314000")), out / "viewer" / "search.json")
    # The night swap: each tile colour's night colour and lit colour (night.py).
    ramps = yaml.safe_load((root / "style" / "palette.yaml").read_text())["ramps"]
    swap = night.palette(ramps, style["look"]["night"])
    (out / "viewer" / "palette.json").write_text(json.dumps(swap, separators=(",", ":")))
    local = dict(values, tile_px=TILE, url=f"../tiles/{look}/{{z}}/{{x}}_{{y}}.webp", search_url="search.json",
                 palette_url="palette.json", weather_url=WEATHER_URL, issues_url=ISSUES_URL,
                 levels=json.dumps({str(k): [f"{x}_{y}" for x, y in v] for k, v in levels.items()}))
    (out / "viewer" / "index.html").write_text(_wrap(_fill(template, local)))

    if not pack_preview:
        return {"viewer": out / "viewer" / "index.html", "values": values}
    pack_dir = out / "preview" / "pack"
    sheets = pack(tiles_root, pack_dir)
    budget = area.get("preview_mb")
    if budget:
        sheets = preview_subset(sheets, pack_dir, start, TILE * 4, float(budget))
    prev = dict(values, tile_px=TILE * 4, url="pack/{z}/{x}_{y}.webp", search_url="", palette_url="", weather_url="",
                issues_url="",
                levels=json.dumps({str(k): [f"{x}_{y}" for x, y in v] for k, v in sheets.items()}))
    page = _fill(template, prev)
    (out / "preview" / "page.html").write_text(page)
    (out / "preview" / "index.html").write_text(_wrap(page))
    files = [pack_dir / str(lv) / f"{x}_{y}.webp" for lv, v in sorted(sheets.items()) for x, y in v]
    (out / "preview" / "files.txt").write_text("".join(f"{f.relative_to(out / 'preview')}\n" for f in files))
    return {"viewer": out / "viewer" / "index.html", "preview": out / "preview" / "page.html",
            "sheets": len(files), "sheet_mb": sum(f.stat().st_size for f in files) / 1e6, "values": values}


def preview_subset(sheets: dict, pack_dir: Path, centre: dict, sheet_px: int, budget_mb: float) -> dict:
    """The sheets a size-limited preview carries: every sheet of level 1 and coarser, and the
    level-0 sheets nearest the centre while the total stays within budget_mb. Where level 0 is
    left out, the viewer enlarges the next coarser sheet."""
    def size(lv, x, y):
        return (pack_dir / str(lv) / f"{x}_{y}.webp").stat().st_size

    keep = {lv: sorted(v) for lv, v in sheets.items() if lv > 0}
    used = sum(size(lv, x, y) for lv, v in keep.items() for x, y in v)
    cx, cy = centre["x"] / sheet_px, centre["y"] / sheet_px
    near = sorted(sheets.get(0, []), key=lambda t: ((t[0] + 0.5 - cx) ** 2 + (t[1] + 0.5 - cy) ** 2, t))
    chosen = []
    for x, y in near:
        s = size(0, x, y)
        if used + s > budget_mb * 1e6:
            break
        chosen.append((x, y))
        used += s
    keep[0] = sorted(chosen)
    return dict(sorted(keep.items()))


def build_site(root: Path, out_root: Path, look: str = "ramp", limit_mb: float = 1000) -> Path:
    """The public site, ready for GitHub Pages: out/site/ and out/site.tar.gz.

    index.html is the city map over the 512 px tiles in tiles/, and poppelsdorf/ holds the
    comparison page, reached by its address only.
    Everything is relative, so the site works under any path, such as
    https://robonn-club.github.io/isometric-bonn/. The archive goes into a GitHub Release;
    .github/workflows/pages.yml deploys it. Tiles never enter git.
    """
    import os
    import tarfile

    import yaml

    style = yaml.safe_load((root / "style" / "style.yaml").read_text())
    area = yaml.safe_load((root / "areas" / "bonn.yaml").read_text())
    city_out = out_root / area["name"]
    site = out_root / "site"
    if site.exists():
        shutil.rmtree(site)
    (site / "poppelsdorf").mkdir(parents=True)

    # Tiles: hard links when possible (same disk, no extra space), copies otherwise.
    src = city_out / "tiles" / look
    for f in src.rglob("*.webp"):
        dst = site / "tiles" / f.relative_to(src)
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(f, dst)
        except OSError:
            shutil.copy2(f, dst)

    # The city page, pointing at tiles/ and linking the comparison page.
    res = build_city_viewer(area, style, root, city_out, look=look, pack_preview=False)
    page = (city_out / "viewer" / "index.html").read_text()
    page = page.replace(f"../tiles/{look}/{{z}}/{{x}}_{{y}}.webp", "tiles/{z}/{x}_{y}.webp")
    (site / "index.html").write_text(page)
    shutil.copy2(city_out / "viewer" / "search.json", site / "search.json")
    shutil.copy2(city_out / "viewer" / "palette.json", site / "palette.json")

    # The Poppelsdorf comparison page, linking back to the city.
    demo = out_root / "poppelsdorf" / "demo"
    for f in demo.glob("*.png"):
        shutil.copy2(f, site / "poppelsdorf" / f.name)
    p = (demo / "index.html").read_text()
    p = p.replace("<!-- city-link -->", ' See <a href="../">all of Bonn</a>.')
    (site / "poppelsdorf" / "index.html").write_text(p)

    size = sum(f.stat().st_size for f in site.rglob("*") if f.is_file())
    if size > limit_mb * 1e6:
        raise ValueError(f"site is {size / 1e6:.0f} MB, over the {limit_mb:.0f} MB limit of GitHub Pages")
    archive = out_root / "site.tar.gz"
    with tarfile.open(archive, "w:gz", compresslevel=6) as tar:
        for f in sorted(site.rglob("*")):
            if f.is_file():
                tar.add(f, arcname=str(f.relative_to(site)))
    files = sum(1 for f in site.rglob("*") if f.is_file())
    print(f"site: {site} ({files} files, {size / 1e6:.0f} MB); archive {archive} ({archive.stat().st_size / 1e6:.0f} MB)")
    print(f"buildings {res['values']['buildings']}, tiles {res['values']['tiles']}")
    return archive
