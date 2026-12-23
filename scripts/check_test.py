"""The rules check.py applies, on a repository made for each test."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from check import check  # noqa: E402


def dashboard(uid, datasource="gaas-mimir", **extra):
    return {"uid": uid, "title": uid, "panels": [{"datasource": {"uid": datasource}, "targets": []}], **extra}


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, rel, content):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")

    def problems(self, base=None):
        return check(self.root, base)[0]

    def test_a_good_set_passes(self):
        self.write("website/website.json", dashboard("gaas-website", "gaas-loki"))
        self.write("uptime/uptime.json", dashboard("gaas-uptime", "$datasource"))
        self.assertEqual(self.problems(), [])

    def test_each_rule(self):
        cases = {
            "loose.json": (dashboard("a"), "its set's folder"),
            "web/broken.json": ("{", "not JSON"),
            "web/no-panels.json": ({"uid": "b", "title": "b"}, "not a dashboard"),
            "web/no-uid.json": ({"title": "c", "panels": []}, "uid must be"),
            "web/id.json": (dashboard("d", id=7), "has an id"),
            "web/other-ds.json": (dashboard("e", "some-prometheus"), "not one every tenant has"),
            "web/Site_2.json": (dashboard("g"), "lower-case letters"),
            "web/shared.json": (dashboard("f", "${DS_MIMIR}", __inputs=[]), "for sharing externally"),
        }
        for rel, (content, expected) in cases.items():
            with self.subTest(rel=rel):
                self.tearDown()
                self.setUp()
                self.write(rel, content)
                self.assertTrue(any(expected in p for p in self.problems()), self.problems())

    def test_a_stat_without_data_does_not_look_healthy(self):
        def stat(base, **defaults):
            return {"type": "stat", "title": "Down", "fieldConfig": {"defaults": {
                "thresholds": {"steps": [{"color": base, "value": None}, {"color": "green", "value": 0}]}, **defaults}}}
        for panels, expected in (
            ([stat("text")], None),
            ([stat("text", noValue="No limit set")], None),
            ([stat("text", noValue="0")], "shows 0 when it has no data"),
            ([stat("green")], "is green when it has no data"),
            ([{"type": "row", "panels": [stat("green")]}], "is green when it has no data"),
            ([stat("green", color={"mode": "fixed", "fixedColor": "blue"})], None),
            ([{**stat("green"), "options": {"colorMode": "none"}}], None),
            ([{**stat("text"), "targets": [{"expr": "count(up == 0) or vector(0)"}]}], "turns no data into 0"),
            ([{**stat("text"), "targets": [{"expr": "(count(up == 0) or vector(0)) and on() (count(up) > 0)"}]}], None),
        ):
            with self.subTest(expected=expected):
                self.write("a/one.json", {**dashboard("one"), "panels": panels})
                if expected is None:
                    self.assertEqual(self.problems(), [])
                else:
                    self.assertTrue(any(expected in p for p in self.problems()), self.problems())

    def test_an_empty_chart_says_why(self):
        def panel(kind, no_value=None, cells=None):
            overrides = [{"matcher": {"id": "byRegexp", "options": "/.*/"}, "properties": [{"id": "noValue", "value": cells}]}] if cells else []
            return {"type": kind, "title": "Heap", "fieldConfig": {"defaults": {"noValue": no_value} if no_value else {}, "overrides": overrides}}
        for panels, expected in (
            ([panel("timeseries", "No data yet?")], None),
            ([panel("table", "No data yet?", "-")], None),
            ([panel("timeseries")], "does not say why it is empty"),
            ([{"type": "row", "panels": [panel("table")]}], "does not say why it is empty"),
            ([panel("table", "No data yet?")], "fills an empty cell"),
        ):
            with self.subTest(expected=expected):
                self.write("a/one.json", {**dashboard("one"), "panels": panels})
                if expected is None:
                    self.assertEqual(self.problems(), [])
                else:
                    self.assertTrue(any(expected in p for p in self.problems()), self.problems())

    def test_a_uid_is_unique(self):
        self.write("a/one.json", dashboard("same"))
        self.write("b/two.json", dashboard("same"))
        self.assertTrue(any("is also the uid of" in p for p in self.problems()))

    def test_a_file_name_is_unique(self):
        self.write("a/one.json", dashboard("one"))
        self.write("b/one.json", dashboard("two"))
        self.assertTrue(any("has the same file name" in p for p in self.problems()))

    def test_a_uid_never_changes(self):
        git = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=self.root, check=True, capture_output=True)
        git("init", "-q", "-b", "main")
        self.write("web/site.json", dashboard("old-uid"))
        git("add", ".")
        git("commit", "-qm", "base")
        self.write("web/site.json", dashboard("new-uid"))
        self.assertTrue(any("uid changed from old-uid to new-uid" in p for p in self.problems("main")))
        self.assertTrue(any("no such ref" in p for p in self.problems("nope")))


if __name__ == "__main__":
    unittest.main()
