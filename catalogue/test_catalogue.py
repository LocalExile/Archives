import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

import check_waypoint
import validate
from validate import read_catalogue

EXAMPLES = Path(__file__).parent / "examples"


def load(path):
    return json.loads((EXAMPLES / path).read_text("utf-8"))


class CatalogueTests(unittest.TestCase):
    def test_example_releases_match_tagged_manifests_and_collection(self):
        data = read_catalogue((EXAMPLES / "catalogue.json").read_text("utf-8"))
        collection = load("collection/mods.json")
        self.assertEqual(collection["version"], 1)
        rows = {row["id"]: row for row in collection["mods"]}
        for mod in data["mods"]:
            if mod["layout"] == "single":
                folder = "single"
            else:
                row = rows.pop(mod["id"])
                self.assertEqual(row["path"], "mods/" + mod["id"])
                folder = "collection/" + row.pop("path")
                self.assertEqual(row, {k: v for k, v in mod.items() if k not in
                                       {"repository", "repositoryId", "ownerId", "layout",
                                        "releaseId", "assetId", "sha256",
                                        "publishedUtc", "zipBytes", "downloadCount", "notes"}})
            manifest = load(folder + "/mod.json")
            self.assertEqual(manifest, {key: mod[key] for key in (
                "id", "name", "author", "description", "version", "kind", "depends",
                "leagues", "compatibleClientVersions")})
        self.assertFalse(rows)
        first, _, last = data["mods"]
        self.assertEqual(first["id"], last["id"])
        self.assertNotEqual(first["repositoryId"], last["repositoryId"])

    def test_malformed_and_deep_extensions(self):
        data = (EXAMPLES / "catalogue.json").read_text("utf-8")
        for raw in (r'"\ud800"', '{"nested":1,"nested":2}', 'NaN', '[' * 64 + ']' * 64):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                read_catalogue('{"extra":' + raw + ',' + data[1:])

        for key in (r'\ud800', r'\u0076ersion'):
            with self.assertRaises(ValueError):
                read_catalogue('{"' + key + '":1,' + data[1:])
        read_catalogue('{"extra":' + '[' * 63 + ']' * 63 + ',' + data[1:])

    def test_same_publisher_can_own_multiple_repositories(self):
        data = load("catalogue.json")
        first = data["mods"][0]
        first.update(repository="Sample-Team/Orchard", ownerId=52, description="\U0001F34E" * 4096)
        self.assertEqual(len(read_catalogue(json.dumps(data))["mods"]), 3)

        first["description"] += "x"
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(data))

    def test_invalid_fields(self):
        for case in load("rejections.json"):
            with self.subTest(case=case):
                data = load("catalogue.json")
                row = data if case["root"] else data["mods"][0]
                row[case["field"]] = case["value"]
                with self.assertRaises(ValueError):
                    read_catalogue(json.dumps(data))

    def test_missing_required_fields(self):
        data = load("catalogue.json")
        for target in (data, data["mods"][0]):
            for key in list(target):
                with self.subTest(key=key):
                    value = target.pop(key)
                    with self.assertRaises(ValueError):
                        read_catalogue(json.dumps(data))
                    target[key] = value

    def test_conflicts_and_duplicate_properties(self):
        data = load("catalogue.json")
        for index in (0, 1):
            data["mods"].append(data["mods"][index])
            with self.assertRaises(ValueError):
                read_catalogue(json.dumps(data))
            data["mods"].pop()
        with self.assertRaises(ValueError):
            read_catalogue('{"version":1,' + json.dumps(data)[1:])
        data["mods"][2]["ownerId"] = 88
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(data))

    def test_unknown_additive_fields_are_ignored(self):
        data = load("catalogue.json")
        data["mods"][0]["categories"] = ["Gameplay"]
        data["mods"][0]["id"] = "a.b"
        self.assertEqual(len(read_catalogue(json.dumps(data))["mods"]), 3)

    def test_array_bounds_and_extreme_nesting(self):
        data = load("catalogue.json")
        for field in ("depends", "compatibleClientVersions"):
            case = json.loads(json.dumps(data))
            case["mods"][0][field] = [{"a": i} for i in range(2000)]
            with self.subTest(field=field), self.assertRaises(ValueError):
                read_catalogue(json.dumps(case))
        over_limit = json.loads(json.dumps(data))
        over_limit["mods"] = [data["mods"][0]] * 10001
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(over_limit))
        raw = (EXAMPLES / "catalogue.json").read_text("utf-8")
        with self.assertRaises(ValueError):
            read_catalogue('{"extra":' + "[" * 10000 + "]" * 10000 + "," + raw[1:])

    def test_isolated_identity_label_and_cli_rules(self):
        # Same repository name (case-insensitive) under a different repositoryId with the same owner.
        case = load("catalogue.json")
        case["mods"][0].update(repository="sample-team/seasons", repositoryId=999, ownerId=52,
                               layout="collection", id="other", releaseId=901, assetId=902)
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(case))

        # Same owner login with a different ownerId across distinct repositories.
        case = load("catalogue.json")
        case["mods"][0].update(repository="Sample-Team/Other", repositoryId=999, ownerId=99,
                               layout="single", id="other", releaseId=901, assetId=902)
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(case))

        # Two listings with distinct IDs on the same single-layout repository.
        case = load("catalogue.json")
        extra = dict(case["mods"][0], id="orchard2", releaseId=901, assetId=902)
        case["mods"].append(extra)
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(case))

        # Label length boundary (256 accepted, 257 rejected) and sha256 trailing newline.
        case = load("catalogue.json")
        case["mods"][0]["name"] = "A" * 256
        self.assertEqual(len(read_catalogue(json.dumps(case))["mods"]), 3)
        case["mods"][0]["name"] = "A" * 257
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(case))
        case = load("catalogue.json")
        case["mods"][0]["sha256"] += "\n"
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(case))

        # CLI argument errors and non-UTF-8 fixture handling exit cleanly without tracebacks.
        for bad_args in ([], ["a.json", "b.json"]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                validate.main(bad_args)
            self.assertEqual(cm.exception.code, 2)
        with tempfile.TemporaryDirectory() as tmp:
            fixtures = Path(tmp) / "tests" / "Waypoint.Tests" / "Catalogue"
            fixtures.mkdir(parents=True)
            (fixtures / "catalogue.json").write_bytes(b"\xff\xfe")
            (fixtures / "rejections.json").write_bytes((EXAMPLES / "rejections.json").read_bytes())
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                check_waypoint.main([tmp])
            self.assertEqual(cm.exception.code, 2)

    def test_optional_release_metadata_rules(self):
        # All four optional release fields on mods[1] may be omitted individually or together.
        base = load("catalogue.json")
        for key in ("publishedUtc", "zipBytes", "downloadCount", "notes"):
            case = json.loads(json.dumps(base))
            self.assertIn(key, case["mods"][1])
            del case["mods"][1][key]
            self.assertEqual(len(read_catalogue(json.dumps(case))["mods"]), 3)

        # Boundary values: max zipBytes (64 MiB), 0 and int64 max downloadCount, 4096-scalar notes.
        case = json.loads(json.dumps(base))
        case["mods"][0].update(
            publishedUtc="2026-12-15T00:00:00Z",
            zipBytes=67108864,
            downloadCount=0,
            notes="\U0001F34E" * 4096,
        )
        self.assertEqual(len(read_catalogue(json.dumps(case))["mods"]), 3)
        case["mods"][0]["downloadCount"] = 9223372036854775807
        self.assertEqual(len(read_catalogue(json.dumps(case))["mods"]), 3)
        case["mods"][0]["notes"] += "x"
        with self.assertRaises(ValueError):
            read_catalogue(json.dumps(case))

    def test_lece_validator_paths_bounds_and_waypoint_fixture_sync(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            validate.main([str(EXAMPLES / "lece.json")])
        self.assertIn("3 listings", buf.getvalue())

        base = load("lece.json")
        # Non-array leceV1 fails even when mods is null; combined 10,000 cap and supportedBuilds > 64 are enforced.
        with self.assertRaisesRegex(ValueError, "leceV1 must be an array"):
            read_catalogue(json.dumps({**base, "mods": None, "leceV1": {}}))
        over = json.loads(json.dumps(base))
        over["mods"] = [base["mods"][0]] * 6000
        over["leceV1"] = [base["leceV1"][0]] * 4001
        with self.assertRaisesRegex(ValueError, r"leceV1.*10000"):
            read_catalogue(json.dumps(over))
        builds_over = json.loads(json.dumps(base))
        builds_over["leceV1"][0]["nativeClient"]["supportedBuilds"] = [f"3.29.{i}" for i in range(65)]
        with self.assertRaisesRegex(ValueError, r"leceV1\[0\]\.nativeClient\.supportedBuilds"):
            read_catalogue(json.dumps(builds_over))
        depends_over = json.loads(json.dumps(base))
        depends_over["leceV1"][0]["depends"] = [f"m{i}" for i in range(129)]
        with self.assertRaisesRegex(ValueError, r"leceV1\[0\]\.depends"):
            read_catalogue(json.dumps(depends_over))
        # mods[] carrying nativeClient fails on schema disallowing nativeClient, not LECE count pre-checks.
        in_mods = json.loads(json.dumps(base))
        in_mods["mods"][0]["nativeClient"] = {"required": True}
        with self.assertRaisesRegex(ValueError, r"\$\.mods\[0\]"):
            read_catalogue(json.dumps(in_mods))
        # Additional negative LECE contract cases: duplicate builds, whitespace range, unknown key, bool/float counts.
        for change in (
            {"supportedBuilds": ["3.29.3d", "3.29.3d"]},
            {"sdkVersionRange": "   "},
            {"extra": 1},
            {"replacesCount": True},
            {"datPatchesCount": 0.0},
        ):
            with self.subTest(change=change):
                bad = json.loads(json.dumps(base))
                bad["leceV1"][0]["nativeClient"].update(change)
                with self.assertRaises(ValueError):
                    read_catalogue(json.dumps(bad))

        # check_waypoint.py validates all three shared fixtures including lece.json.
        with tempfile.TemporaryDirectory() as tmp:
            fixtures = Path(tmp) / "tests" / "Waypoint.Tests" / "Catalogue"
            fixtures.mkdir(parents=True)
            for name in ("catalogue.json", "lece.json", "rejections.json"):
                (fixtures / name).write_bytes((EXAMPLES / name).read_bytes())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                check_waypoint.main([tmp])
            self.assertIn("Waypoint fixtures match Archives.", out.getvalue())
            (fixtures / "lece.json").write_text("{}", "utf-8")
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                check_waypoint.main([tmp])
            self.assertEqual(cm.exception.code, 2)
            (fixtures / "lece.json").unlink()
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                check_waypoint.main([tmp])
            self.assertEqual(cm.exception.code, 2)
