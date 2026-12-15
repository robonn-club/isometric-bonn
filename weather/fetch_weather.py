"""Write weather.json, the weather over Bonn right now, from two open files of the
Deutscher Wetterdienst (DWD).

  radar    composite RY: precipitation rate on a 1 km grid, every 5 minutes
  station  Köln/Bonn airport (10513): weather code, cloud, visibility, wind, temperature, hourly

Each part carries its own time. When one file cannot be had, the part from the file published
last stays, and the map decides by its time whether it is still good. When neither can be
had, nothing is written, so the published file stays as it is.

    python weather/fetch_weather.py out/weather.json
"""

from __future__ import annotations

import io
import json
import os
import sys
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import h5py
import numpy as np

RADAR_URL = "https://opendata.dwd.de/weather/radar/radolan/ry/raa01-ry_10000-latest-dwd---bin.hdf5"
STATION_URL = "https://opendata.dwd.de/weather/weather_reports/poi/10513-BEOB.csv"
PUBLISHED_URL = os.environ.get(
    "PUBLISHED_URL", "https://raw.githubusercontent.com/robonn-club/isometric-bonn/weather/weather.json")
USER_AGENT = "weather-fetch/1.0 (python-urllib)"
CREDIT = "Based on data from Deutscher Wetterdienst, averaged over Bonn (CC BY 4.0)"

CELLS = json.loads((Path(__file__).parent / "bonn_cells.json").read_text())
WET_MM_H = 0.1  # a cell counts as wet from here; the radar's smallest value is 0.12

# DWD's own table for "present_weather", 1 to 31. It is not the WMO table.
RAIN = {7, 8, 9, 10, 11, 18, 19}  # 10 and 11 are freezing rain
SLEET = {12, 13, 17, 20, 21, 24, 25}  # with ice pellets and graupel
SNOW = {14, 15, 16, 22, 23}

# Our name: (DWD's column, its unit)
COLUMNS = {
    "code": ("present_weather", "CODE_TABLE"),
    "cloud": ("cloud_cover_total", "%"),
    "visibility_km": ("horizontal_visibility", "km"),
    "temperature": ("dry_bulb_temperature_at_2_meter_above_ground", "Grad C"),
    "wind_from": ("mean_wind_direction_during_last_10 min_at_10_meters_above_ground", "Grad"),
    "wind_km_h": ("mean_wind_speed_during last_10_min_at_10_meters_above_ground", "km/h"),
}


class Changed(RuntimeError):
    """DWD changed a file's layout: reading on would give wrong values."""


def _utc(text: str, form: str) -> str:
    return datetime.strptime(text, form).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_radar(raw: bytes) -> dict:
    """Mean rate over the wet cells of Bonn in mm/h, and the share of cells that are wet."""
    with h5py.File(io.BytesIO(raw), "r") as f:
        where, what = f["where"].attrs, f["dataset1/data1/what"].attrs
        for key, value in CELLS["grid"].items():
            found = where[key].decode() if isinstance(value, str) else float(where[key])
            if found != value if isinstance(value, str) else abs(found - value) > 1e-6:
                raise Changed(f"radar grid: {key} is {found}, not {value}")
        if what["quantity"] != b"RATE":
            raise Changed(f"radar quantity: {what['quantity']!r}, not RATE")
        values = f["dataset1/data1/data"][()]
        gain, offset, nodata = (float(what[k]) for k in ("gain", "offset", "nodata"))
        time = _utc((f["what"].attrs["date"] + f["what"].attrs["time"]).decode(), "%Y%m%d%H%M%S")
    cells = np.concatenate([values[row, first:last + 1] for row, first, last in CELLS["runs"]])
    cells = cells[cells != nodata]
    if len(cells) < CELLS["count"] / 2:
        raise ValueError("radar: no data over most of Bonn")
    rate = cells * gain + offset
    wet = rate >= WET_MM_H
    return {"time": time, "rate_mm_h": round(float(rate[wet].mean()), 2) if wet.any() else 0.0,
            "wet_share": round(float(wet.mean()), 2)}


def read_station(raw: bytes) -> dict:
    """The newest row of the station file, with the columns found by name."""
    rows = [line.split(";") for line in raw.decode("utf-8", "replace").splitlines()]
    if len(rows) < 4 or rows[0][:2] != ["surface observations", "Parameter description"]:
        raise Changed("station file: the header is different")
    out = {"time": _utc(f"{rows[3][0]} {rows[3][1]}", "%d.%m.%y %H:%M")}
    for name, (column, unit) in COLUMNS.items():
        if column not in rows[0]:
            raise Changed(f"station file: no column {column!r}")
        i = rows[0].index(column)
        if rows[1][i] != unit:
            raise Changed(f"station file: {column} is in {rows[1][i]!r}, not {unit!r}")
        text = rows[3][i].strip().replace(",", ".")
        out[name] = None if text in ("", "---") else float(text)
    if out["code"] is not None:
        out["code"] = int(out["code"])
    return out


def kind(station: dict | None) -> str:
    """Whether precipitation over Bonn falls as rain, sleet or snow. What the station sees
    counts; when it is dry there, snow falls at 1 °C and below."""
    if not station:
        return "rain"
    for name, codes in (("rain", RAIN), ("sleet", SLEET), ("snow", SNOW)):
        if station["code"] in codes:
            return name
    return "snow" if station["temperature"] is not None and station["temperature"] <= 1.0 else "rain"


def combine(radar: dict | None, station: dict | None, published: dict | None) -> dict | None:
    """The new file, or None when DWD gave nothing new to publish."""
    if not radar and not station:
        return None
    old = published or {}
    radar, station = radar or old.get("radar"), station or old.get("station")
    if radar:
        radar = {**radar, "kind": kind(station)}
    return {"credit": CREDIT, "radar": radar, "station": station}


# --- fetching ------------------------------------------------------------------------------

def get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read(5_000_000)


def allowed(url: str) -> bool:
    """Whether the server's robots.txt lets us read `url`. No robots.txt means yes."""
    parts = urlsplit(url)
    try:
        text = get(f"{parts.scheme}://{parts.netloc}/robots.txt").decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return 400 <= e.code < 500 and e.code not in (401, 403, 429)
    rules = urllib.robotparser.RobotFileParser()
    rules.parse(text.splitlines())
    return rules.can_fetch(USER_AGENT, url)


def part(name: str, url: str, read) -> dict | None:
    """One DWD file, read; None, with a note in the log, when that fails."""
    try:
        if not allowed(url):
            print(f"::warning::{name}: robots.txt does not allow it")
            return None
        return read(get(url))
    except Changed as e:
        print(f"::error::{name}: DWD changed the file. {e}")
    except Exception as e:  # any trouble with one file must not stop the other
        print(f"::warning::{name}: {type(e).__name__}: {e}")
    return None


def last_published() -> dict | None:
    try:
        return json.loads(get(PUBLISHED_URL))
    except (OSError, ValueError) as e:  # the first run, or GitHub is down
        print(f"::notice::no published file: {e}")
        return None


def main(path: str) -> None:
    radar, station = part("radar", RADAR_URL, read_radar), part("station", STATION_URL, read_station)
    new = combine(radar, station, last_published() if not (radar and station) else None)
    if new:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(new, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(out.read_text(encoding="utf-8"))
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"publish={'yes' if new else 'no'}\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "out/weather.json")
