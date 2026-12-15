import json
import unittest
from pathlib import Path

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
                                        "releaseId", "assetId", "sha256"}})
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
