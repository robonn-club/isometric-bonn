"""Surveyed road and rail axes, from the state's topographic model (Basis-DLM).

The cadastre says which ground is road or rail. The Basis-DLM adds what lies on it: the
middle line of every road with its lanes, and for classified roads its measured width; the
middle line of every railway with its number of tracks.

The model covers all of North Rhine-Westphalia in one 4.7 GB archive, stored without
compression. So only the parts Bonn needs are read, by byte ranges: the table of contents,
the line shapes and the attribute rows of Bonn's lines. The result is kept in data/dlm/.
"""

from __future__ import annotations

import functools
import io
import json
import struct
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import shapely

from . import fetch

URL = fetch.BASE + "lm/akt/basis-dlm/basis-dlm_EPSG25832_Shape.zip"
LICENCE = "dl-de/zero-2-0 (confirm from metadata)"
VERSION = 1
REACH_M = 100.0  # lines this far beyond the boundary still count

# Where a line runs.
ON_GROUND, ON_BRIDGE, IN_TUNNEL = 0, 1, 2
MOTORWAY, FEDERAL, STATE, DISTRICT, LOCAL, OTHER = 1301, 1303, 1305, 1306, 1307, 9997
TUNNELS = ("1870", "1880")  # kinds of structure (BWF): tunnel or underpass, protective gallery


class Remote(io.RawIOBase):
    """A file on the server, read by byte ranges."""

    def __init__(self, url: str):
        fetch.check_robots(url)
        self.url, self.pos = url, 0
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": fetch.USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as r:
            self.size = int(r.headers["Content-Length"])
            self.modified = r.headers.get("Last-Modified", "")

    def range(self, start: int, stop: int) -> bytes:
        """Bytes start to stop (exclusive)."""
        req = urllib.request.Request(self.url, headers={"User-Agent": fetch.USER_AGENT,
                                                        "Range": f"bytes={start}-{stop - 1}"})
        with urllib.request.urlopen(req, timeout=300) as r:
            if r.status != 206:
                raise OSError(f"{self.url}: the server sent the whole file, not a part")
            data = r.read()
        if len(data) != stop - start:
            raise OSError(f"{self.url}: got {len(data)} of {stop - start} bytes")
        return data

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset + {0: 0, 1: self.pos, 2: self.size}[whence]
        return self.pos

    def readinto(self, buf):
        stop = min(self.pos + len(buf), self.size)
        if stop <= self.pos:
            return 0
        data = self.range(self.pos, stop)
        buf[: len(data)] = data
        self.pos = stop
        return len(data)


class Archive:
    """The members of a remote zip whose files are stored uncompressed."""

    def __init__(self, url: str):
        self.remote = Remote(url)
        with zipfile.ZipFile(io.BufferedReader(self.remote, 1 << 18)) as z:
            self.info = {i.filename: i for i in z.infolist()}

    def start(self, name: str) -> int:
        i = self.info[name]
        if i.compress_type != zipfile.ZIP_STORED:
            raise OSError(f"{name} is compressed in the archive; it can't be read in parts")
        head = self.remote.range(i.header_offset, i.header_offset + 30)
        return i.header_offset + 30 + sum(struct.unpack("<HH", head[26:30]))

    def read(self, name: str, a: int = 0, b: int | None = None) -> bytes:
        s, size = self.start(name), self.info[name].file_size
        return self.remote.range(s + a, s + (size if b is None else min(b, size)))


def shapes(shp: bytes, box):
    """(row, parts) of every line or polygon record of a shapefile that touches `box`."""
    o, row = 100, 0
    while o < len(shp):
        length = struct.unpack_from(">i", shp, o + 4)[0] * 2
        if struct.unpack_from("<i", shp, o + 8)[0] in (3, 5, 13, 15, 23, 25):
            x0, y0, x1, y1 = struct.unpack_from("<4d", shp, o + 12)
            if x0 < box[2] and x1 > box[0] and y0 < box[3] and y1 > box[1]:
                k, n = struct.unpack_from("<2i", shp, o + 44)
                cut = [*struct.unpack_from(f"<{k}i", shp, o + 52), n]
                xy = np.frombuffer(shp, "<f8", 2 * n, o + 52 + 4 * k).reshape(-1, 2)
                yield row, [xy[a:b] for a, b in zip(cut, cut[1:]) if b - a > 1]
        o += 8 + length
        row += 1


def fields(head: bytes):
    """Header length, row length and {name: (offset, length)} of a dBASE table."""
    _, start, width = struct.unpack("<IHH", head[4:12])
    out, at = {}, 1
    for k in range(32, start - 1, 32):
        out[head[k:k + 11].split(b"\0")[0].decode()] = (at, head[k + 16])
        at += head[k + 16]
    return start, width, out


def rows(archive: Archive, name: str, wanted, columns, gap: int = 400) -> dict[int, dict[str, str]]:
    """Some columns of the wanted rows, read in as few requests as their spread allows."""
    start, width, cols = fields(archive.read(name, 0, 8192))
    wanted, out, i = sorted(wanted), {}, 0
    while i < len(wanted):
        j = i
        while j + 1 < len(wanted) and wanted[j + 1] - wanted[j] < gap:
            j += 1
        data = archive.read(name, start + wanted[i] * width, start + (wanted[j] + 1) * width)
        for row in wanted[i:j + 1]:
            rec = data[(row - wanted[i]) * width:]
            out[row] = {c: rec[cols[c][0]:sum(cols[c])].decode("utf-8", "replace").strip() for c in columns}
        i = j + 1
    return out


def _number(text: str, missing: float = 0.0) -> float:
    try:
        v = float(text)
    except ValueError:
        return missing
    return v if v > 0 else missing  # -9998 and -9999 stand for "not recorded"


def build(poly, log=print) -> dict[str, np.ndarray]:
    """Read the axes near `poly` from the server."""
    ar = Archive(URL)
    area = poly.buffer(REACH_M)
    shapely.prepare(area)
    box = area.bounds
    log(f"  basis-dlm: reading Bonn's road and rail axes from {ar.remote.size / 1e9:.1f} GB on the server")

    def layer(name, columns):
        geo = {r: parts for r, parts in shapes(ar.read(name + ".shp"), box)
               if shapely.MultiLineString(parts).intersects(area)}
        return geo, rows(ar, name + ".dbf", geo, columns)

    tunnels = []
    for name in ("ver06_f", "ver06_l"):
        geo, att = layer(name, ("BWF",))
        for r, parts in geo.items():
            if att[r]["BWF"] in TUNNELS:
                g = shapely.polygons(parts[0]) if name.endswith("f") and len(parts[0]) > 3 else shapely.MultiLineString(parts)
                tunnels.append(shapely.make_valid(g).buffer(4))
    tunnel = shapely.union_all(tunnels) if tunnels else shapely.Polygon()

    def where(line, below) -> int:
        """A line that lies on a structure is in a tunnel or on a bridge."""
        if below != "1":
            return ON_GROUND
        return IN_TUNNEL if shapely.intersection(line, tunnel).length > 0.5 * line.length else ON_BRIDGE

    out = {}
    for key, name, cols in (("rail", "ver03_l", ("GLS", "BKT", "HDU_X")),
                            ("road", "ver01_l", ("BRF", "FSZ", "WDM", "HDU_X"))):
        geo, att = layer(name, cols)
        xy, at, a, b, c = [], [0], [], [], []
        for r in sorted(geo):
            for part in geo[r]:
                line = shapely.LineString(part)
                xy.append(part)
                at.append(at[-1] + len(part))
                c.append(where(line, att[r]["HDU_X"]))
                if key == "rail":
                    a.append(2 if att[r]["GLS"] == "2000" else 1)
                    b.append(att[r]["BKT"] == "1200")  # light rail or tram only
                else:
                    a.append((_number(att[r]["BRF"]), _number(att[r]["FSZ"])))
                    b.append(int(_number(att[r]["WDM"], OTHER)))
        out |= {f"{key}_xy": np.concatenate(xy), f"{key}_at": np.array(at), f"{key}_where": np.array(c, np.uint8)}
        if key == "rail":
            out |= {"rail_tracks": np.array(a, np.uint8), "rail_tram": np.array(b, bool)}
        else:
            out |= {"road_width": np.array(a)[:, 0], "road_lanes": np.array(a)[:, 1], "road_class": np.array(b)}
    out["source"] = np.array(json.dumps({"url": URL, "modified": ar.remote.modified}))
    return out


def path(data_dir: Path) -> Path:
    return data_dir / "dlm" / f"axes_bonn_v{VERSION}.npz"


def load(data_dir: Path) -> dict:
    """The axes near Bonn: for `rail` and `road`, "<key>_lines" as shapely lines with their
    attributes. Fetched on first use."""
    return _load(path(data_dir), data_dir)


@functools.lru_cache(maxsize=2)
def _load(file: Path, data_dir: Path) -> dict:
    if not file.exists():
        from . import city
        tab = build(city.boundary(data_dir))
        file.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(file, **tab)
        fetch.record(data_dir, file, "basis-dlm", URL, LICENCE, json.loads(str(tab["source"]))["modified"])
    with np.load(file) as f:
        tab = {k: f[k] for k in f.files}
    for key in ("rail", "road"):
        at = tab[f"{key}_at"]
        tab[f"{key}_lines"] = shapely.linestrings(tab[f"{key}_xy"], indices=np.repeat(np.arange(len(at) - 1), np.diff(at)))
    return tab
