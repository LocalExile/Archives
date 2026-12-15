"""Build a validated v1 LocalExile community mod catalogue from opted-in GitHub repositories.

Discovers public non-archived GitHub repositories with topic ``localexile-mod``
(excluding LocalExile/LocalExile-Mods), resolves each candidate release against its
exact Git tag and release ZIP, rejects ambiguous layouts, mismatches, and
ClientExtender (nativeClient) payloads, validates the complete output against
``validate.read_catalogue``, and fails closed on scan errors so a broken scan never
replaces a live published snapshot.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    import validate
except ImportError:  # pragma: no cover - when imported as catalogue.build from repo root
    from catalogue import validate  # type: ignore[no-redef]

OFFICIAL_REPOSITORY_NAME = "localexile/localexile-mods"
OFFICIAL_REPOSITORY_ID = 1449354012

DEFAULT_TOPIC = "localexile-mod"
MAX_RELEASE_PAGES = 50
MAX_SEARCH_RESULTS = 1000
MAX_LISTINGS = 10000
MAX_MANIFEST_BYTES = 1 * 1024 * 1024
MAX_ZIP_BYTES = 64 * 1024 * 1024
MAX_ZIP_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_NOTES_LENGTH = 4096
MAX_INT64 = 9223372036854775807

REPO_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.{1,2}$)(?![A-Za-z0-9_.-]*\.[gG][iI][tT]$)[A-Za-z0-9_.-]{1,100}$"
)
MOD_ID_RE = re.compile(
    r"^(?![a-z0-9_.-]*\.\.)(?!mod-state\.txt$)(?!(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$))"
    r"[a-z0-9](?:[a-z0-9_.-]{0,126}[a-z0-9_-])?$"
)
DEPEND_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
TAG_RE = re.compile(r"^([a-z0-9][a-z0-9_.-]{0,127})-v([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})$")
VERSION_RE = re.compile(r"^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}$")
CLIENT_VERSION_RE = re.compile(r"^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}(-[A-Za-z0-9.-]+)?$")
DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")
HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
CONTROL_CHAR_RE = re.compile(r"[\u0000-\u001f\u007f-\u009f]")
LINK_NEXT_RE = re.compile(r'<([^>]+)>;\s*rel="next"', re.IGNORECASE)


class ScanError(RuntimeError):
    """Raised when discovery or GitHub API communication fails and the scan must fail closed."""


class RejectListing(ValueError):
    """Raised when a single candidate repository or release does not satisfy the v1 contract."""


@dataclass(frozen=True)
class HttpResult:
    status: int
    body: bytes
    headers: dict[str, str]


class GitHubClient:
    """Thin GitHub REST + raw download client with injectable transport for offline testing."""

    def __init__(
        self,
        token: str | None = None,
        transport: Callable[[str, dict[str, str], int], HttpResult] | None = None,
        timeout: int = 30,
    ) -> None:
        self._token = token.strip() if token else None
        self._transport = transport or self._urllib_get
        self._timeout = timeout

    def _urllib_get(self, url: str, headers: dict[str, str], max_bytes: int) -> HttpResult:
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                content_length = resp.headers.get("Content-Length")
                if content_length and content_length.isdigit() and int(content_length) > max_bytes:
                    raise RejectListing(f"response exceeds {max_bytes} bytes: {url}")
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise RejectListing(f"response exceeds {max_bytes} bytes: {url}")
                    chunks.append(chunk)
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return HttpResult(status=resp.status, body=b"".join(chunks), headers=hdrs)
        except urllib.error.HTTPError as err:
            body = err.read(65536)
            hdrs = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
            return HttpResult(status=err.code, body=body, headers=hdrs)
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise ScanError(f"Network error fetching {url}: {err}") from err

    def _headers_for(self, url: str) -> dict[str, str]:
        parsed = urllib.parse.urlparse(url)
        headers = {"User-Agent": "LocalExile-Archives-Catalogue/1"}
        if parsed.scheme == "https" and parsed.netloc.lower() == "api.github.com":
            headers["Accept"] = "application/vnd.github+json"
            headers["X-GitHub-Api-Version"] = "2022-11-28"
            if self._token:
                headers["Authorization"] = f"Bearer {self._token}"
        return headers

    def get_json(self, url: str, max_bytes: int = 8 * 1024 * 1024) -> tuple[Any, dict[str, str]]:
        res = self._transport(url, self._headers_for(url), max_bytes)
        if res.status == 404:
            return None, res.headers
        if res.status != 200:
            snippet = res.body[:200].decode("utf-8", errors="replace")
            raise ScanError(f"GitHub API HTTP {res.status} for {url}: {snippet}")
        try:
            text = res.body.decode("utf-8")
            data = json.loads(text, parse_constant=validate.invalid_constant)
        except (UnicodeDecodeError, ValueError) as err:
            raise ScanError(f"Invalid JSON from GitHub API for {url}: {err}") from err
        return data, res.headers

    def get_bytes(self, url: str, max_bytes: int) -> bytes | None:
        res = self._transport(url, self._headers_for(url), max_bytes)
        if res.status == 404:
            return None
        if res.status != 200:
            if res.status in (403, 429) or res.status >= 500:
                raise ScanError(f"HTTP {res.status} fetching {url}")
            raise RejectListing(f"HTTP {res.status} fetching {url}")
        if len(res.body) > max_bytes:
            raise RejectListing(f"response exceeds {max_bytes} bytes: {url}")
        return res.body

    def search_repositories(self, topic: str) -> list[dict[str, Any]]:
        query = urllib.parse.quote(f"topic:{topic} is:public archived:false", safe=":")
        repos: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        page = 1
        while True:
            url = (
                f"https://api.github.com/search/repositories"
                f"?q={query}&sort=updated&order=desc&per_page=100&page={page}"
            )
            data, headers = self.get_json(url)
            if not isinstance(data, dict):
                raise ScanError("Unexpected repository search response")
            if data.get("incomplete_results") is True:
                raise ScanError("GitHub repository search returned incomplete_results=true")
            total_count = data.get("total_count", 0)
            if not isinstance(total_count, int) or total_count > MAX_SEARCH_RESULTS:
                raise ScanError(
                    f"Repository search total_count ({total_count}) exceeds single-query cap ({MAX_SEARCH_RESULTS})"
                )
            items = data.get("items")
            if not isinstance(items, list):
                raise ScanError("Repository search response missing items list")
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("id"), int):
                    if item["id"] not in seen_ids:
                        seen_ids.add(item["id"])
                        repos.append(item)
            link = headers.get("link", "")
            if not items or not LINK_NEXT_RE.search(link):
                break
            page += 1
            if page > 10:
                raise ScanError("Repository search exceeded 10 pages")
        return repos

    def list_releases(self, full_name: str) -> list[dict[str, Any]]:
        releases: list[dict[str, Any]] = []
        for page in range(1, MAX_RELEASE_PAGES + 1):
            url = f"https://api.github.com/repos/{full_name}/releases?per_page=100&page={page}"
            data, headers = self.get_json(url)
            if data is None:
                return []
            if not isinstance(data, list):
                raise ScanError(f"Unexpected releases payload for {full_name}")
            for rel in data:
                if isinstance(rel, dict):
                    releases.append(rel)
            link = headers.get("link", "")
            if not data or not LINK_NEXT_RE.search(link):
                return releases
        raise ScanError(f"Repository {full_name} exceeded {MAX_RELEASE_PAGES} pages of releases")

    def get_tree(self, full_name: str, ref: str) -> tuple[set[str], bool] | None:
        encoded = urllib.parse.quote(ref, safe="")
        url = f"https://api.github.com/repos/{full_name}/git/trees/{encoded}?recursive=1"
        data, _ = self.get_json(url)
        if data is None:
            return None
        if not isinstance(data, dict) or not isinstance(data.get("tree"), list):
            raise RejectListing(f"Invalid git tree response for {full_name}@{ref}")
        paths = {
            entry["path"]
            for entry in data["tree"]
            if isinstance(entry, dict) and entry.get("type") == "blob" and isinstance(entry.get("path"), str)
        }
        return paths, bool(data.get("truncated"))

    def get_raw_file(self, full_name: str, ref: str, path: str, max_bytes: int = MAX_MANIFEST_BYTES) -> bytes | None:
        encoded_ref = urllib.parse.quote(ref, safe="")
        encoded_path = "/".join(urllib.parse.quote(part, safe="") for part in path.split("/"))
        url = f"https://raw.githubusercontent.com/{full_name}/{encoded_ref}/{encoded_path}"
        return self.get_bytes(url, max_bytes=max_bytes)


def _positive_int64(value: Any) -> int | None:
    if type(value) is int and 1 <= value <= MAX_INT64:
        return value
    return None


def _parse_strict_json_object(raw: bytes, context: str) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8-sig")
        obj = json.loads(
            text,
            object_pairs_hook=validate.unique_object,
            parse_constant=validate.invalid_constant,
        )
    except (UnicodeDecodeError, ValueError) as err:
        raise RejectListing(f"Invalid JSON in {context}: {err}") from err
    if not isinstance(obj, dict):
        raise RejectListing(f"{context} must be a JSON object")
    validate.check_json(obj)
    return obj


def _has_key_ci(obj: dict[str, Any], target_lower: str) -> bool:
    return any(k.lower() == target_lower for k in obj)


def _parse_label(obj: dict[str, Any], field: str) -> str:
    value = obj.get(field)
    if not isinstance(value, str):
        raise RejectListing(f"missing or non-string {field}")
    if not value or not value.strip() or len(value) > 256 or CONTROL_CHAR_RE.search(value):
        raise RejectListing(f"invalid {field}")
    return value


def _parse_manifest(raw: bytes, expected_id: str, expected_version: str, context: str) -> dict[str, Any]:
    obj = _parse_strict_json_object(raw, context)
    if _has_key_ci(obj, "nativeclient"):
        raise RejectListing(f"{context} declares nativeClient (excluded from community v1)")

    mod_id = obj.get("id")
    if mod_id != expected_id or not isinstance(mod_id, str) or not MOD_ID_RE.match(mod_id):
        raise RejectListing(f"{context} id {mod_id!r} does not match {expected_id!r}")

    version = obj.get("version")
    if version != expected_version or not isinstance(version, str) or not VERSION_RE.match(version):
        raise RejectListing(f"{context} version {version!r} does not match tag version {expected_version!r}")

    name = _parse_label(obj, "name")
    author = _parse_label(obj, "author")

    description = obj.get("description", "")
    if description is None:
        description = ""
    if not isinstance(description, str) or len(description) > 4096:
        raise RejectListing(f"{context} has invalid description")

    kind = obj.get("kind", "feature")
    if kind not in ("feature", "script"):
        raise RejectListing(f"{context} has unsupported kind {kind!r}")

    leagues = obj.get("leagues", "all")
    if leagues not in ("all", "listed"):
        raise RejectListing(f"{context} has unsupported leagues {leagues!r}")

    depends_raw = obj.get("depends", [])
    if not isinstance(depends_raw, list) or len(depends_raw) > 128:
        raise RejectListing(f"{context} has invalid depends")
    depends: list[str] = []
    seen_depends: set[str] = set()
    for dep in depends_raw:
        if not isinstance(dep, str) or not DEPEND_ID_RE.match(dep):
            raise RejectListing(f"{context} has invalid dependency {dep!r}")
        if dep == expected_id or dep in seen_depends:
            raise RejectListing(f"{context} has self or duplicate dependency {dep!r}")
        seen_depends.add(dep)
        depends.append(dep)

    compat_raw = obj.get("compatibleClientVersions")
    if not isinstance(compat_raw, list) or not (1 <= len(compat_raw) <= 64):
        raise RejectListing(f"{context} must declare 1..64 compatibleClientVersions")
    compat: list[str] = []
    seen_compat: set[str] = set()
    for cv in compat_raw:
        if not isinstance(cv, str) or len(cv) > 128 or not CLIENT_VERSION_RE.match(cv):
            raise RejectListing(f"{context} has invalid compatibleClientVersions entry {cv!r}")
        if cv in seen_compat:
            raise RejectListing(f"{context} has duplicate compatibleClientVersions entry {cv!r}")
        seen_compat.add(cv)
        compat.append(cv)

    return {
        "id": mod_id,
        "name": name,
        "author": author,
        "description": description,
        "version": version,
        "kind": kind,
        "leagues": leagues,
        "depends": depends,
        "compatibleClientVersions": compat,
    }


def _check_collection_index(
    raw: bytes,
    mod_id: str,
    version: str,
    compat: list[str],
    context: str,
) -> None:
    obj = _parse_strict_json_object(raw, context)
    if type(obj.get("version")) is not int or obj["version"] != 1:
        raise RejectListing(f"{context} is not a version 1 mods.json")
    mods = obj.get("mods")
    if not isinstance(mods, list):
        raise RejectListing(f"{context} missing mods array")
    matches = [entry for entry in mods if isinstance(entry, dict) and entry.get("id") == mod_id]
    if len(matches) != 1:
        raise RejectListing(f"{context} must list {mod_id!r} exactly once (found {len(matches)})")
    entry = matches[0]
    if _has_key_ci(entry, "nativeclient"):
        raise RejectListing(f"{context} entry for {mod_id!r} declares nativeClient")
    if entry.get("version") != version:
        raise RejectListing(f"{context} version {entry.get('version')!r} != manifest {version!r}")
    expected_path = f"mods/{mod_id}"
    if entry.get("path") != expected_path:
        raise RejectListing(f"{context} path {entry.get('path')!r} != {expected_path!r}")
    if entry.get("compatibleClientVersions") != compat:
        raise RejectListing(f"{context} compatibleClientVersions disagrees with tagged mod.json")


def _inspect_tagged_layout(tree_paths: set[str], layout: str, mod_id: str) -> tuple[str, bool]:
    has_root_manifest = "mod.json" in tree_paths
    has_collection_index = "mods.json" in tree_paths
    if has_root_manifest and has_collection_index:
        raise RejectListing("ambiguous repository layout: both mod.json and mods.json exist at root")
    if layout == "single" and not has_root_manifest:
        raise RejectListing("single layout tag missing root mod.json")
    if layout == "collection" and not has_collection_index:
        raise RejectListing("collection layout tag missing root mods.json")

    prefix = "" if layout == "single" else f"mods/{mod_id}/"
    mod_files = [
        p[len(prefix):]
        for p in tree_paths
        if p.startswith(prefix) and len(p) > len(prefix)
    ]

    # Reject ClientExtender client projects in the tagged mod folder.
    for rel in mod_files:
        parts = rel.split("/")
        if len(parts) >= 2 and parts[0].lower() == "client" and rel.lower().endswith(".csproj"):
            raise RejectListing("tagged mod folder contains a Client/ .csproj (LECE excluded from v1)")

    def _is_direct_or_server(rel: str, ext: str) -> bool:
        parts = rel.split("/")
        if len(parts) == 1 and parts[0].lower().endswith(ext):
            return True
        if len(parts) == 2 and parts[0] == "Server" and parts[1].lower().endswith(ext):
            return True
        return False

    projects = [rel for rel in mod_files if _is_direct_or_server(rel, ".csproj")]
    scripts = [rel for rel in mod_files if _is_direct_or_server(rel, ".cs")]
    if len(projects) > 1:
        raise RejectListing("tagged mod folder contains more than one server .csproj")
    if len(projects) == 1:
        mod_type = "project"
    elif scripts:
        mod_type = "script"
    else:
        raise RejectListing("tagged mod folder contains neither a server project nor .cs scripts")

    has_settings = "settings.json" in mod_files
    return mod_type, has_settings


def _verify_release_zip(
    zip_bytes: bytes,
    expected_sha256: str,
    expected_id: str,
    expected_version: str,
    expected_type: str,
    expected_settings: bool,
) -> None:
    actual_sha = hashlib.sha256(zip_bytes).hexdigest()
    if actual_sha != expected_sha256:
        raise RejectListing(f"release ZIP SHA-256 mismatch: expected {expected_sha256}, got {actual_sha}")

    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except zipfile.BadZipFile as err:
        raise RejectListing(f"corrupt release ZIP: {err}") from err

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise RejectListing(f"release ZIP exceeds {MAX_ZIP_ENTRIES} entries")

        total_uncompressed = 0
        root_files: set[str] = set()
        has_cs = False
        has_dll = False
        manifest_info: zipfile.ZipInfo | None = None

        for info in infos:
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in name.split("/"):
                raise RejectListing(f"unsafe path in release ZIP: {info.filename!r}")
            total_uncompressed += max(0, info.file_size)
            if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise RejectListing("release ZIP uncompressed size exceeds limit")
            if info.is_dir():
                continue

            parts = [p for p in name.split("/") if p]
            if not parts:
                continue
            first_lower = parts[0].lower()
            if first_lower == "client" and len(parts) >= 2:
                leaf_lower = parts[-1].lower()
                if leaf_lower.endswith((".dll", ".ui")) or (len(parts) >= 3 and parts[1].lower() == "datpatches"):
                    raise RejectListing(f"release ZIP contains Client/ LECE payload ({name})")

            if len(parts) == 1:
                root_files.add(parts[0])
                if parts[0] == "mod.json":
                    manifest_info = info
                if parts[0].lower().endswith(".dll"):
                    has_dll = True
                if parts[0].lower().endswith(".cs"):
                    has_cs = True
            elif len(parts) == 2 and parts[0] == "Server" and parts[1].lower().endswith(".cs"):
                has_cs = True

        if manifest_info is None:
            raise RejectListing("release ZIP missing root mod.json (must not be wrapped in a subdirectory)")
        if manifest_info.file_size > MAX_MANIFEST_BYTES:
            raise RejectListing("release ZIP mod.json exceeds size limit")

        zip_manifest_bytes = zf.read(manifest_info)
        _parse_manifest(zip_manifest_bytes, expected_id, expected_version, "release ZIP mod.json")

        if expected_type == "project" and not has_dll:
            raise RejectListing("project release ZIP contains no root server .dll")
        if expected_type == "script" and not has_cs:
            raise RejectListing("script release ZIP contains no .cs scripts")
        if ("settings.json" in root_files) != expected_settings:
            raise RejectListing("release ZIP settings.json presence disagrees with tagged repository")


def _extract_hash_from_sidecar(raw: bytes) -> str | None:
    try:
        text = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    token = text.split()[0]
    if HEX64_RE.match(token):
        return token.lower()
    return None


def _parse_iso_utc(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolve_release_digest(client: GitHubClient, zip_asset: dict[str, Any], hash_asset: dict[str, Any] | None) -> str | None:
    digest = zip_asset.get("digest")
    if isinstance(digest, str):
        m = DIGEST_RE.match(digest.strip())
        if m:
            return m.group(1).lower()
    if hash_asset is not None:
        hash_url = hash_asset.get("browser_download_url")
        if isinstance(hash_url, str) and hash_url.startswith("https://"):
            raw = client.get_bytes(hash_url, max_bytes=4096)
            if raw is not None:
                return _extract_hash_from_sidecar(raw)
    return None


def _process_repository(
    client: GitHubClient,
    repo: dict[str, Any],
    log: Callable[[str], None],
) -> list[dict[str, Any]]:
    if repo.get("private") is True or repo.get("archived") is True or repo.get("disabled") is True:
        return []

    repo_id = _positive_int64(repo.get("id"))
    owner = repo.get("owner")
    owner_id = _positive_int64(owner.get("id")) if isinstance(owner, dict) else None
    owner_login = owner.get("login") if isinstance(owner, dict) else None
    full_name = repo.get("full_name")
    default_branch = repo.get("default_branch") or "main"

    if (
        repo_id is None
        or owner_id is None
        or not isinstance(full_name, str)
        or not isinstance(owner_login, str)
        or not REPO_RE.match(full_name)
        or full_name.split("/")[0] != owner_login
    ):
        return []

    if repo_id == OFFICIAL_REPOSITORY_ID or full_name.lower() == OFFICIAL_REPOSITORY_NAME:
        return []

    # Discover layout from default branch (reject ambiguous layouts upfront).
    default_tree_res = client.get_tree(full_name, default_branch)
    if default_tree_res is None:
        return []
    default_paths, default_truncated = default_tree_res
    if default_truncated:
        has_root = client.get_raw_file(full_name, default_branch, "mod.json") is not None
        has_index = client.get_raw_file(full_name, default_branch, "mods.json") is not None
    else:
        has_root = "mod.json" in default_paths
        has_index = "mods.json" in default_paths

    if has_root and has_index:
        log(f"skip {full_name}: ambiguous default-branch layout (both mod.json and mods.json)")
        return []
    if has_root:
        repo_layout = "single"
    elif has_index:
        repo_layout = "collection"
    else:
        log(f"skip {full_name}: neither root mod.json nor root mods.json found on {default_branch}")
        return []

    releases = client.list_releases(full_name)
    candidates_by_mod: dict[str, list[tuple[tuple[int, int, int], str, str, dict[str, Any], dict[str, Any], dict[str, Any] | None]]] = {}

    for rel in releases:
        if rel.get("draft") is True or rel.get("prerelease") is True:
            continue
        rel_id = _positive_int64(rel.get("id"))
        tag = rel.get("tag_name")
        if rel_id is None or not isinstance(tag, str):
            continue
        m = TAG_RE.match(tag)
        if not m:
            continue
        mod_id = m.group(1)
        if not MOD_ID_RE.match(mod_id):
            continue
        ver_tuple = (int(m.group(2)), int(m.group(3)), int(m.group(4)))
        version_str = f"{ver_tuple[0]}.{ver_tuple[1]}.{ver_tuple[2]}"
        if tag != f"{mod_id}-v{version_str}":
            continue

        expected_zip = f"{mod_id}-{version_str}.zip"
        assets = rel.get("assets")
        if not isinstance(assets, list):
            continue
        zip_asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == expected_zip), None)
        if zip_asset is None:
            continue
        asset_id = _positive_int64(zip_asset.get("id"))
        zip_url = zip_asset.get("browser_download_url")
        zip_size = zip_asset.get("size")
        if (
            asset_id is None
            or not isinstance(zip_url, str)
            or not zip_url.startswith("https://")
            or (isinstance(zip_size, int) and zip_size > MAX_ZIP_BYTES)
        ):
            continue
        hash_asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == expected_zip + ".sha256"), None)
        candidates_by_mod.setdefault(mod_id, []).append((ver_tuple, version_str, tag, rel, zip_asset, hash_asset))

    # For single-layout repos, only one root mod ID may be published per repo.
    if repo_layout == "single" and len(candidates_by_mod) > 1:
        # Try in deterministic order; validate manifest id at tag so stray tags don't break a single-mod repo,
        # but never emit more than one listing for a single-layout repo.
        pass

    listings: list[dict[str, Any]] = []
    for mod_id in sorted(candidates_by_mod.keys()):
        sorted_candidates = sorted(candidates_by_mod[mod_id], key=lambda c: c[0], reverse=True)
        for _ver_tuple, version_str, tag, rel, zip_asset, hash_asset in sorted_candidates:
            try:
                sha256 = _resolve_release_digest(client, zip_asset, hash_asset)
                if sha256 is None:
                    raise RejectListing("no valid SHA-256 digest or .sha256 sidecar")

                tag_tree_res = client.get_tree(full_name, tag)
                if tag_tree_res is None:
                    raise RejectListing(f"git tree not found for tag {tag}")
                tag_paths, tag_truncated = tag_tree_res
                if tag_truncated:
                    raise RejectListing(f"git tree truncated for tag {tag}")

                mod_type, has_settings = _inspect_tagged_layout(tag_paths, repo_layout, mod_id)

                manifest_path = "mod.json" if repo_layout == "single" else f"mods/{mod_id}/mod.json"
                manifest_raw = client.get_raw_file(full_name, tag, manifest_path)
                if manifest_raw is None:
                    raise RejectListing(f"missing {manifest_path} at tag {tag}")
                manifest = _parse_manifest(manifest_raw, mod_id, version_str, f"{full_name}@{tag}:{manifest_path}")

                if repo_layout == "collection":
                    index_raw = client.get_raw_file(full_name, tag, "mods.json")
                    if index_raw is None:
                        raise RejectListing(f"missing mods.json at tag {tag}")
                    _check_collection_index(
                        index_raw,
                        mod_id,
                        version_str,
                        manifest["compatibleClientVersions"],
                        f"{full_name}@{tag}:mods.json",
                    )

                zip_bytes = client.get_bytes(zip_asset["browser_download_url"], max_bytes=MAX_ZIP_BYTES)
                if zip_bytes is None:
                    raise RejectListing(f"release ZIP not found at {zip_asset['browser_download_url']}")
                _verify_release_zip(zip_bytes, sha256, mod_id, version_str, mod_type, has_settings)

                entry: dict[str, Any] = {
                    "repository": full_name,
                    "repositoryId": repo_id,
                    "ownerId": owner_id,
                    "layout": repo_layout,
                    "id": manifest["id"],
                    "name": manifest["name"],
                    "author": manifest["author"],
                    "description": manifest["description"],
                    "version": manifest["version"],
                    "kind": manifest["kind"],
                    "type": mod_type,
                    "settings": has_settings,
                    "depends": manifest["depends"],
                    "leagues": manifest["leagues"],
                    "compatibleClientVersions": manifest["compatibleClientVersions"],
                    "releaseId": rel["id"],
                    "assetId": zip_asset["id"],
                    "sha256": sha256,
                }

                # Optional v1 informational metadata (ignored by readers that only inspect required v1 fields).
                published_utc = _parse_iso_utc(rel.get("published_at"))
                if published_utc is not None:
                    entry["publishedUtc"] = published_utc
                if type(zip_asset.get("size")) is int and zip_asset["size"] >= 0:
                    entry["zipBytes"] = zip_asset["size"]
                if type(zip_asset.get("download_count")) is int and zip_asset["download_count"] >= 0:
                    entry["downloadCount"] = zip_asset["download_count"]
                body = rel.get("body")
                if isinstance(body, str):
                    normalized_notes = body.replace("\r\n", "\n").replace("\r", "\n").strip()
                    if normalized_notes:
                        entry["notes"] = normalized_notes[:MAX_NOTES_LENGTH]

                listings.append(entry)
                break  # Highest eligible stable release selected for (repositoryId, modId).
            except RejectListing as reason:
                log(f"skip {full_name}@{tag}: {reason}")
                continue

    if repo_layout == "single" and len(listings) > 1:
        log(f"skip {full_name}: single-layout repository yielded multiple distinct mod IDs")
        return []
    return listings


def build_catalogue(
    client: GitHubClient,
    topic: str = DEFAULT_TOPIC,
    generated_utc: str | None = None,
    log: Callable[[str], None] = lambda msg: print(msg, file=sys.stderr),
) -> dict[str, Any]:
    """Run discovery, validate every candidate, and return a validated v1 catalogue object."""
    repos = client.search_repositories(topic)
    all_listings: list[dict[str, Any]] = []
    for repo in sorted(repos, key=lambda r: (str(r.get("full_name", "")).lower(), int(r.get("id", 0)))):
        all_listings.extend(_process_repository(client, repo, log))

    if len(all_listings) > MAX_LISTINGS:
        raise ScanError(f"Discovered {len(all_listings)} listings, exceeding v1 limit of {MAX_LISTINGS}")

    all_listings.sort(key=lambda m: (m["repository"].lower(), m["id"]))
    timestamp = generated_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    snapshot = {
        "version": 1,
        "generatedUtc": timestamp,
        "mods": all_listings,
    }
    serialized = format_catalogue(snapshot)
    validate.read_catalogue(serialized)
    return snapshot


def format_catalogue(snapshot: dict[str, Any]) -> str:
    return json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n"


def snapshots_equal_ignoring_timestamp(a_text: str, b_text: str) -> bool:
    """Return True when two valid catalogue JSON strings differ only in generatedUtc."""
    try:
        a = json.loads(a_text)
        b = json.loads(b_text)
    except ValueError:
        return False
    if not isinstance(a, dict) or not isinstance(b, dict):
        return False
    a_cmp = {k: v for k, v in a.items() if k != "generatedUtc"}
    b_cmp = {k: v for k, v in b.items() if k != "generatedUtc"}
    return a_cmp == b_cmp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Output path for validated catalogue.json")
    parser.add_argument("--topic", default=DEFAULT_TOPIC, help="GitHub repository opt-in topic")
    parser.add_argument("--generated-utc", default=None, help="Explicit UTC timestamp (YYYY-MM-DDTHH:MM:SSZ)")
    parser.add_argument(
        "--compare-existing",
        type=Path,
        default=None,
        help="Optional existing catalogue.json; when content is unchanged (ignoring generatedUtc), preserve it",
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    client = GitHubClient(token=token)
    try:
        snapshot = build_catalogue(client, topic=args.topic, generated_utc=args.generated_utc)
    except (ScanError, ValueError) as err:
        print(f"Catalogue build failed (fail-closed): {err}", file=sys.stderr)
        return 1

    rendered = format_catalogue(snapshot)
    if args.compare_existing is not None and args.compare_existing.is_file():
        existing_text = args.compare_existing.read_text("utf-8")
        if snapshots_equal_ignoring_timestamp(existing_text, rendered):
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(existing_text, "utf-8", newline="\n")
            print(f"Catalogue unchanged ({len(snapshot['mods'])} listings); preserved existing snapshot.")
            return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, "utf-8", newline="\n")
    print(f"Wrote validated v1 catalogue to {args.output} ({len(snapshot['mods'])} listings).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
