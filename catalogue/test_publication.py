"""Exercise both jobs with the synthetic GitHub and a throwaway file-only Git remote."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import continuity
import discover
import feed
import github
import prepare
from test_discover import NOW, World, example_world, manifest, policy, reply, zipped

ROOT = Path(__file__).resolve().parent.parent
MAIN = "a" * 40


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(contextlib.chdir(self.root))
        self.enterContext(mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                                         GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0"))
        self.remote = self.root / "origin.git"
        feed.git("init", "-q", "--bare", "-b", "main", str(self.remote))
        feed.git("--git-dir", str(self.remote), "config", "uploadpack.allowFilter", "true")
        self.checkout()
        self.main = self.advance_main()
        self.world, self.now, self.cache = example_world(), NOW, None
        self.options = dict(GITHUB_SHA=self.main, GITHUB_EVENT_NAME="workflow_dispatch", GITHUB_TOKEN="synthetic",
                            GITHUB_REF="refs/heads/main", GITHUB_REPOSITORY=continuity.REPO, GITHUB_RUN_ATTEMPT="1",
                            PUBLICATION_ENABLED="true")
        self.rules = policy()

    def checkout(self):
        # A fresh checkout per job, like checkout with fetch-depth 1.
        where = Path(tempfile.mkdtemp(dir=self.root))
        os.chdir(where)
        feed.git("init", "-q", "-b", "main")
        feed.git("remote", "add", "origin", self.remote.as_uri())

    def advance_main(self):
        feed.git("-c", "user.name=Tests", "-c", "user.email=tests@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "seed")
        feed.git("push", "-q", "origin", "HEAD:main")
        return feed.git("rev-parse", "HEAD").decode().strip()

    def scan(self, *, client=None, **overrides):
        self.now += timedelta(minutes=1)
        self.checkout()
        self.log, self.out = [], Path.cwd() / "output"
        with (mock.patch.object(prepare.github, "GitHub", return_value=client or self.world.client()),
              mock.patch.object(discover, "load_policy", return_value=self.rules),
              mock.patch.object(continuity, "load", return_value=self.cache),
              contextlib.redirect_stdout(io.StringIO())):
            result = prepare.prepare({**self.options, **overrides}, self.out, self.now, self.log.append)
        if result:
            folder = self.out / "public"
            folder.mkdir()
            (folder / feed.FILE).write_bytes((self.out / feed.FILE).read_bytes())
            return dict(result, folder=folder, main=self.main, restore=overrides.get("RESTORE", ""))
        return result

    def preview(self, **options):
        self.assertFalse(self.scan(DRY_RUN="true", **options))
        self.assertFalse((self.out / "state.json").exists())
        self.assertIn("Review code", self.log[-1])
        return self.log[-1].split()[-1]

    def store_state(self):
        self.cache = json.loads((self.out / "state.json").read_bytes())

    def send(self, **options):
        request = self.scan(DRY_RUN="false", **options)
        self.assertTrue(request)
        self.store_state()
        self.checkout()
        return feed.publish(**request)

    def bootstrap(self):
        return self.send(BOOTSTRAP="true", REVIEWED=self.preview(BOOTSTRAP="true", PUBLICATION_ENABLED=""))

    def live(self):
        return prepare.public(feed.snapshot(feed.head(self.main)))

    def test_bootstrap_confirmation_orphan_and_repeat(self):
        with self.assertRaisesRegex(ValueError, "Bootstrap"):
            self.scan()
        code = self.preview(BOOTSTRAP="true")
        self.assertEqual("", feed.head(self.main))
        self.world.repos[101]["releases"][0]["body"] = "updated after preview"
        with self.assertRaisesRegex(ValueError, "review code"):
            self.scan(DRY_RUN="false", BOOTSTRAP="true", REVIEWED=code)
        head = self.bootstrap()
        self.assertEqual([head], feed.git("rev-list", "--parents", head).decode().split())
        self.assertEqual([feed.FILE], feed.git("ls-tree", "--name-only", head).decode().splitlines())
        self.assertEqual(3, len(self.live()["mods"]))
        with self.assertRaisesRegex(ValueError, "Bootstrap"):
            self.scan(BOOTSTRAP="true")
        before = self.world.downloads()
        self.assertFalse(self.scan(DRY_RUN="false"))
        self.assertEqual(before, self.world.downloads())
        self.store_state()
        self.assertTrue(discover.usable_state(self.cache, feed.snapshot(head)))
        self.assertEqual(head, feed.head(self.main))

    def test_empty_bootstrap_last_listing_and_unexpected_empty(self):
        self.world = World()
        first = self.bootstrap()
        self.assertEqual([], self.live()["mods"])
        self.world = example_world()
        del self.world.repos[102]
        head = self.send()
        self.assertEqual(first, feed.git("rev-parse", head + "^").decode().strip())
        self.world.repos[101]["meta"]["topics"] = []
        with self.assertRaises(discover.RunFailed):
            self.scan(DRY_RUN="false")
        self.assertEqual(head, feed.head(self.main))
        with self.assertRaisesRegex(ValueError, "review code"):
            self.scan(DRY_RUN="false", ALLOW_DROP="true")
        self.send(ALLOW_DROP="true", REVIEWED=self.preview(ALLOW_DROP="true"))
        self.assertEqual([], self.live()["mods"])

    def test_lece_only_publication_refresh_and_loss_guard(self):
        del self.world.repos[102]
        self.bootstrap()
        heads = []
        for version in ("2.0.0", "3.0.0"):
            data = manifest(version=version, nativeClient={
                "required": True, "sdkVersionRange": ">=1.6.0", "supportedBuilds": ["3.29.3d"],
                "overlays": ["Mods/orchard/a.txt"]})
            self.world.publish(101, data, package={"mod.json": json.dumps(data).encode(), "Main.cs": b"",
                                                   "client/Mods/orchard/a.txt": b""})
            head = self.send()
            heads.append(head)
            self.assertEqual([], self.live()["mods"])
            self.assertEqual(version, self.live()["leceV1"][0]["version"])
            self.assertFalse(self.scan(DRY_RUN="false"))
            self.store_state()
            self.assertIn("orchard", self.cache["repos"]["101"]["keys"])
            self.assertNotIn("staged", self.cache["repos"]["101"])
        # Restore of a leceV1 snapshot rechecks its publisher/opt-in via check_publishers.
        self.world.repos[101]["meta"]["topics"] = []
        with self.assertRaisesRegex(ValueError, "Cannot confirm repository #101"):
            self.scan(DRY_RUN="true", RESTORE=heads[0])
        with self.assertRaises(discover.RunFailed):
            self.scan(DRY_RUN="false")
        self.assertEqual(head, feed.head(self.main))

    def test_last_listing_client_transition_requires_drop_review(self):
        del self.world.repos[102]
        head = self.bootstrap()
        self.assertEqual(["1.0.0"], [r["version"] for r in self.live()["mods"]])
        self.world.publish(101, manifest(version="2.0.0", nativeClient={"required": False}))
        with self.assertRaises(discover.RunFailed):
            self.scan(DRY_RUN="false")
        self.assertEqual(head, feed.head(self.main))
        cleared = self.send(ALLOW_DROP="true", REVIEWED=self.preview(ALLOW_DROP="true"))
        self.assertEqual([], self.live()["mods"])
        downloads = self.world.downloads()
        self.assertFalse(self.scan(DRY_RUN="false"))
        self.assertEqual(downloads, self.world.downloads())
        self.assertEqual(cleared, feed.head(self.main))

    def test_metadata_only_update_and_count_batching(self):
        first = self.bootstrap()
        release = self.world.repos[102]["releases"][1]
        release["assets"][0]["download_count"] += 1
        self.assertFalse(self.scan(GITHUB_EVENT_NAME="schedule", DISCOVERY_ENABLED="true"))
        self.assertEqual(first, feed.head(self.main))
        self.now += timedelta(days=1)
        self.send(GITHUB_EVENT_NAME="schedule", DISCOVERY_ENABLED="true")
        self.assertEqual(43, self.live()["mods"][-1]["downloadCount"])
        release["body"] = "新しい雪 🌨"
        self.send(GITHUB_EVENT_NAME="schedule", DISCOVERY_ENABLED="true")
        self.assertEqual(release["body"], self.live()["mods"][-1]["notes"])

    def test_incomplete_budget_invalid_release_and_publication_pause(self):
        first = self.bootstrap()
        self.world.publish(101, manifest(version="2.0.0"), package=b"not a ZIP")
        self.assertFalse(self.scan(DRY_RUN="false"))  # last good release still qualifies
        self.world.repos[102]["releases"][1]["body"] = "must wait"
        self.world.search_hook = lambda data: dict(data, incomplete_results=True)
        self.assertFalse(self.scan(DRY_RUN="false", ALLOW_DROP="true"))
        self.assertIn("Incomplete", self.log[-1])
        self.world.search_hook = None
        self.assertFalse(self.scan(DRY_RUN="false", client=self.world.client(max_requests=2)))
        self.assertIn("Incomplete", self.log[-1])
        self.assertFalse(self.scan(GITHUB_EVENT_NAME="schedule", DISCOVERY_ENABLED="true", PUBLICATION_ENABLED=""))
        self.assertIn("disabled", self.log[-1])
        self.assertFalse(self.scan(DRY_RUN="false", PUBLICATION_ENABLED="false"))
        self.store_state()
        self.assertTrue(discover.usable_state(self.cache, feed.snapshot(first)))
        self.assertIn("disabled", self.log[-1])
        self.world.broken["/search/"] = reply({}, 401)
        with self.assertRaises(github.Fatal):
            self.scan(DRY_RUN="false")
        self.assertEqual(first, feed.head(self.main))

    def test_stale_first_miss_after_expiry_and_recovery_without_artifacts(self):
        first = self.bootstrap()
        self.now += timedelta(days=100)
        self.cache = None
        del self.world.repos[101]
        self.assertFalse(self.scan(DRY_RUN="false"))
        self.store_state()
        self.assertEqual(1, self.cache["repos"]["101"]["misses"])
        self.assertTrue(discover.usable_state(self.cache, feed.snapshot(first)))
        self.assertEqual(first, feed.head(self.main))
        self.send()
        self.assertEqual([102, 102], [row["repositoryId"] for row in self.live()["mods"]])
        self.cache = None  # push succeeded, workflow failed after push
        downloads = self.world.downloads()
        self.assertFalse(self.scan(DRY_RUN="false"))
        self.assertEqual(downloads + 2, self.world.downloads())

    def test_degraded_state_cannot_attest_to_a_different_release(self):
        first = self.bootstrap()
        self.world.broken["/repositories/102"] = reply({}, 503)
        self.world.publish(101, manifest(version="2.0.0"))
        self.assertFalse(self.scan(DRY_RUN="false"))
        self.store_state()
        self.assertFalse(self.cache["repos"]["101"]["keys"])
        key, row = self.cache["repos"]["101"]["staged"]["orchard"]
        self.assertEqual("2.0.0", row["version"])
        with mock.patch.dict(row, assetId=999):
            self.assertIsNone(discover.usable_state(self.cache, feed.snapshot(first)))
        self.assertEqual(row["assetId"], key[4])
        self.assertEqual(first, feed.head(self.main))
        self.world.broken.clear()
        # A tag moved after the partial validation. A new matching key must be earned.
        self.world.repos[101]["tags"]["orchard-v2.0.0"] = "b" * 40
        before = self.world.downloads()
        self.send()
        self.assertEqual(before + 1, self.world.downloads())
        self.assertEqual("2.0.0", self.live()["mods"][0]["version"])

    def test_withdrawn_staged_update_keeps_live_release_beyond_scan_cap(self):
        first = self.bootstrap()
        releases = self.world.repos[101]["releases"]
        releases[:0] = [dict(id=20000 + n, tag_name=f"other-v{n}.0.0", draft=False,
                             prerelease=False, assets=[]) for n in range(1000)]
        self.world.publish(101, manifest(version="2.0.0"))
        self.world.broken["/repositories/102"] = reply({}, 503)
        self.assertFalse(self.scan(DRY_RUN="false"))
        self.store_state()
        self.assertIsNotNone(discover.usable_state(self.cache, feed.snapshot(first)))
        self.assertEqual("2.0.0", self.cache["repos"]["101"]["staged"]["orchard"][1]["version"])

        self.world.broken.clear()
        self.assertEqual("orchard-v2.0.0", releases.pop(0)["tag_name"])
        self.assertFalse(self.scan(DRY_RUN="false"))
        self.assertEqual("ok", json.loads((self.out / "report.json").read_bytes())["status"])
        self.assertEqual(self.live()["mods"], json.loads((self.out / feed.FILE).read_bytes())["mods"])

    def test_new_collection_can_finish_over_several_scans_including_bootstrap(self):
        self.world = World()
        self.world.repo(300, 70, "big/Collection")
        for n in range(28):
            self.world.publish(300, manifest(f"m{n}"), f"mods/m{n}/")
        self.assertFalse(self.scan(BOOTSTRAP="true", PUBLICATION_ENABLED="", DRY_RUN="false",
                                   client=self.world.client(max_requests=900)))
        self.assertIn("Incomplete", self.log[-1])
        self.assertEqual("", feed.head(self.main))
        self.store_state()
        self.assertTrue(discover.usable_state(self.cache, ""))
        self.assertEqual(27, len(self.cache["repos"]["300"]["staged"]))
        code = self.preview(BOOTSTRAP="true", PUBLICATION_ENABLED="", client=self.world.client(max_requests=900))
        first = self.send(BOOTSTRAP="true", REVIEWED=code, client=self.world.client(max_requests=900))
        self.assertEqual(28, len(self.live()["mods"]))
        downloads = self.world.downloads()
        for n in range(28):
            self.world.publish(300, manifest(f"m{n}", version="2.0.0"), f"mods/m{n}/")
        for _ in range(8):
            request = self.scan(DRY_RUN="false", client=self.world.client(max_requests=200))
            if request:
                feed.publish(**request)
                break
            self.store_state()
            self.assertEqual(first, feed.head(self.main))
            self.assertTrue(discover.usable_state(self.cache, feed.snapshot(first)))
        self.assertEqual(["2.0.0"] * 28, [r["version"] for r in self.live()["mods"]])
        self.assertEqual(downloads + 28, self.world.downloads())

    def test_staggered_missing_repositories_converge_on_a_complete_scan(self):
        self.world.repo(103, 53, "third/Garden")
        self.world.publish(103, manifest("garden"))
        first = self.bootstrap()
        for repo in (101, 102):
            del self.world.repos[repo]
            self.assertFalse(self.scan(DRY_RUN="false"))
            self.store_state()
            self.assertEqual(first, feed.head(self.main))
        self.assertEqual(2, self.cache["repos"]["101"]["misses"])
        self.assertEqual(1, self.cache["repos"]["102"]["misses"])
        self.send()
        self.assertEqual([103], [r["repositoryId"] for r in self.live()["mods"]])

    def test_restore_is_a_new_commit_with_current_policy(self):
        first = self.bootstrap()
        self.world.publish(101, manifest(version="2.0.0"))
        second = self.send()
        self.rules = policy({"assetId": 302, "reason": "withdrawn"})
        code = self.preview(RESTORE=first)
        with self.assertRaisesRegex(ValueError, "schedules paused"):
            self.scan(RESTORE=first, REVIEWED=code, DISCOVERY_ENABLED="true", DRY_RUN="false")
        with self.assertRaisesRegex(ValueError, "outside"):
            self.scan(RESTORE=self.main)
        restored = self.send(RESTORE=first, REVIEWED=code)
        self.assertEqual(second, feed.git("rev-parse", restored + "^").decode().strip())
        self.assertEqual([301, 303], [row["assetId"] for row in self.live()["mods"]])
        self.assertTrue(discover.usable_state(self.cache, feed.snapshot(restored)))
        self.assertIn("restore", feed.git("log", "-1", "--format=%s", restored).decode())
        self.assertEqual("1.0.0", self.live()["mods"][0]["version"])

    def test_restore_rechecks_publisher_fork_topic_and_loss_against_live(self):
        self.world = World()
        empty = self.bootstrap()
        self.world = example_world()
        head = self.send()
        with self.assertRaises(discover.RunFailed):
            self.scan(RESTORE=empty)
        meta = self.world.repos[101]["meta"]
        for change in ({"fork": True}, {"topics": []}, {"owner": dict(meta["owner"], id=888)},
                       {"fork": None}, {"archived": None}, {"disabled": None}):
            with mock.patch.dict(meta, change), self.assertRaises(ValueError):
                self.scan(RESTORE=head)
        for missing in ("fork", "archived", "disabled"):
            patched = {k: v for k, v in meta.items() if k != missing}
            with mock.patch.dict(self.world.repos[101], meta=patched), self.assertRaises(ValueError):
                self.scan(RESTORE=head)
        self.assertEqual(head, feed.head(self.main))
        options = dict(RESTORE=empty, ALLOW_DROP="true")
        self.send(**options, REVIEWED=self.preview(**options))
        self.assertEqual([], self.live()["mods"])

    def manual_edit(self, base, data):
        blob = feed.git("hash-object", "-w", "--stdin", data=data).strip()
        tree = feed.git("mktree", data=b"100644 blob " + blob + b"\tcatalogue.json\n").decode().strip()
        bad = feed.git("-c", "user.name=Tests", "-c", "user.email=tests@example.invalid", "commit-tree",
                       tree, "-p", base, "-m", "manual edit").decode().strip()
        feed.git("push", "-q", "origin", f"{bad}:{feed.BRANCH}")
        return bad

    def test_damage_needs_reviewed_parent_repair_even_with_identical_listings(self):
        first = self.bootstrap()
        broken = self.manual_edit(first, b"{")
        with self.assertRaisesRegex(ValueError, "Damaged"):
            self.scan(DRY_RUN="false")
        with self.assertRaisesRegex(ValueError, "review code"):
            self.scan(RESTORE=first, DRY_RUN="false")
        restored = self.send(RESTORE=first, REVIEWED=self.preview(RESTORE=first))
        self.assertEqual(broken, feed.git("rev-parse", restored + "^").decode().strip())
        self.assertEqual(3, len(self.live()["mods"]))
        self.manual_edit(restored, b"\xff")
        with self.assertRaisesRegex(ValueError, "sole parent"):
            self.scan(RESTORE=first)
        self.rules = policy({"assetId": 301, "reason": "withdrawn"})
        self.send(RESTORE=restored, REVIEWED=self.preview(RESTORE=restored))
        self.assertEqual([303, 302], [r["assetId"] for r in self.live()["mods"]])

    def test_reader_valid_extension_never_hides_a_loss(self):
        self.world = World()
        first = self.bootstrap()
        self.world = example_world()
        live = dict(self.world.scan()[0], extension=True)
        raw = discover.dump(live).encode()
        tip = first
        self.assertIn(b"Initial", raw)
        for data in (raw, b"\xef\xbb\xbf" + raw, raw.replace(b"Initial", b"Init\xffal")):
            tip = self.manual_edit(tip, data)
            with self.assertRaises(discover.RunFailed):
                self.scan(RESTORE=first)

    def test_repair_handles_oversize_on_wire_or_after_http_decoding(self):
        good = self.bootstrap()
        damaged = feed.snapshot_bytes(good).replace(b"Initial", b"Init\xffal")
        # Waypoint checks the response length and the UTF-8 byte count after decoding.
        for data in (b" " * (feed.MAX_BYTES + 1), b"\xff" * 3_500_000, damaged.ljust(feed.MAX_BYTES)):
            with self.subTest(size=len(data)):
                bad = self.manual_edit(good, data)
                code = self.preview(RESTORE=good)
                good = self.send(RESTORE=good, REVIEWED=code)
                self.assertEqual(bad, feed.git("rev-parse", good + "^").decode().strip())
                self.assertEqual(3, len(self.live()["mods"]))

    def test_live_download_ticks_do_not_invalidate_bootstrap_review(self):
        code = self.preview(BOOTSTRAP="true")
        self.world.repos[102]["releases"][1]["assets"][0]["download_count"] += 1
        self.send(BOOTSTRAP="true", REVIEWED=code)
        self.assertEqual(43, self.live()["mods"][-1]["downloadCount"])

    def test_interruption_concurrent_writer_and_stale_retry(self):
        first = self.bootstrap()
        release = self.world.repos[101]["releases"][0]
        release["body"] = "old"
        old = self.scan(DRY_RUN="false")
        release["body"] = "new"
        new = self.scan(DRY_RUN="false")
        original = feed.git

        def interrupted(*args, **kwargs):
            if "push" in args:
                raise OSError("interrupted")
            return original(*args, **kwargs)

        with mock.patch.object(feed, "git", interrupted), self.assertRaises(OSError):
            feed.publish(**old)
        self.assertEqual(first, feed.head(self.main))

        def race(*args, **kwargs):
            if "push" in args:  # after the last ref check, before Git negotiates the update
                with mock.patch.object(feed, "git", original):
                    feed.publish(**new)
                return subprocess.run(["git", *args], capture_output=True, check=True).stdout
            return original(*args, **kwargs)

        with mock.patch.object(feed, "git", race), self.assertRaises(subprocess.CalledProcessError):
            feed.publish(**old)
        for request in (old, new):
            with self.assertRaisesRegex(ValueError, "Stale"):
                feed.publish(**request)
        self.assertEqual("new", self.live()["mods"][0]["notes"])

    def test_wrong_main_or_ambiguous_name_blocks_publish(self):
        request = self.scan(BOOTSTRAP="true", DRY_RUN="false", REVIEWED=self.preview(BOOTSTRAP="true"))
        feed.git("fetch", "-q", "origin", "main")
        feed.git("push", "-q", "origin", f"{self.main}:refs/tags/catalogue")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            feed.publish(**request)
        feed.git("checkout", "-q", "-B", "main", "FETCH_HEAD")
        self.advance_main()
        with self.assertRaisesRegex(ValueError, "main moved"):
            feed.publish(**request)

    def test_branch_deletion_during_push_does_not_recreate_it(self):
        first = self.bootstrap()
        self.world.repos[101]["releases"][0]["body"] = "edit"
        request = self.scan(DRY_RUN="false")
        original = feed.git

        def deleted(*args, **kwargs):
            if "push" in args:
                original("--git-dir", str(self.remote), "update-ref", "-d", feed.BRANCH, first)
                return subprocess.run(["git", *args], capture_output=True, check=True).stdout
            return original(*args, **kwargs)

        with mock.patch.object(feed, "git", deleted), self.assertRaises(subprocess.CalledProcessError):
            feed.publish(**request)
        self.assertEqual("", feed.head(self.main))

    def test_corrupt_artifact_or_private_files_cannot_escape(self):
        first = self.bootstrap()
        self.world.repos[101]["releases"][0]["body"] = "changed"
        request = self.scan(DRY_RUN="false")
        path = request["folder"] / feed.FILE
        for private in ("state.json", "report.md", ".env"):
            extra = path.with_name(private)
            extra.write_bytes(b"internal")
            with self.assertRaisesRegex(ValueError, "only"):
                feed.publish(**request)
            extra.unlink()
        for data in (b"\xff", b"{}", b"", b"[" * (feed.MAX_BYTES + 1)):
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                feed.publish(**request)
        path.unlink()
        with self.assertRaises(ValueError):
            feed.publish(**request)
        self.assertEqual(first, feed.head(self.main))

    def test_validation_failure_and_stale_time_keep_previous_tip(self):
        first = self.bootstrap()
        self.world.repos[101]["releases"][0]["body"] = "edit"
        write = discover.write

        def corrupt(folder, files):
            write(folder, files)
            (folder / feed.FILE).write_bytes(b"{")

        with mock.patch.object(discover, "write", corrupt), self.assertRaises(ValueError):
            self.scan(DRY_RUN="false")
        self.assertFalse((self.out / "state.json").exists())
        self.now = NOW
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.scan(DRY_RUN="false")
        self.assertEqual(first, feed.head(self.main))

    def test_restore_without_branch_and_oversize_matching_digest(self):
        with self.assertRaisesRegex(ValueError, "existing catalogue branch"):
            self.scan(RESTORE="b" * 40)
        first = self.bootstrap()
        self.world.repos[101]["releases"][0]["body"] = "changed"
        request = self.scan(DRY_RUN="false")
        oversize = b" " * (feed.MAX_BYTES + 1)
        (request["folder"] / feed.FILE).write_bytes(oversize)
        # Even with a matching SHA-256 digest, the writer independently enforces the 10 MiB limit.
        with self.assertRaisesRegex(ValueError, "oversized"):
            feed.publish(**dict(request, digest=hashlib.sha256(oversize).hexdigest()))
        self.assertEqual(first, feed.head(self.main))

    @mock.patch.dict(os.environ, RESTORE="", ALLOW_DROP="")
    def test_cli_entry_points_and_shallow_clone_publication(self):
        # Missing summary or required runner variables exit cleanly without tracebacks.
        with mock.patch.dict(os.environ, {}, clear=True), self.assertRaises(SystemExit) as cm:
            prepare.main()
        self.assertIn("Stopped before publication", str(cm.exception))

        shallow = self.root / "shallow-discover"
        feed.git("clone", "-q", "--depth=1", "--no-tags", self.remote.as_uri(), str(shallow))
        os.chdir(shallow)
        summary = self.root / "summary.md"
        output = self.root / "github_output.txt"
        bad_env = dict(self.options, BOOTSTRAP="true", GITHUB_STEP_SUMMARY=str(summary), GITHUB_OUTPUT=str(output))
        bad_env.pop("GITHUB_TOKEN", None)
        with mock.patch.dict(os.environ, bad_env, clear=False):
            os.environ.pop("GITHUB_TOKEN", None)
            with self.assertRaises(SystemExit) as cm:
                prepare.main()
        self.assertIn("Stopped before publication", str(cm.exception))
        self.assertIn(r"GITHUB\_TOKEN", str(cm.exception))
        self.assertIn(r"GITHUB\_TOKEN", summary.read_text("utf-8"))

        # Run prepare.main() and isolated `python -I catalogue/feed.py` on real --depth=1 clones.
        code = self.preview(BOOTSTRAP="true", PUBLICATION_ENABLED="")
        os.chdir(shallow)
        (shallow / "output").rmdir()
        run_env = dict(self.options, DRY_RUN="false", BOOTSTRAP="true", REVIEWED=code,
                       GITHUB_STEP_SUMMARY=str(summary), GITHUB_OUTPUT=str(output))
        with (mock.patch.dict(os.environ, run_env, clear=False),
              mock.patch.object(prepare.github, "GitHub", return_value=self.world.client()),
              mock.patch.object(discover, "load_policy", return_value=self.rules),
              mock.patch.object(continuity, "load", return_value=None)):
            prepare.main()
        pairs = dict(line.split("=", 1) for line in output.read_text("utf-8").splitlines() if "=" in line)
        self.assertEqual(pairs["base"], "")
        self.assertEqual(len(pairs["digest"]), 64)

        pub_dir = self.root / "artifact-pub"
        pub_dir.mkdir()
        (pub_dir / feed.FILE).write_bytes((shallow / "output" / feed.FILE).read_bytes())
        shallow_pub = self.root / "shallow-publish"
        feed.git("clone", "-q", "--depth=1", "--no-tags", self.remote.as_uri(), str(shallow_pub))
        proc = subprocess.run(
            [sys.executable, "-I", str(ROOT / "catalogue" / "feed.py"), str(pub_dir)],
            cwd=shallow_pub,
            env=dict(os.environ, SNAPSHOT_SHA256=pairs["digest"], GITHUB_SHA=self.main,
                     BASE=pairs["base"], GITHUB_STEP_SUMMARY=str(summary)),
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        first = feed.head(self.main)
        self.assertEqual([first], feed.git("--git-dir", str(self.remote), "rev-list", "--parents", first).decode().split())

        # Fast-forward update via isolated `python -I catalogue/feed.py` from another --depth=1 clone.
        self.world.repos[101]["releases"][0]["body"] = "updated notes"
        self.now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(seconds=5)
        req = self.scan(DRY_RUN="false")
        shallow_pub2 = self.root / "shallow-publish-2"
        feed.git("clone", "-q", "--depth=1", "--no-tags", self.remote.as_uri(), str(shallow_pub2))
        proc2 = subprocess.run(
            [sys.executable, "-I", str(ROOT / "catalogue" / "feed.py"), str(req["folder"])],
            cwd=shallow_pub2,
            env=dict(os.environ, SNAPSHOT_SHA256=req["digest"], GITHUB_SHA=self.main,
                     BASE=req["base"], GITHUB_STEP_SUMMARY=str(summary)),
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        second = feed.head(self.main)
        self.assertEqual(
            [second, first],
            feed.git("--git-dir", str(self.remote), "rev-list", "--parents", "-n", "1", second).decode().split(),
        )


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.catalogue, self.state, self.report = example_world().scan()
        self.text = discover.dump(self.catalogue)
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / feed.FILE

    def test_second_miss_does_not_age_a_recent_check_during_an_outage(self):
        world = example_world()
        cache = self.state
        # A successful recheck did not change the week-old public file. A second
        # repository times out during removal, then the missing one times out too.
        for day, failures in ((8, {}), (9, {101: 404}), (10, {101: 404, 102: 503}), (11, {101: 503})):
            world.broken = {f"/repositories/{repo}": reply({}, code) for repo, code in failures.items()}
            candidate, state, report = world.scan(self.catalogue, cache, now=NOW + timedelta(days=day))
            cache = continuity.for_live(state, candidate, self.catalogue, self.text, report)
        self.assertEqual("degraded", report["status"])
        self.assertEqual(1, report["counts"]["retained"])
        self.assertEqual(self.catalogue["mods"], candidate["mods"])

    def test_bytes_schema_report_exclusions_and_unexpected_fields(self):
        def verify(**changes):
            return prepare.validate_candidate(self.path, self.state, {**self.report, **changes},
                                              None, policy(), "", False)

        with self.assertRaises(FileNotFoundError):
            verify()
        for raw in (b"", b"{", b"{}", b"\xff", b'{"version":1,"version":1}',
                    b" " * feed.MAX_BYTES + b"\n", self.text.replace("Orchard", "changed").encode()):
            self.path.write_bytes(raw)
            with self.assertRaises(ValueError):
                verify()
        self.path.write_bytes(self.text.encode())
        self.assertEqual(self.state["catalogueSha256"], verify())
        self.assertFalse(verify(status="degraded"))
        self.assertFalse(verify(stopped="rate limit"))
        with self.assertRaisesRegex(ValueError, "inconsistent"):
            verify(listed=0)
        with self.assertRaisesRegex(ValueError, "excluded"):
            prepare.validate_candidate(self.path, self.state, self.report, None,
                                       policy({"releaseId": 201, "reason": "withdrawn"}), "", True)
        with self.assertRaisesRegex(ValueError, "Unexpected field"):
            prepare.public(discover.dump(dict(self.catalogue, diagnostics="hidden")))
        row = self.catalogue["mods"][0]
        with mock.patch.dict(row, internal="private"), self.assertRaisesRegex(ValueError, "Unexpected field"):
            prepare.public(discover.dump(self.catalogue))
        with mock.patch.dict(row, repositoryId=1449354012), self.assertRaisesRegex(ValueError, "official"):
            prepare.public(discover.dump(self.catalogue))

    def test_utf8_bytes_not_character_count(self):
        self.catalogue["mods"][0]["notes"] = "🎁"
        text = discover.dump(self.catalogue)
        exact = text + " " * (feed.MAX_BYTES - len(text.encode()))
        self.assertLess(len(exact) + 1, feed.MAX_BYTES)
        self.assertEqual(self.catalogue, prepare.public(exact))
        with self.assertRaisesRegex(ValueError, "10 MiB"):
            prepare.public(exact + " ")

    def test_state_provenance_expiry_corruption_and_public_divergence(self):
        archive = zipped({"state.json": discover.dump(self.state)})
        run = dict(path=".github/workflows/discover.yml", head_sha=MAIN, head_repository={"full_name": continuity.REPO},
                   id=12, run_number=9, run_attempt=1, event="schedule", head_branch="main", conclusion="success")
        item = dict(name="catalogue-state", id=21, expired=False)

        def load(data=archive, text=self.text, digest=None):
            info = dict(item, size_in_bytes=len(data), digest=digest or "sha256:" + hashlib.sha256(data).hexdigest())
            preview = dict(run, run_number=10, id=13)
            responses = {
                f"workflows/discover.yml/runs?branch=main&status=success&head_sha={MAIN}&per_page=10":
                    json.dumps({"workflow_runs": [run, preview]}),
                "runs/13/artifacts?name=catalogue-state": '{"artifacts":[]}',
                "runs/12/artifacts?name=catalogue-state": json.dumps({"artifacts": [info]}),
                "artifacts/21/zip": data,
            }
            with mock.patch.object(continuity, "api", side_effect=responses.__getitem__):
                return continuity.load(MAIN, text)

        self.assertEqual(self.state, load())
        self.assertIsNone(load(text=self.text + " "))
        self.assertIsNone(load(digest="wrong"))
        with mock.patch.dict(item, expired=True):
            self.assertIsNone(load())
        with mock.patch.object(continuity, "api", side_effect=OSError):
            self.assertIsNone(continuity.load(MAIN, self.text))
        for change in (dict(event="pull_request"), dict(conclusion="failure"), dict(head_branch="fork"), dict(run_attempt=2),
                       dict(head_repository={"full_name": "fork/Archives"}), dict(path="other"), dict(head_sha="old")):
            with mock.patch.dict(run, change):
                self.assertIsNone(load())
        for data in (b"broken", zipped({"state.json": b"{"}), zipped({"state.json": b"{}"}),
                     zipped({"state.json": discover.dump(self.state), "../catalogue.json": b"!"})):
            self.assertIsNone(load(data))

    def test_workflow_trust_boundaries(self):
        folder = ROOT / ".github/workflows"
        contract = (folder / "contract.yml").read_text("utf-8")
        workflow = (folder / "discover.yml").read_text("utf-8")
        reader, writer = workflow.split("\n  publish:\n")
        self.assertNotIn("write", contract + reader)
        self.assertNotIn("pull_request", workflow)
        self.assertNotIn("pull_request_target", contract)
        self.assertNotIn("secrets.", workflow)
        self.assertIn("dry_run:", reader)
        self.assertIn("default: true", reader.split("bootstrap:")[0])
        self.assertIn("contents: read", reader)
        self.assertIn("actions: read", reader)
        self.assertIn("always() && github.run_attempt != '1'", reader)
        for job in (reader, contract):
            self.assertIn("--only-binary=:all: --require-hashes", job)
            self.assertIn("requirements-ci.txt", job)
        self.assertIn("needs: discover", writer)
        self.assertIn("contents: write", writer)
        self.assertIn("!inputs.dry_run", writer)
        self.assertIn("github.run_attempt == '1'", writer)
        self.assertIn("vars.CATALOGUE_PUBLICATION_ENABLED == 'true'", writer)
        self.assertIn("needs.discover.outputs.artifact", writer)
        self.assertEqual(1, writer.count("run: "))
        self.assertNotIn("pip install", writer)
        for job in (reader, writer):
            self.assertIn("github.repository == 'LocalExile/Archives'", job)
            self.assertIn("github.ref == 'refs/heads/main'", job)
            self.assertIn("vars.CATALOGUE_DISCOVERY_ENABLED == 'true'", job)
            self.assertIn("persist-credentials: false", job)
        for line in (workflow + contract).splitlines():
            if "uses:" in line:
                self.assertRegex(line, r"actions/[\w-]+@[0-9a-f]{40} ")

    def test_non_main_forks_pull_requests_reruns_and_disabled_schedules_stop_before_git(self):
        env = dict(GITHUB_REPOSITORY=continuity.REPO, GITHUB_REF="refs/heads/main", GITHUB_RUN_ATTEMPT="1",
                   GITHUB_EVENT_NAME="workflow_dispatch")
        for overrides in (dict(GITHUB_REPOSITORY="fork/Archives"), dict(GITHUB_REF="refs/heads/other"),
                          dict(GITHUB_EVENT_NAME="pull_request"), dict(GITHUB_RUN_ATTEMPT="2"),
                          dict(GITHUB_EVENT_NAME="schedule"),
                          dict(DRY_RUN="false", PUBLICATION_ENABLED="false", REVIEWED="code")):
            with self.assertRaises(ValueError):
                prepare.prepare({**env, **overrides}, self.path.parent, NOW, self.fail)
