#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Offline osm.py regressions with a mocked Overpass answer. Run: uv run skills/geo-sleuth/tests/test_osm.py"""
from __future__ import annotations

import argparse
import contextlib
import io
import math
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import osm  # noqa: E402


def building(eid: int, lat: float, lon: float, side_m: float = 60.0) -> dict:
    dlat = side_m / 111000
    dlon = side_m / (111000 * math.cos(math.radians(lat)))
    ring = [(lat, lon), (lat, lon + dlon), (lat + dlat, lon + dlon), (lat + dlat, lon), (lat, lon)]
    return {"type": "way", "id": eid, "tags": {"building": "yes"}, "geometry": [{"lat": a, "lon": b} for a, b in ring]}


def neighbor_counts(elements: list[dict], within: float) -> list[int]:
    args = argparse.Namespace(filter=None, min_area=1000, within=within, sort="area", proxy=None, cache=None)
    with patch.object(osm, "_scope", lambda a: ("", "")), patch.object(osm, "run", lambda *a, **k: {"elements": elements}), \
            contextlib.redirect_stdout(io.StringIO()):
        pts = osm.cmd_buildings(args)
    return [int(re.search(r"nb(\d+)", label).group(1)) for label in pts]


class BuildingsNeighbors(unittest.TestCase):
    def test_east_west_neighbor_within_radius_counts_at_any_latitude(self):
        # A degree of longitude is shorter than a degree of latitude: two buildings 190 m apart east-west are neighbors within 200 m
        for lat in (0.5, 30.0, 45.0, 60.0):
            for lon in (100.0, 100.0013, 100.0031):
                dlon = 190 / (111195 * math.cos(math.radians(lat)))
                els = [building(1, lat, lon), building(2, lat, lon + dlon)]
                self.assertEqual(neighbor_counts(els, 200), [1, 1], (lat, lon))

    def test_neighbor_beyond_radius_is_not_counted(self):
        lat = 60.0
        dlon = 260 / (111195 * math.cos(math.radians(lat)))
        els = [building(1, lat, 100.0), building(2, lat, 100.0 + dlon)]
        self.assertEqual(neighbor_counts(els, 200), [0, 0])


def line(eid: int, tags: dict, pts: list[tuple[float, float]]) -> dict:
    return {"type": "way", "id": eid, "tags": tags, "geometry": [{"lat": a, "lon": b} for a, b in pts]}


def crossings(elements: list[dict]) -> dict:
    args = argparse.Namespace(a='["railway"="rail"]', b='["power"="line"]', bend_min=0, bend_within="100:1000", bend_filter=False,
                              rank_near=None, ring=None, cluster=100, proxy=None, cache=None, out=None)
    with patch.object(osm, "_scope", lambda a: ("", "")), patch.object(osm, "run", lambda *a, **k: {"elements": elements}), contextlib.redirect_stdout(io.StringIO()):
        return osm.cmd_intersect(args)


class IntersectLongSegments(unittest.TestCase):
    def test_crossing_in_a_cell_between_the_ends_of_a_long_segment_is_found(self):
        # OSM maps a straight railway with a node every kilometre or two, so the crossing sits in a 500 m cell that holds neither end
        for lat in (-30.0, 0.0, 37.9, 60.0):
            kx = 111320 * math.cos(math.radians(lat))
            for lon in (95.0, 95.00123, 95.00311, 95.00417):
                rail = line(1, {"railway": "rail"}, [(lat, lon), (lat, lon + 1400 / kx)])
                tower = line(2, {"power": "line"}, [(lat - 150 / 110540, lon + 700 / kx), (lat + 150 / 110540, lon + 700 / kx)])
                found = crossings([rail, tower])
                self.assertEqual(len(found), 1, (lat, lon))
                (cross_lat, cross_lon), = found.values()
                self.assertAlmostEqual(cross_lat, lat, places=5)
                self.assertAlmostEqual(cross_lon, lon + 700 / kx, places=5)

    def test_long_diagonal_segments_cross_once(self):
        lat, lon = 37.9, 95.0
        kx = 111320 * math.cos(math.radians(lat))
        rail = line(1, {"railway": "rail"}, [(lat, lon), (lat + 3000 / 110540, lon + 3000 / kx)])
        tower = line(2, {"power": "line"}, [(lat + 3000 / 110540, lon), (lat, lon + 3000 / kx)])
        found = crossings([rail, tower])
        self.assertEqual(len(found), 1)
        (cross_lat, cross_lon), = found.values()
        self.assertAlmostEqual(cross_lat, lat + 1500 / 110540, places=5)
        self.assertAlmostEqual(cross_lon, lon + 1500 / kx, places=5)

    def test_lines_that_do_not_cross_find_nothing(self):
        lat, lon = 37.9, 95.0
        kx = 111320 * math.cos(math.radians(lat))
        rail = line(1, {"railway": "rail"}, [(lat, lon), (lat, lon + 1400 / kx)])
        tower = line(2, {"power": "line"}, [(lat + 20 / 110540, lon + 700 / kx), (lat + 300 / 110540, lon + 700 / kx)])
        self.assertEqual(crossings([rail, tower]), {})


if __name__ == "__main__":
    unittest.main()
