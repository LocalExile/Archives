"""Offline unit tests for catalogue/build.py using synthetic GitHub fixtures and in-memory ZIPs."""
import hashlib
import io
import json
import unittest
import zipfile

import build
import validate


def make_zip(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            data = content.encode("utf-8") if isinstance(content, str) else content
            zf.writestr(name, data)
    return buf.getvalue()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FakeTransport:
    def __init__(self) -> None:
        self.routes: dict[str, build.HttpResult] = {}

    def add_json(self, url: str, payload, status: int = 200, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.routes[url] = build.HttpResult(status=status, body=body, headers=headers or {})

    def add_bytes(self, url: str, data: bytes, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.routes[url] = build.HttpResult(status=status, body=data, headers=headers or {})

    def __call__(self, url: str, headers: dict[str, str], max_bytes: int) -> build.HttpResult:
        if url in self.routes:
            res = self.routes[url]
            if len(res.body) > max_bytes:
                raise build.RejectListing("exceeds max_bytes")
            return res
        return build.HttpResult(status=404, body=b"not found", headers={})


SEARCH_URL = (
    "https://api.github.com/search/repositories"
    "?q=topic:localexile-mod%20is:public%20archived:false&sort=updated&order=desc&per_page=100&page=1"
)


def repo_obj(repo_id: int, owner_id: int, owner: str, name: str, *, private=False, archived=False) -> dict:
    return {
        "id": repo_id,
        "full_name": f"{owner}/{name}",
        "private": private,
        "archived": archived,
        "disabled": False,
        "default_branch": "main",
        "owner": {"id": owner_id, "login": owner},
    }


def tree_obj(paths: list[str], truncated: bool = False) -> dict:
    return {
        "truncated": truncated,
        "tree": [{"path": p, "type": "blob"} for p in paths],
    }


class CatalogueBuilderTests(unittest.TestCase):
    def test_single_and_collection_repositories_produce_valid_snapshot(self):
        transport = FakeTransport()

        # 1) Single-mod script repository (sample-author/Orchard)
        orchard_manifest = {
            "id": "orchard",
            "name": "Orchard",
            "author": "Example Author",
            "description": "Counts harvested fruit.",
            "version": "1.1.0",
            "kind": "script",
            "depends": ["Game"],
            "leagues": "all",
            "compatibleClientVersions": ["0.8.0-beta"],
        }
        orchard_zip = make_zip({
            "mod.json": json.dumps(orchard_manifest),
            "Orchard.cs": "class Orchard {}",
        })
        orchard_sha = sha256_hex(orchard_zip)

        # 2) Collection repository (sample-team/Winter) with two mods and two versions of winter
        winter_manifest_v2 = {
            "id": "winter",
            "name": "Winter",
            "author": "Team Author",
            "description": "A winter league.",
            "version": "2.0.0",
            "kind": "feature",
            "depends": ["Game"],
            "leagues": "listed",
            "compatibleClientVersions": ["0.8.0-beta"],
        }
        winter_zip_v2 = make_zip({
            "mod.json": json.dumps(winter_manifest_v2),
            "winter.dll": b"MZstub",
            "settings.json": "{}",
        })
        winter_sha_v2 = sha256_hex(winter_zip_v2)

        # Same mod id 'orchard' from a second publisher -> must NOT merge publishers
        team_orchard_manifest = {
            "id": "orchard",
            "name": "Winter Orchard",
            "author": "Team Author",
            "version": "1.0.0",
            "compatibleClientVersions": ["0.8.0-beta"],
        }
        team_orchard_zip = make_zip({
            "mod.json": json.dumps(team_orchard_manifest),
            "Server/Orchard.cs": "class Orchard {}",
        })
        team_orchard_sha = sha256_hex(team_orchard_zip)

        collection_index_winter = {
            "version": 1,
            "mods": [
                {
                    "id": "winter",
                    "version": "2.0.0",
                    "path": "mods/winter",
                    "compatibleClientVersions": ["0.8.0-beta"],
                },
                {
                    "id": "orchard",
                    "version": "1.0.0",
                    "path": "mods/orchard",
                    "compatibleClientVersions": ["0.8.0-beta"],
                },
            ],
        }

        # 3) Official repository & archived repository (both must be excluded)
        transport.add_json(SEARCH_URL, {
            "total_count": 4,
            "incomplete_results": False,
            "items": [
                repo_obj(101, 51, "sample-author", "Orchard"),
                repo_obj(102, 52, "sample-team", "Winter"),
                repo_obj(build.OFFICIAL_REPOSITORY_ID, 349515513, "LocalExile", "LocalExile-Mods"),
                repo_obj(103, 53, "old-author", "OldMod", archived=True),
            ],
        })

        # Single repo routes
        transport.add_json(
            "https://api.github.com/repos/sample-author/Orchard/git/trees/main?recursive=1",
            tree_obj(["mod.json", "Orchard.cs"]),
        )
        transport.add_json(
            "https://api.github.com/repos/sample-author/Orchard/releases?per_page=100&page=1",
            [
                {
                    "id": 299,
                    "tag_name": "orchard-v9.0.0",
                    "draft": True,
                    "prerelease": False,
                    "assets": [],
                },
                {
                    "id": 201,
                    "tag_name": "orchard-v1.1.0",
                    "draft": False,
                    "prerelease": False,
                    "published_at": "2026-12-10T10:00:00Z",
                    "body": "Release notes\r\nLine 2",
                    "assets": [
                        {
                            "id": 301,
                            "name": "orchard-1.1.0.zip",
                            "browser_download_url": "https://github.com/sample-author/Orchard/releases/download/orchard-v1.1.0/orchard-1.1.0.zip",
                            "size": len(orchard_zip),
                            "download_count": 25,
                            "digest": f"sha256:{orchard_sha.upper()}",
                        }
                    ],
                },
            ],
        )
        transport.add_json(
            "https://api.github.com/repos/sample-author/Orchard/git/trees/orchard-v1.1.0?recursive=1",
            tree_obj(["mod.json", "Orchard.cs"]),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/sample-author/Orchard/orchard-v1.1.0/mod.json",
            json.dumps(orchard_manifest).encode("utf-8"),
        )
        transport.add_bytes(
            "https://github.com/sample-author/Orchard/releases/download/orchard-v1.1.0/orchard-1.1.0.zip",
            orchard_zip,
        )

        # Collection repo routes
        transport.add_json(
            "https://api.github.com/repos/sample-team/Winter/git/trees/main?recursive=1",
            tree_obj(["mods.json", "mods/winter/mod.json", "mods/winter/Server/winter.csproj", "mods/winter/settings.json"]),
        )
        transport.add_json(
            "https://api.github.com/repos/sample-team/Winter/releases?per_page=100&page=1",
            [
                {
                    "id": 202,
                    "tag_name": "winter-v1.0.0",
                    "draft": False,
                    "prerelease": False,
                    "assets": [
                        {
                            "id": 302,
                            "name": "winter-1.0.0.zip",
                            "browser_download_url": "https://github.com/sample-team/Winter/releases/download/winter-v1.0.0/winter-1.0.0.zip",
                            "size": 100,
                            "digest": "sha256:" + "0" * 64,
                        }
                    ],
                },
                {
                    "id": 203,
                    "tag_name": "winter-v2.0.0",
                    "draft": False,
                    "prerelease": False,
                    "published_at": "2026-12-12T12:00:00Z",
                    "assets": [
                        {
                            "id": 303,
                            "name": "winter-2.0.0.zip",
                            "browser_download_url": "https://github.com/sample-team/Winter/releases/download/winter-v2.0.0/winter-2.0.0.zip",
                            "size": len(winter_zip_v2),
                            "download_count": 77,
                        },
                        {
                            "id": 304,
                            "name": "winter-2.0.0.zip.sha256",
                            "browser_download_url": "https://github.com/sample-team/Winter/releases/download/winter-v2.0.0/winter-2.0.0.zip.sha256",
                            "size": 80,
                        },
                    ],
                },
                {
                    "id": 204,
                    "tag_name": "orchard-v1.0.0",
                    "draft": False,
                    "prerelease": False,
                    "assets": [
                        {
                            "id": 305,
                            "name": "orchard-1.0.0.zip",
                            "browser_download_url": "https://github.com/sample-team/Winter/releases/download/orchard-v1.0.0/orchard-1.0.0.zip",
                            "size": len(team_orchard_zip),
                            "digest": f"sha256:{team_orchard_sha}",
                        }
                    ],
                },
            ],
        )
        transport.add_bytes(
            "https://github.com/sample-team/Winter/releases/download/winter-v2.0.0/winter-2.0.0.zip.sha256",
            f"{winter_sha_v2}  winter-2.0.0.zip\n".encode("utf-8"),
        )
        transport.add_json(
            "https://api.github.com/repos/sample-team/Winter/git/trees/winter-v2.0.0?recursive=1",
            tree_obj(["mods.json", "mods/winter/mod.json", "mods/winter/Server/winter.csproj", "mods/winter/settings.json"]),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/sample-team/Winter/winter-v2.0.0/mods/winter/mod.json",
            json.dumps(winter_manifest_v2).encode("utf-8"),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/sample-team/Winter/winter-v2.0.0/mods.json",
            json.dumps(collection_index_winter).encode("utf-8"),
        )
        transport.add_bytes(
            "https://github.com/sample-team/Winter/releases/download/winter-v2.0.0/winter-2.0.0.zip",
            winter_zip_v2,
        )

        transport.add_json(
            "https://api.github.com/repos/sample-team/Winter/git/trees/orchard-v1.0.0?recursive=1",
            tree_obj(["mods.json", "mods/orchard/mod.json", "mods/orchard/Server/Orchard.cs"]),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/sample-team/Winter/orchard-v1.0.0/mods/orchard/mod.json",
            json.dumps(team_orchard_manifest).encode("utf-8"),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/sample-team/Winter/orchard-v1.0.0/mods.json",
            json.dumps(collection_index_winter).encode("utf-8"),
        )
        transport.add_bytes(
            "https://github.com/sample-team/Winter/releases/download/orchard-v1.0.0/orchard-1.0.0.zip",
            team_orchard_zip,
        )

        client = build.GitHubClient(transport=transport)
        snapshot = build.build_catalogue(client, generated_utc="2026-12-15T20:00:00Z", log=lambda _: None)

        # Must pass Archives' own strict contract validator unchanged.
        validated = validate.read_catalogue(build.format_catalogue(snapshot))
        self.assertEqual(len(validated["mods"]), 3)

        by_key = {(m["repository"], m["id"]): m for m in validated["mods"]}
        orchard = by_key[("sample-author/Orchard", "orchard")]
        self.assertEqual(orchard["layout"], "single")
        self.assertEqual(orchard["type"], "script")
        self.assertEqual(orchard["sha256"], orchard_sha)
        self.assertEqual(orchard["downloadCount"], 25)
        self.assertEqual(orchard["notes"], "Release notes\nLine 2")

        winter = by_key[("sample-team/Winter", "winter")]
        self.assertEqual(winter["version"], "2.0.0")
        self.assertEqual(winter["type"], "project")
        self.assertTrue(winter["settings"])
        self.assertEqual(winter["sha256"], winter_sha_v2)

        team_orchard = by_key[("sample-team/Winter", "orchard")]
        self.assertEqual(team_orchard["description"], "")
        self.assertEqual(team_orchard["kind"], "feature")
        self.assertEqual(team_orchard["depends"], [])
        self.assertEqual(team_orchard["leagues"], "all")

    def test_rejects_ambiguous_layout_mismatched_index_and_native_client_payloads(self):
        transport = FakeTransport()

        # Repo A: ambiguous layout (both mod.json and mods.json)
        # Repo B: tagged manifest clean, but release ZIP hides nativeClient in mod.json
        # Repo C: collection mods.json disagrees on version with tagged mod.json
        # Repo D: tagged folder contains Client/MyMod.Client.csproj
        clean_manifest = {
            "id": "sneaky",
            "name": "Sneaky",
            "author": "Author",
            "version": "1.0.0",
            "compatibleClientVersions": ["0.8.0-beta"],
        }
        sneaky_zip_manifest = dict(clean_manifest, nativeClient={"required": True, "sdkVersionRange": ">=1.7.0"})
        sneaky_zip = make_zip({"mod.json": json.dumps(sneaky_zip_manifest), "Sneaky.cs": "class S {}"})
        sneaky_sha = sha256_hex(sneaky_zip)

        mismatch_manifest = {
            "id": "drift",
            "name": "Drift",
            "author": "Author",
            "version": "1.0.0",
            "compatibleClientVersions": ["0.8.0-beta"],
        }
        mismatch_zip = make_zip({"mod.json": json.dumps(mismatch_manifest), "Drift.cs": "class D {}"})
        mismatch_sha = sha256_hex(mismatch_zip)

        client_proj_manifest = {
            "id": "dual",
            "name": "Dual",
            "author": "Author",
            "version": "1.0.0",
            "compatibleClientVersions": ["0.8.0-beta"],
        }
        client_proj_zip = make_zip({"mod.json": json.dumps(client_proj_manifest), "Dual.cs": "class D {}"})
        client_proj_sha = sha256_hex(client_proj_zip)

        transport.add_json(SEARCH_URL, {
            "total_count": 4,
            "incomplete_results": False,
            "items": [
                repo_obj(201, 61, "u1", "Ambiguous"),
                repo_obj(202, 62, "u2", "Sneaky"),
                repo_obj(203, 63, "u3", "Mismatch"),
                repo_obj(204, 64, "u4", "DualProj"),
            ],
        })

        # Repo A
        transport.add_json(
            "https://api.github.com/repos/u1/Ambiguous/git/trees/main?recursive=1",
            tree_obj(["mod.json", "mods.json"]),
        )

        # Repo B (nativeClient hidden in ZIP)
        transport.add_json(
            "https://api.github.com/repos/u2/Sneaky/git/trees/main?recursive=1",
            tree_obj(["mod.json", "Sneaky.cs"]),
        )
        transport.add_json(
            "https://api.github.com/repos/u2/Sneaky/releases?per_page=100&page=1",
            [{
                "id": 501,
                "tag_name": "sneaky-v1.0.0",
                "draft": False,
                "prerelease": False,
                "assets": [{
                    "id": 601,
                    "name": "sneaky-1.0.0.zip",
                    "browser_download_url": "https://github.com/u2/Sneaky/releases/download/sneaky-v1.0.0/sneaky-1.0.0.zip",
                    "size": len(sneaky_zip),
                    "digest": f"sha256:{sneaky_sha}",
                }],
            }],
        )
        transport.add_json(
            "https://api.github.com/repos/u2/Sneaky/git/trees/sneaky-v1.0.0?recursive=1",
            tree_obj(["mod.json", "Sneaky.cs"]),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/u2/Sneaky/sneaky-v1.0.0/mod.json",
            json.dumps(clean_manifest).encode("utf-8"),
        )
        transport.add_bytes(
            "https://github.com/u2/Sneaky/releases/download/sneaky-v1.0.0/sneaky-1.0.0.zip",
            sneaky_zip,
        )

        # Repo C (collection mods.json disagrees on version)
        transport.add_json(
            "https://api.github.com/repos/u3/Mismatch/git/trees/main?recursive=1",
            tree_obj(["mods.json", "mods/drift/mod.json", "mods/drift/Drift.cs"]),
        )
        transport.add_json(
            "https://api.github.com/repos/u3/Mismatch/releases?per_page=100&page=1",
            [{
                "id": 502,
                "tag_name": "drift-v1.0.0",
                "draft": False,
                "prerelease": False,
                "assets": [{
                    "id": 602,
                    "name": "drift-1.0.0.zip",
                    "browser_download_url": "https://github.com/u3/Mismatch/releases/download/drift-v1.0.0/drift-1.0.0.zip",
                    "size": len(mismatch_zip),
                    "digest": f"sha256:{mismatch_sha}",
                }],
            }],
        )
        transport.add_json(
            "https://api.github.com/repos/u3/Mismatch/git/trees/drift-v1.0.0?recursive=1",
            tree_obj(["mods.json", "mods/drift/mod.json", "mods/drift/Drift.cs"]),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/u3/Mismatch/drift-v1.0.0/mods/drift/mod.json",
            json.dumps(mismatch_manifest).encode("utf-8"),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/u3/Mismatch/drift-v1.0.0/mods.json",
            json.dumps({
                "version": 1,
                "mods": [{
                    "id": "drift",
                    "version": "1.0.1",
                    "path": "mods/drift",
                    "compatibleClientVersions": ["0.8.0-beta"],
                }],
            }).encode("utf-8"),
        )
        transport.add_bytes(
            "https://github.com/u3/Mismatch/releases/download/drift-v1.0.0/drift-1.0.0.zip",
            mismatch_zip,
        )

        # Repo D (Client/*.csproj present at tag)
        transport.add_json(
            "https://api.github.com/repos/u4/DualProj/git/trees/main?recursive=1",
            tree_obj(["mod.json", "Dual.cs", "Client/Dual.Client.csproj"]),
        )
        transport.add_json(
            "https://api.github.com/repos/u4/DualProj/releases?per_page=100&page=1",
            [{
                "id": 503,
                "tag_name": "dual-v1.0.0",
                "draft": False,
                "prerelease": False,
                "assets": [{
                    "id": 603,
                    "name": "dual-1.0.0.zip",
                    "browser_download_url": "https://github.com/u4/DualProj/releases/download/dual-v1.0.0/dual-1.0.0.zip",
                    "size": len(client_proj_zip),
                    "digest": f"sha256:{client_proj_sha}",
                }],
            }],
        )
        transport.add_json(
            "https://api.github.com/repos/u4/DualProj/git/trees/dual-v1.0.0?recursive=1",
            tree_obj(["mod.json", "Dual.cs", "Client/Dual.Client.csproj"]),
        )
        transport.add_bytes(
            "https://raw.githubusercontent.com/u4/DualProj/dual-v1.0.0/mod.json",
            json.dumps(client_proj_manifest).encode("utf-8"),
        )
        transport.add_bytes(
            "https://github.com/u4/DualProj/releases/download/dual-v1.0.0/dual-1.0.0.zip",
            client_proj_zip,
        )

        client = build.GitHubClient(transport=transport)
        snapshot = build.build_catalogue(client, generated_utc="2026-12-15T20:00:00Z", log=lambda _: None)
        self.assertEqual(snapshot["mods"], [])

    def test_scan_fails_closed_on_incomplete_search_or_api_errors(self):
        # incomplete_results=true must raise ScanError so live snapshot is never replaced.
        t1 = FakeTransport()
        t1.add_json(SEARCH_URL, {"total_count": 1, "incomplete_results": True, "items": []})
        with self.assertRaises(build.ScanError):
            build.build_catalogue(build.GitHubClient(transport=t1), log=lambda _: None)

        # HTTP 500 on search must raise ScanError.
        t2 = FakeTransport()
        t2.add_json(SEARCH_URL, {"message": "server error"}, status=500)
        with self.assertRaises(build.ScanError):
            build.build_catalogue(build.GitHubClient(transport=t2), log=lambda _: None)

        # HTTP 403 rate limit while scanning a repo's releases must raise ScanError.
        t3 = FakeTransport()
        t3.add_json(SEARCH_URL, {
            "total_count": 1,
            "incomplete_results": False,
            "items": [repo_obj(301, 71, "alice", "ModA")],
        })
        t3.add_json(
            "https://api.github.com/repos/alice/ModA/git/trees/main?recursive=1",
            tree_obj(["mod.json", "ModA.cs"]),
        )
        t3.add_json(
            "https://api.github.com/repos/alice/ModA/releases?per_page=100&page=1",
            {"message": "API rate limit exceeded"},
            status=403,
        )
        with self.assertRaises(build.ScanError):
            build.build_catalogue(build.GitHubClient(transport=t3), log=lambda _: None)

    def test_snapshots_equal_ignoring_timestamp(self):
        a = json.dumps({"version": 1, "generatedUtc": "2026-12-15T10:00:00Z", "mods": []})
        b = json.dumps({"version": 1, "generatedUtc": "2026-12-15T16:00:00Z", "mods": []})
        c = json.dumps({"version": 1, "generatedUtc": "2026-12-15T16:00:00Z", "mods": [{"id": "x"}]})
        self.assertTrue(build.snapshots_equal_ignoring_timestamp(a, b))
        self.assertFalse(build.snapshots_equal_ignoring_timestamp(a, c))


if __name__ == "__main__":
    unittest.main()
