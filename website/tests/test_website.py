import hashlib
import json
import os
import re
import shutil
import subprocess
import unittest
from datetime import date
from http.client import HTTPConnection
from tempfile import TemporaryDirectory
from threading import Thread

from website.preview import ASSETS, FIXTURES, ROOT, preview


class WebsiteTests(unittest.TestCase):
    def test_example_contract(self):
        data = json.loads((ROOT / "fixtures/data.json").read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"current", "builtAt", "headCommit", "statuses",
                                     "areas", "majors", "systems", "recentChanges"})
        self.assertEqual(data["headCommit"], "0" * 40)
        versions = {v["version"] for v in data["majors"]}
        self.assertIn(data["current"], versions)
        self.assertEqual(len(versions), len(data["majors"]))
        for version in data["majors"]:
            self.assertEqual(set(version), {"version", "name", "date"})
            date.fromisoformat(version["date"])
        areas, prefixes, ids = set(), set(), set()
        for area in data["areas"]:
            self.assertEqual(set(area), {"id", "title", "scope"})
            self.assertNotIn(area["id"], areas)
            areas.add(area["id"])
        for system in data["systems"]:
            self.assertEqual(set(system), {"prefix", "system", "area", "summary",
                                           "custom", "eras", "entries"})
            self.assertIn(system["area"], areas)
            self.assertNotIn(system["prefix"], prefixes)
            prefixes.add(system["prefix"])
            eras = set()
            for era in system["eras"]:
                self.assertEqual(set(era), {"id", "title", "start", "end", "kind",
                                            "implicit", "upstreamUnassessed"})
                self.assertNotIn(era["id"], eras)
                eras.add(era["id"])
                self.assertIn(era["start"], versions)
                self.assertIn(era["end"], versions | {None})
            for entry in system["entries"]:
                required = {"id", "_era", "rule", "status", "source"}
                optional = {"evidence", "pointer", "code", "history", "added", "removed", "note"}
                self.assertTrue(required <= entry.keys() <= required | optional)
                self.assertIn(entry["_era"], eras)
                for event in entry.get("history", []):
                    self.assertEqual(set(event), {"patch", "change", "source"})
                    self.assertIn(event["patch"], versions)
                self.assertTrue(entry["id"].startswith(system["prefix"] + "."))
                self.assertNotIn(entry["id"], ids)
                ids.add(entry["id"])
                self.assertIn(entry["status"], data["statuses"])
                if entry["status"] == "verified":
                    stamp, description = entry["evidence"].split(" · ", 1)
                    date.fromisoformat(stamp)
                    self.assertTrue(description.strip())
        self.assertIn("example.lantern.light", ids)
        for finding in data["recentChanges"]["highlights"]:
            self.assertEqual(set(finding), {"id", "date", "name", "summary"})
            self.assertIn(finding["id"], ids)
            date.fromisoformat(finding["date"])
        self.assertEqual(set(data["recentChanges"]), {"highlights"})

    def test_related_examples(self):
        def read(name):
            return json.loads((self.folder / name).read_text(encoding="utf-8"))

        manifest = read("code-index.json")
        self.assertEqual(set(manifest), {"commit", "summary", "fileParts"})
        self.assertEqual(set(manifest["summary"]), {"prodFiles", "methods"})
        files = {}
        for name in manifest["fileParts"]:
            self.assertIn(name, FIXTURES)
            digest = hashlib.sha256((self.folder / name).read_bytes()).hexdigest()[:16]
            self.assertEqual(name, f"code-files-{digest}.json")
            part = read(name)
            self.assertFalse(files.keys() & part.keys())
            files.update(part)
        self.assertEqual(len(files), manifest["summary"]["prodFiles"])
        self.assertEqual(sum(len(f["methods"]) for f in files.values()), manifest["summary"]["methods"])
        for file in files.values():
            self.assertEqual(set(file), {"project", "layer", "lines", "methods", "callFiles", "stats", "tests"})
            for method in file["methods"]:
                self.assertEqual(set(method), {"name", "line"})
                self.assertIn(method["line"], range(1, file["lines"] + 1))
            self.assertLessEqual(set(file["callFiles"]), files.keys())
        systems = read("data.json")["systems"]
        prefixes = {s["prefix"] for s in systems}
        for system in systems:
            for entry in system["entries"]:
                self.assertLessEqual(set(entry.get("code", [])), files.keys())

        stats = read("stat-catalogue.json")
        self.assertEqual(set(stats), {"pin", "fresh", "lines", "rows"})
        ids = {stat["id"] for stat in stats["rows"]}
        self.assertEqual(len(ids), len(stats["rows"]))
        for index, (_, keys) in enumerate(stats["lines"]):
            self.assertEqual(set(keys), {s["id"] for s in stats["rows"] if index in s["lines"]})
        for stat in stats["rows"]:
            fields = {"id", "key", "local", "sources", "lines", "refs", "status"}
            self.assertTrue(fields <= stat.keys() <= fields | {"change", "review"})
            self.assertLessEqual(stat["sources"].keys(), {"equipment", "craft"})
            if "review" in stat:
                self.assertEqual(set(stat["review"]), {"summary", "evidence"})
            if stat["status"] == "verified":
                date.fromisoformat(stat["review"]["evidence"][:10])
            self.assertEqual(stat["refs"], sum(stat["key"] in f["stats"] for f in files.values()))

        commits = read("history.json")["commits"]
        prs = read("prs.json")["prs"]
        issues = read("issues.json")["issues"]
        for item in commits + prs + issues:
            self.assertLessEqual(set(item["systems"]), prefixes)
            for file in item["files"]:
                self.assertIn(file if isinstance(file, str) else file["path"], files)
        for issue in issues:
            self.assertEqual(set(issue), {"number", "title", "excerpt", "updatedAt", "systems", "files", "linkedPrs"})
            self.assertEqual({link["pr"] for link in issue["linkedPrs"]},
                             {pr["number"] for pr in prs if issue["number"] in pr["linkedIssues"]})
        for pr in prs:
            self.assertEqual(set(pr), {"number", "title", "draft", "updatedAt", "systems", "files", "linkedIssues"})
        for commit in commits:
            self.assertEqual(set(commit), {"sha", "date", "kind", "subject", "systems", "files"})
        for point in read("perf.json")["points"]:
            self.assertEqual(set(point), {"sha", "date", "values"})
            self.assertIn(point["sha"], {c["sha"] for c in commits})

    def setUp(self):
        self.server, self.folder = self.enterContext(preview())
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def test_only_preview_files_are_served(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        files = {p.relative_to(self.folder).as_posix() for p in self.folder.rglob("*") if p.is_file()}
        self.assertEqual(files, {*ASSETS, *FIXTURES})
        connection = HTTPConnection(*self.server.server_address, timeout=5)
        self.addCleanup(connection.close)
        for path in ["/", "/stats", "/stats.html", "/data.json", "/app.js", "/fonts/OFL.txt"]:
            connection.request("GET", path)
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertTrue(response.read())
        for path in ["/.git/config", "/../README.md", "/fixtures/data.json", "/fonts/"]:
            connection.request("GET", path)
            response = connection.getresponse()
            self.assertEqual(response.status, 404)
            response.read()

    def test_busy_port_is_refused(self):
        with self.assertRaises(OSError), preview(self.server.server_port):
            self.fail("A second preview shared the port")

    def open_browser(self, width, route=""):
        browser = os.environ.get("ARCHIVES_BROWSER") or shutil.which("google-chrome")
        if not browser:
            self.skipTest("Set ARCHIVES_BROWSER to your Chrome or Edge executable")
        profile = self.enterContext(TemporaryDirectory(dir=ROOT, prefix=".preview-profile-"))
        return subprocess.run([
            browser, "--headless", "--no-first-run", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            f"--user-data-dir={profile}",
            f"--window-size={width},800", "--virtual-time-budget=5000", "--dump-dom",
            f"http://127.0.0.1:{self.server.server_port}/{route}",
        ], capture_output=True, encoding="utf-8", errors="replace", timeout=30, check=True).stdout

    def test_invalid_data_is_explained(self):
        path = self.folder / "data.json"
        example = json.loads(path.read_text(encoding="utf-8"))
        unknown_area = {**example["systems"][0], "area": "unknown"}
        for change in ({"majors": []}, {"systems": [unknown_area]}):
            with self.subTest(change=list(change)):
                path.write_text(json.dumps({**example, **change}), encoding="utf-8")
                self.assertIn("Couldn’t load example data</h1>", self.open_browser(1280))

    def test_legacy_stat_link(self):
        html = self.open_browser(1280, "stats#stat=103")
        self.assertIn('Stat 103</code>', html)

    def test_excluded_rules_and_stale_location(self):
        path = self.folder / "data.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        s = data["systems"][0]
        example = s["entries"][0]
        for i, change in enumerate(({"pointer": True}, {"status": "skip"}, {"status": "unassessed"})):
            s["entries"].append({**example, "id": f"excluded.{i}", **change})
        data["areas"].append({"id": "server", "title": "Server", "scope": "Server"})
        data["systems"].extend([{**s, "area": "server"}, {**s, "custom": True}])
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertIn(">3 of 6</strong>", self.open_browser(1280))
        html = self.open_browser(390, "#rule=example.lantern.light&area=former&sys=old")
        self.assertIn("example.lantern.light</code>", html)

    def test_index_integrity(self):
        path = self.folder / "code-index.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        files = {}
        for name in manifest["fileParts"]:
            part = self.folder / name
            files.update(json.loads(part.read_text(encoding="utf-8")))
        part.write_bytes(part.read_bytes() + b" ")
        self.assertIn("Couldn’t load example data</h1>", self.open_browser(1280, "#tab=code"))
        path.write_text(json.dumps({"summary": manifest["summary"], "files": files}), encoding="utf-8")
        self.assertIn("Harbour/Gate.cs", self.open_browser(1280, "#tab=code"))
        del files["Harbour/Gate.cs"]
        path.write_text(json.dumps({"summary": manifest["summary"], "files": files}), encoding="utf-8")
        self.assertIn("Couldn’t load example data</h1>", self.open_browser(1280, "#tab=overlaps"))

    def test_browser(self):
        shutil.copyfile(ROOT / "tests/browser.js", self.folder / "browser.js")
        with (self.folder / "index.html").open("a", encoding="utf-8") as index:
            index.write('<script type="module" src="browser.js"></script>')

        for width in (390, 1280):
            with self.subTest(width=width):
                outcome = re.search(r'<body[^>]* data-test="([^"]+)"', self.open_browser(width))
                self.assertIsNotNone(outcome, "Browser checks did not finish")
                self.assertEqual(outcome[1], "passed")
