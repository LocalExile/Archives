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

from website.preview import ASSETS, ROOT, preview


class WebsiteTests(unittest.TestCase):
    def test_example_contract(self):
        data = json.loads((ROOT / "fixtures/data.json").read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"current", "builtAt", "headCommit", "statuses",
                                     "areas", "majors", "systems"})
        self.assertEqual(data["headCommit"], "0" * 40)
        version, = data["majors"]
        self.assertEqual(set(version), {"version", "name", "date"})
        self.assertEqual(version["version"], data["current"])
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
            era, = system["eras"]
            self.assertEqual(set(era), {"id", "title", "start", "end", "kind",
                                        "implicit", "upstreamUnassessed"})
            self.assertEqual(era["id"], "current")
            self.assertEqual(era["start"], data["current"])
            self.assertIsNone(era["end"])
            for entry in system["entries"]:
                required = {"id", "_era", "rule", "status", "source"}
                self.assertTrue(required <= entry.keys() <= required | {"evidence", "pointer"})
                self.assertEqual(entry["_era"], era["id"])
                self.assertTrue(entry["id"].startswith(system["prefix"] + "."))
                self.assertNotIn(entry["id"], ids)
                ids.add(entry["id"])
                self.assertIn(entry["status"], data["statuses"])
                if entry["status"] == "verified":
                    stamp, description = entry["evidence"].split(" · ", 1)
                    date.fromisoformat(stamp)
                    self.assertTrue(description.strip())
        self.assertIn("example.lantern.light", ids)

    def setUp(self):
        self.server, self.folder = self.enterContext(preview())
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def test_only_preview_files_are_served(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        files = {p.relative_to(self.folder).as_posix() for p in self.folder.rglob("*") if p.is_file()}
        self.assertEqual(files, {*ASSETS, "data.json"})
        connection = HTTPConnection(*self.server.server_address, timeout=5)
        self.addCleanup(connection.close)
        for path in ["/", "/data.json", "/app.js", "/fonts/OFL.txt"]:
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

    def open_browser(self, width):
        browser = os.environ.get("ARCHIVES_BROWSER") or shutil.which("google-chrome")
        if not browser:
            self.skipTest("Set ARCHIVES_BROWSER to your Chrome or Edge executable")
        profile = self.enterContext(TemporaryDirectory(dir=ROOT, prefix=".preview-profile-"))
        return subprocess.run([
            browser, "--headless", "--no-first-run", "--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            f"--user-data-dir={profile}",
            f"--window-size={width},800", "--virtual-time-budget=5000", "--dump-dom",
            f"http://127.0.0.1:{self.server.server_port}/",
        ], capture_output=True, encoding="utf-8", errors="replace", timeout=30, check=True).stdout

    def test_invalid_data_is_explained(self):
        path = self.folder / "data.json"
        example = json.loads(path.read_text(encoding="utf-8"))
        unknown_area = {**example["systems"][0], "area": "unknown"}
        for change in ({"majors": []}, {"systems": [unknown_area]}):
            with self.subTest(change=list(change)):
                path.write_text(json.dumps({**example, **change}), encoding="utf-8")
                self.assertIn("Couldn’t load example data</h1>", self.open_browser(1280))

    def test_browser(self):
        shutil.copyfile(ROOT / "tests/browser.js", self.folder / "browser.js")
        with (self.folder / "index.html").open("a", encoding="utf-8") as index:
            index.write('<script type="module" src="browser.js"></script>')

        for width in (390, 1280):
            with self.subTest(width=width):
                outcome = re.search(r'<body[^>]* data-test="([^"]+)"', self.open_browser(width))
                self.assertIsNotNone(outcome, "Browser checks did not finish")
                self.assertEqual(outcome[1], "passed")
