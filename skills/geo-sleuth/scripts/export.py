#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Export a conclusion as a map file: GeoJSON or KML, to open in QGIS, Google Earth, geojson.io or any GIS.

It collects what the case already wrote, all optional:
  --result result.json  answer lat/lon, radius_m (drawn as the error circle), name or label
  --spec   spec.json    evidence.py spec: camera, heading, hfov, range_m (the view wedge), labels, lines
  --board  board.json   candidates with their extent, share at their level, and why excluded ones were excluded
  --fit    fit.json     terrain.py fit: the top camera positions with heading and field of view
and --camera / --heading / --hfov / --range / --at / --radius override or fill in.

The output format follows the extension of --out (.geojson or .json, .kml). GeoJSON features carry a `role` property
(answer, error_radius, camera, view, sight_line, label, line, candidate, excluded, fit_camera, fit_view) and
simplestyle colours; KML puts each role in a folder with its own style.

Examples:
  export.py --result result.json --spec spec.json --board board.json --out result.kml
  export.py --at 51.42999,5.48795 --radius 40 --camera 51.4304,5.4878 --heading 160 --hfov 60 --out answer.geojson
  export.py --fit fit.json --top 10 --out fit.kml
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).parent))
import geo  # noqa: E402

#: simplestyle colours per role; KML uses the same
STYLE = {
    "answer": {"marker-color": "#e11d48", "marker-size": "large"},
    "error_radius": {"stroke": "#e11d48", "stroke-width": 2, "fill": "#e11d48", "fill-opacity": 0.12},
    "camera": {"marker-color": "#06b6d4", "marker-size": "medium"},
    "view": {"stroke": "#06b6d4", "stroke-width": 2, "fill": "#06b6d4", "fill-opacity": 0.18},
    "sight_line": {"stroke": "#06b6d4", "stroke-width": 2},
    "label": {"marker-color": "#facc15", "marker-size": "small"},
    "line": {"stroke": "#22d3ee", "stroke-width": 2},
    "candidate": {"stroke": "#f59e0b", "stroke-width": 1.5, "fill": "#f59e0b", "fill-opacity": 0.08, "marker-color": "#f59e0b"},
    "excluded": {"stroke": "#6b7280", "stroke-width": 1, "fill": "#6b7280", "fill-opacity": 0.05, "marker-color": "#6b7280"},
    "fit_camera": {"marker-color": "#8b5cf6", "marker-size": "small"},
    "fit_view": {"stroke": "#8b5cf6", "stroke-width": 1, "fill": "#8b5cf6", "fill-opacity": 0.06},
}
ROLE_TITLE = {"answer": "Answer", "error_radius": "Error radius", "camera": "Camera", "view": "View wedge",
              "sight_line": "Sight line", "label": "Labels", "line": "Lines", "candidate": "Candidates",
              "excluded": "Excluded candidates", "fit_camera": "Skyline fit: camera positions", "fit_view": "Skyline fit: view wedges"}


def _ll(s: str) -> tuple[float, float]:
    a, b = (float(v) for v in s.split(","))
    return a, b


def _neg_coords(argv: list[str]) -> list[str]:
    """argparse treats negative coordinates like -33.86,151.2 as option names; a leading space makes them plain values."""
    return [" " + a if re.match(r"^-\d[\d.]*(,-?[\d.]+)+$", a) else a for a in argv]


def _xy(p: tuple[float, float]) -> list[float]:
    return [round(p[1], 7), round(p[0], 7)]


def feature(role: str, geom: dict, **props) -> dict:
    return {"type": "Feature", "geometry": geom,
            "properties": {"role": role, **{k: v for k, v in props.items() if v is not None}, **STYLE[role]}}


def point(p: tuple[float, float]) -> dict:
    return {"type": "Point", "coordinates": _xy(p)}


def circle(c: tuple[float, float], r: float, n: int = 72) -> dict:
    ring = [_xy(geo.dest(c, 360 * i / n, r)) for i in range(n)]
    return {"type": "Polygon", "coordinates": [ring + [ring[0]]]}


def wedge(c: tuple[float, float], heading: float, hfov: float, r: float) -> dict:
    n = max(8, int(hfov / 2))
    ring = [_xy(c)] + [_xy(geo.dest(c, heading - hfov / 2 + hfov * i / n, r)) for i in range(n + 1)]
    return {"type": "Polygon", "coordinates": [ring + [ring[0]]]}


def bbox_polygon(bb: list[float]) -> dict:
    s, w, n, e = bb
    return {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}


# ---------------------------------------------------------------- sources

def from_answer(answer, radius, name) -> list[dict]:
    out = [feature("answer", point(answer), name=name, lat=answer[0], lon=answer[1], radius_m=radius)]
    if radius:
        out.append(feature("error_radius", circle(answer, radius), name=f"{name}: ±{radius:g} m", radius_m=radius))
    return out


def from_camera(camera, heading, hfov, rng, answer) -> list[dict]:
    if heading is None and answer:
        heading = geo.bearing(camera, answer)
    reach = rng or max(geo.distance(camera, answer) * 1.15 if answer else 0, 150)
    out = [feature("camera", point(camera), name="camera" + (f" {heading:.0f}°" if heading is not None else ""),
                   lat=camera[0], lon=camera[1], heading=None if heading is None else round(heading % 360, 1), hfov=hfov)]
    if heading is not None and hfov:
        out.append(feature("view", wedge(camera, heading, hfov, reach), name=f"view {heading % 360:.0f}°, {hfov:g}° wide",
                           heading=round(heading % 360, 1), hfov=hfov, range_m=round(reach)))
    elif heading is not None:
        to = answer or geo.dest(camera, heading, reach)
        out.append(feature("sight_line", {"type": "LineString", "coordinates": [_xy(camera), _xy(to)]},
                           name=f"heading {heading % 360:.0f}°", heading=round(heading % 360, 1)))
    return out


def from_spec(spec: dict) -> list[dict]:
    out = []
    for lb in spec.get("labels", []):
        if lb.get("at") and lb.get("text"):
            out.append(feature("label", point(tuple(lb["at"])), name=str(lb["text"])))
    for ln in spec.get("lines", []):
        if ln.get("from") is not None and ln.get("bearing") is not None and ln.get("length_m"):
            a = tuple(ln["from"])
            b = geo.dest(a, float(ln["bearing"]), float(ln["length_m"]))
            out.append(feature("line", {"type": "LineString", "coordinates": [_xy(a), _xy(b)]},
                               name=ln.get("text") or f"bearing {float(ln['bearing']):.0f}°", bearing=ln["bearing"], length_m=ln["length_m"]))
    return out


def from_board(b: dict) -> list[dict]:
    try:
        import board as B
        shares = {}
        for lv in B.LEVELS:
            for r in B._scores(b, lv, "uniform"):
                shares[r["name"]] = round(r["share"], 3)
    except Exception:  # noqa: BLE001 - a board from another version still exports, without shares
        shares = {}
    out = []
    for name, c in b.get("candidates", {}).items():
        geom = bbox_polygon(c["bbox"]) if c.get("bbox") else point(tuple(c["center"])) if c.get("center") else None
        if geom is None:
            continue
        excluded = c.get("status") == "excluded"
        ex = c.get("excluded_by") or {}
        out.append(feature("excluded" if excluded else "candidate", geom, name=name, level=c.get("level"), parent=c.get("parent"),
                           share=None if excluded else shares.get(name), status=c.get("status"),
                           why=ex.get("why") if excluded else None, computed=ex.get("computed") if excluded else None))
    return out


def from_fit(fit: dict, top: int) -> list[dict]:
    clusters = fit.get("clusters") or []
    recs = [c["best"] for c in clusters if c.get("best")] if len(clusters) > 1 else fit.get("cams", [])
    params = fit.get("params", {})
    cx = (params.get("photo") or {}).get("cx")
    reach = float(params.get("range_m") or 3000)  # the distance the skyline was rendered to
    out = []
    for rank, r in enumerate(recs[:top], 1):
        cam = tuple(r["cam"])
        hfov = 2 * math.degrees(math.atan(cx / r["f"])) if cx and r.get("f") else None
        props = {"rank": rank, "heading": r.get("H"), "hfov": None if hfov is None else round(hfov, 1), "f35": r.get("f35"),
                 "rms_px": r.get("rms_px"), "total": r.get("total"), "hit": r.get("hit"), "cluster": r.get("name") or None}
        out.append(feature("fit_camera", point(cam), name=f"fit #{rank}: {r.get('H')}°", **props))
        if hfov and r.get("H") is not None:
            out.append(feature("fit_view", wedge(cam, float(r["H"]), hfov, reach), name=f"fit #{rank} view", range_m=round(reach), **props))
    return out


# ---------------------------------------------------------------- writers

def _kml_color(hex_rgb: str, alpha: float) -> str:
    h = hex_rgb.lstrip("#")
    return f"{int(alpha * 255):02x}{h[4:6]}{h[2:4]}{h[0:2]}"


def _kml_coords(ring) -> str:
    return " ".join(f"{x},{y},0" for x, y in ring)


def _kml_geom(g: dict) -> str:
    t, c = g["type"], g["coordinates"]
    if t == "Point":
        return f"<Point><coordinates>{c[0]},{c[1]},0</coordinates></Point>"
    if t == "LineString":
        return f"<LineString><tessellate>1</tessellate><coordinates>{_kml_coords(c)}</coordinates></LineString>"
    if t == "Polygon":
        inner = "".join(f"<innerBoundaryIs><LinearRing><coordinates>{_kml_coords(r)}</coordinates></LinearRing></innerBoundaryIs>" for r in c[1:])
        return (f"<Polygon><tessellate>1</tessellate><outerBoundaryIs><LinearRing><coordinates>{_kml_coords(c[0])}</coordinates>"
                f"</LinearRing></outerBoundaryIs>{inner}</Polygon>")
    raise ValueError(f"no KML for {t}")


def to_kml(fc: dict, title: str) -> str:
    styles = []
    for role, s in STYLE.items():
        icon = (f"<IconStyle><color>{_kml_color(s['marker-color'], 1)}</color><scale>{ {'large': 1.3, 'medium': 1.0}.get(s.get('marker-size'), 0.8) }</scale>"
                "<Icon><href>http://maps.google.com/mapfiles/kml/paddle/wht-blank.png</href></Icon></IconStyle>") if "marker-color" in s else ""
        line = f"<LineStyle><color>{_kml_color(s['stroke'], 1)}</color><width>{s['stroke-width']}</width></LineStyle>" if "stroke" in s else ""
        poly = f"<PolyStyle><color>{_kml_color(s['fill'], s['fill-opacity'])}</color></PolyStyle>" if "fill" in s else ""
        styles.append(f'<Style id="{role}">{icon}{line}{poly}</Style>')
    folders = []
    for role in STYLE:
        feats = [f for f in fc["features"] if f["properties"]["role"] == role]
        if not feats:
            continue
        marks = []
        for f in feats:
            p = f["properties"]
            data = "".join(f'<Data name="{escape(str(k))}"><value>{escape(str(v))}</value></Data>'
                           for k, v in p.items() if k not in STYLE[role] and k not in ("role",))
            marks.append(f"<Placemark><name>{escape(str(p.get('name', role)))}</name><styleUrl>#{role}</styleUrl>"
                         f"<ExtendedData>{data}</ExtendedData>{_kml_geom(f['geometry'])}</Placemark>")
        folders.append(f"<Folder><name>{ROLE_TITLE[role]}</name>{''.join(marks)}</Folder>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            f"<name>{escape(title)}</name>{''.join(styles)}{''.join(folders)}</Document></kml>\n")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--result", type=Path, help="result.json: lat, lon, radius_m, name/label")
    ap.add_argument("--spec", type=Path, help="evidence.py spec: camera, heading, hfov, range_m, labels, lines")
    ap.add_argument("--board", type=Path, help="board.json: candidates with extents, shares and exclusions")
    ap.add_argument("--fit", type=Path, help="terrain.py fit output: top camera positions")
    ap.add_argument("--top", type=int, default=10, help="camera positions taken from --fit (default 10)")
    ap.add_argument("--at", help="answer lat,lon (overrides --result)")
    ap.add_argument("--radius", type=float, help="error radius m (overrides result.json radius_m)")
    ap.add_argument("--label", help="answer name (default: result.json name/label, else 'answer')")
    ap.add_argument("--camera", help="camera lat,lon (overrides --spec)")
    ap.add_argument("--heading", type=float, help="camera heading, 0 = north (default: --spec, else toward the answer)")
    ap.add_argument("--hfov", type=float, help="horizontal field of view in degrees: draws the view wedge")
    ap.add_argument("--range", type=float, help="view wedge length m (default: --spec range_m, else past the answer)")
    ap.add_argument("--out", type=Path, required=True, help="output .geojson / .json or .kml")
    args = ap.parse_args(_neg_coords(sys.argv[1:]))

    kind = args.out.suffix.lower()
    if kind not in (".geojson", ".json", ".kml"):
        sys.exit("--out must end in .geojson, .json or .kml")
    res = json.loads(args.result.read_text(encoding="utf-8")) if args.result else {}
    spec = json.loads(args.spec.read_text(encoding="utf-8")) if args.spec else {}
    num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
    answer = _ll(args.at) if args.at else ((float(res["lat"]), float(res["lon"])) if num(res.get("lat")) and num(res.get("lon")) else None)
    radius = args.radius if args.radius is not None else (float(res["radius_m"]) if num(res.get("radius_m")) else None)
    name = args.label or str(res.get("name") or res.get("label") or "answer")
    camera = _ll(args.camera) if args.camera else (tuple(spec["camera"]) if spec.get("camera") else None)
    heading = args.heading if args.heading is not None else spec.get("heading")
    hfov = args.hfov if args.hfov is not None else spec.get("hfov")
    rng = args.range if args.range is not None else spec.get("range_m")

    feats: list[dict] = []
    if args.board:
        feats += from_board(json.loads(args.board.read_text(encoding="utf-8")))
    if args.fit:
        feats += from_fit(json.loads(args.fit.read_text(encoding="utf-8")), args.top)
    feats += from_spec(spec)
    if camera:
        feats += from_camera(camera, heading, hfov, rng, answer)
    if answer:
        feats += from_answer(answer, radius, name)
    if not feats:
        sys.exit("nothing to export: give --result with lat/lon, --at, --camera, --spec, --board or --fit")

    fc = {"type": "FeatureCollection", "name": name, "features": feats}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if kind == ".kml":
        args.out.write_text(to_kml(fc, name), encoding="utf-8")
    else:
        args.out.write_text(json.dumps(fc, ensure_ascii=False, indent=1), encoding="utf-8")
    counts = {}
    for f in feats:
        counts[f["properties"]["role"]] = counts.get(f["properties"]["role"], 0) + 1
    print(f"{args.out}: " + ", ".join(f"{v} {k}" for k, v in counts.items()))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
