"""Rules for one community mod release. Shared by discovery and the author check.

Nothing here touches the network, extracts an archive to disk or runs mod content.
"""
import io
import json
import re
import stat
import struct
import zipfile
import zlib

from jsonschema import Draft202012Validator

from validate import SCHEMA, check_json, invalid_constant, unique_object

MAX_ZIP = 64 << 20  # Waypoint refuses larger downloads and larger extracted packages
MAX_FILES = 2000
MAX_MANIFEST = 1 << 20
ROW = Draft202012Validator({"$ref": "#/$defs/mod", "$defs": SCHEMA["$defs"]})
ID = re.compile(SCHEMA["$defs"]["mod"]["properties"]["id"]["pattern"])
VERSION = re.compile(SCHEMA["$defs"]["mod"]["properties"]["version"]["pattern"])
META = ("id", "name", "author", "description", "version", "kind", "depends", "leagues",
        "compatibleClientVersions")
NATIVE = (".exe", ".so", ".dylib", ".sys")
HINTS = {
    "id": "use 1 to 128 lowercase letters, digits, '.', '_' or '-', starting with a letter or digit",
    "name": "give a display name of at most 256 characters with no control characters",
    "author": "credit an author in at most 256 characters with no control characters",
    "description": "use text of at most 4096 characters",
    "version": "use three numbers such as 1.2.3 (no prerelease suffix)",
    "kind": 'use "feature" or "script"',
    "depends": "list up to 128 different mod IDs, or leave it out",
    "leagues": 'use "all" or "listed"',
    "compatibleClientVersions": "list 1 to 64 LocalExile releases you tested, such as 0.8.0-beta",
    "repository": "the repository name is not accepted by catalogue v1",
}


class Reject(Exception):
    """This release or repository does not qualify. The message is written for the author."""


def read_manifest(text, name="mod.json"):
    try:
        data = json.loads(text, object_pairs_hook=unique_object, parse_constant=invalid_constant)
        check_json(data)
    except (ValueError, RecursionError) as error:
        raise Reject(f"{name} is not strict JSON (no comments, trailing commas or duplicate "
                     f"properties): {str(error)[:120]}") from error
    if not isinstance(data, dict):
        raise Reject(f"{name} must be a JSON object")
    return data


def listing_meta(manifest, mod_id, version):
    """Catalogue metadata from a manifest that must describe exactly this ID and version."""
    if any(key.lower() == "nativeclient" for key in manifest):
        raise Reject("mod.json declares nativeClient; client-side mods are not listed by community discovery")
    if manifest.get("id") != mod_id:
        raise Reject(f"mod.json id must be {mod_id!r}")
    if manifest.get("version") != version:
        raise Reject(f"mod.json version must be {version!r} to match the release tag")
    kind = manifest.get("kind", "feature")
    meta = {"id": mod_id, "name": manifest.get("name"), "author": manifest.get("author"),
            "description": manifest.get("description", ""), "version": version,
            "kind": kind.lower() if isinstance(kind, str) else kind,
            "depends": manifest.get("depends", []), "leagues": manifest.get("leagues", "all"),
            "compatibleClientVersions": manifest.get("compatibleClientVersions")}
    for field in ("name", "author", "compatibleClientVersions"):
        if meta[field] is None:
            raise Reject(f"mod.json needs {field}: {HINTS[field]}")
    return meta


def check_row(row):
    """Reject a listing that the v1 catalogue would refuse, naming the field."""
    for field, limit in (("depends", 128), ("compatibleClientVersions", 64)):
        if isinstance(row.get(field), list) and len(row[field]) > limit:
            raise Reject(f"{field}: {HINTS[field]}")
    error = next(ROW.iter_errors(row), None)
    if error:
        field = str(error.absolute_path[0]) if error.absolute_path else ""
        raise Reject(f"{field}: {HINTS[field]}" if field in HINTS else f"listing: {error.message[:160]}")
    if row["id"] in row["depends"]:
        raise Reject("depends: a mod cannot depend on itself")


def tree_type(root, server):
    """(type, settings) from the file names in the mod folder and its Server/ folder."""
    names = [name.lower() for name in list(root) + list(server)]
    if any(name.endswith(".csproj") for name in names):
        kind = "project"
    elif any(name.endswith(".cs") for name in names):
        kind = "script"
    else:
        raise Reject("no server project (.csproj) or scripts (.cs) in the mod folder or its Server/ folder")
    return kind, "settings.json" in root


def _entry_count(data):
    """Entries promised by the ZIP end record, checked before zipfile allocates for them."""
    at = len(data) - 22 if data[-22:-18] == b"PK\x05\x06" and data[-2:] == b"\0\0" \
        else data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if at < 0 or len(data) - at < 22:
        raise Reject("the asset is not a ZIP archive")
    count, size = struct.unpack_from("<HL", data, at + 10)
    if data[max(0, at - 20):at][:4] == b"PK\x06\x07" or count == 0xFFFF or size == 0xFFFFFFFF:
        raise Reject("ZIP64 archives are not accepted")
    if size > MAX_FILES * 1024:
        raise Reject("the ZIP directory is too large")
    return count


def inspect_package(data, mod_id, version, meta, kind, settings):
    """Check a downloaded release ZIP against its tagged metadata without extracting it."""
    if not 0 < _entry_count(data) <= MAX_FILES:
        raise Reject(f"the ZIP must hold 1 to {MAX_FILES} entries")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError, OSError, struct.error) as error:
        raise Reject("the asset is not a readable ZIP archive") from error
    files, seen, total = {}, set(), 0
    for info in infos:
        name = info.filename.replace("\\", "/")
        parts = name.rstrip("/").split("/")
        if (name.startswith("/") or ":" in name or any(part in ("", ".", "..") for part in parts)
                or any(ord(char) < 32 for char in name)):
            raise Reject(f"unsafe path in ZIP: {name[:80]!r}")
        if info.flag_bits & 1 or stat.S_ISLNK(info.external_attr >> 16):
            raise Reject(f"encrypted entries and links are not accepted: {name[:80]!r}")
        if "/".join(parts).lower() in seen:
            raise Reject(f"duplicate path in ZIP: {name[:80]!r}")
        seen.add("/".join(parts).lower())
        total += info.file_size
        if not name.endswith("/"):
            files[name] = info
    if total > MAX_ZIP:
        raise Reject("the ZIP unpacks to more than 64 MiB")
    if "mod.json" not in files:
        raise Reject("mod.json must be at the top level of the ZIP, not inside a folder")
    try:
        with archive.open(files["mod.json"]) as stream:
            raw = stream.read(MAX_MANIFEST + 1)
        if len(raw) > MAX_MANIFEST:
            raise Reject("mod.json in the ZIP is larger than 1 MiB")
        manifest = read_manifest(raw.decode("utf-8-sig"), "mod.json in the ZIP")
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, OSError,
            EOFError, UnicodeDecodeError) as error:
        raise Reject("mod.json in the ZIP cannot be read") from error
    packed = listing_meta(manifest, mod_id, version)
    different = [field for field in META if packed[field] != meta[field]]
    if different:
        raise Reject("mod.json in the ZIP differs from mod.json at the release tag: " + ", ".join(different))
    for name in files:
        low = name.lower()
        if low.startswith("client/") or low.endswith(".client.dll"):
            raise Reject(f"client-side payload is not accepted: {name[:80]!r}")
        if low.endswith(NATIVE):
            raise Reject(f"native binaries are not accepted: {name[:80]!r}")
    top = [name for name in files if "/" not in name]
    assembly = manifest.get("assembly", mod_id + ".dll")
    if kind == "project":
        if assembly not in top:
            raise Reject(f"the repository has a server project, so the ZIP must contain the built {assembly!s:.80}")
    elif not any(name.lower().endswith(".cs") for name in top) or \
            any(name.lower().endswith((".dll", ".csproj")) for name in top):
        raise Reject("the repository holds loose scripts, so the ZIP must contain the .cs files at its "
                     "top level and no .dll or .csproj")
    if ("settings.json" in top) != settings:
        raise Reject("settings.json must be present in both the tagged mod folder and the ZIP, or in neither")
