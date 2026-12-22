#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Offline geo.py regressions. Run: uv run skills/geo-sleuth/tests/test_geo.py"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import geo


class FramePredictAsymptote(unittest.TestCase):
    """A wide landmark near ±90° off-axis crosses tan(±90°); it must stay 'out', never 'full'."""

    def test_wide_landmark_near_ninety_degrees_is_out_not_full(self):
        cam = (30.0, 120.0)
        for bearing_deg, name in ((87.0, "EastTower"), (273.0, "WestTower")):
            pt = {"name": name, "ll": geo.dest(cam, bearing_deg, 400.0), "w": 60.0, "h": 150.0}
            for hfov in (12.0, 30.0, 65.0):
                with self.subTest(landmark=name, hfov=hfov):
                    rows = geo.frame_predict(cam, heading=0.0, hfov=hfov, width_px=1080, pts=[pt])
                    self.assertEqual(rows[0]["in_frame"], "out", rows[0])

    def test_very_close_wide_landmark_crossing_asymptote_into_fov_is_partial(self):
        cam = (30.0, 120.0)
        # dist=100m, w=346m -> half_w ≈ 60°, rel=+87° -> spans [+27°, +147°], entering hfov=65° (±32.5°)
        pt = {"name": "NearWall", "ll": geo.dest(cam, 87.0, 100.0), "w": 346.0}
        rows = geo.frame_predict(cam, heading=0.0, hfov=65.0, width_px=1080, pts=[pt])
        self.assertEqual(rows[0]["in_frame"], "partial", rows[0])

    def test_standard_full_partial_out_behind_classifications(self):
        cam = (30.0, 120.0)
        pts = [
            {"name": "Center", "ll": geo.dest(cam, 0.0, 500.0), "w": 40.0},
            {"name": "Edge", "ll": geo.dest(cam, 30.0, 500.0), "w": 60.0},
            {"name": "Outside", "ll": geo.dest(cam, 50.0, 500.0), "w": 40.0},
            {"name": "Behind", "ll": geo.dest(cam, 120.0, 500.0), "w": 40.0},
        ]
        rows = {r["name"]: r["in_frame"] for r in geo.frame_predict(cam, heading=0.0, hfov=60.0, width_px=1080, pts=pts)}
        self.assertEqual(rows, {"Center": "full", "Edge": "partial", "Outside": "out", "Behind": "behind"})

    def test_cli_frame_does_not_falsely_exclude_position_from_asymptote_landmark(self):
        cam = (30.0, 120.0)
        east = geo.dest(cam, 87.0, 400.0)
        proc = subprocess.run(
            [
                sys.executable, str(SCRIPTS / "geo.py"), "frame",
                "--at", f"{cam[0]},{cam[1]}",
                "--heading", "0",
                "--width", "1080",
                "--hfov", "12:70",
                "--pt", f"EastTower:{east[0]:.6f},{east[1]:.6f}:h=150:w=60",
            ],
            check=True, capture_output=True, text=True,
        )
        self.assertIn("absence cannot exclude", proc.stdout)
        self.assertIn("0 can be excluded", proc.stdout)


if __name__ == "__main__":
    unittest.main()
