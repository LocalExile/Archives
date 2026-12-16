"""Offline discovery tests. World is a fake GitHub; no test opens a network connection."""
import contextlib
import functools
import hashlib
import io
import json
import re
import struct
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, unquote, urlsplit

import discover
import github
import mods
from github import GitHub
from validate import listings, read_catalogue

EXAMPLES = Path(__file__).parent / "examples"
NOW = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
TOPIC = discover.TOPIC


def load(path):
    return json.loads((EXAMPLES / path).read_text("utf-8"))


def zipped(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name if isinstance(name, zipfile.ZipInfo) else zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data)
    return buffer.getvalue()


def managed_dll(flags=1, metadata=b"BSJB", sections=1, pe32=False, chars=0x2000,
                export_dir=(0, 0), clr_size=72, meta_size=64, streams=1, stream_name=b"#~",
                stream_offset=36, stream_size=24, optional_size=None):
    """A structurally valid minimal IL-only .NET assembly with a CLR header, metadata root and tables stream."""
    data = bytearray(1024)
    data[:2], data[0x80:0x84] = b"MZ", b"PE\0\0"
    struct.pack_into("<L", data, 0x3C, 0x80)
    struct.pack_into("<H", data, 0x86, sections)
    opt_size = (224 if pe32 else 240) if optional_size is None else optional_size
    struct.pack_into("<H", data, 0x94, opt_size)
    struct.pack_into("<H", data, 0x96, chars)
    magic, dirs_off = (0x10B, 96) if pe32 else (0x20B, 112)
    struct.pack_into("<H", data, 0x98, magic)
    struct.pack_into("<L", data, 0x98 + dirs_off - 4, 16)
    struct.pack_into("<LL", data, 0x98 + dirs_off, *export_dir)
    struct.pack_into("<LL", data, 0x98 + dirs_off + 14 * 8, 0x2000, clr_size)
    struct.pack_into("<LLLL", data, 0x98 + opt_size + 8, 0x200, 0x2000, 0x200, 0x200)  # section: RVA 0x2000 -> file 0x200
    struct.pack_into("<LLLLL", data, 0x200, 72, 0, 0x2100, meta_size, flags)
    data[0x300:0x304] = metadata
    struct.pack_into("<HHLL", data, 0x304, 1, 1, 0, 4)          # major, minor, reserved, version length
    data[0x310:0x314] = b"v4.0"
    struct.pack_into("<HH", data, 0x314, 0, streams)            # flags, stream count
    struct.pack_into("<LL", data, 0x318, stream_offset, stream_size)
    padded = stream_name + b"\0" + b"\0" * (-(len(stream_name) + 1) % 4)
    data[0x320:0x320 + len(padded)] = padded
    return bytes(data)


def reply(data, status=200, **headers):
    return status, headers, data if isinstance(data, bytes) else json.dumps(data).encode()


def policy(*rules, forks=()):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "policy.json"
        path.write_text(json.dumps({"officialRepositoryIds": [1449354012], "allowedForkIds": list(forks),
                                    "exclude": list(rules)}), "utf-8")
        return discover.load_policy(path)


class World:
    """A fake GitHub. Call it as a transport: world(url, headers, limit)."""

    def __init__(self):
        self.repos, self.assets, self.broken, self.calls, self.sleeps = {}, {}, {}, [], []
        self.headers, self.search_hook, self.counter = [], None, 5000

    def repo(self, repo_id, owner_id, name, **meta):
        self.repos[repo_id] = {"meta": {
            "id": repo_id, "full_name": name, "owner": {"id": owner_id, "login": name.split("/")[0]},
            "private": False, "visibility": "public", "fork": False, "archived": False, "disabled": False,
            "topics": [TOPIC], "created_at": "2026-01-01T00:00:00Z", **meta},
            "files": {"": {}}, "tags": {}, "releases": [], "index": []}
        return self.repos[repo_id]

    def publish(self, repo_id, manifest, folder="", kind="script", settings=False, tree=None, package=None,
                digest=True, release_id=None, asset_id=None, companion=None, index_row=None, download_count=None,
                **release):
        """Commit a mod on the default branch and at its tag, then publish the release."""
        repo, mod_id, version = self.repos[repo_id], manifest["id"], manifest["version"]
        text = json.dumps(manifest).encode()
        source = {"Server/Main.cs": b"// script"} if kind == "script" else {"Server/Mod.csproj": b"<Project/>"}
        built = {"Main.cs": b"// script"} if kind == "script" else {mod_id + ".dll": managed_dll()}
        if settings:
            source["settings.json"] = built["settings.json"] = b"{}"
        files = {folder + name: data for name, data in {"mod.json": text, **(source if tree is None else tree)}.items()}
        if folder:
            row = {**manifest, "path": "mods/" + mod_id, "type": kind, "settings": settings, **(index_row or {})}
            repo["index"] = [r for r in repo["index"] if r["id"] != mod_id or "nativeClient" in r] + [row]
            files["mods.json"] = json.dumps({"version": 1, "mods": repo["index"]}).encode()
        tag = f"{mod_id}-v{version}"
        repo["files"][""].update(files)
        repo["files"]["refs/tags/" + tag] = dict(repo["files"][""])
        data = package if isinstance(package, bytes) else zipped({"mod.json": text, **built} if package is None else package)
        self.counter += 2
        release_id, asset_id = release_id or self.counter, asset_id or self.counter + 1
        self.assets[asset_id] = data
        name = f"{mod_id}-{version}.zip"
        zip_asset = {"id": asset_id, "name": name, "state": "uploaded", "size": len(data),
                     "updated_at": "2026-12-01T00:00:00Z",
                     "digest": "sha256:" + hashlib.sha256(data).hexdigest() if digest is True else digest or None}
        if download_count is not None:
            zip_asset["download_count"] = download_count
        assets = [zip_asset]
        if companion is not None:
            self.assets[asset_id + 100000] = companion
            assets.append({"id": asset_id + 100000, "name": name + ".sha256", "state": "uploaded", "size": len(companion)})
        repo["tags"][tag] = f"{release_id:040x}"
        repo["releases"].insert(0, {"id": release_id, "tag_name": tag, "draft": False, "prerelease": False,
                                    "assets": assets, **release})
        return data

    def __call__(self, url, headers, limit):
        self.calls.append(url)
        self.headers.append((url, headers))
        for part, answer in self.broken.items():
            if part in url:
                answer = answer.pop(0) if isinstance(answer, list) and answer else answer
                if isinstance(answer, Exception):
                    raise answer
                if answer:
                    return answer
        parsed = urlsplit(url)
        path, query = parsed.path, parse_qs(parsed.query)
        if parsed.hostname != "api.github.com":
            return reply(self.assets[int(path.rsplit("/", 1)[1])][:limit + 1])
        if path == "/search/repositories":
            start, end = re.search(r"created:(\S+)\.\.(\S+)", query["q"][0]).groups()
            ids = sorted(i for i, r in self.repos.items() if TOPIC in r["meta"]["topics"] and not r["meta"]["private"]
                         and start <= r["meta"]["created_at"][:10] <= end)
            page, size = int(query["page"][0]), int(query["per_page"][0])
            data = {"total_count": len(ids), "incomplete_results": False,
                    "items": [{"id": i} for i in ids[(page - 1) * size:page * size]]}
            return reply(self.search_hook(data) if self.search_hook else data)
        match = re.fullmatch(r"/repositories/(\d+)", path)
        if match:
            repo = self.repos.get(int(match[1]))
            return reply(repo["meta"]) if repo else reply({"message": "Not Found"}, 404)
        match = re.fullmatch(r"/repos/([^/]+/[^/]+)(/.*)?", path)
        repo = next((r for r in self.repos.values() if r["meta"]["full_name"].lower() == match[1].lower()), None)
        rest = match[2] or ""
        if repo is None:
            return reply({"message": "Not Found"}, 404)
        if not rest:
            return reply(repo["meta"])
        if rest == "/releases":
            page, size = int(query["page"][0]), int(query["per_page"][0])
            for release in repo["releases"]:  # GitHub reports the size of whatever is stored now
                for asset in release.get("assets") or []:
                    if isinstance(asset, dict) and asset.get("id") in self.assets and not asset.get("fixed"):
                        asset["size"] = len(self.assets[asset["id"]])
            return reply(repo["releases"][(page - 1) * size:page * size])
        if rest.startswith("/releases/tags/"):
            tag = unquote(rest[len("/releases/tags/"):])
            for release in repo["releases"]:
                if release.get("tag_name") == tag and not release.get("draft"):
                    for asset in release.get("assets") or []:
                        if isinstance(asset, dict) and asset.get("id") in self.assets and not asset.get("fixed"):
                            asset["size"] = len(self.assets[asset["id"]])
                    return reply(release)
            return reply({"message": "Not Found"}, 404)
        if rest.startswith("/git/ref/tags/"):
            sha = repo["tags"].get(rest[len("/git/ref/tags/"):])
            return reply({"object": {"sha": sha}}) if sha else reply({"message": "Not Found"}, 404)
        if rest.startswith("/releases/assets/"):
            if headers.get("Accept") != github.BINARY:
                return reply({"id": int(rest.rsplit("/", 1)[1]), "name": "metadata-not-binary"})
            return reply(b"", 302, location="https://release-assets.githubusercontent.com/a/" + rest.rsplit("/", 1)[1])
        if rest.startswith("/contents"):
            tree = repo["files"].get(query.get("ref", [""])[0])
            target = rest[len("/contents"):].strip("/")
            if tree is not None and target in tree:
                if headers.get("Accept") != github.RAW:
                    return reply({"type": "file", "encoding": "base64", "content": ""})
                return reply(tree[target][:limit + 1])
            prefix = target + "/" if target else ""
            names = {name[len(prefix):] for name in (tree or {}) if name.startswith(prefix)}
            if names:
                return reply([{"name": n.split("/")[0], "type": "dir" if "/" in n else "file"} for n in sorted(names)])
            return reply({"message": "Not Found"}, 404)
        raise AssertionError("unexpected request " + url)

    def client(self, **options):
        options.setdefault("max_requests", 100000)
        return GitHub(transport=self, sleep=self.sleeps.append, clock=lambda: 1_000_000, **options)

    def scan(self, previous=None, state=None, rules=None, now=NOW, client=None, **options):
        options.setdefault("bootstrap", previous is None)
        return discover.run(client or self.client(), rules or policy(), previous, state, now, **options)

    def downloads(self):
        return sum("release-assets" in url for url in self.calls)


def manifest(mod_id="orchard", version="1.0.0", **extra):
    return dict(load("single/mod.json"), id=mod_id, version=version, **extra)


def example_world():
    world = World()
    world.repo(101, 51, "sample-author/Orchard")
    world.publish(101, load("single/mod.json"), release_id=201, asset_id=301)
    world.repo(102, 52, "sample-team/Seasons")
    world.publish(102, load("collection/mods/winter/mod.json"), "mods/winter/", "project", True, release_id=202,
                  asset_id=302, published_at="2026-12-12T12:00:00Z", download_count=42,
                  body="Initial winter league release.")
    world.publish(102, load("collection/mods/orchard/mod.json"), "mods/orchard/", release_id=203, asset_id=303)
    return world


def found(report, repo, mod=None):
    return [(e["status"], e["reason"]) for e in report["entries"] if e["repositoryId"] == repo and e["mod"] == mod]


def listed(catalogue):
    return [(row["repositoryId"], row["id"], row["version"]) for row in catalogue["mods"]]


class DiscoveryTests(unittest.TestCase):
    def test_examples_become_the_documented_snapshot(self):
        world = example_world()
        catalogue, state, report = world.scan()
        expected = sorted(load("catalogue.json")["mods"], key=lambda row: (row["repositoryId"], row["id"]))
        for row, wanted in zip(catalogue["mods"], expected, strict=True):
            self.assertEqual(row["zipBytes"], len(world.assets[row["assetId"]]))
            compared = dict(row, sha256=wanted["sha256"])
            if "zipBytes" in wanted:
                compared["zipBytes"] = wanted["zipBytes"]
            else:
                compared.pop("zipBytes")
            self.assertEqual(compared, wanted)
            self.assertEqual(list(compared), list(wanted))
            self.assertEqual(row["sha256"], hashlib.sha256(world.assets[row["assetId"]]).hexdigest())
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["counts"]["accepted"], 3)
        self.assertEqual(state["lastFullSuccessUtc"], "2026-12-15T12:00:00Z")
        text = discover.dump(catalogue)
        self.assertEqual(read_catalogue(text)["generatedUtc"], "2026-12-15T12:00:00Z")
        # The same inputs give the same bytes, and two publishers keep the shared ID apart.
        self.assertEqual(discover.dump(example_world().scan()[0]), text)
        self.assertEqual([key for key in listed(catalogue) if key[1] == "orchard"],
                         [(101, "orchard", "1.0.0"), (102, "orchard", "1.0.0")])

    def test_lece_contract_and_cross_list_identity(self):
        snapshot = load("lece.json")
        self.assertEqual(snapshot, read_catalogue(json.dumps(snapshot)))
        client = snapshot["leceV1"][0]
        for change in ({"rawAccess": True}, {"assembly": "../escape.Client.dll"}, {"supportedBuilds": []},
                       {"required": 1}, {"replacesCount": 0.0}, {"sdkVersionRange": ""}):
            row = dict(client, nativeClient={**client["nativeClient"], **change})
            with self.assertRaises(ValueError):
                read_catalogue(json.dumps(dict(snapshot, leceV1=[row])))
        for bad in (dict(snapshot, mods=[client]), dict(snapshot, leceV1=snapshot["mods"]),
                    dict(snapshot, leceV1=[dict(client, assetId=snapshot["mods"][0]["assetId"])])):
            with self.assertRaises(ValueError):
                read_catalogue(json.dumps(bad))

    def test_lece_assembly_assets_cache_and_rejected_updates(self):
        nc = dict(required=False, sdkVersionRange=">=1.6.0 <2.0.0", supportedBuilds=["3.29.3d"])
        for kind in ("script", "project", "assets"):
            with self.subTest(kind=kind):
                world = example_world()
                if kind == "assets":
                    client = dict(nc, payloadDir="assets", overlays=["Mods/orchard/ui.txt"],
                                  replaces=["Data/BaseItemTypes.datc64"], datPatches=["patches/items.datpatch.json"],
                                  textPatches=["patches/ui.textpatch.json"], bundleFile="orchard.bundle.bin",
                                  animationPatches=["patches/walk.animpatch.json"],
                                  spritePatches=[dict(name="Icon", texture="Art/Icon.dds", x1=0, y1=0, x2=8, y2=8)],
                                  actionAliases=[{"newActionId": "custom_slash", "baseActionId": "BurningArrow", "mode": "Both"}])
                else:
                    client = dict(nc, assembly="orchard.Client.dll")
                data = manifest(version="2.0.0", nativeClient=client)
                package = {"mod.json": json.dumps(data).encode()}
                if kind == "project":
                    package["orchard.dll"] = managed_dll()
                else:
                    package["Main.cs"] = b""
                if kind == "assets":
                    package.update({
                        "assets/Mods/orchard/ui.txt": b"example",
                        "assets/Data/BaseItemTypes.datc64": b"dat",
                        "assets/patches/items.datpatch.json": b"{}",
                        "assets/patches/ui.textpatch.json": b"{}",
                        "assets/patches/walk.animpatch.json": b"{}",
                        "orchard.bundle.bin": b"bundle",
                    })
                else:
                    package["orchard.Client.dll"] = managed_dll()
                world.publish(102, data, "mods/orchard/", kind="project" if kind == "project" else "script", package=package)
                first, state, report = world.scan()
                self.assertEqual(report["listed"], 3, report)
                self.assertEqual(len(first["mods"]), 2)
                self.assertEqual(first["leceV1"][0]["version"], "2.0.0")
                self.assertNotIn("overlays", first["leceV1"][0]["nativeClient"])
                if kind == "assets":
                    self.assertEqual(first["leceV1"][0]["nativeClient"]["replacesCount"], 1)
                    self.assertEqual(first["leceV1"][0]["nativeClient"]["datPatchesCount"], 1)
                before = world.downloads()
                self.assertEqual(world.scan(first, state)[0], first)
                self.assertEqual(before, world.downloads())
                restored = discover.run(None, policy(), first, None, NOW, offline=True)[0]
                self.assertEqual(first, restored)
                excluded = policy(dict(repositoryId=102, mod="orchard", reason="test"))
                self.assertNotIn("leceV1", world.scan(first, state, excluded)[0])
                self.assertNotIn("leceV1", discover.run(None, excluded, first, state, NOW, offline=True)[0])
                # Replace the previous index entry, keeping one listing like a real collection.
                world.repos[102]["index"] = [r for r in world.repos[102]["index"] if r["id"] != "orchard"]
                world.publish(102, manifest(version="3.0.0", nativeClient=client), "mods/orchard/")
                result, _, report = world.scan(first, state)
                self.assertNotIn("leceV1", result)
                self.assertNotIn((102, "orchard", "1.0.0"), listed(result))
                self.assertIn("older releases", str(found(report, 102, "orchard")))

    def test_lece_rejects_undeclared_assemblies_raw_access_and_changed_payload(self):
        nc = dict(required=True, sdkVersionRange=">=1.6.0", supportedBuilds=["3.29.3d"], assembly="orchard.Client.dll")
        # Baseline project LECE package succeeds before mutating individual failure modes.
        base_world = example_world()
        base_data = manifest(version="2.0.0", nativeClient=nc)
        base_pkg = {"mod.json": json.dumps(base_data).encode(), "orchard.dll": managed_dll(),
                    "orchard.Client.dll": managed_dll()}
        base_world.publish(101, base_data, kind="project", package=base_pkg)
        ok, _, _ = base_world.scan()
        self.assertEqual(ok["leceV1"][0]["version"], "2.0.0")
        for label, change, extra, expected in [
            ("raw_access", {"rawAccess": True}, {}, "RawAccess"),
            ("changed_required", {"required": False}, {}, "differs"),
            ("changed_overlays", {"overlays": ["Mods/orchard/new.ui"]}, {}, "differs"),
            ("extra_client_dll_on_project", {}, {"extra.Client.dll": managed_dll()}, "client-side payload"),
            ("unmanaged_client_dll", {}, {"orchard.Client.dll": b"not managed"}, "native binaries"),
            ("native_exe", {}, {"tools/run.exe": b""}, "native binaries"),
        ]:
            with self.subTest(label=label):
                world = example_world()
                data = manifest(version="2.0.0", nativeClient=nc)
                packed = dict(data, nativeClient={**nc, **change})
                world.publish(101, packed if "rawAccess" in change else data, kind="project", package={
                    "mod.json": json.dumps(packed).encode(), "orchard.dll": managed_dll(),
                    "orchard.Client.dll": managed_dll(), **extra})
                result, _, report = world.scan()
                self.assertNotIn("leceV1", result)
                reason = str(found(report, 101, "orchard"))
                self.assertIn("older releases", reason)
                self.assertIn(expected, reason)

    def test_lece_hardening_index_collisions_fallback_and_rules_upgrade(self):
        nc = dict(required=True, sdkVersionRange=">=1.6.0 <2.0.0", supportedBuilds=["3.29.3d"],
                  assembly="orchard.Client.dll", replaces=[], datPatches=[])
        data = manifest(version="2.0.0", nativeClient=nc)
        pkg = {"mod.json": json.dumps(data).encode(), "Main.cs": b"// server", "orchard.Client.dll": managed_dll()}

        # 1. Collection mods.json: omitted nativeClient and canonical WaypointCatalogClientSummary both qualify;
        # mis-cased, unknown-only, or contradictory summaries reject without fallback.
        for label, idx_override, expect_ok in [
            ("omitted", None, True),
            ("waypoint_summary", {"nativeClient": {"required": True, "sdkVersionRange": ">=1.6.0 <2.0.0",
                                                   "rawAccess": False, "replacesCount": 0,
                                                   "hasClientAssembly": True, "datPatchesCount": 0}}, True),
            ("capitalized_raw_access", {"nativeClient": {"RawAccess": True, "Required": False}}, False),
            ("case_duplicate_key", {"nativeClient": {"required": True, "Required": True}}, False),
            ("bad_sprite_list", {"nativeClient": {"spritePatches": None}}, False),
            ("bad_alias_list", {"nativeClient": {"actionAliases": False}}, False),
            ("extra_animation", {"nativeClient": {"animationPatches": ["missing.animpatch.json"]}}, False),
            ("empty_arrays", {"nativeClient": {"animationPatches": [], "spritePatches": []}}, True),
            ("unknown_only", {"nativeClient": {"customOnly": 1}}, False),
            ("mismatched_replaces_list", {"nativeClient": {"required": True, "replaces": ["Data/A.datc64"]}}, False),
            ("wrong_has_client_assembly", {"nativeClient": {"hasClientAssembly": False}}, False),
        ]:
            with self.subTest(index_case=label):
                world = example_world()
                world.publish(102, data, "mods/orchard/", index_row=idx_override, package=pkg)
                if idx_override is None:
                    rows = [{k: v for k, v in r.items() if k != "nativeClient"} for r in world.repos[102]["index"]]
                    raw_idx = json.dumps({"version": 1, "mods": rows}).encode()
                    world.repos[102]["index"] = rows
                    world.repos[102]["files"][""]["mods.json"] = raw_idx
                    world.repos[102]["files"]["refs/tags/orchard-v2.0.0"]["mods.json"] = raw_idx
                result, _, report = world.scan()
                if expect_ok:
                    self.assertEqual(result["leceV1"][0]["version"], "2.0.0")
                else:
                    self.assertNotIn("leceV1", result)
                    self.assertNotIn((102, "orchard", "1.0.0"), listed(result))
                    self.assertIn("nativeClient disagrees", str(found(report, 102, "orchard")))

        # 2. Client declarations cannot consume the server half or bypass manifest validation.
        sprite = dict(name="Icon", texture="Art/Icon.dds", x1=0, y1=0, x2=8, y2=8)
        bad_manifests = [
            ("missing_animation", {**nc, "animationPatches": ["missing.animpatch.json"]}, pkg, "script"),
            ("wrong_extension", {**nc, "animationPatches": ["a.json"]}, {**pkg, "client/a.json": b"{}"}, "script"),
            ("unsafe_animation", {**nc, "animationPatches": ["../a.animpatch.json"]}, pkg, "script"),
            ("animation_casing", {**nc, "AnimationPatches": []}, pkg, "script"),
            ("missing_dat", {**nc, "datPatches": ["missing.datpatch.json"]}, pkg, "script"),
            ("missing_text", {**nc, "textPatches": ["missing.textpatch.json"]}, pkg, "script"),
            ("bad_texture", {**nc, "spritePatches": [dict(sprite, texture="../tex")]}, pkg, "script"),
            ("duplicate_sprite", {**nc, "spritePatches": [sprite, dict(sprite, name=" icon ")]}, pkg, "script"),
            ("bad_rectangle", {**nc, "spritePatches": [dict(sprite, x1=10)]}, pkg, "script"),
            ("overridden_coordinate", {**nc, "spritePatches": [dict(sprite, X1=-1)]}, pkg, "script"),
            ("capitalized_coordinate", {**nc, "spritePatches": [dict(name="Icon", texture="Art/Icon.dds", X1=-1)]}, pkg, "script"),
            ("overridden_texture", {**nc, "spritePatches": [dict(sprite, Texture="../bad")]}, pkg, "script"),
            ("bad_number", {**nc, "spritePatches": [dict(sprite, y2=True)]}, pkg, "script"),
            ("invalid_sprite", {**nc, "spritePatches": [None]}, pkg, "script"),
            ("bundle_main_cs", {**nc, "bundleFile": "Main.cs"}, pkg, "script"),
            ("payload_dir_main_cs", {**nc, "payloadDir": "Main.cs"}, pkg, "script"),
            ("bundle_server_dll", {**nc, "bundleFile": "orchard.dll"},
             {"mod.json": b"", "orchard.dll": managed_dll(), "orchard.Client.dll": managed_dll()}, "project"),
            ("payload_dir_server_dll", {**nc, "payloadDir": "orchard.dll"},
             {"mod.json": b"", "orchard.dll": managed_dll(), "orchard.Client.dll": managed_dll()}, "project"),
            ("same_server_client_dll", nc,
             {"mod.json": b"", "orchard.Client.dll": managed_dll()}, "project"),
            ("invalid_sdk_range", {**nc, "sdkVersionRange": "banana"}, pkg, "script"),
            ("bad_datpatch_ext", {**nc, "datPatches": ["a.txt"]}, {**pkg, "client/a.txt": b"{}"}, "script"),
            ("bad_textpatch_ext", {**nc, "textPatches": ["a.txt"]}, {**pkg, "client/a.txt": b"{}"}, "script"),
            ("reserved_client_dll", {**nc, "assembly": "con.Client.dll"}, pkg, "script"),
            ("empty_assets_no_assembly", {"required": True, "sdkVersionRange": ">=1.6.0", "supportedBuilds": ["3.29.3d"]},
             {"mod.json": b"", "Main.cs": b""}, "script"),
            ("case_dup_nc_keys", {**nc, "spritePatches": [], "SpritePatches": []}, pkg, "script"),
            ("non_string_overlays", {**nc, "overlays": [123]}, pkg, "script"),
            ("capitalized_raw_access", {**nc, "RawAccess": True}, pkg, "script"),
        ]
        for label, bad_nc, base_p, kind in bad_manifests:
            with self.subTest(bad_manifest=label):
                world = example_world()
                d = manifest(version="2.0.0", nativeClient=bad_nc)
                if label == "same_server_client_dll":
                    d["assembly"] = "orchard.Client.dll"
                p = dict(base_p, **{"mod.json": json.dumps(d).encode()})
                world.publish(101, d, kind=kind, package=p)
                result, _, report = world.scan()
                self.assertNotIn("leceV1", result)
                self.assertNotIn((101, "orchard", "1.0.0"), listed(result))
                self.assertIn("older releases", str(found(report, 101, "orchard")))

        # 3. Collection LECE mod with an ordinary mod.json error reports the mod.json error and stops fallback.
        world = example_world()
        world.publish(102, data, "mods/orchard/", package=pkg)
        world.repos[102]["files"]["refs/tags/orchard-v2.0.0"]["mods/orchard/mod.json"] = json.dumps(
            dict(data, version="2.0.1")).encode()
        result, _, report = world.scan()
        self.assertNotIn((102, "orchard", "1.0.0"), listed(result))
        reason = str(found(report, 102, "orchard"))
        self.assertIn("version must be", reason)
        self.assertNotIn("nativeClient disagrees", reason)

        # 4. Early ZIP errors, duplicate index rows, and duplicate manifest keys cannot conceal client markers;
        # matched server-only controls still fall back on both fresh and cached scans.
        d2 = manifest(version="2.0.0")
        raw2 = json.dumps(d2).encode()
        for fault in ("zip_dup_path", "zip_client_file", "dup_index_row", "dup_manifest_key"):
            for has_client in (True, False):
                with self.subTest(fault=fault, has_client=has_client):
                    world = example_world()
                    prev, state, _ = world.scan()
                    if fault == "zip_dup_path":
                        p = {"mod.json": raw2, "Main.cs": b"", "main.cs": b""}
                        if has_client:
                            p["orchard.Client.dll"] = managed_dll()
                        world.publish(102, d2, "mods/orchard/", package=p)
                    elif fault == "zip_client_file":
                        packed_m = dict(d2, nativeClient={"required": True}) if has_client else d2
                        world.publish(102, d2, "mods/orchard/",
                                      package={"mod.json": json.dumps(packed_m).encode(), "Main.cs": b"", "Client": b"note"})
                    elif fault == "dup_index_row":
                        world.publish(102, d2, "mods/orchard/")
                        rows = list(world.repos[102]["index"])
                        rows.append(dict(rows[-1], **({"nativeClient": {"required": True}} if has_client else {})))
                        world.repos[102]["files"]["refs/tags/orchard-v2.0.0"]["mods.json"] = json.dumps(
                            {"version": 1, "mods": rows}).encode()
                    else:
                        world.publish(102, d2, "mods/orchard/")
                        dup_doc = ('{"id":"orchard","id":"orchard","version":"2.0.0"'
                                   + (',"nativeClient":{"required":true}}' if has_client else '}'))
                        world.repos[102]["files"]["refs/tags/orchard-v2.0.0"]["mods/orchard/mod.json"] = dup_doc.encode()
                    for _ in range(2):
                        prev, state, report = world.scan(prev, state)
                        self.assertEqual(report["status"], "ok")
                        self.assertEqual((102, "orchard", "1.0.0") in listed(prev), not has_client)

        # 5. changes_since reports client-added, client-changed, and client-removed transitions.
        world = example_world()
        server_snap, state, _ = world.scan()
        world.publish(101, data, package=pkg)
        lece_snap, state, rep_add = world.scan(server_snap, state)
        self.assertIn("client-added", [c["change"] for c in rep_add["changes"] if c["repositoryId"] == 101])
        edited_rows = json.loads(json.dumps(listings(lece_snap)))
        edited_rows[-1]["nativeClient"]["required"] = False
        self.assertEqual([c["change"] for c in discover.changes_since(lece_snap, edited_rows)], ["client-changed"])
        world.publish(101, manifest(version="3.0.0"))
        back_snap, _, rep_rem = world.scan(lece_snap, state)
        self.assertIn("client-removed", [c["change"] for c in rep_rem["changes"] if c["repositoryId"] == 101])

        # 6. Recheck older cached entries after the client patch validation upgrade,
        # and usable_state rejects a corrupted staged LECE row.
        old_state = json.loads(json.dumps(state))
        old_state["rulesVersion"] = 4
        self.assertIsNone(discover.usable_state(old_state, discover.dump(lece_snap)))
        bad_staged = json.loads(json.dumps(state))
        bad_row = json.loads(json.dumps(lece_snap["leceV1"][0]))
        bad_row["nativeClient"]["replacesCount"] = 0.0
        bad_key = bad_staged["repos"]["101"]["keys"].pop("orchard")
        bad_staged["repos"]["101"]["staged"] = {"orchard": [bad_key, bad_row]}
        self.assertIsNone(discover.usable_state(bad_staged, discover.dump(lece_snap)))

    def test_lece_patch_validation_aliases_index_and_fallback_hardening(self):
        nc = dict(required=True, sdkVersionRange=">=1.6.0 <2.0.0", supportedBuilds=["3.29.3d"],
                  assembly="orchard.Client.dll", replaces=["Data/A.datc64"],
                  overlays=["Mods/orchard/a.ui"], datPatches=["patches/a.datpatch.json"],
                  textPatches=["patches/a.textpatch.json"], animationPatches=["patches/walk.animpatch.json"],
                  bundleFile="orchard.bundle.bin",
                  spritePatches=[
                      dict(name="Stra\u00dfe", texture=r"Art\UI\Icon.dds"),
                      dict(name="STRASSE", texture="Art/UI/Icon2.dds", x1=0, y1=0, x2=2147483647, y2=2147483647),
                  ],
                  actionAliases=[
                      {"newActionId": "Pr3Base", "baseActionId": "BurningArrow"},
                      {"newActionId": "Pr3Child", "baseActionId": "Pr3Base", "mode": "Ranged1"},
                      {"newActionId": "Pr3Num", "baseActionId": "BurningArrow", "mode": 2},
                  ])
        data = manifest(version="2.0.0", nativeClient=nc)
        base_files = {
            "mod.json": json.dumps(data).encode(), "Main.cs": b"// server", "orchard.Client.dll": managed_dll(),
            "orchard.bundle.bin": b"bundle", "client/Data/A.datc64": b"d", "client/Mods/orchard/a.ui": b"u",
            "client/patches/a.datpatch.json": b"{}", "client/patches/a.textpatch.json": b"{}",
            "client/patches/walk.animpatch.json": b"{}",
        }
        # 1. Valid sprites (ordinal Strasse/STRASSE, omitted coords, max int, backslash texture),
        # valid actionAliases (omitted/string/int mode, chained), and default payloadDir in mods.json pass.
        world = example_world()
        world.publish(102, data, "mods/orchard/", index_row={"nativeClient": {**nc, "payloadDir": "client"}},
                      package=base_files)
        ok_snap, ok_state, ok_rep = world.scan()
        self.assertEqual(ok_rep["status"], "ok")
        self.assertEqual(ok_snap["leceV1"][0]["version"], "2.0.0")

        # 2. Collection mods.json content mismatches across all full-declaration fields reject without fallback.
        for label, override, expected_field in [
            ("sprite_content", {"spritePatches": [dict(name="Other", texture="Art/Other.dds")]}, "spritePatches"),
            ("alias_content", {"actionAliases": [{"newActionId": "Other", "baseActionId": "BurningArrow"}]}, "actionAliases"),
            ("same_len_replaces", {"replaces": ["Data/B.datc64"]}, "replaces"),
            ("same_len_dat", {"datPatches": ["patches/b.datpatch.json"]}, "datPatches"),
            ("diff_overlays", {"overlays": ["Mods/orchard/b.ui"]}, "overlays"),
            ("diff_text", {"textPatches": ["patches/b.textpatch.json"]}, "textPatches"),
            ("diff_payload_dir", {"payloadDir": "assets"}, "payloadDir"),
            ("diff_bundle_file", {"bundleFile": "other.bundle.bin"}, "bundleFile"),
            ("bad_payload_type", {"payloadDir": 123}, "nativeClient disagrees"),
            ("bad_bundle_type", {"bundleFile": None}, "nativeClient disagrees"),
        ]:
            with self.subTest(index_mismatch=label):
                w = example_world()
                w.publish(102, data, "mods/orchard/", index_row={"nativeClient": override}, package=base_files)
                res, _, rep = w.scan()
                self.assertNotIn("leceV1", res)
                self.assertNotIn((102, "orchard", "1.0.0"), listed(res))
                reason = str(found(rep, 102, "orchard"))
                self.assertIn("nativeClient disagrees", reason)
                self.assertIn(expected_field, reason)

        # 3. Specific-reason rejections for sprite texture/coords/name, animation paths/ZIP case, and actionAliases.
        simple_nc = dict(required=True, sdkVersionRange=">=1.6.0", supportedBuilds=["3.29.3d"], assembly="orchard.Client.dll")
        simple_pkg = {"Main.cs": b"// server", "orchard.Client.dll": managed_dll()}
        sprite = dict(name="Icon", texture="Art/Icon.dds", x1=0, y1=0, x2=8, y2=8)
        alias = dict(newActionId="Pr3Arrow", baseActionId="BurningArrow")
        bad_cases = [
            ("sprite_quote_tex", {**simple_nc, "spritePatches": [dict(sprite, texture='Art/Bad"Icon.dds')]}, simple_pkg, "spritePatches texture"),
            ("sprite_lf_tex", {**simple_nc, "spritePatches": [dict(sprite, texture="Art/Bad\nIcon.dds")]}, simple_pkg, "spritePatches texture"),
            ("sprite_cr_tex", {**simple_nc, "spritePatches": [dict(sprite, texture="Art/Bad\rIcon.dds")]}, simple_pkg, "spritePatches texture"),
            ("sprite_empty_seg", {**simple_nc, "spritePatches": [dict(sprite, texture="Art//Icon.dds")]}, simple_pkg, "spritePatches texture"),
            ("sprite_colon_tex", {**simple_nc, "spritePatches": [dict(sprite, texture="C:/Icon.dds")]}, simple_pkg, "spritePatches texture"),
            ("sprite_empty_name", {**simple_nc, "spritePatches": [dict(sprite, name="  ")]}, simple_pkg, "spritePatches name"),
            ("sprite_quote_name", {**simple_nc, "spritePatches": [dict(sprite, name='Bad"Name')]}, simple_pkg, "spritePatches name"),
            ("sprite_y_inverted", {**simple_nc, "spritePatches": [dict(sprite, y1=10, y2=8)]}, simple_pkg, "spritePatches coordinates"),
            ("sprite_neg_x1", {**simple_nc, "spritePatches": [dict(sprite, x1=-1)]}, simple_pkg, "spritePatches coordinates"),
            ("sprite_overflow", {**simple_nc, "spritePatches": [dict(sprite, x2=2147483648)]}, simple_pkg, "spritePatches coordinates"),
            ("anim_leading_space", {**simple_nc, "animationPatches": ["patches/ walk.animpatch.json"]},
             {**simple_pkg, "client/patches/ walk.animpatch.json": b"{}"}, "animationPatches entries"),
            ("anim_c1_control", {**simple_nc, "animationPatches": ["patches/walk\x85.animpatch.json"]},
             {**simple_pkg, "client/patches/walk\x85.animpatch.json": b"{}"}, "animationPatches entries"),
            ("anim_zip_root", {**simple_nc, "animationPatches": ["walk.animpatch.json"]},
             {**simple_pkg, "walk.animpatch.json": b"{}"}, "missing nativeClient animationPatches file"),
            ("anim_zip_case", {**simple_nc, "animationPatches": ["patches/walk.animpatch.json"]},
             {**simple_pkg, "client/patches/Walk.animpatch.json": b"{}"}, "missing nativeClient animationPatches file"),
            ("payload_leading_space", {**simple_nc, "payloadDir": " client"}, simple_pkg, "payloadDir"),
            ("payload_c1_control", {**simple_nc, "payloadDir": "client\x85"}, simple_pkg, "payloadDir"),
            ("alias_non_list", {**simple_nc, "actionAliases": False}, simple_pkg, "actionAliases array"),
            ("alias_null_item", {**simple_nc, "actionAliases": [None]}, simple_pkg, "actionAliases object"),
            ("alias_wrong_keys", {**simple_nc, "actionAliases": [{"id": "custom_slash"}]}, simple_pkg, "actionAliases ID"),
            ("alias_space_id", {**simple_nc, "actionAliases": [dict(alias, newActionId="Bad ID")]}, simple_pkg, "actionAliases ID"),
            ("alias_self_base", {**simple_nc, "actionAliases": [dict(newActionId="Same", baseActionId="Same")]}, simple_pkg, "actionAliases ID"),
            ("alias_dup_id", {**simple_nc, "actionAliases": [alias, dict(alias, baseActionId="Fireball")]}, simple_pkg, "actionAliases ID"),
            ("alias_bad_mode", {**simple_nc, "actionAliases": [dict(alias, mode="Wrong")]}, simple_pkg, "actionAliases mode"),
            ("alias_bool_mode", {**simple_nc, "actionAliases": [dict(alias, mode=True)]}, simple_pkg, "actionAliases mode"),
            ("alias_int_mode_oob", {**simple_nc, "actionAliases": [dict(alias, mode=3)]}, simple_pkg, "actionAliases mode"),
            ("alias_case_dup", {**simple_nc, "actionAliases": [{**alias, "NewActionId": "Other"}]}, simple_pkg, "actionAliases property names"),
        ]
        for label, bad_nc, files_p, expected in bad_cases:
            with self.subTest(bad_case=label):
                w = example_world()
                d = manifest(version="2.0.0", nativeClient=bad_nc)
                w.publish(101, d, package={**files_p, "mod.json": json.dumps(d).encode()})
                res, _, rep = w.scan()
                self.assertNotIn("leceV1", res)
                self.assertNotIn((101, "orchard", "1.0.0"), listed(res))
                reason = str(found(rep, 101, "orchard"))
                self.assertIn("older releases", reason)
                self.assertIn(expected, reason)

        # 4. Duplicate keys inside a collection row, bad index root with client row, and lone surrogates in
        # client manifests still stop fallback across fresh and cached scans without poisoning sibling mods.
        for fault in ("index_row_dup_key", "index_bad_root_case", "manifest_surrogate"):
            for has_client in (True, False):
                with self.subTest(fault=fault, has_client=has_client):
                    w = example_world()
                    prev, st, _ = w.scan()
                    w.publish(102, manifest(version="2.0.0"), "mods/orchard/")
                    if fault == "index_row_dup_key":
                        # Put a client section on sibling winter to verify sibling rows never poison server-only orchard.
                        winter_row = dict(w.repos[102]["index"][0], nativeClient={"required": True})
                        orchard_raw = ('{"id":"orchard","path":"mods/orchard","version":"2.0.0",'
                                       '"compatibleClientVersions":["0.8.0-beta"],'
                                       + ('"nativeClient":{"animationPatches":[],"animationPatches":["a.animpatch.json"]}}'
                                          if has_client else '"kind":"feature","kind":"feature"}'))
                        raw_idx = '{"version":1,"mods":[' + json.dumps(winter_row) + "," + orchard_raw + "]}"
                        w.repos[102]["files"]["refs/tags/orchard-v2.0.0"]["mods.json"] = raw_idx.encode()
                    elif fault == "index_bad_root_case":
                        rows = list(w.repos[102]["index"])
                        if has_client:
                            rows[-1] = dict(rows[-1], nativeClient={"required": True})
                        w.repos[102]["files"]["refs/tags/orchard-v2.0.0"]["mods.json"] = json.dumps(
                            {"Version": 1, "mods": rows}).encode()
                    else:
                        bad_mod = ('{"id":"orchard","name":"Orchard","author":"Sample","version":"2.0.0",'
                                   '"compatibleClientVersions":["0.8.0-beta"]'
                                   + (',"nativeClient":{"spritePatches":[{"name":"\\ud800","texture":"Art/a.dds"}]}}'
                                      if has_client else ',"description":"\\ud800"}'))
                        w.repos[102]["files"]["refs/tags/orchard-v2.0.0"]["mods/orchard/mod.json"] = bad_mod.encode()
                    for _ in range(2):
                        prev, st, rep = w.scan(prev, st)
                        self.assertEqual(rep["status"], "ok")
                        self.assertEqual((102, "orchard", "1.0.0") in listed(prev), not has_client)

        # 5. End-to-end rules v4 -> v5 revalidation rechecks a cached LECE release without changing v1 feed format.
        v4_world = example_world()
        bad_tex_nc = {**simple_nc, "spritePatches": [dict(sprite, texture='Art/Bad"Icon.dds')]}
        bad_tex_data = manifest(version="2.0.0", nativeClient=bad_tex_nc)
        v4_world.publish(101, bad_tex_data, package={**simple_pkg, "mod.json": json.dumps(bad_tex_data).encode()})
        # Simulate a v4 snapshot that previously accepted the release before sprite texture quote validation existed.
        v4_snap, v4_state, _ = example_world().scan()
        v4_snap["mods"] = [r for r in v4_snap["mods"] if r["repositoryId"] != 101]
        v4_snap["leceV1"] = [dict(ok_snap["leceV1"][0], repository="sample-author/Orchard",
                                  repositoryId=101, ownerId=51, layout="single",
                                  releaseId=v4_world.repos[101]["releases"][0]["id"],
                                  assetId=v4_world.repos[101]["releases"][0]["assets"][0]["id"],
                                  sha256=v4_world.repos[101]["releases"][0]["assets"][0]["digest"][7:])]
        with tempfile.TemporaryDirectory() as tmp:
            prev_dir = Path(tmp)
            snap_text = discover.dump(v4_snap)
            v4_state["rulesVersion"] = 4
            v4_state["catalogueSha256"] = hashlib.sha256(snap_text.encode()).hexdigest()
            (prev_dir / "catalogue.json").write_text(snap_text, "utf-8", newline="\n")
            (prev_dir / "state.json").write_text(discover.dump(v4_state), "utf-8", newline="\n")
            loaded_prev, loaded_state = discover.load_previous(prev_dir)
            self.assertIsNone(loaded_state)
            res, new_state, rep = v4_world.scan(loaded_prev, loaded_state, allow_drop=True)
            self.assertEqual(rep["status"], "ok")
            self.assertEqual(new_state["rulesVersion"], discover.RULES_VERSION)
            self.assertNotIn("leceV1", res)
            self.assertNotIn((101, "orchard", "1.0.0"), listed(res))
            self.assertIn("spritePatches texture", str(found(rep, 101, "orchard")))
            self.assertEqual(listed(res), [(102, "orchard", "1.0.0"), (102, "winter", "1.0.0")])

    def test_client_transition_stops_fallback_across_scans(self):
        for source in ("manifest", "index", "zip manifest", "client folder", "client dll"):
            with self.subTest(source=source):
                world = example_world()
                previous, state, _ = world.scan()
                data = manifest(version="2.0.0")
                client = dict(data, nativeClient={"required": False})
                package = {"mod.json": json.dumps(client if source == "zip manifest" else data).encode(),
                           "Main.cs": b""}
                if source in ("client folder", "client dll"):
                    package["Client/ui.txt" if source == "client folder" else "orchard.Client.dll"] = b""
                world.publish(102, client if source == "manifest" else data, "mods/orchard/",
                              index_row={"nativeClient": {}} if source == "index" else None, package=package)
                if source == "manifest":
                    # Real collection indexes omit nativeClient; test tagged mod.json independently.
                    rows = [{k: v for k, v in row.items() if k != "nativeClient"} for row in world.repos[102]["index"]]
                    world.repos[102]["index"] = rows
                    raw_index = json.dumps({"version": 1, "mods": rows}).encode()
                    world.repos[102]["files"][""]["mods.json"] = raw_index
                    world.repos[102]["files"]["refs/tags/orchard-v2.0.0"]["mods.json"] = raw_index
                for prior, memory in ((None, None), (previous, state)):
                    result, saved, report = world.scan(prior, memory)
                    self.assertEqual(listed(result), [(101, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
                    self.assertEqual(report["status"], "ok")
                    self.assertIn("older releases", str(found(report, 102, "orchard")))
                    for _ in range(2):
                        downloads, before = world.downloads(), len(world.calls)
                        result, saved, _ = world.scan(result, saved)
                        self.assertEqual(listed(result), [(101, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
                        self.assertEqual(world.downloads(), downloads)
                        self.assertFalse([u for u in world.calls[before:] if "?ref=" in u])
                if source == "manifest":
                    # A later server-only collection release requalifies even with saved client-rejection state.
                    world.publish(102, manifest(version="3.0.0"), "mods/orchard/")
                    recovered, _, _ = world.scan(result, saved)
                    self.assertEqual(listed(recovered),
                                     [(101, "orchard", "1.0.0"), (102, "orchard", "3.0.0"), (102, "winter", "1.0.0")])

    def test_client_boundary_respects_stable_version_order(self):
        world = example_world()
        world.publish(101, manifest(version="2.0.0", nativeClient={}), prerelease=True)
        self.assertIn((101, "orchard", "1.0.0"), listed(world.scan()[0]))
        world.repos[101]["releases"][0]["prerelease"] = False
        world.publish(101, manifest(version="2.1.0"), package={"wrong.txt": b""})
        stopped, saved, report = world.scan()
        self.assertFalse(any(repo == 101 for repo, _, _ in listed(stopped)))
        versions = {e["version"] for e in report["entries"] if e["repositoryId"] == 101 and e["mod"] == "orchard"}
        self.assertEqual(versions, {"2.1.0", "2.0.0"})
        # A valid server-only release above the client boundary still qualifies under broken 2.1.0.
        world.publish(101, manifest(version="2.0.5"))
        mid, saved, _ = world.scan(stopped, saved)
        self.assertIn((101, "orchard", "2.0.5"), listed(mid))
        world.publish(101, manifest(version="3.0.0"))
        self.assertIn((101, "orchard", "3.0.0"), listed(world.scan(mid, saved)[0]))

    def test_zip_client_detection_is_order_independent_and_folder_exact(self):
        data = manifest(version="2.0.0")
        raw = json.dumps(data).encode()
        stop_cases = (
            ("exe_then_client_dll", {"mod.json": raw, "Main.cs": b"", "tools/helper.exe": b"", "orchard.Client.dll": b""}),
            ("client_dll_then_exe", {"mod.json": raw, "Main.cs": b"", "orchard.Client.dll": b"", "tools/helper.exe": b""}),
            ("wrapped_client_dll", {"orchard/mod.json": raw, "orchard/orchard.Client.dll": b""}),
            ("client_dir_entry", {"mod.json": raw, "Main.cs": b"", "Client/": b""}),
            ("client_dir_file", {"mod.json": raw, "Main.cs": b"", "Client/ui.txt": b""}),
        )
        for label, package in stop_cases:
            with self.subTest(label=label):
                world = example_world()
                world.publish(102, data, "mods/orchard/", package=package)
                result, _, report = world.scan()
                self.assertEqual(listed(result), [(101, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
                self.assertIn("older releases", str(found(report, 102, "orchard")))
        # A regular top-level file named Client is still rejected as packaging, without stopping fallback.
        world = example_world()
        world.publish(102, data, "mods/orchard/", package={"mod.json": raw, "Main.cs": b"", "Client": b"notes"})
        result, _, report = world.scan()
        self.assertEqual(listed(result), [(101, "orchard", "1.0.0"), (102, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
        self.assertNotIn("older releases", str(found(report, 102, "orchard")))

    def test_client_declarations_survive_other_package_errors(self):
        data = manifest(version="2.0.0")
        client = dict(data, nativeClient={"required": True})
        for fault in ("oversize checksum", "exe first", "exe last"):
            for declares_client in (True, False):
                with self.subTest(fault=fault, client=declares_client):
                    world = example_world()
                    previous, state, _ = world.scan()
                    tagged = client if declares_client else data
                    if fault == "oversize checksum":
                        world.publish(102, tagged, "mods/orchard/", companion=b"x" * 4097)
                        reason = "larger than allowed"
                    else:
                        package = {"mod.json": json.dumps(tagged).encode(), "Main.cs": b"", "helper.exe": b""}
                        if fault == "exe first":
                            package = dict(reversed(package.items()))
                        world.publish(102, data, "mods/orchard/", package=package)
                        reason = "native binaries"
                    for _ in range(2):  # fresh verdict, then cached rejection
                        previous, state, report = world.scan(previous, state)
                        self.assertEqual(report["status"], "ok")
                        self.assertEqual((102, "orchard", "1.0.0") in listed(previous), not declares_client)
                        self.assertIn("nativeClient" if declares_client else reason,
                                      str(found(report, 102, "orchard")))

    def test_tagged_client_beats_asset_faults_and_sha256_exclusion_matches_cache(self):
        mutations = (
            ("missing_zip", lambda w: w.repos[102]["releases"][0]["assets"].clear()),
            ("wrong_zip_name", lambda w: w.repos[102]["releases"][0]["assets"][0].update(name="orchard-2.0.0-lece.zip")),
            ("oversize_zip", lambda w: w.repos[102]["releases"][0]["assets"][0].update(size=mods.MAX_ZIP + 1, fixed=True)),
            ("missing_digest", lambda w: w.repos[102]["releases"][0]["assets"][0].update(digest=None)),
        )
        for label, mutate in mutations:
            with self.subTest(label=label):
                world = example_world()
                world.publish(102, manifest(version="2.0.0", nativeClient={"required": False}), "mods/orchard/")
                mutate(world)
                result, saved, report = world.scan()
                self.assertEqual(listed(result), [(101, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
                self.assertIn("older releases", str(found(report, 102, "orchard")))
                before = len(world.calls)
                again, _, _ = world.scan(result, saved)
                self.assertEqual(listed(again), listed(result))
                self.assertFalse([u for u in world.calls[before:] if "?ref=" in u])
        # Missing ZIP on a server-only release still falls back, and attaching the ZIP later qualifies it.
        world = example_world()
        world.publish(101, manifest(version="2.0.0"))
        saved_asset = world.repos[101]["releases"][0]["assets"].pop()
        first, state, report = world.scan()
        self.assertEqual(listed(first), [(101, "orchard", "1.0.0"), (102, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
        self.assertIn("one uploaded asset", str(found(report, 101, "orchard")))
        world.repos[101]["releases"][0]["assets"].append(saved_asset)
        second, _, _ = world.scan(first, state)
        self.assertIn((101, "orchard", "2.0.0"), listed(second))
        # A collection index row declaring nativeClient still stops fallback when mod.json at the tag is missing.
        world = example_world()
        world.publish(102, manifest(version="2.0.0"), "mods/orchard/", index_row={"nativeClient": {}})
        world.repos[102]["files"]["refs/tags/orchard-v2.0.0"].pop("mods/orchard/mod.json")
        result, _, report = world.scan()
        self.assertEqual(listed(result), [(101, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
        self.assertIn("older releases", str(found(report, 102, "orchard")))
        # SHA-256 exclusions give identical results on fresh and cached scans, with or without a GitHub digest.
        for mode in ("github", "companion"):
            with self.subTest(sha256_exclusion=mode):
                world = example_world()
                previous, state, _ = world.scan()
                if mode == "github":
                    raw_zip = world.publish(102, manifest(version="2.0.0", nativeClient={"required": False}), "mods/orchard/")
                    sha = hashlib.sha256(raw_zip).hexdigest()
                else:
                    raw_zip = world.publish(102, manifest(version="2.0.0", nativeClient={"required": False}), "mods/orchard/",
                                            digest=None, companion=b"")
                    sha = hashlib.sha256(raw_zip).hexdigest()
                    world.assets[world.repos[102]["releases"][0]["assets"][1]["id"]] = f"{sha}  orchard-2.0.0.zip\n".encode()
                after_client, client_state, _ = world.scan(previous, state)
                self.assertEqual(listed(after_client), [(101, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
                rules = policy({"sha256": sha, "reason": "withdrawn"})
                fresh, _, _ = world.scan(rules=rules)
                cached, _, _ = world.scan(after_client, client_state, rules=rules)
                self.assertEqual(listed(fresh), [(101, "orchard", "1.0.0"), (102, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
                self.assertEqual(listed(cached), listed(fresh))

    def test_unchanged_releases_are_not_downloaded_again(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        self.assertEqual(world.downloads(), 3)
        world.repo(103, 53, "bad/Broken")
        world.publish(103, manifest("broken"), package={"wrong.txt": b""})
        second, state, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual(world.downloads(), 4)
        self.assertEqual(second["mods"], catalogue["mods"])
        self.assertEqual(found(report, 103, "broken")[0][0], "skipped")
        third, _, report = world.scan(second, state, now=NOW + timedelta(hours=2))
        self.assertEqual(world.downloads(), 4)  # the rejected package is remembered too
        self.assertEqual(found(report, 103, "broken")[0][0], "skipped")
        # Moving a tag or replacing the asset forces a full recheck.
        world.repos[101]["tags"]["orchard-v1.0.0"] = "f" * 40
        world.scan(third, state, now=NOW + timedelta(hours=3))
        self.assertEqual(world.downloads(), 5)

    def test_search_pages_shards_and_refuses_partial_answers(self):
        world = World()
        for number in range(1500):
            world.repo(number + 1, 9, f"o/r{number}", created_at=f"2025-{1 + number % 12:02d}-{1 + number % 28:02d}T00:00:00Z")
        self.assertEqual(discover.search(world.client(), NOW.date()), set(range(1, 1501)))
        self.assertTrue(any("page=2" in url for url in world.calls))
        for hook in (lambda data: dict(data, incomplete_results=True),
                     lambda data: dict(data, items=data["items"][:-1]),
                     lambda data: dict(data, items=None),
                     lambda data: dict(data, total_count=5000)):  # one day cannot be split further
            world.search_hook = hook
            with self.subTest(hook=hook), self.assertRaises(github.Unavailable):
                discover.search(world.client(), NOW.date())

    def test_failed_search_never_delists_known_repositories(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        world.broken["/search/"] = reply({"message": "boom"}, 502)
        world.repo(104, 54, "new/Arrival")
        world.publish(104, manifest("arrival"))
        second, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual(listed(second), listed(catalogue))  # known ones rechecked by ID, the new one waits
        self.assertEqual((report["status"], report["search"]["complete"]), ("degraded", False))
        self.assertEqual(report["lastFullSuccessUtc"], "2026-12-15T12:00:00Z")
        with self.assertRaises(discover.RunFailed):
            world.scan()  # no earlier snapshot and no search result: nothing trustworthy to publish
        with self.assertRaises(discover.RunFailed):
            world.scan(bootstrap=False)

    def test_opt_out_is_immediate_but_outages_and_single_404s_keep_listings(self):
        world = example_world()
        world.repo(105, 55, "gone/Away")
        world.publish(105, manifest("away"))
        catalogue, state, _ = world.scan()
        world.repos[101]["meta"]["topics"] = []
        world.broken["/repositories/102"] = reply({"message": "unavailable"}, 503)
        del world.repos[105]
        second, state, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1), allow_drop=True)
        self.assertEqual(listed(second), [(102, "orchard", "1.0.0"), (102, "winter", "1.0.0"), (105, "away", "1.0.0")])
        self.assertEqual(found(report, 101)[0][0], "removed")
        self.assertIn("opted-out", found(report, 101)[0][1])
        self.assertEqual(found(report, 102, "winter")[0][0], "retained")
        self.assertEqual(found(report, 105, "away")[0][0], "retained")
        self.assertEqual(report["status"], "degraded")
        self.assertEqual(state["repos"]["102"]["checked"]["winter"], "2026-12-15T12:00:00Z")
        third, state, report = world.scan(second, state, now=NOW + timedelta(hours=2))
        self.assertEqual(listed(third), listed(second)[:2])
        self.assertEqual(found(report, 105)[0][0], "removed")
        # A listing that cannot be confirmed for a week is dropped rather than served stale forever.
        fourth, _, report = world.scan(third, state, now=NOW + timedelta(days=8), allow_drop=True)
        self.assertEqual(fourth["mods"], [])
        self.assertIn("more than 7 days", found(report, 102, "winter")[0][1])

    def test_rate_limits_wait_briefly_then_stop_without_losing_listings(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        limited = reply({"message": "API rate limit exceeded"}, 403, **{"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1000030"})
        world.broken["/repositories/101"] = [limited]
        second, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual((world.sleeps, report["status"]), ([31], "ok"))
        world.broken["/repositories/101"] = reply({"message": "API rate limit exceeded"}, 429, **{"retry-after": "3600"})
        client = world.client()
        third, _, report = world.scan(second, state, now=NOW + timedelta(hours=2), client=client)
        self.assertEqual(world.sleeps, [31])  # an hour-long wait is refused, not slept
        self.assertEqual(listed(third), listed(catalogue))
        self.assertEqual((report["status"], report["counts"]["retained"]), ("degraded", 3))
        self.assertIn("rate limit", report["stopped"])
        del world.broken["/repositories/101"]
        budget = world.client(max_requests=3)
        fourth, _, report = world.scan(second, state, now=NOW + timedelta(hours=2), client=budget)
        self.assertEqual((budget.requests, listed(fourth)), (3, listed(catalogue)))
        self.assertIn("request budget", report["stopped"])

    def test_renames_and_transfers_follow_the_numeric_identity(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        world.repos[101]["meta"].update(full_name="sample-author/Grove")
        world.repos[102]["meta"].update(full_name="new-team/Seasons", owner={"id": 77, "login": "new-team"})
        second, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual([(r["repository"], r["repositoryId"], r["ownerId"]) for r in second["mods"]],
                         [("sample-author/Grove", 101, 51), ("new-team/Seasons", 102, 77), ("new-team/Seasons", 102, 77)])
        self.assertEqual([c["change"] for c in report["changes"]], ["renamed", "owner-changed", "owner-changed"])
        self.assertEqual(world.downloads(), 3)
        # A kept listing may not contradict a fresh one: the old login now belongs to someone else.
        world.broken["/repositories/101"] = reply({}, 503)
        world.repo(106, 99, "sample-author/Fresh")
        world.publish(106, manifest("fresh"))
        third, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertNotIn(101, [row["repositoryId"] for row in third["mods"]])
        self.assertEqual([status for status, _ in found(report, 101, "orchard")], ["removed"])
        self.assertIn("conflicts", found(report, 101, "orchard")[0][1])

    def test_repository_gate(self):
        cases = {"fork": {"fork": True}, "archived": {"archived": True}, "private": {"private": True},
                 "disabled": {"disabled": True}, "opted-out": {"topics": ["other"]}, "invalid": {"full_name": "a/x.git"}}
        for status, change in cases.items():
            world = example_world()
            world.repos[101]["meta"].update(change)
            world.search_hook = lambda data: dict(data, total_count=2, items=[{"id": 101}, {"id": 102}])
            catalogue, state, report = world.scan()
            with self.subTest(status=status):
                self.assertEqual(state["repos"]["101"]["triedUtc"], "2026-12-15T12:00:00Z")  # it takes turns too
                self.assertNotIn(101, [row["repositoryId"] for row in catalogue["mods"]])
                self.assertTrue(found(report, 101)[0][1].startswith(status))
        world = example_world()
        world.repos[101]["meta"]["fork"] = True
        self.assertIn(101, [row["repositoryId"] for row in world.scan(rules=policy(forks=[101]))[0]["mods"]])
        # Official status comes from the trusted ID list, and its feed never mixes into this one.
        world = example_world()
        world.repo(1449354012, 349515513, "LocalExile/LocalExile-Mods")
        world.publish(1449354012, manifest("official"), "mods/official/")
        world.repo(107, 51, "sample-author/Claims")
        world.publish(107, manifest("claims", official=True, repository="LocalExile/LocalExile-Mods", ownerId=349515513))
        catalogue, _, report = world.scan()
        self.assertTrue(found(report, 1449354012)[0][1].startswith("official"))
        row = next(row for row in catalogue["mods"] if row["id"] == "claims")
        self.assertEqual((row["repository"], row["ownerId"], "official" in row), ("sample-author/Claims", 51, False))

    def test_one_bad_mod_does_not_remove_its_neighbours(self):
        good = load("collection/mods/orchard/mod.json")
        bad = manifest("bad")
        link = zipfile.ZipInfo("link", (2026, 1, 1, 0, 0, 0))
        link.external_attr = 0o120777 << 16
        packed = {"mod.json": json.dumps(bad).encode(), "Main.cs": b""}
        cases = [
            ("nativeClient", dict(manifest=dict(bad, nativeClient={"required": True}))),
            ("nativeClient", dict(manifest=dict(bad, NativeClient=None))),
            ("nativeClient", dict(index_row={"nativeClient": {}})),
            ("compatibleClientVersions", dict(manifest={k: v for k, v in bad.items() if k != "compatibleClientVersions"})),
            ("compatibleClientVersions", dict(manifest=dict(bad, compatibleClientVersions=["current"]))),
            ("depends", dict(manifest=dict(bad, depends=["bad"]))),
            ("kind", dict(manifest=dict(bad, kind="league"))),
            ("name", dict(manifest=dict(bad, name="a\u0007b"))),
            ("disagrees with mod.json on version", dict(index_row={"version": "9.9.9"})),
            ("disagrees with mod.json on path", dict(index_row={"path": "mods/bad/"})),
            ("no server project", dict(tree={"notes.txt": b""})),
            ("differs from mod.json at the release tag", dict(package={"mod.json": json.dumps(dict(bad, name="Other")).encode(), "Main.cs": b""})),
            ("top level of the ZIP", dict(package={"bad/mod.json": packed["mod.json"], "bad/Main.cs": b""})),
            ("unsafe path", dict(package=dict(packed, **{"../evil.cs": b""}))),
            ("unsafe path", dict(package=dict(packed, **{"C:/evil.cs": b""}))),
            ("links are not accepted", dict(package={**packed, link: b"mod.json"})),
            ("client-side payload", dict(package=dict(packed, **{"Client/ui.txt": b""}))),
            ("client-side payload", dict(package=dict(packed, **{"bad.Client.dll": b""}))),
            ("native binaries", dict(package=dict(packed, **{"tools/helper.exe": b""}))),
            ("no .dll or .csproj", dict(package=dict(packed, **{"lib/bad.dll": managed_dll()}))),
            ("native binaries", dict(package=dict(packed, **{"native.dll": b"MZ" + b"\0" * 600}))),
            ("native binaries", dict(kind="project", package=dict(packed, **{"bad.dll": b"MZ"}))),
            ("exactly like that", dict(manifest=dict(bad, Version="9.9.9"))),
            ("exactly like that", dict(manifest=dict(bad, ID="other"))),
            ("assembly must be a plain file name", dict(manifest=dict(bad, assembly="mod.json"))),
            ("assembly must be a plain file name", dict(manifest=dict(bad, assembly="../x.dll"))),
            ("differs from mod.json at the release tag: assembly", dict(kind="project", package={
                "mod.json": json.dumps(dict(bad, assembly="b.dll")).encode(), "b.dll": managed_dll()})),
            ("listed more than once", dict(index_twice=True)),
            ("must contain the 64-character", dict(companion=b"SHA256 hash of file:\r\nnot a hash\r\n")),
            ("settings.json", dict(package=dict(packed, **{"settings.json": b"{}"}))),
            ("not a ZIP archive", dict(package=b"not a zip at all, just bytes")),
            ("does not match its published SHA-256", dict(digest="sha256:" + "0" * 64)),
            ("no SHA-256", dict(digest=None)),
            ("disagrees with the digest", dict(companion=b"1" * 64 + b"  bad-1.0.0.zip\n")),
            ("no published stable release", dict(prerelease=True)),
            ("no published stable release", dict(draft=True)),
            ("built bad.dll at its top level", dict(kind="project", package=packed)),
            ("strict JSON", dict(raw=b'{"id": "bad", // comment\n}')),
        ]
        for reason, options in cases:
            world = World()
            world.repo(102, 52, "sample-team/Seasons")
            world.publish(102, good, "mods/orchard/")
            raw, twice = options.pop("raw", None), options.pop("index_twice", False)
            if twice:
                world.repos[102]["index"].append({"id": "bad", "nativeClient": {}})
            world.publish(102, options.pop("manifest", bad), "mods/bad/", **options)
            if raw:
                world.repos[102]["files"]["refs/tags/bad-v1.0.0"]["mods/bad/mod.json"] = raw
            catalogue, _, report = world.scan()
            with self.subTest(reason=reason):
                self.assertEqual(listed(catalogue), [(102, "orchard", "1.0.0")])
                self.assertEqual(found(report, 102, "bad")[0][0], "skipped")
                self.assertIn(reason, found(report, 102, "bad")[0][1])
        # A broken row in the index is reported and skipped; both layouts at once is ambiguous.
        world = example_world()
        index = world.repos[102]["files"][""]
        index["mods.json"] = json.dumps({"version": 1, "mods": json.loads(index["mods.json"])["mods"] + [{"id": "Bad Id"}, 7]}).encode()
        world.repos[101]["files"][""]["mods.json"] = index["mods.json"]
        catalogue, _, report = world.scan()
        self.assertEqual(listed(catalogue), [(102, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
        self.assertIn("both mod.json and mods.json", found(report, 101)[0][1])
        self.assertEqual(len([e for e in report["entries"] if e["repositoryId"] == 102 and e["status"] == "skipped"]), 2)

    def test_highest_eligible_stable_version_wins(self):
        world = World()
        world.repo(101, 51, "sample-author/Orchard")
        for version in ("1.9.0", "1.10.0", "0.5.0"):
            world.publish(101, manifest(version=version))
        world.publish(101, manifest(version="2.0.0"), prerelease=True)
        world.repos[101]["releases"].append({"id": 1, "tag_name": "other-v9.9.9", "assets": [], "draft": False, "prerelease": False})
        world.repos[101]["releases"].append({"id": 2, "tag_name": "orchard-v3.0.0-beta", "assets": [], "draft": False, "prerelease": False})
        catalogue, state, _ = world.scan()
        self.assertEqual(listed(catalogue), [(101, "orchard", "1.10.0")])
        # A newer release that fails falls back to the best one that passes, without a source build.
        data = world.publish(101, manifest(version="1.11.0"), digest=None, companion=b"")
        second, state, report = world.scan(catalogue, state)
        self.assertEqual(listed(second), [(101, "orchard", "1.10.0")])
        self.assertEqual(sorted(e["status"] for e in report["entries"]), ["accepted", "skipped"])
        # A sha256sum-style companion file supplies the digest when GitHub recorded none.
        world.assets[world.repos[101]["releases"][0]["assets"][1]["id"]] = \
            hashlib.sha256(data).hexdigest().upper().encode() + b"  orchard-1.11.0.zip\n"
        world.repos[101]["releases"][0]["assets"][1]["updated_at"] = "later"
        third, _, report = world.scan(second, state)
        self.assertEqual(listed(third), [(101, "orchard", "1.11.0")])
        self.assertEqual(report["changes"][0]["change"], "updated")
        # A replaced package under the same version is listed but called out for maintainers.
        release = world.repos[101]["releases"][0]
        swapped = zipped({"mod.json": json.dumps(manifest(version="1.11.0")).encode(), "Main.cs": b"// changed"})
        world.assets[9001] = swapped
        release["assets"] = [dict(release["assets"][0], id=9001, size=len(swapped),
                                  digest="sha256:" + hashlib.sha256(swapped).hexdigest())]
        fourth, _, report = world.scan(third, state, now=NOW + timedelta(hours=1))
        self.assertEqual((fourth["mods"][0]["assetId"], report["changes"][0]["change"]), (9001, "asset-replaced"))

    def test_maintainer_exclusions(self):
        world = example_world()
        world.publish(101, manifest(version="1.1.0"), release_id=211, asset_id=311)
        catalogue, state, _ = world.scan()
        digest = next(row["sha256"] for row in catalogue["mods"] if row["id"] == "winter")
        cases = [
            ({"repositoryId": 102}, [(101, "orchard", "1.1.0")]),
            ({"repositoryId": 102, "mod": "winter"}, [(101, "orchard", "1.1.0"), (102, "orchard", "1.0.0")]),
            ({"releaseId": 211}, [(101, "orchard", "1.0.0"), (102, "orchard", "1.0.0"), (102, "winter", "1.0.0")]),
            ({"assetId": 311}, [(101, "orchard", "1.0.0"), (102, "orchard", "1.0.0"), (102, "winter", "1.0.0")]),
            ({"sha256": digest}, [(101, "orchard", "1.1.0"), (102, "orchard", "1.0.0")]),
        ]
        for rule, expected in cases:
            rules = policy(dict(rule, reason="reported as harmful"))
            with self.subTest(rule=rule):
                fresh, _, report = example_world_with_update().scan(rules=rules)
                self.assertEqual(listed(fresh), expected)
                self.assertTrue(any(e["status"] == "excluded" and "reported as harmful" in e["reason"] for e in report["entries"]))
                # The same rules apply to cached listings and to an offline restore of an old snapshot.
                cached, _, _ = world.scan(catalogue, state, rules, now=NOW + timedelta(hours=1))
                self.assertEqual(listed(cached), expected)
                # Offline there is no older release to fall back to: the excluded listing just goes.
                restored, _, report = discover.run(None, rules, catalogue, state, NOW, offline=True)
                self.assertEqual(listed(restored), [key for key in expected if key != (101, "orchard", "1.0.0")])
                self.assertEqual(report["status"], "offline")
                keys = [(e["repositoryId"], e["mod"]) for e in report["entries"]]
                self.assertEqual(len(keys), len(set(keys)))  # one final status per repository or listing
                # Removing the rule relists the mod on the next ordinary run.
                self.assertEqual(listed(world.scan(cached, None, now=NOW + timedelta(hours=2))[0]), listed(catalogue))
        for bad in ({"repositoryId": 1}, {"repositoryId": "1", "reason": "x"}, {"sha256": "ABC", "reason": "x"},
                    {"releaseId": 1, "assetId": 2, "reason": "x"}, {"reason": "x"}, {"repositoryId": True, "reason": "x"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                policy(bad)

    def test_loss_guard_matches_the_previous_release(self):
        world = World()
        for repo in (101, 102):
            world.repo(repo, repo, f"author{repo}/Mod")
            world.publish(repo, manifest(), release_id=repo + 100)
            world.publish(repo, manifest(version="2.0.0"), release_id=repo + 200)
        catalogue, state, _ = world.scan()
        for repo in world.repos.values():
            repo["releases"].pop(0)  # Both current versions disappeared without explanation.
        older = policy(*[{"releaseId": i, "reason": "old version"} for i in (201, 202)])
        with self.assertRaisesRegex(discover.RunFailed, "2 of 2 listings would disappear"):
            world.scan(catalogue, state, older)
        # Conversely, an excluded current asset is a deliberate loss even after opt-out.
        for repo in world.repos.values():
            repo["meta"]["topics"] = []
        current = policy(*[{"assetId": row["assetId"], "reason": "withdrawn"} for row in catalogue["mods"]])
        self.assertEqual(world.scan(catalogue, state, current)[0]["mods"], [])

    def test_malformed_policy_cannot_silently_disable_exclusions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "policy.json"
            for rules in ('{}', '""', '[null]', '[{"repositoryId":101,"mod":"orchard ","reason":"x"}]',
                          '[{"repositoryId":101,"reason":"x"}],"exclude":[]'):
                path.write_text('{"officialRepositoryIds":[],"allowedForkIds":[],"exclude":' + rules + '}', "utf-8")
                with self.subTest(rules=rules), self.assertRaises(ValueError):
                    discover.load_policy(path)

    def test_large_losses_need_a_human(self):
        world = World()
        for number in range(8):
            world.repo(200 + number, 60 + number, f"author{number}/Mod")
            world.publish(200 + number, manifest(f"mod{number}"))
        catalogue, state, _ = world.scan()
        self.assertEqual(len(catalogue["mods"]), 8)
        for number in range(6):
            world.repos[200 + number]["meta"]["topics"] = []
        with self.assertRaisesRegex(discover.RunFailed, "6 of 8 listings would disappear"):
            world.scan(catalogue, state)
        self.assertEqual(len(world.scan(catalogue, state, allow_drop=True)[0]["mods"]), 2)
        # Maintainer exclusions are deliberate and do not trip the guard.
        rules = policy(*[{"repositoryId": 200 + number, "reason": "spam"} for number in range(8)])
        for number in range(6):
            world.repos[200 + number]["meta"]["topics"] = [TOPIC]
        self.assertEqual(world.scan(catalogue, state, rules)[0]["mods"], [])

    def test_identities_keep_full_64_bit_precision(self):
        world = World()
        big = 2 ** 63 - 1
        world.repo(big, big - 1, "sample-author/Orchard")
        world.publish(big, manifest(), release_id=big - 2, asset_id=big - 3)
        text = discover.dump(world.scan()[0])
        self.assertIn(f'"repositoryId": {big},', text)
        row = read_catalogue(text)["mods"][0]
        self.assertEqual((row["repositoryId"], row["ownerId"], row["releaseId"], row["assetId"]), (big, big - 1, big - 2, big - 3))

    def test_report_escapes_untrusted_text(self):
        world = example_world()
        index = world.repos[102]["files"][""]
        index["mods.json"] = json.dumps({"version": 1, "mods": [{"id": "x|<script>`\n# [a](b)"}]}).encode()
        text = discover.markdown(world.scan()[2])
        self.assertIn("x\\|\\<script\\>\\` \\# \\[a\\](b)", text)
        self.assertNotIn("<script>", text)


def example_world_with_update():
    world = example_world()
    world.publish(101, manifest(version="1.1.0"), release_id=211, asset_id=311)
    return world


class CommandTests(unittest.TestCase):
    def run_cli(self, world, *argv):
        output = io.StringIO()
        with mock.patch.object(discover, "GitHub", functools.partial(GitHub, transport=world, sleep=world.sleeps.append)), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                discover.main(list(argv))
                code = 0
            except SystemExit as error:
                code = error.code
        return code, output.getvalue() + (code if isinstance(code, str) else "")

    def test_failed_runs_leave_the_snapshot_alone_and_old_snapshots_restore(self):
        world = example_world()
        with tempfile.TemporaryDirectory() as folder:
            live, older, restored = Path(folder, "live"), Path(folder, "older"), Path(folder, "restored")
            self.assertNotEqual(self.run_cli(world, "run", "--out", str(live))[0], 0)  # no --bootstrap
            self.assertFalse((live / "catalogue.json").exists())
            self.assertEqual(self.run_cli(world, "run", "--out", str(older), "--bootstrap")[0], 0)
            world.publish(101, manifest(version="1.1.0"))
            code, text = self.run_cli(world, "run", "--out", str(live), "--previous", str(older))
            self.assertEqual(code, 0, text)
            self.assertIn("1.0.0 -\\> 1.1.0", text)
            good = (live / "catalogue.json").read_bytes()
            self.assertNotIn(b"\r", good)
            self.assertEqual(sorted(p.name for p in live.iterdir()), ["catalogue.json", "report.json", "report.md", "state.json"])

            # Dry run: nothing that a later run reads is touched.
            code, _ = self.run_cli(world, "run", "--out", str(live), "--previous", str(live), "--dry-run")
            self.assertEqual((code, (live / "catalogue.json").read_bytes()), (0, good))
            self.assertTrue((live / "dry-run-catalogue.json").exists())

            # A scan that would wipe the catalogue fails and changes nothing.
            for repo in world.repos.values():
                repo["meta"]["topics"] = []
            code, text = self.run_cli(world, "run", "--out", str(live), "--previous", str(live))
            self.assertIn("would disappear", text)
            self.assertEqual((live / "catalogue.json").read_bytes(), good)
            self.assertIn("left unchanged", (live / "last-failure.md").read_text("utf-8"))

            # An interrupted write leaves the old file; a damaged snapshot is refused as input.
            with mock.patch.object(discover.os, "replace", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                discover.write(live, [("catalogue.json", "{}")])
            self.assertEqual((live / "catalogue.json").read_bytes(), good)
            broken = Path(folder, "broken")
            broken.mkdir()
            (broken / "catalogue.json").write_text('{"version": 1, "mods": [', "utf-8")
            code, text = self.run_cli(world, "run", "--out", str(restored), "--previous", str(broken))
            self.assertIn("cannot be used", text)

            # Roll back: rebuild from the older snapshot offline, with today's exclusions applied.
            rules = Path(folder, "policy.json")
            rules.write_text(json.dumps({"officialRepositoryIds": [], "allowedForkIds": [],
                                         "exclude": [{"repositoryId": 102, "mod": "winter", "reason": "withdrawn"}]}), "utf-8")
            code, text = self.run_cli(world, "run", "--offline", "--out", str(restored), "--previous", str(older), "--policy", str(rules))
            self.assertEqual(code, 0, text)
            snapshot = read_catalogue((restored / "catalogue.json").read_text("utf-8"))
            self.assertEqual(listed(snapshot), [(101, "orchard", "1.0.0"), (102, "orchard", "1.0.0")])
            # The restored folder works as the next run's starting point even without state.json.
            (restored / "state.json").unlink()
            for repo in world.repos.values():
                repo["meta"]["topics"] = [TOPIC]
            code, text = self.run_cli(world, "run", "--out", str(restored), "--previous", str(restored), "--policy", str(rules))
            self.assertEqual(code, 0, text)
            snapshot = read_catalogue((restored / "catalogue.json").read_text("utf-8"))
            self.assertEqual(listed(snapshot), [(101, "orchard", "1.1.0"), (102, "orchard", "1.0.0")])

    def test_author_check_of_a_repository(self):
        world = example_world()
        code, text = self.run_cli(world, "check", "sample-team/seasons")
        self.assertEqual(code, 0, text)
        self.assertIn("[ok] winter 1.0.0", text)
        self.assertIn("qualifies for discovery", text)
        world.repos[101]["meta"]["topics"] = []
        world.publish(101, manifest(version="1.1.0"), package={"mod.json": b"{}"})
        code, text = self.run_cli(world, "check", "sample-author/Orchard")
        self.assertEqual(code, 1, text)  # the older release still qualifies, but the author must know
        self.assertIn("[skipped] orchard 1.1.0", text)
        self.assertIn("so 1.0.0 is the version that is listed", text)
        self.assertIn("Add it to opt in", text)
        world.repos[101]["releases"].clear()
        code, text = self.run_cli(world, "check", "sample-author/Orchard")
        self.assertEqual(code, 1)
        self.assertIn("no published stable release tagged orchard-v<version>", text)
        self.assertIn("cannot find", self.run_cli(world, "check", "nobody/nothing")[1])
        self.assertIn("owner/name", self.run_cli(world, "check", "not a repository")[1])
        world.broken["/repos/"] = reply({"message": "API rate limit exceeded"}, 403, **{"x-ratelimit-remaining": "0", "x-ratelimit-reset": "9999999999"})
        self.assertIn("try again later", self.run_cli(world, "check", "sample-author/Orchard")[1])

    def test_author_check_of_a_local_folder_and_zip(self):
        with tempfile.TemporaryDirectory() as folder:
            mod = Path(folder, "orchard")
            (mod / "Server").mkdir(parents=True)
            (mod / "mod.json").write_bytes(b"\xef\xbb\xbf" + (EXAMPLES / "single/mod.json").read_bytes())
            self.assertIn("no server project", self.run_cli(World(), "check", "--local", str(mod))[1])
            (mod / "Server" / "Orchard.cs").write_text("// script", "utf-8")
            code, text = self.run_cli(World(), "check", "--local", str(mod))
            self.assertEqual(code, 0, text)
            self.assertIn("Tag the release commit orchard-v1.0.0 and attach orchard-1.0.0.zip", text)
            package = Path(folder, "orchard-1.0.0.zip")
            package.write_bytes(zipped({"mod.json": (EXAMPLES / "single/mod.json").read_bytes(), "Orchard.cs": b""}))
            code, text = self.run_cli(World(), "check", "--local", str(mod), "--zip", str(package))
            self.assertEqual(code, 0, text)
            self.assertIn("SHA-256 " + hashlib.sha256(package.read_bytes()).hexdigest(), text)
            wrong = Path(folder, "orchard.zip")
            wrong.write_bytes(package.read_bytes())
            self.assertIn("must be named orchard-1.0.0.zip", self.run_cli(World(), "check", "--local", str(mod), "--zip", str(wrong))[1])
            (mod / "mod.json").write_text('{"id": "Orchard"}', "utf-8")
            self.assertIn("lowercase", self.run_cli(World(), "check", "--local", str(mod))[1])
            self.assertIn("is not a folder", self.run_cli(World(), "check", "--local", str(Path(folder, "missing")))[1])


class SafetyTests(unittest.TestCase):
    def test_archives_are_inspected_without_trusting_their_headers(self):
        meta = mods.listing_meta(manifest(), "orchard", "1.0.0")
        text = json.dumps(manifest()).encode()
        check = lambda data: mods.inspect_package(data, "orchard", "1.0.0", meta, "script", False, "orchard.dll")
        check(zipped({"mod.json": text, "Main.cs": b"", "data/": b"", "data/a.txt": b"x"}))
        many = zipped({"mod.json": text, **{f"f{n}.cs": b"" for n in range(mods.MAX_FILES)}})
        bomb = zipped({"mod.json": text, "Main.cs": b"", "big.bin": b"\0" * (mods.MAX_ZIP + 1)})
        huge_manifest = zipped({"mod.json": b" " * (mods.MAX_MANIFEST + 1), "Main.cs": b""})
        twice = zipped({"mod.json": text, "Main.cs": b"", "main.CS": b""})
        encrypted = bytearray(zipped({"mod.json": text, "Main.cs": b""}))
        for at in (m.start() for m in re.finditer(b"PK\x01\x02", bytes(encrypted))):
            encrypted[at + 8] |= 1
        zip64 = zipped({"mod.json": text, "Main.cs": b""})
        zip64 = zip64[:-22] + b"PK\x06\x07" + b"\0" * 16 + zip64[-22:]
        lying = bytearray(zipped({"mod.json": text, "Main.cs": b""}))
        lying[-10:-6] = (64 << 20).to_bytes(4, "little")  # claims a 64 MiB central directory
        for name, data in (("entries", many), ("64 MiB", bomb), ("larger than 128 KiB", huge_manifest),
                           ("duplicate", twice), ("encrypted", bytes(encrypted)), ("ZIP64", zip64),
                           ("directory is too large", bytes(lying)), ("not a ZIP", b""), ("not a ZIP", b"PK\x05\x06")):
            with self.subTest(name=name), self.assertRaisesRegex(mods.Reject, name):
                check(data)

    def test_client_only_talks_to_github_and_bounds_what_it_reads(self):
        world = World()
        world.assets[7] = b"x" * 50
        world.repo(1, 1, "a/b")
        client = world.client(token="secret")
        self.assertEqual(client.get("/repos/a/b/releases/assets/7", accept=github.BINARY, limit=50, download=True), b"x" * 50)
        sent = dict(world.headers)
        self.assertEqual(sent["https://api.github.com/repos/a/b/releases/assets/7"]["Authorization"], "Bearer secret")
        self.assertNotIn("Authorization", sent["https://release-assets.githubusercontent.com/a/7"])
        with self.assertRaises(github.TooLarge):
            client.get("/repos/a/b/releases/assets/7", accept=github.BINARY, limit=49, download=True)
        with self.assertRaises(github.Unavailable):  # asset hosts are only allowed for downloads
            client.get("/repos/a/b/releases/assets/7", accept=github.BINARY)
        for target in ("http://api.github.com/x", "https://evil.example/x", "https://api.github.com@evil.example/x",
                       "https://api.github.com:8443/x", "file:///etc/passwd", ""):
            world.broken["/redirect"] = reply(b"", 302, location=target)
            with self.subTest(target=target), self.assertRaises(github.Unavailable):
                client.get("/redirect", download=True)
        world.broken["/loop"] = reply(b"", 302, location="https://api.github.com/loop")
        with self.assertRaises(github.Unavailable):
            client.get("/loop")
        world.broken["/flaky"] = [reply({}, 500), TimeoutError(), reply({"ok": 1})]
        self.assertEqual(client.json("/flaky"), {"ok": 1})
        self.assertEqual(world.sleeps, [1, 2])
        world.broken["/down"] = reply({}, 503)
        with self.assertRaises(github.Unavailable):
            client.get("/down")
        world.broken["/html"] = reply(b"<html>")
        with self.assertRaises(github.Unavailable):
            client.json("/html")
        world.broken["/denied"] = reply({"message": "bad credentials"}, 401)
        with self.assertRaises(github.Fatal):
            client.get("/denied")
        for status in (404, 410, 451):
            world.broken["/missing"] = reply({}, status)
            with self.assertRaises(github.NotFound):
                client.get("/missing")

    def test_real_transport_does_not_follow_redirects_itself(self):
        self.assertIsNone(github._NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://example.invalid/"))


class ReviewRegressionTests(unittest.TestCase):
    """One case per defect found in review of the first implementation."""

    def test_archive_tricks(self):
        meta = mods.listing_meta(manifest(), "orchard", "1.0.0")
        text = json.dumps(manifest()).encode()
        check = lambda data: mods.inspect_package(data, "orchard", "1.0.0", meta, "script", False, "orchard.dll")
        for method in (zipfile.ZIP_LZMA, zipfile.ZIP_BZIP2):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", method) as archive:
                archive.writestr("mod.json", text)
                archive.writestr("Main.cs", b"")
            with self.subTest(method=method), self.assertRaisesRegex(mods.Reject, "stored or deflated"):
                check(buffer.getvalue())
        lying = bytearray(zipped({"mod.json": text, **{f"f{n}.cs": b"" for n in range(mods.MAX_FILES)}}))
        lying[-14:-12] = lying[-12:-10] = (5).to_bytes(2, "little")  # end record claims five entries
        with self.assertRaisesRegex(mods.Reject, "entries"):
            check(bytes(lying))
        for name in ("trailing./a.cs", "space /a.cs"):
            with self.subTest(name=name), self.assertRaisesRegex(mods.Reject, "unsafe path"):
                check(zipped({"mod.json": text, "Main.cs": b"", name: b""}))
        hidden = zipped({"mod.json": text, "Main.cs": b"", "evil.cs_.txt": b""}).replace(b"evil.cs_.txt", b"evil.cs\0.txt")
        with self.assertRaisesRegex(mods.Reject, "unsafe path"):  # readers disagree about names holding a NUL
            check(hidden)
        self.assertTrue(mods._managed(managed_dll()))
        header_only = bytearray(managed_dll(sections=0))  # claims a CLR header that no section holds
        for bad in (b"MZ" + b"\xff" * 600, bytes(header_only), managed_dll(flags=0), managed_dll(metadata=b"XXXX"),
                    managed_dll()[:0x210]):
            self.assertFalse(mods._managed(bad))
        index = json.dumps({"version": 1, "mods": [dict(manifest(), path="mods/orchard")] * 2})
        with self.assertRaisesRegex(mods.Reject, "exactly once"):
            mods.check_index(index, "orchard", "1.0.0", meta)
        with self.assertRaisesRegex(mods.Reject, '"version": 1'):
            mods.check_index(index.replace('"version": 1', '"version": 2', 1), "orchard", "1.0.0", meta)

    def test_layout_change_is_revalidated_not_served_from_cache(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        files = world.repos[101]["files"][""]
        del files["mod.json"]
        files["mods.json"] = json.dumps({"version": 1, "mods": [dict(manifest(), path="mods/orchard")]}).encode()
        second, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertNotIn(101, [row["repositoryId"] for row in second["mods"]])
        self.assertIn("missing at tag", found(report, 101, "orchard")[0][1])

    def test_hiccups_are_not_remembered_or_read_as_verdicts(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        world.publish(101, manifest(version="1.1.0"), release_id=211, asset_id=311)
        # The new ZIP 404s once: 1.0.0 stays, nothing is cached against 1.1.0, and the next run lists it.
        world.broken["/releases/assets/311"] = [reply({}, 404)]
        second, state2, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual((listed(second)[0], found(report, 101, "orchard")[0][0]), ((101, "orchard", "1.0.0"), "retained"))
        third, _, _ = world.scan(second, state2, now=NOW + timedelta(hours=2))
        self.assertEqual(listed(third)[0], (101, "orchard", "1.1.0"))
        # A release list that 404s, or a repository record without topics, never counts as "gone" or "opted out".
        for part, answer in (("/Orchard/releases?", reply({}, 404)),
                             ("/repositories/101", reply({k: v for k, v in world.repos[101]["meta"].items() if k != "topics"})),
                             ("/repositories/101", reply(dict(world.repos[101]["meta"], private=None))),
                             ("/repositories/101", reply(dict(world.repos[101]["meta"], id=101, owner={"id": 2 ** 63, "login": "sample-author"}))),
                             ("/repositories/101", reply(dict(world.repos[101]["meta"], owner={"id": 51, "login": None})))):
            world.broken = {part: answer}
            state3 = state2
            for hour in (3, 4, 5):
                kept, state3, report = world.scan(second, state3, now=NOW + timedelta(hours=hour))
                with self.subTest(part=part, hour=hour):
                    self.assertEqual(found(report, 101, "orchard")[0][0], "retained")
                    self.assertIn(101, [row["repositoryId"] for row in kept["mods"]])
        # A tag that moves while it is being validated is not trusted for this run.
        world.broken = {}
        calls = []

        def moving(url, headers, limit, real=world.__call__):
            calls.append(url)
            if url.endswith("/git/ref/tags/orchard-v1.1.0") and len([c for c in calls if c == url]) == 2:
                return reply({"object": {"sha": "e" * 40}})
            return real(url, headers, limit)

        _, _, report = discover.run(GitHub(transport=moving, sleep=lambda s: None, max_requests=10000), policy(),
                                    second, None, NOW + timedelta(hours=6))
        self.assertEqual(found(report, 101, "orchard")[0][0], "retained")
        self.assertIn("moved during the scan", found(report, 101)[0][1])

    def test_state_is_a_disposable_cache(self):
        world = example_world()
        first, state1, _ = world.scan()
        world.publish(101, manifest(version="1.1.0"))
        second, state2, _ = world.scan(first, state1, now=NOW + timedelta(hours=1))
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "catalogue.json").write_text(discover.dump(first), "utf-8", newline="\n")
            for text in (discover.dump(state2),                      # newer state beside an older catalogue
                         '{"version": true, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {}}',
                         '{"version": 1.0, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {}}',
                         '{"version": 1, "rulesVersion": true, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {}}',
                         '{"version": 1, "rulesVersion": FLOAT_RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {}}',
                         '{"version": 1, "rulesVersion": 1, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {}}',
                         '{"version": 1, "rulesVersion": 99, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {}}',
                         '{"version": 1, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {"101": "bad"}}',
                         '{"version": 1, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": "<b>", "repos": {}}',
                         '{"version": 1, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {"101": {"triedUtc": 5}}}',
                         '{"version": 1, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {"101": {"keys": "x"}}}',
                         '{"version": 1, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {"101": {"keys": {"orchard": [1]}}}}',
                         '{"version": 1, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {"101": {"checked": {"orchard": null}}}}',
                         '{"version": 1, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {"101": {"misses": 999}}}',
                         '{"version": 2, "rulesVersion": RULES, "catalogueSha256": "HASH", "lastFullSuccessUtc": null, "repos": {}}',
                         "[1]", "not json"):
                text = text.replace("HASH", state1["catalogueSha256"])
                text = text.replace("FLOAT_RULES", str(float(discover.RULES_VERSION)))
                text = text.replace("RULES", str(discover.RULES_VERSION))
                (folder / "state.json").write_text(text, "utf-8")
                with self.subTest(text=text[:60]):
                    catalogue, state = discover.load_previous(folder)
                    self.assertIsNone(state)
                    self.assertEqual(listed(world.scan(catalogue, state, now=NOW + timedelta(hours=2))[0])[0], (101, "orchard", "1.1.0"))
            # A v1 state holding a plain rejection for a LECE release is discarded and revalidated under v2.
            v1_world = example_world()
            v1_cat, v1_state, _ = v1_world.scan()
            v1_world.publish(102, manifest(version="2.0.0", nativeClient={"required": False}), "mods/orchard/")
            rel = v1_world.repos[102]["releases"][0]
            asset = rel["assets"][0]
            legacy_key = json.dumps(["collection", "orchard-v2.0.0", v1_world.repos[102]["tags"]["orchard-v2.0.0"],
                                     rel["id"], asset["id"], asset["size"], asset["updated_at"], asset["digest"], None])
            v1_state = json.loads(json.dumps(v1_state))
            v1_state["rulesVersion"] = 1
            v1_state["repos"]["102"]["rejects"][legacy_key] = "mod.json declares nativeClient"
            (folder / "catalogue.json").write_text(discover.dump(v1_cat), "utf-8", newline="\n")
            (folder / "state.json").write_text(discover.dump(v1_state), "utf-8", newline="\n")
            loaded_cat, loaded_state = discover.load_previous(folder)
            self.assertIsNone(loaded_state)
            rechecked, _, _ = v1_world.scan(loaded_cat, loaded_state, now=NOW + timedelta(hours=3))
            self.assertEqual(listed(rechecked), [(101, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
            (folder / "catalogue.json").write_text(discover.dump(first), "utf-8", newline="\n")
            (folder / "state.json").write_text(discover.dump(state1), "utf-8")
            self.assertEqual(discover.load_previous(folder)[1], state1)

    def test_request_budget_is_shared_fairly(self):
        world = World()
        world.repo(300, 70, "big/Collection")
        for number in range(12):
            world.publish(300, manifest(f"mod{number:02d}"), f"mods/mod{number:02d}/")
        for number in range(3):
            world.repo(400 + number, 80 + number, f"small{number}/Mod")
            world.publish(400 + number, manifest(f"small{number}"))
        catalogue, state, runs = None, None, 0
        while runs < 12:
            runs += 1
            catalogue, state, report = world.scan(catalogue, state, now=NOW + timedelta(hours=runs), bootstrap=True,
                                                  client=world.client(max_requests=100))
            self.assertLessEqual(report["requests"], 100)
            if report["status"] == "ok":
                break
        # Partial work is banked, small repositories are not starved, and it converges to a full scan.
        self.assertEqual((len(catalogue["mods"]), report["status"]), (15, "ok"))
        self.assertLess(runs, 8)
        steady = world.client(max_requests=40)
        self.assertEqual(world.scan(catalogue, state, now=NOW + timedelta(hours=20), client=steady)[2]["status"], "ok")
        # A search that would eat the whole budget is cut off, and known repositories are still rechecked.
        world.search_hook = lambda data: dict(data, total_count=5000, items=[{"id": 9000 + len(world.calls) * 100 + n} for n in range(100)])
        limited = world.client(max_requests=40)
        _, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=21), client=limited)
        self.assertFalse(report["search"]["complete"])
        self.assertGreater(report["counts"]["accepted"], 0)
        self.assertEqual(sum("/search/" in url for url in world.calls[-limited.requests:]), 13)

    def test_search_is_retried_once_and_dry_runs_leave_state_alone(self):
        world = example_world()
        world.broken["/search/"] = [reply({"incomplete_results": True, "total_count": 0, "items": []})]
        self.assertEqual(world.scan()[2]["status"], "ok")
        self.assertEqual(sum("/search/" in url for url in world.calls), 2)
        with tempfile.TemporaryDirectory() as folder:
            live = Path(folder, "live")
            cli = CommandTests.run_cli
            self.assertEqual(cli(self, world, "run", "--out", str(live), "--bootstrap")[0], 0)
            before = {p.name: p.read_bytes() for p in live.iterdir()}
            world.publish(101, manifest(version="1.1.0"))
            self.assertEqual(cli(self, world, "run", "--out", str(live), "--previous", str(live), "--dry-run")[0], 0)
            after = {p.name: p.read_bytes() for p in live.iterdir() if not p.name.startswith("dry-run-")}
            self.assertEqual(after, before)
            # A write interrupted after state.json but before catalogue.json is detected on the next run.
            real = discover.os.replace

            def interrupted(source, target):
                if str(target).endswith("catalogue.json"):
                    raise KeyboardInterrupt
                real(source, target)

            with mock.patch.object(discover.os, "replace", interrupted), self.assertRaises(KeyboardInterrupt):
                cli(self, world, "run", "--out", str(live), "--previous", str(live))
            catalogue, state = discover.load_previous(live)
            self.assertEqual((listed(catalogue)[0], state), ((101, "orchard", "1.0.0"), None))
            self.assertEqual(cli(self, world, "run", "--out", str(live), "--previous", str(live))[0], 0)
            self.assertEqual(listed(discover.load_previous(live)[0])[0], (101, "orchard", "1.1.0"))

    def test_companion_digest_files_written_by_windows_tools(self):
        for encode in (lambda h: b"\xef\xbb\xbf" + h.encode() + b"  orchard-1.0.0.zip\r\n",
                       lambda h: ("\ufeff" + h.upper() + "\r\n").encode("utf-16-le"),
                       lambda h: f"SHA256 hash of orchard-1.0.0.zip:\r\n{h}\r\nCertUtil: -hashfile command completed successfully.\r\n".encode()):
            world = World()
            world.repo(101, 51, "sample-author/Orchard")
            data = world.publish(101, manifest(), digest=None, companion=b"")
            world.assets[world.repos[101]["releases"][0]["assets"][1]["id"]] = encode(hashlib.sha256(data).hexdigest())
            with self.subTest(sample=encode("h")[:12]):
                self.assertEqual(listed(world.scan()[0]), [(101, "orchard", "1.0.0")])

    def test_local_check_matches_what_github_will_see(self):
        cli = CommandTests.run_cli
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder, "repo")
            mod = root / "mods" / "orchard"
            (mod / "Server").mkdir(parents=True)
            (mod / "Server" / "Orchard.cs").write_text("// script", "utf-8")
            (mod / "mod.json").write_bytes((EXAMPLES / "collection/mods/orchard/mod.json").read_bytes())
            (root / "mods.json").write_bytes((EXAMPLES / "collection/mods.json").read_bytes())
            code, text = cli(self, World(), "check", "--local", str(mod))
            self.assertEqual(code, 0, text)
            self.assertIn("mods.json lists this mod and agrees", text)
            self.assertIn("collection; run the check on each mods/<id>", cli(self, World(), "check", "--local", str(root))[1])
            (root / "mods.json").write_text('{"mods": []}', "utf-8")
            self.assertIn('"version": 1', cli(self, World(), "check", "--local", str(mod))[1])
            (root / "mods.json").unlink()
            (mod / "mods.json").write_text("{}", "utf-8")
            self.assertIn("keep one layout", cli(self, World(), "check", "--local", str(mod))[1])
            (mod / "mods.json").unlink()
            (mod / "Server").rename(mod / "server-tmp")
            (mod / "server-tmp").rename(mod / "server")
            self.assertIn("exactly Server", cli(self, World(), "check", "--local", str(mod))[1])
            (mod / "mod.json").rename(mod / "Mod.json")
            self.assertIn("exactly mod.json", cli(self, World(), "check", "--local", str(mod))[1])
            self.assertIn("is not a folder", cli(self, World(), "check", "--local", str(mod / "Mod.json"))[1])
            # Arguments that used to be ignored silently are refused with the usage line.
            for argv in (["check"], ["check", "a/b", "--local", str(mod)], ["check", "a/b", "--zip", "x.zip"]):
                code, text = cli(self, World(), *argv)
                self.assertEqual(code, 2, argv)
            self.assertIn("not a web address", cli(self, World(), "check", "https://github.com/a/b")[1])
            self.assertIn("policy file", cli(self, World(), "check", "a/b", "--policy", str(mod / "none.json"))[1])


class SecondReviewTests(unittest.TestCase):
    """One case per defect found when the first round of fixes was reviewed."""

    def collection(self, count=3):
        world = World()
        world.repo(300, 70, "big/Collection")
        for number in range(count):
            world.publish(300, manifest(f"mod{number}"), f"mods/mod{number}/")
        return world

    def test_a_short_budget_reaches_every_mod_and_repository_in_turn(self):
        world = self.collection()
        catalogue, state, _ = world.scan()
        # Steady state costs 4 requests for the repository and 1 per mod: 6 leaves one mod unchecked each run.
        checked = set()
        for day in range(1, 12):
            catalogue, state, report = world.scan(catalogue, state, now=NOW + timedelta(days=day),
                                                  client=world.client(max_requests=6))
            self.assertEqual((len(catalogue["mods"]), report["status"]), (3, "degraded"), day)
            checked |= {e["mod"] for e in report["entries"] if e["status"] == "accepted"}
        self.assertEqual(checked, {"mod0", "mod1", "mod2"})
        # Two repositories and a budget that completes only one per run: they take turns, and neither expires.
        world = example_world()
        catalogue, state, _ = world.scan()
        contacted = []
        for day in range(1, 12):
            client = world.client(max_requests=8)
            before = len(world.calls)
            catalogue, state, report = world.scan(catalogue, state, now=NOW + timedelta(days=day), client=client)
            contacted += re.findall(r"/repositories/(\d+)", " ".join(world.calls[before:]))
            self.assertEqual(len(catalogue["mods"]), 3, day)
        self.assertGreater(contacted.count("101"), 3)
        self.assertGreater(contacted.count("102"), 3)

    def test_one_stuck_mod_does_not_block_the_others(self):
        world = self.collection()
        catalogue, state, _ = world.scan()
        world.publish(300, manifest("mod0", "1.1.0"), "mods/mod0/", asset_id=7001)
        world.publish(300, manifest("mod2", "1.1.0"), "mods/mod2/")
        world.broken["/releases/assets/7001"] = reply({}, 404)
        second, state, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual(listed(second), [(300, "mod0", "1.0.0"), (300, "mod1", "1.0.0"), (300, "mod2", "1.1.0")])
        self.assertEqual((found(report, 300, "mod0")[0][0], report["status"]), ("retained", "degraded"))
        self.assertLess(len(json.dumps(state)), 6000)

    def test_rename_during_a_partial_scan_keeps_unchecked_mods(self):
        world = self.collection(2)
        catalogue, state, _ = world.scan()
        world.repos[300]["meta"].update(full_name="moved/Collection", owner={"id": 71, "login": "moved"})
        second, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1), client=world.client(max_requests=6))
        self.assertEqual([(row["repository"], row["ownerId"], row["id"]) for row in second["mods"]],
                         [("moved/Collection", 71, "mod0"), ("moved/Collection", 71, "mod1")])
        self.assertEqual(sorted(e["status"] for e in report["entries"] if e["mod"]), ["accepted", "retained"])

    def test_incomplete_release_records_and_cut_off_downloads_are_not_verdicts(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        good = world.repos[101]["releases"][0]
        for broken in ([{}], [dict(good, assets=None)], [dict(good, draft=None)], [dict(good, id="201")],
                       [dict(good, assets=[{"name": "orchard-1.0.0.zip"}])],
                       [dict(good, assets=[{"id": 301, "name": "orchard-1.0.0.zip", "size": 100}])],
                       [dict(good, assets=[{"id": 301, "name": "orchard-1.0.0.zip", "state": "uploaded"}])], [7]):
            world.broken = {"/Orchard/releases?": reply(broken)}
            kept, _, report = world.scan(catalogue, None, now=NOW + timedelta(hours=1))
            with self.subTest(broken=str(broken)[:40]):
                self.assertEqual((listed(kept), report["status"]), (listed(catalogue), "degraded"))
                self.assertEqual(found(report, 101, "orchard")[0][0], "retained")
        # A new ZIP that arrives cut off is tried again next run instead of being remembered as broken.
        world.broken = {}
        data = world.publish(101, manifest(version="1.1.0"), asset_id=7001)
        world.broken["release-assets.githubusercontent.com/a/7001"] = [reply(data[:-9])]
        second, state, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual((listed(second)[0], found(report, 101, "orchard")[0][0]), ((101, "orchard", "1.0.0"), "retained"))
        self.assertEqual(listed(world.scan(second, state, now=NOW + timedelta(hours=2))[0])[0], (101, "orchard", "1.1.0"))
        # The real transport refuses a body shorter than its Content-Length.
        class Short:
            status, headers = 200, {"Content-Length": "100"}
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, size, sent=[b"x" * 40]): return sent.pop() if sent else b""
        with mock.patch.object(github._OPENER, "open", return_value=Short()), self.assertRaises(github.http.client.IncompleteRead):
            github.transport("https://api.github.com/x", {}, 1000)

    def test_more_archive_tricks(self):
        meta = mods.listing_meta(manifest(), "orchard", "1.0.0")
        text = json.dumps(manifest()).encode()
        check = lambda data: mods.inspect_package(data, "orchard", "1.0.0", meta, "script", False, "orchard.dll")
        short = bytearray(zipped({"mod.json": text, "Main.cs": b"", "extra.cs": b""}))
        short[-14:-12] = short[-12:-10] = (2).to_bytes(2, "little")  # three entries, the end record says two
        forced = io.BytesIO()
        with zipfile.ZipFile(forced, "w") as archive:
            archive.writestr("mod.json", text)
            with archive.open("Main.cs", "w", force_zip64=True) as stream:
                stream.write(b"")
        slashed = zipped({"mod.json": text, "Main.cs": b"", "dir_x.cs": b""}).replace(b"dir_x.cs", b"dir\\x.cs")
        for name, data in (("entries it declares", bytes(short)), ("ZIP64", forced.getvalue()), ("unsafe path", slashed),
                           ("client-side payload", zipped({"mod.json": text, "Main.cs": b"", "client/": b""})),
                           ("share one name", zipped({"mod.json": text, "Main.cs": b"", "data": b"", "data/a.txt": b""}))):
            with self.subTest(name=name), self.assertRaisesRegex(mods.Reject, name):
                check(data)
        index = json.dumps({"version": 1, "mods": [], "Mods": [dict(manifest(), path="mods/orchard")]})
        with self.assertRaisesRegex(mods.Reject, "exactly like that"):
            mods.check_index(index, "orchard", "1.0.0", meta)
        long_name = "x" * 5000 + ".dll"
        with self.assertRaises(mods.Reject) as caught:
            mods.inspect_package(zipped({"mod.json": json.dumps(manifest(assembly=long_name)).encode()}), "orchard", "1.0.0",
                                 meta, "project", False, long_name)
        self.assertLess(len(str(caught.exception)), 400)

    def test_state_must_agree_with_the_catalogue_row(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        world.publish(101, manifest(version="1.1.0"))
        newer, newer_state, _ = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        state["repos"]["101"]["keys"] = newer_state["repos"]["101"]["keys"]  # a key that is not this row's release
        again, _, _ = world.scan(catalogue, state, now=NOW + timedelta(hours=2))
        self.assertEqual(again["mods"][0], newer["mods"][0])

    def test_exclusions_are_one_status_and_not_a_loss(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        rules = policy(*[{"assetId": asset, "reason": "withdrawn"} for asset in (301, 302, 303)])
        emptied, _, report = world.scan(catalogue, state, rules, now=NOW + timedelta(hours=1))
        self.assertEqual(emptied["mods"], [])
        self.assertEqual(sorted(e["status"] for e in report["entries"] if e["mod"]), ["excluded"] * 3)

    def test_failed_dry_run_and_relative_local_check(self):
        cli = CommandTests.run_cli
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder, "out")
            self.assertNotEqual(cli(self, example_world(), "run", "--out", str(out), "--dry-run")[0], 0)
            self.assertEqual([p.name for p in out.iterdir()], ["dry-run-last-failure.md"])
            mod = Path(folder, "repo", "mods", "orchard")
            (mod / "Server").mkdir(parents=True)
            (mod / "Server" / "Orchard.cs").write_text("// script", "utf-8")
            (mod / "mod.json").write_bytes((EXAMPLES / "collection/mods/orchard/mod.json").read_bytes())
            (mod.parent.parent / "mods.json").write_text('{"version": 1, "mods": []}', "utf-8")
            with contextlib.chdir(mod):
                self.assertIn("exactly once", cli(self, World(), "check", "--local", ".")[1])
            (mod / "mod.json").write_bytes(b" " * (mods.MAX_MANIFEST + 1))
            self.assertIn("larger than 128 KiB", cli(self, World(), "check", "--local", str(mod))[1])

    def test_unlisted_or_stuck_repositories_cannot_crowd_out_listings(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        # Two big junk collections swap the topic every run, so each always looks brand new.
        for junk in (901, 902):
            world.repo(junk, junk, f"junk{junk}/Pile")
            for number in range(15):
                world.publish(junk, manifest(f"junk{number:02d}"), f"mods/junk{number:02d}/")
            for name in [n for n in world.repos[junk]["files"] if n.startswith("refs/tags/")]:
                world.repos[junk]["files"][name] = {}
        for day in range(1, 11):
            world.repos[901]["meta"]["topics"] = [TOPIC] if day % 2 else []
            world.repos[902]["meta"]["topics"] = [] if day % 2 else [TOPIC]
            client = world.client(max_requests=24)
            catalogue, state, report = world.scan(catalogue, state, now=NOW + timedelta(days=day), client=client)
            self.assertEqual([e["status"] for e in report["entries"] if e["repositoryId"] in (101, 102)], ["accepted"] * 3, day)
        # A listed repository that can never finish within the budget still gives up its place at the front.
        world = example_world()
        catalogue, state, _ = world.scan()
        world.repos[101]["releases"] += [{"id": 10000 + n, "tag_name": f"other-v{n}.0.0", "draft": False,
                                           "prerelease": False, "assets": []} for n in range(700)]
        fresh = 0
        for day in range(1, 11):
            catalogue, state, report = world.scan(catalogue, state, now=NOW + timedelta(days=day),
                                                  client=world.client(max_requests=12))
            fresh += found(report, 102, "winter")[0][0] == "accepted"
            self.assertIn((102, "winter", "1.0.0"), listed(catalogue), day)
        self.assertGreaterEqual(fresh, 4)

    def test_a_dll_that_understates_its_size_is_not_inflated(self):
        import tracemalloc
        import zlib
        text = json.dumps(manifest()).encode()
        meta = mods.listing_meta(manifest(), "orchard", "1.0.0")
        dll = zipfile.ZipInfo("orchard.dll", (2026, 1, 1, 0, 0, 0))
        dll.compress_type = zipfile.ZIP_DEFLATED
        data = bytearray(zipped({"mod.json": text, dll: managed_dll() + b"\0" * (32 << 20)}))
        at = data.rfind(b"PK\x01\x02")  # the DLL's directory entry: declare only the 1024-byte header
        struct.pack_into("<L", data, at + 16, zlib.crc32(managed_dll()))
        struct.pack_into("<L", data, at + 24, 1024)
        lfh = data.rfind(b"PK\x03\x04")
        struct.pack_into("<L", data, lfh + 14, zlib.crc32(managed_dll()))
        struct.pack_into("<L", data, lfh + 22, 1024)
        data = bytes(data)
        self.assertLess(len(data), 1 << 20)
        tracemalloc.start()
        with self.assertRaisesRegex(mods.Reject, "larger than declared"):
            mods.inspect_package(data, "orchard", "1.0.0", meta, "project", False, "orchard.dll")
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertLess(peak, 4 << 20)

    def test_new_mods_wait_behind_listed_ones_in_a_collection(self):
        world = self.collection()
        catalogue, state, _ = world.scan()
        for number in range(3, 6):
            world.publish(300, manifest(f"mod{number}"), f"mods/mod{number}/")
        _, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1), client=world.client(max_requests=9))
        self.assertEqual([e["status"] for e in report["entries"] if e["mod"] in ("mod0", "mod1", "mod2")], ["accepted"] * 3)


class HardeningTests(unittest.TestCase):
    """Regressions for archive, PE, manifest, HTTP, state-machine and CLI review findings."""

    def test_deep_and_long_zip_paths_are_rejected_bounded(self):
        text = json.dumps(manifest()).encode()
        meta = mods.listing_meta(manifest(), "orchard", "1.0.0")
        check = lambda data: mods.inspect_package(data, "orchard", "1.0.0", meta, "script", False, "orchard.dll")
        deep = "a/" * 2000 + "x.cs"
        over_depth = "a/" * 33 + "x.cs"
        long_path = "d/" + "x" * 240 + ".cs"
        check(zipped({"mod.json": text, "Main.cs": b"", "a/" * 32 + "x.cs": b""}))  # 32 enclosing folders passes
        for name in (deep, over_depth, long_path):
            with self.subTest(length=len(name)), self.assertRaisesRegex(mods.Reject, "unsafe path"):
                check(zipped({"mod.json": text, "Main.cs": b"", name: b""}))

    def test_zip64_extra_field_with_low_extract_version_never_aborts_scan(self):
        world = example_world()
        world.repo(109, 59, "craft/Zip64")
        text = json.dumps(manifest("zip64")).encode()
        raw = bytearray(zipped({"mod.json": text, "Main.cs": b"// ok"}))
        cd = raw.find(b"PK\x01\x02")
        fname_len, extra_len = struct.unpack_from("<HH", raw, cd + 28)
        struct.pack_into("<H", raw, cd + 30, extra_len + 12)
        struct.pack_into("<L", raw, cd + 42, 0xFFFFFFFF)
        pos = cd + 46 + fname_len + extra_len
        raw[pos:pos] = struct.pack("<HHQ", 1, 8, (1 << 64) - 1)
        eocd = raw.rfind(b"PK\x05\x06")
        struct.pack_into("<L", raw, eocd + 12, struct.unpack_from("<L", raw, eocd + 12)[0] + 12)
        world.publish(109, manifest("zip64"), package=bytes(raw))
        catalogue, _, report = world.scan()
        self.assertEqual(listed(catalogue), [(101, "orchard", "1.0.0"), (102, "orchard", "1.0.0"), (102, "winter", "1.0.0")])
        self.assertIn("ZIP64", found(report, 109, "zip64")[0][1])
        # A fake EOCD signature inside a trailing ZIP comment is rejected BEFORE ZipFile() is ever opened.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("mod.json", text)
            archive.writestr("Main.cs", b"// ok")
            archive.comment = b"PK\x05\x06" + b"\0" * 18 + b"trailing"
        meta = mods.listing_meta(manifest("zip64"), "zip64", "1.0.0")
        with mock.patch.object(mods.zipfile, "ZipFile", side_effect=AssertionError("ZipFile must not run")), \
                self.assertRaisesRegex(mods.Reject, "ambiguous end record"):
            mods.inspect_package(buf.getvalue(), "zip64", "1.0.0", meta, "script", False, "zip64.dll")

    def test_all_entries_are_verified_for_bombs_corruption_and_header_agreement(self):
        import tracemalloc
        text = json.dumps(manifest()).encode()
        meta = mods.listing_meta(manifest(), "orchard", "1.0.0")
        check = lambda data: mods.inspect_package(data, "orchard", "1.0.0", meta, "script", False, "orchard.dll")
        # Genuine data-descriptor ZIP (written to a non-seekable stream so bit 3 is actually set) must pass.
        class NonSeekable(io.RawIOBase):
            def __init__(self): self.buf = bytearray()
            def writable(self): return True
            def seekable(self): return False
            def write(self, b): self.buf.extend(b); return len(b)
        sink = NonSeekable()
        with zipfile.ZipFile(sink, "w", zipfile.ZIP_DEFLATED) as archive:
            with archive.open("mod.json", "w") as out:
                out.write(text)
            with archive.open("Main.cs", "w") as out:
                out.write(b"// streamed")
        streamed_bytes = bytes(sink.buf)
        with zipfile.ZipFile(io.BytesIO(streamed_bytes)) as zf:
            self.assertTrue(all(info.flag_bits & 0x08 for info in zf.infolist()))
        check(streamed_bytes)
        # Non-DLL 70 MiB understated bomb is rejected immediately with bounded memory.
        big = zipfile.ZipInfo("data.bin", (2026, 1, 1, 0, 0, 0))
        big.compress_type = zipfile.ZIP_DEFLATED
        bomb = bytearray(zipped({"mod.json": text, "Main.cs": b"// ok", big: b"\0" * (70 << 20)}))
        cd_at, lfh_at = bomb.rfind(b"PK\x01\x02"), bomb.rfind(b"PK\x03\x04")
        struct.pack_into("<L", bomb, cd_at + 24, 1)
        struct.pack_into("<L", bomb, lfh_at + 22, 1)
        tracemalloc.start()
        with self.assertRaisesRegex(mods.Reject, "larger than declared"):
            check(bytes(bomb))
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertLess(peak, 4 << 20)
        # Corrupted script entry (damaged CRC) is rejected.
        corrupt = bytearray(zipped({"mod.json": text, "Main.cs": b"// valid script"}))
        cd_at, lfh_at = corrupt.rfind(b"PK\x01\x02"), corrupt.rfind(b"PK\x03\x04")
        corrupt[cd_at + 16] ^= 0xFF
        corrupt[lfh_at + 14] ^= 0xFF
        with self.assertRaisesRegex(mods.Reject, "corrupted"):
            check(bytes(corrupt))
        # Mismatched LFH/CD file name and mismatched descriptor flag are rejected.
        mismatch = bytearray(zipped({"mod.json": text, "Main.cs": b"// ok"}))
        lfh_at = mismatch.rfind(b"PK\x03\x04")
        mismatch[lfh_at + 30:lfh_at + 37] = b"Fake.cs"
        with self.assertRaisesRegex(mods.Reject, "mismatched header"):
            check(bytes(mismatch))
        flag_diff = bytearray(zipped({"mod.json": text, "Main.cs": b"// ok"}))
        cd_at = flag_diff.rfind(b"PK\x01\x02")
        flag_diff[cd_at + 8] |= 0x08  # CD claims data descriptor, LFH does not
        with self.assertRaisesRegex(mods.Reject, "mismatched header"):
            check(bytes(flag_diff))
        # Overlapping entry headers are rejected.
        overlap = bytearray(zipped({"mod.json": text, "Main.cs": b"// ok"}))
        cd_at = overlap.rfind(b"PK\x01\x02")
        struct.pack_into("<L", overlap, cd_at + 42, 0)  # second entry points at first entry's offset
        with self.assertRaisesRegex(mods.Reject, "overlaps"):
            check(bytes(overlap))

    def test_windows_unsafe_paths_and_nonregular_modes_are_rejected(self):
        text = json.dumps(manifest()).encode()
        meta = mods.listing_meta(manifest(), "orchard", "1.0.0")
        check = lambda data: mods.inspect_package(data, "orchard", "1.0.0", meta, "script", False, "orchard.dll")
        for bad_name in ("nul.cs", "sub/CON.txt", "aux", "COM1.json", "bad<x>.cs", "bad?x.cs", "bad*x.cs"):
            with self.subTest(bad_name=bad_name), self.assertRaisesRegex(mods.Reject, "unsafe path"):
                check(zipped({"mod.json": text, "Main.cs": b"", bad_name: b""}))
        for bad_asm in ("con.dll", "a?b.dll", "a|b.dll"):
            with self.subTest(bad_asm=bad_asm), self.assertRaisesRegex(mods.Reject, "assembly"):
                mods.assembly_of({"assembly": bad_asm}, "orchard")
        fifo = zipfile.ZipInfo("pipe.txt", (2026, 1, 1, 0, 0, 0))
        fifo.external_attr = 0o010644 << 16
        with self.assertRaisesRegex(mods.Reject, "links are not accepted"):
            check(zipped({"mod.json": text, "Main.cs": b"", fifo: b""}))

    def test_managed_dll_structural_checks(self):
        self.assertTrue(mods._managed(managed_dll(pe32=True)))
        self.assertTrue(mods._managed(managed_dll(pe32=False)))
        for label, bad in (
            ("not_dll", managed_dll(chars=0)),
            ("export_table", managed_dll(export_dir=(0x2000, 40))),
            ("native_entry", managed_dll(flags=0x11)),
            ("short_clr", managed_dll(clr_size=16)),
            ("short_meta", managed_dll(meta_size=4)),
            ("zero_streams", managed_dll(streams=0)),
            ("truncated_stream_hdr", managed_dll(meta_size=24)),
            ("stream_overlaps_hdr", managed_dll(meta_size=36, stream_offset=0)),
            ("stream_oob", managed_dll(stream_size=100)),
            ("no_tables_stream", managed_dll(stream_name=b"#Strings")),
            ("short_optional", managed_dll(optional_size=128)),
        ):
            with self.subTest(label=label):
                self.assertFalse(mods._managed(bad))

    def test_manifest_flags_leading_zeros_and_index_case_duplicates(self):
        self.assertEqual(mods.listing_meta(manifest(enabled=False, preload=True), "orchard", "1.0.0")["id"], "orchard")
        for bad in (manifest(enabled="false"), manifest(preload=1), manifest(Enabled=True)):
            with self.subTest(bad=bad), self.assertRaises(mods.Reject):
                mods.listing_meta(bad, "orchard", "1.0.0")
        with self.assertRaisesRegex(mods.Reject, "leading zeros"):
            mods.listing_meta(manifest(version="1.02.0"), "orchard", "1.02.0")
        meta = mods.listing_meta(manifest(), "orchard", "1.0.0")
        dup_case = json.dumps({"version": 1, "mods": [dict(manifest(), path="mods/orchard"),
                                                      {"ID": "orchard", "path": "mods/orchard", "version": "1.0.0"}]})
        with self.assertRaisesRegex(mods.Reject, "exactly once"):
            mods.check_index(dup_case, "orchard", "1.0.0", meta)
        wrong_case = json.dumps({"version": 1, "mods": [dict(manifest(mod_id="Orchard"), path="mods/orchard")]})
        with self.assertRaisesRegex(mods.Reject, "disagrees with mod.json on id"):
            mods.check_index(wrong_case, "orchard", "1.0.0", meta)

    def test_http_deadline_redirects_429_and_error_responses(self):
        import urllib.error
        # Malformed redirect URLs / ports become Unavailable instead of leaking ValueError.
        world = World()
        client = world.client()
        for bad_loc in ("https://api.github.com:notaport/x", "https://[bad/x"):
            world.broken["/bad-redir"] = reply(b"", 302, location=bad_loc)
            with self.subTest(bad_loc=bad_loc), self.assertRaisesRegex(github.Unavailable, "unexpected redirect"):
                client.get("/bad-redir")
        # Headerless HTTP 429 is treated as throttling (not misreported as HTTP 403).
        world = World()
        world.broken["/throttled"] = [reply(b"slow down", 429), reply({"ok": 1})]
        self.assertEqual(world.client().json("/throttled"), {"ok": 1})
        self.assertEqual(world.sleeps, [60])
        # transport() returns HTTPError status cleanly (e.g. 404 -> NotFound, not retried OSError).
        err = urllib.error.HTTPError("https://api.github.com/missing", 404, "Not Found", {}, io.BytesIO(b"nope"))
        with mock.patch.object(github._OPENER, "open", side_effect=err):
            status, _, body = github.transport("https://api.github.com/missing", {}, 1000)
        self.assertEqual((status, body), (404, b"nope"))
        # transport() enforces the monotonic deadline across slow streaming reads and adjusts socket timeout.
        timeouts = []
        class FakeSock:
            def settimeout(self, value): timeouts.append(value)
        class SlowResponse:
            status, headers = 200, {}
            fp = type("FP", (), {"raw": type("Raw", (), {"_sock": FakeSock()})()})()
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read1(self, n): return b"x"
        ticks = iter([100.0, 100.5, 106.0])
        with mock.patch.object(github._OPENER, "open", return_value=SlowResponse()), \
                mock.patch.object(github.time, "monotonic", side_effect=lambda: next(ticks)), \
                self.assertRaises(TimeoutError):
            github.transport("https://api.github.com/slow", {}, 1000, timeout=30, deadline=5)
        self.assertEqual(timeouts, [4.5])
        # Four consecutive 429s stop the client instead of immediately hammering GitHub on the next request.
        world = World()
        world.broken["/still-limited"] = reply(b"slow down", 429, **{"retry-after": "10"})
        limited_client = world.client()
        with self.assertRaisesRegex(github.Unavailable, "rate limit"):
            limited_client.get("/still-limited")
        self.assertEqual(world.sleeps, [10, 10, 10])
        before_calls = len(world.calls)
        with self.assertRaisesRegex(github.Unavailable, "rate limit"):
            limited_client.get("/next")
        self.assertEqual(len(world.calls), before_calls)
        # Real http.client.HTTPResponse over a local socket pair closes its OS descriptor on the final
        # Content-Length byte once the caller releases its socket reference (matching urllib).
        import http.client
        import socket
        client_sock, server_sock = socket.socketpair()
        try:
            server_sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nabc")
            server_sock.shutdown(socket.SHUT_WR)
            resp = http.client.HTTPResponse(client_sock)
            resp.begin()
            client_sock.close()  # resp's makefile() now owns the last reference to the descriptor
            with mock.patch.object(github._OPENER, "open", return_value=resp):
                status, _, body = github.transport("https://api.github.com/ok", {}, 1000)
            self.assertEqual((status, body), (200, b"abc"))
        finally:
            client_sock.close()
            server_sock.close()
        # A transport-level ValueError from urllib parsing a malformed Location header becomes Unavailable.
        world = World()
        world.broken["/bad-url"] = ValueError("Invalid IPv6 URL")
        with self.assertRaisesRegex(github.Unavailable, "unexpected redirect"):
            world.client().get("/bad-url")

    def test_layout_switch_during_partial_scan_never_forges_layout(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        # Repo 101 was single ("orchard"); it switches to a collection adding "winter", and "orchard" hits an outage.
        files = world.repos[101]["files"][""]
        del files["mod.json"]
        world.publish(101, manifest("winter"), "mods/winter/", release_id=250, asset_id=350)
        rows = json.loads(files["mods.json"])["mods"] + [dict(manifest("orchard"), path="mods/orchard")]
        files["mods.json"] = json.dumps({"version": 1, "mods": rows}).encode()
        world.broken["/Orchard/git/ref/tags/orchard-v1.0.0"] = reply({}, 503)
        second, _, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        # Winter is freshly listed as collection; unverified orchard must NOT be forged into collection layout.
        rows_101 = [row for row in second["mods"] if row["repositoryId"] == 101]
        self.assertEqual([(r["id"], r["layout"]) for r in rows_101], [("winter", "collection")])
        self.assertIn("conflicts", found(report, 101, "orchard")[0][1])

    def test_drop_guard_writes_diagnostic_report_on_failure(self):
        world = example_world()
        with tempfile.TemporaryDirectory() as folder:
            live = Path(folder, "live")
            cli = CommandTests.run_cli
            self.assertEqual(cli(self, world, "run", "--out", str(live), "--bootstrap")[0], 0)
            for repo in world.repos.values():
                repo["meta"]["topics"] = []
            code, text = cli(self, world, "run", "--out", str(live), "--previous", str(live))
            self.assertNotEqual(code, 0)
            self.assertIn("would disappear", text)
            failure_md = (live / "last-failure.md").read_text("utf-8")
            self.assertIn("## Changes since the previous snapshot", failure_md)
            self.assertIn("opted-out", failure_md)
            failure_json = json.loads((live / "last-failure.json").read_text("utf-8"))
            self.assertEqual(len(failure_json["changes"]), 3)

    def test_rules_version_bump_revalidates_cached_verdicts_and_releases_deduplicate(self):
        world = example_world()
        catalogue, state, _ = world.scan()
        self.assertEqual(world.downloads(), 3)
        with mock.patch.object(discover, "RULES_VERSION", discover.RULES_VERSION + 1):
            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                (folder / "catalogue.json").write_text(discover.dump(catalogue), "utf-8", newline="\n")
                (folder / "state.json").write_text(discover.dump(state), "utf-8", newline="\n")
                _, loaded_state = discover.load_previous(folder)
                self.assertIsNone(loaded_state)
        # Duplicate release IDs across pages do not consume MAX_TRIES or double-download a bad ZIP.
        world = World()
        world.repo(101, 51, "sample-author/Orchard")
        world.publish(101, manifest(version="1.0.0"), release_id=201, asset_id=301)
        world.publish(101, manifest(version="1.1.0"), release_id=202, asset_id=302, package={"wrong.txt": b""})
        bad_release = world.repos[101]["releases"][0]
        world.repos[101]["releases"].insert(0, dict(bad_release))  # duplicate across pagination shift
        world.repos[101]["releases"].insert(0, dict(bad_release))
        catalogue, _, _ = world.scan()
        self.assertEqual(listed(catalogue), [(101, "orchard", "1.0.0")])
        self.assertEqual(world.downloads(), 2)  # bad 1.1.0 downloaded once + good 1.0.0 once

    def test_cell_truncates_before_escaping_and_large_folder_listing_rejects(self):
        escaped = discover.cell("a" * 199 + "|")
        self.assertTrue(escaped.endswith(r"\|"))
        self.assertFalse(escaped.endswith("\\") and not escaped.endswith("\\\\"))
        world = example_world()
        world.broken["/Orchard/contents?"] = reply([{"name": f"f{i}.cs", "type": "file"} for i in range(1000)])
        _, _, report = world.scan()
        self.assertIn("too many files", found(report, 101, "orchard")[0][1])

    def test_author_check_large_collection_and_local_case_checks(self):
        cli = CommandTests.run_cli
        world = World()
        world.repo(300, 70, "big/Collection")
        for number in range(28):
            world.publish(300, manifest(f"mod{number:02d}"), f"mods/mod{number:02d}/")
        # Default authenticated check succeeds past 200 requests (28 mods need >220 requests).
        with mock.patch.dict(discover.os.environ, {"GITHUB_TOKEN": "tok"}):
            code, text = cli(self, world, "check", "big/Collection")
        self.assertEqual(code, 0, text)
        self.assertIn("qualifies for discovery", text)
        # Tight explicit --max-requests prints partial results and explains the budget limit.
        code, text = cli(self, world, "check", "big/Collection", "--max-requests", "25")
        self.assertNotEqual(code, 0)
        self.assertIn("[ok] mod00", text)
        self.assertIn("--max-requests", text)
        # check --local enforces exact-case mods/ and mods.json for collections, without rejecting
        # standalone single-mod repos checked out under a directory named Mods/.
        with tempfile.TemporaryDirectory() as folder:
            standalone = Path(folder, "Mods", "orchard")
            (standalone / "Server").mkdir(parents=True)
            (standalone / ".git").mkdir()
            (standalone / "Server" / "Orchard.cs").write_text("// script", "utf-8")
            (standalone / "mod.json").write_bytes((EXAMPLES / "single/mod.json").read_bytes())
            self.assertEqual(cli(self, World(), "check", "--local", str(standalone))[0], 0)
            root = Path(folder, "repo")
            (root / ".git").mkdir(parents=True)
            mod = root / "mods" / "orchard"
            (mod / "Server").mkdir(parents=True)
            (mod / "Server" / "Orchard.cs").write_text("// script", "utf-8")
            (mod / "mod.json").write_bytes((EXAMPLES / "collection/mods/orchard/mod.json").read_bytes())
            self.assertIn("root needs mods.json", cli(self, World(), "check", "--local", str(mod))[1])
            (root / "Mods.json").write_bytes((EXAMPLES / "collection/mods.json").read_bytes())
            self.assertIn("exactly mods.json", cli(self, World(), "check", "--local", str(mod))[1])
            (root / "Mods.json").rename(root / "mods.json")
            (root / "mod.json").write_text("{}", "utf-8")
            self.assertIn("both mod.json and mods.json", cli(self, World(), "check", "--local", str(mod))[1])
            (root / "mod.json").unlink()
            (root / "mods").rename(root / "mods-tmp")
            (root / "mods-tmp").rename(root / "Mods")
            self.assertIn("exactly mods", cli(self, World(), "check", "--local", str(root / "Mods" / "orchard"))[1])

            # Local LECE author check validates both mod.json alone and --zip.
            lece_dir = Path(folder, "lece-mod")
            (lece_dir / "Server").mkdir(parents=True)
            (lece_dir / "Server" / "Main.cs").write_text("// script", "utf-8")
            nc = {"required": True, "sdkVersionRange": ">=1.6.0 <2.0.0", "supportedBuilds": ["3.29.3d"],
                  "assembly": "orchard.Client.dll"}
            lece_manifest = manifest(version="2.0.0", nativeClient=nc)
            (lece_dir / "mod.json").write_text(json.dumps(lece_manifest), "utf-8")
            lece_zip = Path(folder, "orchard-2.0.0.zip")
            lece_zip.write_bytes(zipped({"mod.json": json.dumps(lece_manifest).encode(), "Main.cs": b"// script",
                                         "orchard.Client.dll": managed_dll()}))
            code, out = cli(self, World(), "check", "--local", str(lece_dir), "--zip", str(lece_zip))
            self.assertEqual(code, 0, out)
            self.assertIn("orchard-2.0.0.zip is valid", out)
            for bad_nc in ({**nc, "sdkVersionRange": "latest"}, {**nc, "payloadDir": "a/b"},
                           {**nc, "bundleFile": "../x.bin"}, {**nc, "assembly": "con.Client.dll"}):
                (lece_dir / "mod.json").write_text(json.dumps(manifest(version="2.0.0", nativeClient=bad_nc)), "utf-8")
                self.assertNotEqual(cli(self, World(), "check", "--local", str(lece_dir))[0], 0)

            # Local collection LECE check compares full patch/sprite/alias declarations in mods.json.
            col_root = Path(folder, "lece-col")
            (col_root / ".git").mkdir(parents=True)
            col_mod = col_root / "mods" / "orchard"
            (col_mod / "Server").mkdir(parents=True)
            (col_mod / "Server" / "Main.cs").write_text("// script", "utf-8")
            full_nc = {**nc, "spritePatches": [{"name": "Icon", "texture": "Art/Icon.dds", "x1": 0, "y1": 0, "x2": 8, "y2": 8}],
                       "actionAliases": [{"newActionId": "Pr3Arrow", "baseActionId": "BurningArrow", "mode": "Both"}]}
            col_manifest = manifest(version="2.0.0", nativeClient=full_nc)
            (col_mod / "mod.json").write_text(json.dumps(col_manifest), "utf-8")
            base_row = {**col_manifest, "path": "mods/orchard", "type": "script", "settings": False}
            (col_root / "mods.json").write_text(json.dumps({"version": 1, "mods": [base_row]}), "utf-8")
            code, out = cli(self, World(), "check", "--local", str(col_mod))
            self.assertEqual(code, 0, out)
            self.assertIn("agrees with its mod.json", out)
            for field, bad_val in (
                ("spritePatches", [{"name": "Other", "texture": "Art/Other.dds"}]),
                ("actionAliases", [{"newActionId": "Other", "baseActionId": "BurningArrow"}]),
            ):
                bad_row = {**base_row, "nativeClient": {**full_nc, field: bad_val}}
                (col_root / "mods.json").write_text(json.dumps({"version": 1, "mods": [bad_row]}), "utf-8")
                code, out = cli(self, World(), "check", "--local", str(col_mod))
                self.assertNotEqual(code, 0)
                self.assertIn(field, out)

    def test_optional_release_metadata_refreshes_on_cached_releases_and_sanitizes_notes(self):
        world = World()
        world.repo(101, 51, "sample-author/Orchard")
        raw_body = "  Line 1\r\nLine 2\rLine 3\x00\x0b\x1f\x7f\x85\ud800\t" + ("x" * 4200) + "  "
        data = world.publish(
            101, manifest(), release_id=201, asset_id=301,
            published_at="2026-12-10T12:30:45.999+02:00",
            download_count=25,
            body=raw_body,
        )
        world.repo(102, 52, "other-author/Minimal")
        minimal_data = world.publish(
            102, manifest("minimal"), release_id=202, asset_id=302,
            published_at="2026-12-10T10:00:00",  # naive timestamp omitted safely
            download_count=-5,                   # negative count omitted safely
            body="   \r\n\x00  ",                # empty after sanitizing omitted safely
        )
        world.repo(103, 53, "third-author/Emoji")
        emoji_data = world.publish(
            103, manifest("emoji"), release_id=203, asset_id=303,
            published_at="2026-12-10T12:30:45+00:60",  # malformed offset omitted safely
            download_count=True,                       # bool is not an int count
            body="\U0001F34E" * 4094 + "   tail",
        )

        catalogue, state, report = world.scan()
        self.assertEqual(report["status"], "ok")
        self.assertEqual(world.downloads(), 3)
        by_repo = {row["repositoryId"]: row for row in catalogue["mods"]}

        orchard = by_repo[101]
        self.assertEqual(orchard["publishedUtc"], "2026-12-10T10:30:45Z")
        self.assertEqual(orchard["zipBytes"], len(data))
        self.assertEqual(orchard["downloadCount"], 25)
        self.assertEqual(len(orchard["notes"]), 4096)
        self.assertTrue(orchard["notes"].startswith("Line 1\nLine 2\nLine 3\t"))
        for bad in ("\x00", "\x0b", "\x1f", "\x7f", "\x85", "\ud800", "\r"):
            self.assertNotIn(bad, orchard["notes"])

        minimal = by_repo[102]
        self.assertEqual(minimal["zipBytes"], len(minimal_data))
        for absent in ("publishedUtc", "downloadCount", "notes"):
            self.assertNotIn(absent, minimal)

        emoji = by_repo[103]
        self.assertEqual(emoji["zipBytes"], len(emoji_data))
        self.assertNotIn("publishedUtc", emoji)
        self.assertNotIn("downloadCount", emoji)
        self.assertEqual(emoji["notes"], "\U0001F34E" * 4094)

        # Malformed separators, invalid offsets, and out-of-range UTC conversions must omit publishedUtc.
        for bad_stamp in (
            "0001-01-01T00:00:00+01:00",
            "9999-12-31T23:59:59-01:00",
            "2026-12-10X12:30:45Z",
            "2026-12-10\x0012:30:45Z",
            "2026-12-10T12:30:45+00:60",
            "2026-12-10T12:30:45+24:00",
            "2026-12-10T10Z",
        ):
            with self.subTest(bad_stamp=bad_stamp):
                self.assertIsNone(discover._utc_stamp(bad_stamp))

        # Updating published_at, download_count, and clearing release body refreshes cached rows with zero ZIP re-downloads.
        rel = world.repos[101]["releases"][0]
        rel["published_at"] = "2026-12-11T00:00:00+01:00"
        rel["assets"][0]["download_count"] = 99
        rel["body"] = ""
        second, state2, report2 = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual(report2["status"], "ok")
        self.assertEqual(world.downloads(), 3)
        orchard2 = next(r for r in second["mods"] if r["repositoryId"] == 101)
        self.assertEqual(orchard2["publishedUtc"], "2026-12-10T23:00:00Z")
        self.assertEqual(orchard2["downloadCount"], 99)
        self.assertNotIn("notes", orchard2)
        self.assertEqual(orchard2["zipBytes"], len(data))

        # Offline restore preserves optional metadata from previous snapshots and accepts older snapshots without it.
        restored, _, _ = world.scan(second, state2, offline=True, now=NOW + timedelta(hours=2))
        self.assertEqual(restored["mods"], second["mods"])
        legacy_prev = json.loads(json.dumps(second))
        for row in legacy_prev["mods"]:
            for key in discover.OPTIONAL:
                row.pop(key, None)
        legacy_restored, _, _ = world.scan(legacy_prev, None, offline=True, now=NOW + timedelta(hours=2))
        self.assertEqual(legacy_restored["mods"], legacy_prev["mods"])

        # Online scan from a pre-PR snapshot paired with a valid state.json populates optional fields with zero re-downloads.
        with tempfile.TemporaryDirectory() as tmp:
            prev_dir = Path(tmp)
            legacy_text = discover.dump(legacy_prev)
            legacy_state = json.loads(json.dumps(state2))
            legacy_state["catalogueSha256"] = hashlib.sha256(legacy_text.encode()).hexdigest()
            (prev_dir / "catalogue.json").write_text(legacy_text, "utf-8", newline="\n")
            (prev_dir / "state.json").write_text(discover.dump(legacy_state), "utf-8", newline="\n")
            loaded_prev, loaded_state = discover.load_previous(prev_dir)
            self.assertIsNotNone(loaded_state)
            upgraded, _, upgrade_report = world.scan(loaded_prev, loaded_state, now=NOW + timedelta(hours=3))
            self.assertEqual(upgrade_report["status"], "ok")
            self.assertEqual(world.downloads(), 3)
            self.assertEqual(upgraded["mods"], second["mods"])

    def test_release_cap_gate_bools_and_crlf_byte_limit(self):
        # 1. Previously listed mods aged past the 1000-release scan cap stay listed via tag lookup.
        world = example_world()
        catalogue, state, _ = world.scan()
        tag_calls = []
        orig_call = World.__call__

        def spy(self_world, url, headers, limit):
            if "/releases/tags/" in url:
                tag_calls.append(url)
            return orig_call(self_world, url, headers, limit)

        # Exactly 1000 releases with both collection mods inside the window: zero tag fallbacks.
        filler = [{"id": 20000 + n, "tag_name": f"other-v{n}.0.0", "draft": False,
                   "prerelease": False, "assets": []} for n in range(998)]
        world.repos[102]["releases"] = filler + world.repos[102]["releases"]
        with mock.patch.object(World, "__call__", spy):
            exact, state, report = world.scan(catalogue, state, now=NOW + timedelta(hours=1))
        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(exact["mods"]), 3)
        self.assertEqual(tag_calls, [])

        # Push orchard 1.0.0 and winter 1.0.0 past #1000 and add an older winter 0.9.0 on page 1.
        extra = [{"id": 30000 + n, "tag_name": f"other-v{998 + n}.0.0", "draft": False,
                  "prerelease": False, "assets": []} for n in range(5)]
        world.repos[102]["releases"] = extra + world.repos[102]["releases"]
        world.publish(102, manifest("winter", version="0.9.0"), "mods/winter/", kind="project")
        before_downloads = world.downloads()
        with mock.patch.object(World, "__call__", spy):
            kept, state, report = world.scan(exact, state, now=NOW + timedelta(hours=2))
        self.assertEqual(report["status"], "ok")
        self.assertEqual(world.downloads(), before_downloads)
        self.assertEqual(sorted(t.rsplit("/", 1)[-1] for t in tag_calls), ["orchard-v1.0.0", "winter-v1.0.0"])
        by_id = {(r["repositoryId"], r["id"]): r["version"] for r in kept["mods"]}
        self.assertEqual(by_id[(102, "orchard")], "1.0.0")
        self.assertEqual(by_id[(102, "winter")], "1.0.0")

        # Deleting a release beyond #1000 returns 404 from the tag lookup and removes it cleanly.
        world.repos[102]["releases"] = [r for r in world.repos[102]["releases"] if r["tag_name"] != "orchard-v1.0.0"]
        after_del, state, report = world.scan(kept, state, now=NOW + timedelta(hours=3))
        self.assertEqual(report["status"], "ok")
        self.assertNotIn((102, "orchard"), {(r["repositoryId"], r["id"]) for r in after_del["mods"]})
        self.assertIn((102, "winter"), {(r["repositoryId"], r["id"]) for r in after_del["mods"]})

        # A transient 503 on the tag lookup degrades and retains winter instead of removing it.
        world.broken["/releases/tags/winter-v1.0.0"] = reply({}, 503)
        degraded, _, report = world.scan(after_del, state, now=NOW + timedelta(hours=4))
        self.assertEqual(report["status"], "degraded")
        self.assertIn((102, "winter"), {(r["repositoryId"], r["id"]) for r in degraded["mods"]})

        # 2. Missing or non-boolean fork/archived/disabled flags fail closed as Unavailable.
        base_meta = dict(example_world().repos[101]["meta"])
        for flag in ("fork", "archived", "disabled"):
            for bad in ({**base_meta, flag: None}, {**base_meta, flag: "false"},
                        {k: v for k, v in base_meta.items() if k != flag}):
                with self.subTest(flag=flag, present=flag in bad, val=bad.get(flag)):
                    with self.assertRaises(github.Unavailable):
                        discover.gate(bad, policy())

        # 3. discover.load_previous() enforces the 10 MiB byte limit without CRLF shrinkage.
        text = discover.dump(catalogue)
        pad_lines = ((10 << 20) - len(text.encode("utf-8"))) // 2 + 10
        crlf_bytes = text.encode("utf-8") + b"\r\n" * pad_lines
        self.assertGreater(len(crlf_bytes), 10 << 20)
        self.assertLessEqual(len(crlf_bytes.replace(b"\r\n", b"\n")), 10 << 20)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "catalogue.json").write_bytes(crlf_bytes)
            with self.assertRaises(discover.RunFailed):
                discover.load_previous(folder)


if __name__ == "__main__":
    unittest.main()
