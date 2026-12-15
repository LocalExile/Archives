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
FIELDS = {name.lower(): name for name in META + ("assembly", "path", "type", "settings", "mods")}
NATIVE = (".exe", ".so", ".dylib", ".sys")
HINTS = {
    "id": "use 1 to 128 lowercase letters, digits, '.', '_' or '-', starting with a letter or digit, "
          "with no '..', no trailing '.', and not a reserved Windows name such as con or nul",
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


def check_keys(data, name):
    """Waypoint matches property names without regard to case, so spellings must be unambiguous."""
    seen = set()
    for key in data:
        if key.lower() in seen or FIELDS.get(key.lower(), key) != key:
            raise Reject(f"{name}: write the property {FIELDS.get(key.lower(), key)!r} exactly like that, once")
        seen.add(key.lower())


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


def assembly_of(manifest, mod_id, name="mod.json"):
    """File name of the compiled server assembly, as Waypoint will look for it."""
    assembly = manifest.get("assembly", mod_id + ".dll")
    if not isinstance(assembly, str) or not re.fullmatch(r"[^/\\:\x00-\x1f]+\.dll", assembly, re.I):
        raise Reject(f"{name}: assembly must be a plain file name ending in .dll")
    return assembly


def listing_meta(manifest, mod_id, version, name="mod.json"):
    """Catalogue metadata from a manifest that must describe exactly this ID and version."""
    if any(key.lower() == "nativeclient" for key in manifest):
        raise Reject(f"{name} declares nativeClient; client-side mods are not listed by community discovery")
    check_keys(manifest, name)
    if manifest.get("id") != mod_id:
        raise Reject(f"{name} id must be {mod_id!r}")
    if manifest.get("version") != version:
        raise Reject(f"{name} version must be {version!r} to match the release tag and ZIP name")
    kind = manifest.get("kind", "feature")
    meta = {"id": mod_id, "name": manifest.get("name"), "author": manifest.get("author"),
            "description": manifest.get("description", ""), "version": version,
            "kind": kind.lower() if isinstance(kind, str) else kind,
            "depends": manifest.get("depends", []), "leagues": manifest.get("leagues", "all"),
            "compatibleClientVersions": manifest.get("compatibleClientVersions")}
    for field in ("name", "author", "compatibleClientVersions"):
        if meta[field] is None:
            raise Reject(f"{name} needs {field}: {HINTS[field]}")
    assembly_of(manifest, mod_id, name)
    return meta


def read_index(text, name="mods.json"):
    """The rows of a collection index."""
    data = read_manifest(text, name)
    check_keys(data, name)
    rows = data.get("mods")
    if type(data.get("version")) is not int or data["version"] != 1 or not isinstance(rows, list):
        raise Reject(f'{name} must be {{"version": 1, "mods": [...]}}')
    return rows


def check_index(text, mod_id, version, meta, name="mods.json"):
    """A collection index must list the mod once and agree with its mod.json."""
    rows = read_index(text, name)
    mine =[row for row in rows if isinstance(row, dict) and row.get("id") == mod_id]
    if len(mine) != 1:
        raise Reject(f"{name} must list {mod_id} exactly once")
    if any(key.lower() == "nativeclient" for key in mine[0]):
        raise Reject(f"{name} declares nativeClient; client-side mods are not listed")
    check_keys(mine[0], name)
    for field, expected in (("path", "mods/" + mod_id), ("version", version),
                            ("compatibleClientVersions", meta["compatibleClientVersions"])):
        if mine[0].get(field) != expected:
            raise Reject(f"{name} disagrees with mod.json on {field} (expected {json.dumps(expected)[:80]})")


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
        raise Reject("no server project (.csproj) or scripts (.cs) in the mod folder or its Server/ folder "
                     "(names are case-sensitive)")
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


def _managed(data):
    """True when a DLL is an IL-only .NET assembly: its CLR header and metadata are really there.

    This tells a .NET library from a native one. It is not a review of what the code does.
    """
    try:
        pe = struct.unpack_from("<L", data, 0x3C)[0]
        if data[:2] != b"MZ" or data[pe:pe + 4] != b"PE\0\0":
            return False
        sections, optional_size = struct.unpack_from("<H", data, pe + 6)[0], struct.unpack_from("<H", data, pe + 20)[0]
        optional = pe + 24
        directories = optional + {0x10B: 96, 0x20B: 112}[struct.unpack_from("<H", data, optional)[0]]
        if struct.unpack_from("<L", data, directories - 4)[0] < 15:
            return False

        def mapped(rva, size):
            """File bytes behind a virtual address range, or b'' when no section holds all of it."""
            for number in range(sections):
                address, stored, offset = struct.unpack_from("<LLL", data, optional + optional_size + 40 * number + 12)
                if address <= rva and rva + size <= address + stored:
                    chunk = data[offset + rva - address:offset + rva - address + size]
                    return chunk if len(chunk) == size else b""
            return b""

        clr = mapped(*struct.unpack_from("<L", data, directories + 14 * 8), 72)
        if len(clr) != 72 or struct.unpack_from("<L", clr)[0] != 72 or not struct.unpack_from("<L", clr, 16)[0] & 1:
            return False
        return mapped(struct.unpack_from("<L", clr, 8)[0], 4) == b"BSJB"
    except (struct.error, KeyError):
        return False


def inspect_package(data, mod_id, version, meta, kind, settings, assembly, source="mod.json at the release tag"):
    """Check a downloaded release ZIP against its tagged metadata without extracting it."""
    declared = _entry_count(data)
    if not 0 < declared <= MAX_FILES:
        raise Reject(f"the ZIP must hold 1 to {MAX_FILES} entries")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError, OSError, struct.error) as error:
        raise Reject("the asset is not a readable ZIP archive") from error
    if len(infos) != declared:
        raise Reject("the ZIP does not hold the number of entries it declares")
    files, seen, folders, total = {}, set(), set(), 0
    for info in infos:
        name = info.filename
        parts = name.rstrip("/").split("/")
        # Python rewrites some stored names (backslashes, NUL); any such difference is ambiguous between readers.
        if (info.orig_filename != name or "\\" in name or name.startswith("/") or ":" in name
                or any(part in ("", ".", "..") or part != part.rstrip(". ") for part in parts)
                or any(ord(char) < 32 for char in name)):
            raise Reject(f"unsafe path in ZIP: {name[:80]!r}")
        if info.flag_bits & 1 or stat.S_ISLNK(info.external_attr >> 16):
            raise Reject(f"encrypted entries and links are not accepted: {name[:80]!r}")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Reject(f"only stored or deflated ZIP entries are accepted: {name[:80]!r}")
        if info.extract_version > 20:  # 45 marks ZIP64 fields, which ordinary tools only write for huge files
            raise Reject(f"ZIP64 and newer ZIP features are not accepted: {name[:80]!r}")
        if "/".join(parts).lower() in seen:
            raise Reject(f"duplicate path in ZIP: {name[:80]!r}")
        seen.add("/".join(parts).lower())
        folders.update("/".join(parts[:depth]).lower() for depth in range(1, len(parts)))
        if parts[0].lower() == "client":
            raise Reject(f"client-side payload is not accepted: {name[:80]!r}")
        total += info.file_size
        if not name.endswith("/"):
            files[name] = info
    clash = next((name for name in files if name.lower() in folders), None)
    if clash:
        raise Reject(f"a file and a folder share one name in the ZIP: {clash[:80]!r}")
    if total > MAX_ZIP:
        raise Reject("the ZIP unpacks to more than 64 MiB")
    if "mod.json" not in files:
        raise Reject("mod.json must be at the top level of the ZIP, not inside a folder "
                     "(zip the files, not the folder that holds them)")

    def head(name, limit):
        try:
            with archive.open(files[name]) as stream:
                # Never ask for more than the entry declares: zipfile inflates up to the amount requested.
                return stream.read(min(limit, files[name].file_size))
        except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, OSError, EOFError) as error:
            raise Reject(f"{name[:80]!r} in the ZIP cannot be read") from error

    if files["mod.json"].file_size > MAX_MANIFEST:
        raise Reject("mod.json in the ZIP is larger than 1 MiB")
    raw = head("mod.json", MAX_MANIFEST)
    try:
        manifest = read_manifest(raw.decode("utf-8-sig"), "mod.json in the ZIP")
    except UnicodeDecodeError as error:
        raise Reject("mod.json in the ZIP is not UTF-8 text") from error
    packed = listing_meta(manifest, mod_id, version, "mod.json in the ZIP")
    different = [field for field in META if packed[field] != meta[field]]
    if assembly_of(manifest, mod_id, "mod.json in the ZIP") != assembly:
        different.append("assembly")
    if different:
        raise Reject(f"mod.json in the ZIP differs from {source}: " + ", ".join(different))
    for name in files:
        low = name.lower()
        if low.endswith(".client.dll"):
            raise Reject(f"client-side payload is not accepted: {name[:80]!r}")
        # Reading a whole DLL is bounded by its declared size, and those were added up against 64 MiB above.
        if low.endswith(NATIVE) or low.endswith(".dll") and not _managed(head(name, MAX_ZIP)):
            raise Reject(f"native binaries are not accepted (only .NET assemblies): {name[:80]!r}")
    top = [name for name in files if "/" not in name]
    if kind == "project":
        if assembly not in top:
            raise Reject(f"the repository has a server project (.csproj), so the ZIP must contain the built "
                         f"{assembly[:80]} at its top level, with exactly that name (case matters)")
    elif not any(name.lower().endswith(".cs") for name in top) or \
            any(name.lower().endswith((".dll", ".csproj")) for name in files):
        raise Reject("the repository holds loose scripts, so the ZIP must contain the .cs files at its top "
                     "level (move them out of Server/ when zipping) and no .dll or .csproj")
    if ("settings.json" in top) != settings:
        raise Reject("settings.json must be present in both the mod folder and the ZIP, or in neither")
