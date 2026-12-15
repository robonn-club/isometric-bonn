"""The weather file: what is read, what stays when DWD fails, and what stops the script."""

import io
import json
import math
from pathlib import Path

import h5py
import numpy as np
import pytest

import fetch_weather as fw

STATION = (Path(__file__).parent / "samples" / "10513-BEOB.csv").read_bytes()


def radar_file(fill=0, quantity=b"RATE", nodata_rows=(), **grid) -> bytes:
    """A radar file in DWD's layout, with `fill` (in 0.01 mm/h) in every cell of Germany."""
    a = np.full((1200, 1100), fill, np.uint16)
    for row in nodata_rows:
        a[row] = 65535
    buffer = io.BytesIO()
    with h5py.File(buffer, "w") as f:
        f.create_dataset("dataset1/data1/data", data=a, compression="gzip")
        f.create_group("dataset1/data1/what").attrs.update(
            {"quantity": np.bytes_(quantity), "gain": 0.01, "offset": 0.0, "nodata": 65535.0, "undetect": 0.0})
        f.create_group("what").attrs.update({"date": np.bytes_(b"20261215"), "time": np.bytes_(b"134500")})
        where = {**fw.CELLS["grid"], **grid}
        f.create_group("where").attrs.update(
            {k: np.bytes_(v.encode()) if isinstance(v, str) else v for k, v in where.items()})
    return buffer.getvalue()


def station_file(**values) -> bytes:
    """The sample station file with some of its newest values replaced (as DWD writes them)."""
    rows = [line.split(";") for line in STATION.decode().splitlines()]
    for name, value in values.items():
        rows[3][rows[0].index(fw.COLUMNS[name][0])] = value
    return "\n".join(";".join(r) for r in rows).encode()


def cell_of(lat: float, lon: float) -> tuple[int, int]:
    """Row and column of a position: the polar stereographic formulas (Snyder 21-33 ff.)."""
    a, b = 6378137.0, 6356752.3142451802
    e = math.sqrt(1 - (b / a) ** 2)

    def t(phi):
        return math.tan(math.pi / 4 - phi / 2) / ((1 - e * math.sin(phi)) / (1 + e * math.sin(phi))) ** (e / 2)

    true = math.radians(60)
    m = math.cos(true) / math.sqrt(1 - (e * math.sin(true)) ** 2)
    rho = a * m * t(math.radians(lat)) / t(true)
    x = rho * math.sin(math.radians(lon - 10)) + 543196.83521776402
    y = -rho * math.cos(math.radians(lon - 10)) + 3622588.8619310018
    return round(-y / 1000), round(x / 1000)  # the first cell is centred on (0, 0)


def in_bonn(cell) -> bool:
    return any(row == cell[0] and first <= cell[1] <= last for row, first, last in fw.CELLS["runs"])


def test_cells_are_bonn():
    assert sum(last - first + 1 for _, first, last in fw.CELLS["runs"]) == fw.CELLS["count"]
    assert cell_of(fw.CELLS["grid"]["UL_lat"], fw.CELLS["grid"]["UL_lon"]) in {(0, 0), (-1, 0), (0, -1), (-1, -1)}
    for name, lat, lon in (("Münster", 50.7333, 7.0997), ("Bad Godesberg", 50.6850, 7.1550), ("Beuel", 50.7390, 7.1220),
                           ("Duisdorf", 50.7160, 7.0490)):
        assert in_bonn(cell_of(lat, lon)), name
    for name, lat, lon in (("Köln", 50.9413, 6.9583), ("Siegburg", 50.7950, 7.2070), ("Königswinter", 50.6740, 7.1950)):
        assert not in_bonn(cell_of(lat, lon)), name


def test_radar_rates():
    assert fw.read_radar(radar_file()) == {"time": "2026-12-15T13:45:00Z", "rate_mm_h": 0.0, "wet_share": 0.0}
    assert fw.read_radar(radar_file(fill=250)) == {"time": "2026-12-15T13:45:00Z", "rate_mm_h": 2.5, "wet_share": 1.0}


def test_radar_leaves_out_cells_without_data():
    rows = sorted({r for r, _, _ in fw.CELLS["runs"]})
    assert fw.read_radar(radar_file(fill=100, nodata_rows=rows[:2]))["rate_mm_h"] == 1.0
    with pytest.raises(ValueError, match="no data"):
        fw.read_radar(radar_file(fill=100, nodata_rows=rows))


@pytest.mark.parametrize("change", [{"UL_lon": 1.5}, {"xsize": 900}, {"projdef": "+proj=merc"}])
def test_a_changed_grid_stops(change):
    with pytest.raises(fw.Changed):
        fw.read_radar(radar_file(**change))


def test_a_changed_quantity_stops():
    with pytest.raises(fw.Changed):
        fw.read_radar(radar_file(quantity=b"ACRR"))


def test_station_sample():
    assert fw.read_station(STATION) == {"time": "2026-12-15T13:00:00Z", "code": 4, "cloud": 100.0, "visibility_km": 42.8,
                                        "temperature": 11.1, "wind_from": 220.0, "wind_km_h": 10.0}


def test_station_gaps_and_minus():
    s = fw.read_station(station_file(visibility_km="---", code="---", temperature="-3,4"))
    assert s["visibility_km"] is None and s["code"] is None and s["temperature"] == -3.4


def test_a_changed_station_file_stops():
    for old, new in ((b"horizontal_visibility", b"visibility"), (b";km;", b";m;"), (b"surface obs", b"Surface obs")):
        with pytest.raises(fw.Changed):
            fw.read_station(STATION.replace(old, new))


def test_kind_for_every_code():
    def at(code, temperature):
        return fw.kind({"code": code, "temperature": temperature})

    assert [at(c, 5.0) for c in range(1, 32)] == (
        ["rain"] * 11 + ["sleet"] * 2 + ["snow"] * 3 + ["sleet"] + ["rain"] * 2 + ["sleet"] * 2 + ["snow"] * 2
        + ["sleet"] * 2 + ["rain"] * 6)
    assert at(4, 1.0) == "snow" and at(4, 1.1) == "rain"  # dry at the airport: the temperature decides
    assert at(7, 0.5) == "rain" and at(10, -2.0) == "rain"  # rain seen there stays rain
    assert at(None, None) == "rain" and fw.kind(None) == "rain"


OLD = {"credit": "x", "radar": {"time": "old", "rate_mm_h": 1.0, "wet_share": 1.0, "kind": "rain"},
       "station": {"time": "old", "code": 14, "temperature": 0.0}}


def test_the_last_good_part_stays():
    radar = {"time": "new", "rate_mm_h": 2.0, "wet_share": 0.5}
    station = {"time": "new", "code": 4, "temperature": 9.0}
    assert fw.combine(radar, None, OLD)["radar"] == {**radar, "kind": "snow"}  # with the station's last word
    assert fw.combine(radar, None, OLD)["station"] == OLD["station"]
    assert fw.combine(None, station, OLD)["radar"]["time"] == "old"
    assert fw.combine(None, station, None)["radar"] is None
    assert fw.combine(None, None, OLD) is None


@pytest.mark.parametrize("fails, publish", [((), "yes"), (("radar",), "yes"), (("station",), "yes"), (("radar", "station"), "no")])
def test_main(fails, publish, monkeypatch, tmp_path):
    def get(url):
        if url.endswith("robots.txt"):
            raise fw.urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        if url == fw.PUBLISHED_URL:
            return json.dumps(OLD).encode()
        name = "radar" if url == fw.RADAR_URL else "station"
        if name in fails:
            raise TimeoutError
        return radar_file(fill=250) if name == "radar" else STATION

    monkeypatch.setattr(fw, "get", get)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    out = tmp_path / "site" / "weather.json"
    fw.main(str(out))
    assert (tmp_path / "output").read_text() == f"publish={publish}\n"
    assert out.exists() == (publish == "yes")
    if publish == "yes":
        new = json.loads(out.read_text(encoding="utf-8"))
        assert new["radar"]["time"] == ("old" if "radar" in fails else "2026-12-15T13:45:00Z")
        assert new["station"]["time"] == ("old" if "station" in fails else "2026-12-15T13:00:00Z")


@pytest.mark.parametrize("code, ok", [(404, True), (403, False), (500, False)])
def test_robots_without_a_file(code, ok, monkeypatch):
    def get(url):
        raise fw.urllib.error.HTTPError(url, code, "", {}, None)

    monkeypatch.setattr(fw, "get", get)
    assert fw.allowed(fw.RADAR_URL) is ok


def test_robots_rules(monkeypatch):
    monkeypatch.setattr(fw, "get", lambda url: b"User-agent: *\nDisallow: /weather/radar/\n")
    assert not fw.allowed(fw.RADAR_URL) and fw.allowed(fw.STATION_URL)
