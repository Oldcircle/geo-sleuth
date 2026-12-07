#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Offline export.py regressions: GeoJSON and KML from result.json, spec.json, board.json and fit.json. Run: uv run skills/geo-sleuth/tests/test_export.py"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import export  # noqa: E402
import geo  # noqa: E402

RESULT = {"lat": 51.42999, "lon": 5.48795, "radius_m": 40, "name": "Sint-Joriskerk"}
SPEC = {"map": "area.jpg", "camera": [51.4304, 5.4878], "heading": 160, "hfov": 60, "range_m": 200,
        "labels": [{"at": [51.4302, 5.4881], "text": "tower"}],
        "lines": [{"from": [51.4304, 5.4878], "bearing": 170, "length_m": 75}]}
BOARD = {"candidates": {
    "A": {"level": "area", "parent": "X", "bbox": [51.42, 5.48, 51.44, 5.50], "center": [51.43, 5.49], "prior": 1.0, "status": "open"},
    "B": {"level": "area", "parent": "X", "bbox": None, "center": [51.5, 5.6], "prior": 1.0, "status": "open"},
    "C": {"level": "area", "parent": "X", "bbox": [51.0, 5.0, 51.1, 5.1], "prior": 1.0, "status": "excluded",
          "excluded_by": {"clue": "K1", "why": "tower not in frame", "computed": "frame.json"}},
    "D": {"level": "area", "parent": "X", "bbox": None, "prior": 1.0, "status": "open"}},
    "clues": {"K1": {"text": "tower", "status": "read", "used": True}},
    "evidence": [{"candidate": "A", "clue": "K1", "lr": 3.0, "why": "", "file": ""}]}
FIT = {"params": {"photo": {"cx": 700}, "range_m": 5000}, "clusters": [],
       "cams": [{"cam": [40.1, 26.4], "H": 235.0, "f": 700.0, "f35": 30, "rms_px": 4.1, "total": 0.2, "name": "s"},
                {"cam": [40.2, 26.5], "H": 10.0, "f": 1400.0, "f35": 60, "rms_px": 6.0, "total": 0.3, "name": "t"}]}


def run(tmp: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / "export.py"), *args], cwd=tmp, capture_output=True, text=True)


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for name, data in (("result.json", RESULT), ("spec.json", SPEC), ("board.json", BOARD), ("fit.json", FIT)):
            (self.tmp / name).write_text(json.dumps(data), encoding="utf-8")

    def roles(self, fc: dict) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for f in fc["features"]:
            out.setdefault(f["properties"]["role"], []).append(f)
        return out

    def test_everything_to_geojson(self):
        p = run(self.tmp, "--result", "result.json", "--spec", "spec.json", "--board", "board.json", "--fit", "fit.json", "--out", "a.geojson")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = self.roles(json.loads((self.tmp / "a.geojson").read_text(encoding="utf-8")))
        self.assertEqual(r["answer"][0]["geometry"]["coordinates"], [5.48795, 51.42999])
        self.assertEqual(r["answer"][0]["properties"]["name"], "Sint-Joriskerk")
        ring = r["error_radius"][0]["geometry"]["coordinates"][0]
        self.assertEqual(ring[0], ring[-1])
        for x, y in ring[:-1]:
            self.assertAlmostEqual(geo.distance((51.42999, 5.48795), (y, x)), 40, delta=0.5)
        view = r["view"][0]
        self.assertEqual(view["properties"]["heading"], 160)
        self.assertEqual(view["properties"]["range_m"], 200)
        self.assertEqual(view["geometry"]["coordinates"][0][0], [5.4878, 51.4304])
        self.assertEqual(len(r["label"]), 1)
        self.assertEqual(len(r["line"]), 1)
        self.assertEqual({f["properties"]["name"] for f in r["candidate"]}, {"A", "B"})        # D has no extent
        a = next(f for f in r["candidate"] if f["properties"]["name"] == "A")
        self.assertEqual(a["geometry"]["type"], "Polygon")
        self.assertGreater(a["properties"]["share"], 0.5)
        self.assertEqual(r["excluded"][0]["properties"]["why"], "tower not in frame")
        self.assertEqual([f["properties"]["rank"] for f in r["fit_camera"]], [1, 2])
        self.assertAlmostEqual(r["fit_view"][0]["properties"]["hfov"], 2 * math.degrees(math.atan(700 / 700)), places=1)
        self.assertEqual(r["fit_view"][0]["properties"]["range_m"], 5000)       # the fit's own render range
        far = max(geo.distance((40.1, 26.4), (y, x)) for x, y in r["fit_view"][0]["geometry"]["coordinates"][0])
        self.assertAlmostEqual(far, 5000, delta=5)

    def test_kml_parses_with_folders(self):
        p = run(self.tmp, "--result", "result.json", "--spec", "spec.json", "--board", "board.json", "--out", "a.kml")
        self.assertEqual(p.returncode, 0, p.stderr)
        root = ET.parse(self.tmp / "a.kml").getroot()
        ns = {"k": "http://www.opengis.net/kml/2.2"}
        folders = [f.find("k:name", ns).text for f in root.iter("{http://www.opengis.net/kml/2.2}Folder")]
        self.assertIn("Answer", folders)
        self.assertIn("View wedge", folders)
        self.assertIn("Excluded candidates", folders)
        styles = {s.get("id") for s in root.iter("{http://www.opengis.net/kml/2.2}Style")}
        self.assertTrue(set(export.STYLE) <= styles)

    def test_overrides_and_heading_toward_answer(self):
        p = run(self.tmp, "--at", "-33.8568,151.2153", "--camera", "-33.8600,151.2100", "--out", "b.geojson")
        self.assertEqual(p.returncode, 0, p.stderr)
        r = self.roles(json.loads((self.tmp / "b.geojson").read_text(encoding="utf-8")))
        h = r["camera"][0]["properties"]["heading"]
        self.assertAlmostEqual(h, geo.bearing((-33.86, 151.21), (-33.8568, 151.2153)) % 360, places=1)
        self.assertIn("sight_line", r)                     # no hfov: a line, not a wedge
        self.assertNotIn("error_radius", r)

    def test_nothing_to_export(self):
        p = run(self.tmp, "--out", "c.geojson")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("nothing to export", p.stderr)

    def test_bad_extension(self):
        p = run(self.tmp, "--at", "1,2", "--out", "c.shp")
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
