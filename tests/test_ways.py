"""Roads and tracks from surveyed lines: widths, pavements, planted strips, sleepers and rails."""

import struct

import numpy as np
import shapely
import yaml

from isometric_bonn import dlm, ways
from isometric_bonn.cli import ROOT

CFG = yaml.safe_load((ROOT / "style" / "style.yaml").read_text())["render"]


def test_measured_width_goes_before_counted_lanes():
    got = ways.carriageway(np.array([7.5, 0, 0, 0]), np.array([2, 2, 1, 0]), 3.25)
    assert got.tolist() == [7.5, 6.5, 3.75, 6.5]


def _street(width_m, half, motorway=False):
    """A straight street along the columns, `width_m` between the plots."""
    n = 120
    x = (np.arange(n) + 0.5) * 0.5 - 30
    axis = np.abs(np.tile(x, (n, 1)))
    road = axis < width_m / 2
    flat = np.zeros((n, n))
    return road, axis, np.full((n, n), half), np.full((n, n), not motorway), flat


def test_a_wide_street_has_pavement_on_both_sides():
    road, axis, half, street, flat = _street(12, 3.25)
    code = ways.classify(road, axis, half, street, flat, flat, CFG)
    row = code[60]
    assert (row[(axis[60] < 3)] == ways.CARRIAGE).all()
    walk = np.flatnonzero(row == ways.PAVEMENT)
    assert (walk < 60).sum() == (walk >= 60).sum() > 2
    assert (code[~road] == ways.NONE).all()


def test_a_lane_without_room_and_a_motorway_have_no_pavement():
    for args in ((6.5, 3.25), (20, 5, True)):
        road, axis, half, street, flat = _street(*args)
        code = ways.classify(road, axis, half, street, flat, flat, CFG)
        assert not (code == ways.PAVEMENT).any()


def test_planted_strips_stay_green_but_leaves_over_the_road_do_not():
    road, axis, half, street, flat = _street(20, 8)
    ndvi = np.where(axis < 2, 0.5, 0.0)
    low = ways.classify(road, axis, half, street, ndvi, flat, CFG)
    high = ways.classify(road, axis, half, street, ndvi, flat + 6, CFG)
    assert (low[10:-10][axis[10:-10] < 1.5] == ways.GREEN).all()
    assert not (high == ways.GREEN).any()


def test_rails_lie_at_gauge_with_sleepers_between():
    side = np.linspace(-2, 2, 401)
    code = ways.track_code(side, np.zeros(401) + 1.5, np.abs(side), CFG)  # between two sleepers
    rail = side[code == ways.RAIL]
    assert abs(rail[rail > 0].mean() - 0.72) < 0.01 and abs(rail[rail < 0].mean() + 0.72) < 0.01
    assert code[200] == ways.BED and code[0] == 0
    assert ways.track_code(np.zeros(1), np.array([0.1]), np.zeros(1), CFG)[0] == ways.SLEEPER
    assert ways.track_code(np.zeros(1), np.zeros(1), np.array([np.inf]), CFG)[0] == 0


def test_a_double_line_gets_two_tracks_and_a_tunnel_none(tmp_path, monkeypatch):
    table = {"rail_lines": np.array([shapely.LineString([(0, 0), (100, 0)]), shapely.LineString([(0, 50), (100, 50)])]),
             "rail_tracks": np.array([2, 1]), "rail_tram": np.array([False, False]),
             "rail_where": np.array([dlm.ON_GROUND, dlm.IN_TUNNEL])}
    monkeypatch.setattr(ways.dlm, "load", lambda d: table)
    n = np.array([2.0, -2.0, 0.0, 50.0])
    side, station, d = ways.nearest_track(tmp_path, np.full(4, 40.0), n, CFG, (dlm.ON_GROUND,))
    assert np.allclose(d[:2], 0, atol=0.3) and abs(d[2] - 2) < 0.1
    assert np.isinf(d[3])


def test_an_axis_runs_on_to_the_end_of_the_slab_but_a_line_below_does_not_climb():
    line = shapely.LineString
    lines = np.array([line([(0, 0), (100, 0)]),     # on the bridge
                      line([(100, 0), (300, 0)]),   # goes on from it
                      line([(50, -80), (50, 80)]),  # passes below
                      line([(0, 0), (-200, 0)])])   # goes on from it, but under another bridge
    where = np.array([dlm.ON_BRIDGE, dlm.ON_GROUND, dlm.ON_GROUND, dlm.ON_GROUND])
    got, row = ways.on_bridges(lines, where, np.array([lines[0], line([(-30, -40), (-30, 40)])]))
    assert row.tolist() == [0, 1]
    assert got[1].bounds == (100, 0, 100 + ways.BRIDGE_RUN_M, 0)


def test_shapefile_lines_and_table_rows(monkeypatch):
    """One line inside the box and one outside, with their attributes, from raw bytes."""
    def record(i, pts):
        xy = np.array(pts, "<f8")
        body = struct.pack("<i4d2ii", 3, *xy.min(0), *xy.max(0), 1, len(xy), 0) + xy.tobytes()
        return struct.pack(">2i", i, len(body) // 2) + body
    shp = bytes(100) + record(1, [(0, 0), (5, 5)]) + record(2, [(90, 90), (99, 99)])
    got = list(dlm.shapes(shp, (-1, -1, 10, 10)))
    assert [r for r, _ in got] == [0]
    assert got[0][1][0].tolist() == [[0, 0], [5, 5]]

    field = lambda name, size: name.ljust(11, b"\0") + b"C" + bytes(4) + bytes([size]) + bytes(15)  # noqa: E731
    cols = field(b"BRF", 4) + field(b"WDM", 4)
    dbf = bytes(4) + struct.pack("<IHH", 2, 32 + len(cols) + 1, 9) + bytes(20) + cols + b"\r"
    dbf += b" 7.501301" + b" -9991307"

    class Local:
        def read(self, name, a=0, b=None):
            return dbf[a:b]
    out = dlm.rows(Local(), "x.dbf", [0, 1], ("BRF", "WDM"))
    assert out == {0: {"BRF": "7.50", "WDM": "1301"}, 1: {"BRF": "-999", "WDM": "1307"}}
    assert dlm._number("7.50") == 7.5 and dlm._number("-9998") == 0 and dlm._number("") == 0
