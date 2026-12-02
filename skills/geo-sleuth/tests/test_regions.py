#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Offline regressions for region packs and country context. Run: uv run skills/geo-sleuth/tests/test_regions.py"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SKILL = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))
import regions  # noqa: E402

# A fake second country whose area code 020 collides with China's, and whose 0120 covers two districts
FIXTURE = {
    "region.json": {"code": "QQ", "name": "Testland", "names": ["Testland", "TL"], "status": "community", "docs": ["clues.md"],
                    "admin_levels": {"1": "admin1", "2": "admin2"},
                    "lookups": {"area-code": {"file": "data/area_codes.json"}}},
    "data/area_codes.json": {"_meta": {"kind": "area-code", "source": ["https://example.org/codes"], "fetched": "2026-10-08",
                                       "license": "CC0", "count": 3, "normalize": {"digits_only": True, "ensure_prefix": "0"}},
                             "entries": {"020": [{"admin1": "North", "admin2": "Porta"}],
                                         "0120": [{"admin1": "North", "admin2": "Alda"}, {"admin1": "North", "admin2": "Brin"}],
                                         "0431": [{"admin1": "吉林省", "admin2": "长春市", "district": "朝阳区"}]}},
    "tests.json": [{"kind": "area-code", "value": "0120-555", "expect": [{"admin1": "North", "admin2": "Alda"}, {"admin1": "North", "admin2": "Brin"}]}],
    "clues.md": "# Testland\n\n## Signs\n\n### Blue signs\n- Look for: blue\n- Points to: North\n- Strength: weak\n- Counterexamples: none seen\n- Sources: test\n",
}


def write_pack(root: Path, files: dict) -> Path:
    d = root / "qq"
    for rel, body in files.items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body if isinstance(body, str) else json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return d


def run(script: str, *args: str, env: dict | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / script), *args], capture_output=True, text=True, encoding="utf-8",
                          env={**os.environ, "PYTHONUTF8": "1", **(env or {})}, cwd=cwd)


class BundledPacks(unittest.TestCase):
    def test_bundled_packs_pass_lint(self):
        r = run("regions.py", "lint")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_poi_default_sources_come_from_the_pack_that_claims_the_script(self):
        for keyword, sources in (("万科城", "so,osm,sug"), ("東京タワー", "so,osm,sug"), ("Starbucks", None), ("서울역", None)):
            self.assertEqual((regions.poi_for_script(keyword) or {}).get("sources"), sources, keyword)
        from unittest.mock import patch
        with patch.object(regions, "packs", return_value={}):
            self.assertIsNone(regions.poi_for_script("万科城"))      # core itself prefers no country

    def test_malformed_optional_settings_do_not_break_other_packs(self):
        from unittest.mock import patch
        good = {"osm_name_keys": ["name:fr"], "services": {"poi": {"sources": "osm", "keyword_scripts": ["LATIN"]}}}
        for bad in ({"osm_name_keys": 7}, {"services": {"poi": {"keyword_scripts": [7]}}},
                    {"services": []}, {"services": {"poi": ["osm"]}}):
            with self.subTest(bad=bad), patch.object(regions, "packs", return_value={"AA": bad, "ZZ": good}):
                self.assertEqual(regions.osm_name_keys(), ("name", "name:fr"))
                self.assertEqual(regions.poi_for_script("Cafe"), good["services"]["poi"])

    def test_script_names_must_be_a_list_not_an_accidental_character_prefix_set(self):
        from unittest.mock import patch
        with patch.object(regions, "packs", return_value={"AA": {"osm_name_keys": "name:fr", "services": {"poi": {"sources": "so", "keyword_scripts": "LATIN"}}}}):
            self.assertEqual(regions.osm_name_keys(), ("name",))
            self.assertIsNone(regions.poi_for_script("Cafe"))

    def test_cn_lookups_keep_their_answers(self):
        m = regions.lookup("plate", "粤B·12345", "cn")["matches"]
        self.assertEqual([(x["admin1"], x.get("admin2")) for x in m], [("广东省", "深圳市")])
        m = regions.lookup("area-code", "0817-1234567")["matches"]
        self.assertEqual([(x["country_code"], x["admin2"]) for x in m], [("CN", "南充市")])

    def test_descriptions_are_not_places(self):
        # Wikipedia cells like "市区普通汽车" (city-area cars) used to become fake candidates
        m = regions.lookup("plate", "京A", "cn")["matches"]
        self.assertEqual(len(m), 1)
        self.assertEqual({k for k in regions.MATCH_LEVELS if m[0].get(k)}, {"admin1"})

    def test_unknown_country_is_unsupported_not_china(self):
        r = run("clues.py", "lookup", "area-code", "020", "--country", "India", "--json")
        d = json.loads(r.stdout)
        self.assertEqual(d["status"], "unsupported")
        self.assertEqual(d["matches"], [])

    def test_country_without_that_table_is_unsupported(self):
        d = regions.lookup("plate", "ABC", "jp")
        self.assertEqual(d["status"], "unsupported")

    def test_foreign_plate_format_is_not_matched_against_cn(self):
        d = regions.lookup("plate", "KA01AB1234")
        self.assertEqual(d["matches"], [])

    def test_foreign_plate_format_reaches_the_agent_with_each_table_usage(self):
        # QA against the bundled packs, which is what an agent runs; the status rules themselves are in MixedFormatPacks.
        d = regions.lookup("plate", "KA01AB1234")
        self.assertEqual((d["status"], d["searched"]), ("not_applicable", []))
        self.assertIn("doesn't fit the CN plate format", d["note"])
        self.assertIn("whole civil plate", d["note"])          # TR usage reaches the caller too

    def test_same_name_districts_stay_apart(self):
        rows = run("clues.py", "lookup", "admin", "朝阳区", "--json")
        chains = {tuple(m["chain"]) for m in json.loads(rows.stdout)["matches"]}
        self.assertIn(("北京市", "朝阳区"), chains)
        self.assertIn(("吉林省", "长春市", "朝阳区"), chains)

    def test_uz_non_geographic_area_code_gives_tashkent_no_preference_over_samarkand(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            board = Path(tmpdir) / "board.json"
            run("board.py", "--board", str(board), "init", "--photo", "x.jpg", "--country", "uz")
            run("board.py", "--board", str(board), "add", "Toshkent", "Samarqand", "--level", "admin1")
            r = run("board.py", "--board", str(board), "apply", "--kind", "area-code", "--value", "+998 78 123 45 67", "--country", "uz")
            self.assertEqual(r.returncode, 0, r.stderr)
            b = json.loads(board.read_text(encoding="utf-8"))
            lr = {e["candidate"]: e["lr"] for e in b.get("evidence", [])}
            self.assertNotIn("Toshkent", lr)
            self.assertNotIn("Samarqand", lr)

    def test_uz_board_next_prints_maktab_tip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            board = Path(tmpdir) / "board.json"
            run("board.py", "--board", str(board), "init", "--photo", "x.jpg", "--country", "uz")
            run("board.py", "--board", str(board), "add", "Toshkent", "Samarqand", "--level", "admin1")
            r = run("board.py", "--board", str(board), "next")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("maktab", r.stdout)


class MixedFormatPacks(unittest.TestCase):
    """Status when an installed pack couldn't be searched: that is a lookup error, not a format verdict about the value."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        good = admin_pack(self.root / "aa", SAME_NAMES, {"plate": {"file": "plates.json"}},
                          {"plates.json": {"_meta": {"kind": "plate", "source": ["test"], "fetched": "2026-11-19",
                                                      "license": "CC0", "key_pattern": "^[A-Z]{3}(?=\\d{4}$)",
                                                      "usage": "three letters and four digits, ABC1234"},
                                            "entries": {"ABC": [{"admin1": "North"}]}}})
        good["code"] = "AA"
        self.packs = {"AA": good,
                      "ZZ": {"code": "ZZ", "name": "Brokenland", "dir": self.root / "zz",
                             "lookups": {"plate": {"file": "data/missing.json"}}}}

    def tearDown(self):
        self.tmp.cleanup()

    def lookup(self, kind: str, value: str) -> dict:
        from unittest.mock import patch
        with patch.object(regions, "packs", return_value=self.packs):
            return regions.lookup(kind, value)

    def test_no_table_could_search_the_value_is_an_error_not_a_format_verdict(self):
        d = self.lookup("plate", "12-34")
        self.assertEqual((d["status"], d["searched"]), ("error", []))
        self.assertIn("ZZ pack is broken", d["note"])
        self.assertIn("three letters and four digits", d["note"])   # the healthy table's usage still reaches the caller

    def test_matches_from_healthy_tables_survive_a_broken_one(self):
        d = self.lookup("plate", "ABC1234")
        self.assertEqual((d["status"], [m["country_code"] for m in d["matches"]]), ("ok", ["AA"]))
        self.assertIn("ZZ pack is broken", d["note"])

    def test_a_kind_no_pack_declares_is_unsupported(self):
        self.assertEqual(self.lookup("postal-code", "12345")["status"], "unsupported")


class FixturePack(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        write_pack(self.root / "packs", FIXTURE)
        self.env = {"GEO_SLEUTH_REGIONS": str(self.root / "packs")}

    def tearDown(self):
        self.tmp.cleanup()

    def lookup(self, *args):
        return json.loads(run("clues.py", "lookup", *args, "--json", env=self.env).stdout)

    def test_no_country_returns_every_country(self):
        d = self.lookup("area-code", "020")
        self.assertEqual(sorted(m["country_code"] for m in d["matches"]), ["CN", "QQ"])
        self.assertIn("several countries", d["note"])

    def alias_pack(self, **alias) -> tuple[Path, dict]:
        """Fixture pack with an admin table whose 'Ålda' item carries `alias` (aliases=...), suffix ' District'."""
        files = json.loads(json.dumps(FIXTURE))
        files["region.json"].update(admin_table="data/admin.json", name_suffixes=[" District"])
        files["data/admin.json"] = {"_meta": {"source": ["test"], "fetched": "2026-10-18", "license": "CC0"},
                                    "items": [{"name": "North", "code": "1", "level": 1, "parent": ""},
                                              {"name": "Ålda", "code": "11", "level": 2, "parent": "North", **alias}]}
        d = write_pack(self.root / "alias", files)
        return d, {"GEO_SLEUTH_REGIONS": str(self.root / "alias")}

    def admin(self, q, env, *country):
        r = run("clues.py", "lookup", "admin", q, *country, "--json", env=env)
        self.assertNotIn("Traceback", r.stderr, q)
        return json.loads(r.stdout)["matches"]

    def test_admin_alias_finds_the_table_name(self):
        _, env = self.alias_pack(aliases=["Alda District"])
        for q in ("Ålda", "Ålda District", "Alda", "Alda District"):   # suffix stripped on the query and on the alias
            self.assertEqual([m["admin2"] for m in self.admin(q, env, "--country", "qq")], ["Ålda"], q)

    def test_malformed_aliases_fail_lint_and_leave_lookups_working(self):
        for bad in ("Alda", [7], [""], ["Alda", None], {"Alda": 1}, None):
            d, env = self.alias_pack(aliases=bad)
            errs, _ = regions.lint(dict(json.loads((d / "region.json").read_text(encoding="utf-8")), dir=d))
            self.assertTrue(any("aliases must be a list" in e for e in errs), (bad, errs))
            # an unrelated pack stays queryable while the malformed one is scanned
            self.assertIn(("北京市", "朝阳区"), {tuple(m["chain"]) for m in self.admin("朝阳区", env)}, bad)
            self.assertEqual([m["admin2"] for m in self.admin("Ålda", env, "--country", "qq")], ["Ålda"], bad)
            self.assertEqual(self.admin("A", env, "--country", "qq"), [], bad)   # a bare string isn't split into characters
        for ok in ({}, {"aliases": []}):
            d, _ = self.alias_pack(**ok)
            errs, _ = regions.lint(dict(json.loads((d / "region.json").read_text(encoding="utf-8")), dir=d))
            self.assertFalse(any("aliases" in e for e in errs), (ok, errs))

    def test_country_restricts(self):
        d = self.lookup("area-code", "020", "--country", "Testland")
        self.assertEqual([m["admin2"] for m in d["matches"]], ["Porta"])
        d = self.lookup("area-code", "020", "--country", "cn")
        self.assertEqual([m["admin2"] for m in d["matches"]], ["广州市"])

    def test_removing_the_pack_leaves_cn_unchanged(self):
        with_pack = [m for m in self.lookup("area-code", "0817")["matches"] if m["country_code"] == "CN"]
        without = json.loads(run("clues.py", "lookup", "area-code", "0817", "--json").stdout)["matches"]
        self.assertEqual(with_pack, without)

    def test_multi_place_key_gives_one_candidate_each(self):
        board = self.root / "board.json"
        run("board.py", "--board", str(board), "init", "--photo", "x.jpg", env=self.env)
        r = run("board.py", "--board", str(board), "apply", "--kind", "area-code", "--value", "0120-555", "--country", "qq", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        b = json.loads(board.read_text(encoding="utf-8"))
        self.assertIn("Alda", b["candidates"])
        self.assertIn("Brin", b["candidates"])
        self.assertEqual(b["candidates"]["Alda"]["cid"], "QQ/North/Alda")
        # one piece of evidence per place
        self.assertEqual(sum(1 for e in b["evidence"] if e["candidate"] == "North"), 1)

    def test_siblings_listed_by_children_are_down_weighted(self):
        # children records candidates with parent = the listed area; a lookup naming one of them must still count against the rest
        board = self.root / "board.json"
        run("board.py", "--board", str(board), "init", "--photo", "x.jpg", env=self.env)
        run("board.py", "--board", str(board), "add", "Porta", "Cora", "--level", "admin2", "--parent", "North", env=self.env)
        run("board.py", "--board", str(board), "apply", "--kind", "area-code", "--value", "020", "--country", "qq", env=self.env)
        b = json.loads(board.read_text(encoding="utf-8"))
        lr = {e["candidate"]: e["lr"] for e in b["evidence"]}
        self.assertGreater(lr["Porta"], 1)
        self.assertLess(lr["Cora"], 1)

    def test_same_name_elsewhere_gets_its_own_candidate(self):
        board = self.root / "board.json"
        run("board.py", "--board", str(board), "init", "--photo", "x.jpg", env=self.env)
        run("board.py", "--board", str(board), "add", "朝阳区", "--level", "district", "--parent", "北京市", env=self.env)
        r = run("board.py", "--board", str(board), "apply", "--kind", "area-code", "--value", "0431", "--country", "qq", env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        b = json.loads(board.read_text(encoding="utf-8"))
        self.assertIn("朝阳区 (长春市)", b["candidates"])
        beijing = [e for e in b["evidence"] if e["candidate"] == "朝阳区"]
        self.assertTrue(all(e["lr"] < 1 for e in beijing), beijing)

    def test_board_country_drives_apply_and_next(self):
        board = self.root / "board.json"
        run("board.py", "--board", str(board), "init", "--photo", "x.jpg", "--country", "cn", env=self.env)
        run("board.py", "--board", str(board), "apply", "--kind", "area-code", "--value", "020", env=self.env)
        b = json.loads(board.read_text(encoding="utf-8"))
        self.assertNotIn("Porta", b["candidates"])
        run("board.py", "--board", str(board), "add", "A区", "B区", "--level", "district", env=self.env)
        out = run("board.py", "--board", str(board), "next", env=self.env).stdout
        self.assertIn("baidu_pano.py sample", out)
        run("board.py", "--board", str(board), "country", "none", env=self.env)
        out = run("board.py", "--board", str(board), "next", env=self.env).stdout
        self.assertIn("gsv.py sheet", out)

    def board(self, *args):
        return run("board.py", "--board", str(self.root / "board.json"), *args, env=self.env)

    def read_board(self):
        return json.loads((self.root / "board.json").read_text(encoding="utf-8"))

    def test_country_without_the_table_is_not_down_weighted(self):
        # India has no pack here: an area code that isn't Chinese says nothing about India
        self.board("init", "--photo", "x.jpg")
        self.board("add", "China", "India", "Testland", "--level", "country")
        self.board("apply", "--kind", "area-code", "--value", "0817")
        lr = {}
        for e in self.read_board()["evidence"]:
            lr.setdefault(e["candidate"], []).append(e["lr"])
        self.assertEqual(lr["China"], [20.0])
        self.assertNotIn("India", lr)
        self.assertEqual(lr["Testland"], [0.05])   # its table was searched and had no 0817

    def test_country_context_doesnt_stand_in_for_unknown_countries(self):
        for how in (("init", "--photo", "x.jpg", "--country", "cn"), ("init", "--photo", "x.jpg")):
            (self.root / "board.json").unlink(missing_ok=True)
            self.board(*how)
            self.board("add", "China", "India", "--level", "country")
            self.board("apply", "--kind", "area-code", "--value", "0817", "--country", "cn")
            cands = {e["candidate"] for e in self.read_board()["evidence"]}
            self.assertIn("China", cands)
            self.assertNotIn("India", cands, how)

    def test_province_and_same_stem_city_are_two_places(self):
        self.board("init", "--photo", "x.jpg")
        self.board("add", "吉林省", "--level", "admin1")
        self.board("add", "吉林市", "--level", "admin2", "--parent", "吉林省")
        self.board("apply", "--kind", "plate", "--value", "吉B", "--country", "cn")
        b = self.read_board()
        self.assertEqual(sorted(b["candidates"]), ["吉林市", "吉林省"])
        self.assertEqual(b["candidates"]["吉林市"]["level"], "admin2")
        ev = {e["candidate"] for e in b["evidence"] if e["lr"] > 1}
        self.assertEqual(ev, {"吉林市", "吉林省"})

    def test_country_context_doesnt_overwrite_global_observations(self):
        self.board("init", "--photo", "x.jpg", "--country", "us")
        self.board("add", "United States", "Japan", "--level", "country")
        self.board("apply", "--kind", "driving-side", "--value", "left")
        lr = {e["candidate"]: e["lr"] for e in self.read_board()["evidence"]}
        self.assertGreater(lr["Japan"], 1)
        self.assertLess(lr["United States"], 1)
        self.board("country", "cn")
        r = self.board("apply", "--kind", "driving-side", "--value", "right")
        self.assertNotIn("returned nothing", r.stdout)

    def test_broken_pack_doesnt_break_other_countries(self):
        bad = self.root / "packs" / "zz"
        bad.mkdir(parents=True)
        (bad / "region.json").write_text(json.dumps({"code": "ZZ", "name": "Brokenland", "names": ["Brokenland"], "status": "stub",
                                                     "docs": [], "lookups": {"area-code": {"file": "data/missing.json"}}}), encoding="utf-8")
        d = self.lookup("area-code", "0817")
        self.assertEqual([m["country_code"] for m in d["matches"]], ["CN"])
        self.assertIn("ZZ pack is broken", d["note"])
        self.assertEqual(self.lookup("area-code", "0817", "--country", "zz")["status"], "error")
        # valid JSON of the wrong shape: same isolation, and lint reports it instead of crashing
        (bad / "data").mkdir()
        (bad / "data" / "missing.json").write_text("[]", encoding="utf-8")
        d = self.lookup("area-code", "0817")
        self.assertEqual([m["country_code"] for m in d["matches"]], ["CN"])
        r = run("regions.py", "lint", "zz", env=self.env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("must be an object", r.stdout)
        self.assertNotIn("Traceback", r.stderr)

    def test_lint_rejects_code_merged_names_and_missing_sources(self):
        bad = json.loads(json.dumps(FIXTURE))
        bad["data/area_codes.json"]["_meta"].pop("source")
        bad["data/area_codes.json"]["entries"]["0120"] = [{"admin1": "North", "admin2": "Alda / Brin"}]
        bad["helper.py"] = "print('hi')\n"
        bad["clues.md"] = FIXTURE["clues.md"].replace("- Counterexamples: none seen\n", "")
        d = write_pack(self.root / "bad", bad)
        regions.packs(reload=True)
        errs, _ = regions.lint(dict(json.loads((d / "region.json").read_text(encoding="utf-8")), dir=d))
        text = "\n".join(errs)
        self.assertIn("helper.py", text)
        self.assertIn("_meta.source", text)
        self.assertIn("Alda / Brin", text)
        self.assertIn("Counterexamples", text)

    def test_lint_reports_malformed_optional_manifest_settings(self):
        for field, value in [('osm_name_keys', 7), ('services', []), ('services', {'poi': ['osm']}),
                             ('services', {'poi': {'keyword_scripts': 'LATIN'}}), ('also_children', 'Elsewhere')]:
            with self.subTest(field=field, value=value):
                files = json.loads(json.dumps(FIXTURE))
                files['region.json'][field] = value
                d = write_pack(self.root / 'invalid-options', files)
                errs, _ = regions.lint(dict(files['region.json'], dir=d))
                self.assertTrue(any(field in e for e in errs), errs)


def admin_pack(root: Path, items: list[dict], lookups: dict | None = None, tables: dict | None = None) -> dict:
    """A minimal in-memory pack with an admin table (and optional prefix tables) for admin and format tests."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "admin.json").write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
    for rel_path, body in (tables or {}).items():
        (root / rel_path).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return {"code": "QQ", "name": "Testland", "dir": root, "admin_table": "admin.json",
            "admin_levels": {"4": "admin1", "8": "admin2"}, "lookups": lookups or {}}


# A state and a municipality share a name (São Paulo); a municipality is named like another state (Tocantins in Minas Gerais)
SAME_NAMES = [
    {"name": "São Paulo", "level": 4, "parent": ""},
    {"name": "Minas Gerais", "level": 4, "parent": ""},
    {"name": "Tocantins", "level": 4, "parent": ""},
    {"name": "Rio Grande do Sul", "level": 4, "parent": ""},
    {"name": "São Paulo", "level": 8, "parent": "São Paulo"},
    {"name": "Tocantins", "level": 8, "parent": "Minas Gerais"},
    {"name": "Sant'Ana do Livramento", "level": 8, "parent": "Rio Grande do Sul"},
]


class AdminNamesAndFormats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def find(self, pack: dict, name: str, **kw) -> list[tuple[str, int]]:
        from unittest.mock import patch
        with patch.object(regions, "packs", return_value={"QQ": pack}):
            return [(it["name"], it["level"]) for _, it in regions.admin_find(name, **kw)]

    def test_case_and_accents_are_ignored_only_when_nothing_matches_exactly(self):
        pack = admin_pack(self.root / "a", SAME_NAMES + [{"name": "Para", "level": 8, "parent": "Minas Gerais"},
                                                         {"name": "Pará", "level": 4, "parent": ""}])
        both = [("São Paulo", 4), ("São Paulo", 8)]
        self.assertEqual(self.find(pack, "sao paulo"), both)
        self.assertEqual(self.find(pack, "SÃO PAULO"), both)
        self.assertEqual(self.find(pack, "Sant’Ana do Livramento"), [("Sant'Ana do Livramento", 8)])   # typographic apostrophe
        self.assertEqual(self.find(pack, "sao paulo", fold=False), [])
        self.assertEqual(self.find(pack, "Pará"), [("Pará", 4)])        # an exact hit is not joined by its folded twin "Para"
        self.assertEqual(self.find(pack, "nowhere"), [])

    def test_an_alias_is_found_next_to_an_item_with_that_exact_name(self):
        # BR: Marau is a municipality in Rio Grande do Sul and an alias of Maraú in Bahia; the exact name used to hide the alias
        from unittest.mock import patch
        pack = admin_pack(self.root / "h", [{"name": "Bahia", "level": 4, "parent": ""},
                                            {"name": "Rio Grande do Sul", "level": 4, "parent": ""},
                                            {"name": "Maraú", "level": 8, "parent": "Bahia", "aliases": ["Marau", "Marau"]},
                                            {"name": "Marau", "level": 8, "parent": "Rio Grande do Sul", "aliases": ["Marau"]},
                                            {"name": "Seat in Bahia", "level": 8, "parent": "Maraú"},
                                            {"name": "Seat in Rio Grande do Sul", "level": 8, "parent": "Marau"}])
        both = [("Marau", 8), ("Maraú", 8)]                                    # items named so come first, each one once
        self.assertEqual(self.find(pack, "Marau"), both)
        self.assertEqual(self.find(pack, "Marau", fold=False), both)
        self.assertEqual(self.find(pack, "Maraú"), [("Maraú", 8)])
        with patch.object(regions, "packs", return_value={"QQ": pack}):         # children of a name: the item named so
            self.assertEqual([k["name"] for k in regions.admin_children("Marau")[1]], ["Seat in Rio Grande do Sul"])
        # With no item of that exact name, an exact alias doesn't cut the matches that ignore the pack's suffixes
        lk = admin_pack(self.root / "k", [{"name": "Kandy District", "level": 4, "parent": ""},
                                          {"name": "Kandy City", "level": 8, "parent": "Kandy District", "aliases": ["Kandy"]}])
        lk["name_suffixes"] = [" District", " City"]
        self.assertEqual(self.find(lk, "Kandy"), [("Kandy District", 4), ("Kandy City", 8)])

    def test_chain_follows_each_items_own_parent(self):
        pack = admin_pack(self.root / "b", SAME_NAMES)
        items = regions.admin_items(pack)
        tocantins_mg = next(i for i in items if i["name"] == "Tocantins" and i["level"] == 8)
        sp_city = next(i for i in items if i["name"] == "São Paulo" and i["level"] == 8)
        self.assertEqual({k: v for k, v in regions.match_from_item(pack, tocantins_mg).items() if k in regions.MATCH_LEVELS},
                         {"admin1": "Minas Gerais", "admin2": "Tocantins"})
        self.assertEqual({k: v for k, v in regions.match_from_item(pack, sp_city).items() if k in regions.MATCH_LEVELS},
                         {"admin1": "São Paulo", "admin2": "São Paulo"})
        self.assertEqual(regions.admin_chain(pack, sp_city), ["São Paulo", "São Paulo"])

    def test_chain_ends_whatever_the_item_order_and_on_bad_data(self):
        # Run in a child process with a timeout: the old walk looped forever on these tables, which would hang the suite
        items = [{"name": "São Paulo", "level": 8, "parent": "São Paulo"}, {"name": "São Paulo", "level": 4, "parent": ""},
                 {"name": "Loop", "level": 8, "parent": "Loop"},
                 {"name": "A", "level": 8, "parent": "B"}, {"name": "B", "level": 8, "parent": "A"},
                 {"name": "Orphan", "level": 8, "parent": "Missing"}]
        d = self.root / "c"
        d.mkdir()
        (d / "admin.json").write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
        code = ("import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import regions\n"
                "p = {'code': 'QQ', 'dir': Path(sys.argv[2]), 'admin_table': 'admin.json', 'admin_levels': {'4': 'admin1', '8': 'admin2'}}\n"
                "print(json.dumps({it['name'] + str(it['level']): regions.admin_chain(p, it) for it in regions.admin_items(p)}))")
        try:
            r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS), str(d)], capture_output=True, text=True,
                               encoding="utf-8", timeout=60)
        except subprocess.TimeoutExpired:
            self.fail("admin_chain did not finish: a same-name or cyclic parent made it loop")
        got = json.loads(r.stdout)
        self.assertEqual(got["São Paulo8"], ["São Paulo", "São Paulo"])     # the municipality listed first no longer loops
        self.assertEqual(got["São Paulo4"], ["São Paulo"])
        self.assertEqual(got["Loop8"], ["Loop"])
        self.assertEqual(got["A8"], ["B", "A"])
        self.assertEqual(got["Orphan8"], ["Missing", "Orphan"])            # a parent the table doesn't list stays on top

    def test_folding_covers_dotless_i_and_suffixes_written_with_a_space(self):
        tr = admin_pack(self.root / "tr", [{"name": "Aydın", "level": 4, "parent": ""}, {"name": "Iğdır", "level": 4, "parent": ""}])
        for q in ("AYDIN", "Aydin", "aydın", "IĞDIR", "Igdir"):
            self.assertEqual([n for n, _ in self.find(tr, q)], ["Aydın" if q.lower().startswith("ayd") else "Iğdır"], q)
        lk = dict(admin_pack(self.root / "lk", [{"name": "Western Province", "level": 4, "parent": ""},
                                                {"name": "Colombo District", "level": 8, "parent": "Western Province"}]),
                  name_suffixes=[" Province", " District"])
        self.assertEqual(self.find(lk, "colombo"), [("Colombo District", 8)])
        self.assertEqual(self.find(lk, "WESTERN"), [("Western Province", 4)])
        self.assertEqual(self.find(lk, "Colombo"), [("Colombo District", 8)])   # the exact, suffix-stripped path still works

    def test_a_value_in_another_format_says_what_the_table_takes(self):
        table = {"_meta": {"kind": "plate", "source": ["test"], "fetched": "2026-11-12", "license": "CC0",
                           "key_pattern": "^[A-Z]{3}(?=\\d{4}$)", "usage": "three letters and four digits, ABC1234"},
                 "entries": {"ABC": [{"admin1": "São Paulo"}]}}
        pack = admin_pack(self.root / "d", SAME_NAMES, {"plate": {"file": "plates.json"}}, {"plates.json": table})
        r = regions.prefix_lookup(pack, "plate", "12-34")
        self.assertEqual((r["status"], r["matches"]), ("not_applicable", []))
        self.assertIn("three letters and four digits", r["note"])
        self.assertEqual(regions.prefix_lookup(pack, "plate", "ABC1234")["status"], "ok")

    def test_drop_prefix_only_drops_a_written_international_prefix(self):
        spec = {"digits_only": True, "drop_prefix": ["+55", "0055"], "ensure_prefix": "0"}
        self.assertEqual(regions.normalize("+55 21 2541-1234", spec), "02125411234")
        self.assertEqual(regions.normalize("0055 21 2541-1234", spec), "02125411234")
        self.assertEqual(regions.normalize("(55) 3222-1234", spec), "05532221234")   # area code 55 itself is kept
        self.assertEqual(regions.normalize("55 3222-1234", spec), "05532221234")
        self.assertEqual(regions.normalize("+55 55 3222-1234", spec), "05532221234")   # only the first prefix is dropped
        # A string instead of a list (lint reports it) must not be read character by character
        self.assertEqual(regions.normalize("51 3222-1234", dict(spec, drop_prefix="+55")), "05132221234")

    def test_cli_and_board_name_a_value_in_another_format(self):
        table = {"_meta": {"kind": "plate", "source": ["test"], "fetched": "2026-11-12", "license": "CC0",
                           "key_pattern": "^[A-Z]{3}(?=\\d{4}$)", "usage": "three letters and four digits, ABC1234"},
                 "entries": {"ABC": [{"admin1": "North"}]}}
        files = json.loads(json.dumps(FIXTURE))
        files["region.json"]["lookups"]["plate"] = {"file": "data/plates.json"}
        files["data/plates.json"] = table
        files["tests.json"].append({"kind": "plate", "value": "ABC1234", "expect": [{"admin1": "North"}]})
        write_pack(self.root / "packs", files)
        env = {"GEO_SLEUTH_REGIONS": str(self.root / "packs")}
        r = run("clues.py", "lookup", "plate", "12-34", "--country", "qq", env=env)
        self.assertIn("not in this table's format", r.stdout)
        self.assertIn("three letters and four digits", r.stdout)
        d = json.loads(run("clues.py", "lookup", "plate", "12-34", "--country", "qq", "--json", env=env).stdout)
        self.assertEqual(d["status"], "not_applicable")
        board = self.root / "board.json"
        run("board.py", "--board", str(board), "init", "--photo", "x.jpg", env=env)
        r = run("board.py", "--board", str(board), "apply", "--kind", "plate", "--value", "12-34", "--country", "qq", env=env)
        self.assertIn("Value doesn't fit the table's format", r.stdout)
        self.assertIn("three letters and four digits", r.stdout)

    def test_exact_switch_gives_the_admin_lookup_as_it_was(self):
        files = json.loads(json.dumps(FIXTURE))
        files["region.json"]["admin_table"] = "data/admin.json"
        files["data/admin.json"] = {"_meta": {"source": ["test"], "fetched": "2026-11-13", "license": "CC0", "count": 4},
                                    "items": [{"name": "North", "code": "N", "level": 1, "parent": ""},
                                              {"name": "South", "code": "S", "level": 1, "parent": ""},
                                              {"name": "Maraú", "code": "N1", "level": 2, "parent": "North", "aliases": ["Marau"]},
                                              {"name": "Marau", "code": "S1", "level": 2, "parent": "South"}]}
        write_pack(self.root / "packs", files)
        env = {"GEO_SLEUTH_REGIONS": str(self.root / "packs")}

        def admin2(*args: str) -> list[str]:
            r = run("clues.py", "lookup", "admin", *args, "--country", "qq", "--json", env=env)
            return [m["admin2"] for m in json.loads(r.stdout)["matches"]]
        self.assertEqual(admin2("Marau"), ["Marau", "Maraú"])
        self.assertEqual(admin2("Marau", "--exact"), ["Marau"])            # no alias join
        self.assertEqual(admin2("MARAU"), ["Maraú", "Marau"])
        self.assertEqual(admin2("MARAU", "--exact"), [])                   # no folding
        r = run("clues.py", "lookup", "admin", "MARAU", "--country", "qq", "--exact", env=env)
        self.assertIn("without --exact", r.stdout)

    def test_a_hand_added_spelling_without_accents_receives_the_lookup(self):
        # No country on the board: the lookup's "Ålda" must land on the hand-added "ALDA", not create a twin that leaves
        # "ALDA" counted as "doesn't point here"
        files = json.loads(json.dumps(FIXTURE))
        files["region.json"]["admin_table"] = "data/admin.json"
        files["data/admin.json"] = {"_meta": {"source": ["test"], "fetched": "2026-11-12", "license": "CC0"},
                                    "items": [{"name": "North", "level": 1, "parent": ""}, {"name": "Ålda", "level": 2, "parent": "North"}]}
        files["data/area_codes.json"]["entries"]["0120"] = [{"admin1": "North", "admin2": "Ålda"}]
        files["tests.json"] = [{"kind": "area-code", "value": "0120-555", "expect": [{"admin1": "North", "admin2": "Ålda"}]}]
        write_pack(self.root / "packs", files)
        env = {"GEO_SLEUTH_REGIONS": str(self.root / "packs")}
        board = self.root / "board.json"
        run("board.py", "--board", str(board), "init", "--photo", "x.jpg", env=env)
        run("board.py", "--board", str(board), "add", "ALDA", "--level", "admin2", "--parent", "North", env=env)
        r = run("board.py", "--board", str(board), "apply", "--kind", "area-code", "--value", "0120-555", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        b = json.loads(board.read_text(encoding="utf-8"))
        self.assertNotIn("Ålda", b["candidates"])
        alda = [e for e in b["evidence"] if e["candidate"] == "ALDA"]
        self.assertTrue(alda and all(e["lr"] > 1 for e in alda), alda)

    def test_lint_rejects_a_malformed_drop_prefix(self):
        files = json.loads(json.dumps(FIXTURE))
        files["data/area_codes.json"]["_meta"]["normalize"]["drop_prefix"] = "+55"
        d = write_pack(self.root / "bad-prefix", files)
        errs, _ = regions.lint(dict(files["region.json"], dir=d))
        self.assertTrue(any("drop_prefix" in e for e in errs), errs)


class GlobalTables(unittest.TestCase):
    def test_driving_side_of_split_countries(self):
        import clues
        side = {c: clues.lookup_driving_side(None, c)["matches"][0]["side"] for c in
                ("China", "Hong Kong", "Macau", "United Kingdom", "Japan", "India", "United States", "Canada", "Ireland")}
        self.assertEqual(side, {"China": "right", "Hong Kong": "left", "Macau": "left", "United Kingdom": "left", "Japan": "left",
                                "India": "left", "United States": "right", "Canada": "right", "Ireland": "left"})


class SameNamesAndPoi(unittest.TestCase):
    def test_same_name_under_another_parent_is_kept(self):
        import board
        b = {"candidates": {}}
        for parent, cid in (("南京市", "CN/江苏省/南京市/鼓楼区"), ("福州市", "CN/福建省/福州市/鼓楼区")):
            key = board._slot(b, "鼓楼区", parent, cid, "district")
            self.assertIsNotNone(key)
            b["candidates"][key] = {"parent": parent, "cid": cid, "level": "district"}
        self.assertEqual(sorted(b["candidates"]), ["鼓楼区", "鼓楼区 (福州市)"])
        self.assertIsNone(board._slot(b, "鼓楼区", "福州市", "CN/福建省/福州市/鼓楼区", "district"))
        self.assertIsNone(board._slot(b, "鼓楼区", "南京市", None, "district"))

    def test_poi_region_without_pack_keeps_the_country_filter(self):
        import poi
        from unittest.mock import patch
        seen = {}

        def fake_osm(kw, city, n, proxy, country):
            seen["country"] = country
            return []
        with patch.object(poi, "search_osm", fake_osm), patch.object(poi, "search_so", side_effect=AssertionError("360 used")), \
                patch.object(sys, "argv", ["poi.py", "Connaught Place", "--region", "in"]):
            poi.main()
        self.assertEqual(seen["country"], "in")
        with patch.object(sys, "argv", ["poi.py", "x", "--region", "Narnia"]), self.assertRaises(SystemExit):
            poi.main()


class CallingCodeSubOnlyKeys(unittest.TestCase):
    """599 (Curacao, Bonaire, Saba, Sint Eustatius) and 672 (Norfolk Island) exist in the table only as "599-9" style keys."""

    def lookup(self, number):
        import clues  # noqa: PLC0415
        return {m["country"] for m in clues.lookup_calling_code(number)["matches"]}

    def test_codes_listed_only_with_a_sub_prefix_are_found(self):
        self.assertEqual(self.lookup("+599 9 736 1234"), {"Curaçao"})
        self.assertIn("Saba", self.lookup("+599 4 416 1234"))
        self.assertEqual(self.lookup("+672 3 12345"), {"Norfolk Island"})

    def test_shared_codes_still_pick_the_area_code(self):
        self.assertEqual(self.lookup("+1 242 555 0100"), {"Bahamas"})
        self.assertEqual(self.lookup("+33 1 23 45 67 89"), {"France"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
