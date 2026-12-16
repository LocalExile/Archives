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
MAX_MANIFEST = 128 << 10  # Waypoint ModCatalog and ModBridge refuse mod.json over 128 KiB
MAX_INDEX = 1 << 20
MAX_PATH = 240
MAX_DEPTH = 32
ROW = Draft202012Validator({"$ref": "#/$defs/mod", "$defs": SCHEMA["$defs"]})
CLIENT = Draft202012Validator(SCHEMA["$defs"]["mod"]["properties"]["nativeClient"])
ID = re.compile(SCHEMA["$defs"]["mod"]["properties"]["id"]["pattern"])
VERSION = re.compile(r"^(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})(?![\s\S])")
SEMVER = re.compile(
    r"^[vV]?(0|[1-9][0-9]{0,9})\.(0|[1-9][0-9]{0,9})\.(0|[1-9][0-9]{0,9})"
    r"(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?(?![\s\S])"
)
RESERVED_WIN = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)
BAD_WIN_CHARS = set('<>:"|?*\x7f/\\')
META = ("id", "name", "author", "description", "version", "kind", "depends", "leagues",
        "compatibleClientVersions")
FIELDS = {name.lower(): name for name in META + ("assembly", "enabled", "preload", "path", "type", "settings", "mods")}
# Paths are relative to payloadDir. Sprites instead reference virtual game textures.
CLIENT_FILES = {"replaces": None, "overlays": None, "datPatches": ".datpatch.json",
                "textPatches": ".textpatch.json", "animationPatches": ".animpatch.json"}
CLIENT_FIELDS = ("required", "sdkVersionRange", "supportedBuilds", "assembly", "rawAccess", "payloadDir",
                 *CLIENT_FILES, "spritePatches", "actionAliases", "bundleFile")
CLIENT_SUMMARY_ONLY = ("hasClientAssembly", "replacesCount", "datPatchesCount")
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


class ClientRelease(Reject):
    """An older server-only build cannot stand in for this client release."""


def check_keys(data, name):
    """Waypoint matches property names without regard to case, so spellings must be unambiguous."""
    seen = set()
    for key in data:
        if key.lower() in seen or FIELDS.get(key.lower(), key) != key:
            raise Reject(f"{name}: write the property {FIELDS.get(key.lower(), key)!r} exactly like that, once")
        seen.add(key.lower())


def _index_declares_client(data, mod_id):
    if not isinstance(data, dict) or mod_id is None:
        return False
    return any(
        isinstance(row, dict) and declares_client(row)
        and any(k.lower() == "id" and isinstance(v, str) and v.lower() == mod_id for k, v in row.items())
        for key, rows in data.items() if key.lower() == "mods" and isinstance(rows, list)
        for row in rows
    )


def read_manifest(text, name="mod.json", *, mod_id=None):
    duplicate = []

    def record_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result and not duplicate:
                duplicate.append(key)
            result[key] = value
        return result

    try:
        data = json.loads(text, object_pairs_hook=record_duplicates, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as error:
        raise Reject(f"{name} is not strict JSON (no comments, trailing commas or duplicate "
                     f"properties): {str(error)[:120]}") from error
    has_client = (_index_declares_client(data, mod_id) if mod_id is not None
                  else isinstance(data, dict) and declares_client(data))
    err = ClientRelease if has_client else Reject
    try:
        check_json(data)
    except (ValueError, RecursionError) as error:
        raise err(f"{name} is not strict JSON (no comments, trailing commas or duplicate "
                  f"properties): {str(error)[:120]}") from error
    if duplicate:
        raise err(f"{name} is not strict JSON (no comments, trailing commas or duplicate "
                  f"properties): duplicate property {duplicate[0]!r}")
    if not isinstance(data, dict):
        raise Reject(f"{name} must be a JSON object")
    return data


def _safe_segment(part):
    """True when one path component is safe on both Windows and Linux."""
    return (bool(part) and len(part) <= 255 and part not in (".", "..")
            and part == part.rstrip(". ")
            and not RESERVED_WIN.match(part)
            and not any(ord(char) < 32 or char in BAD_WIN_CHARS for char in part))


def _clean_segment(part):
    """Reject leading/non-ASCII whitespace and C1 controls refused by LECE path validators."""
    return part == part.strip() and not any(0x80 <= ord(char) <= 0x9f for char in part)


def _ordinal_key(text):
    """Approximate .NET OrdinalIgnoreCase without multi-character expansions such as ß -> SS."""
    return "".join(char.upper() if len(char.upper()) == 1 else char for char in text.strip())


def assembly_of(manifest, mod_id, name="mod.json"):
    """File name of the compiled server assembly, as Waypoint will look for it."""
    assembly = manifest.get("assembly", mod_id + ".dll")
    if not isinstance(assembly, str) or not assembly.lower().endswith(".dll") or not _safe_segment(assembly):
        raise Reject(f"{name}: assembly must be a plain file name ending in .dll")
    return assembly


def declares_client(data):
    return any(key.lower() == "nativeclient" for key in data)


def _valid_semver(text):
    match = SEMVER.match(text)
    if not match or any(int(match[i]) > 2147483647 for i in (1, 2, 3)):
        return False
    return match[4] is None or "" not in match[4].split(".")


def _valid_sdk_range(expr):
    """Match Waypoint/LECE SemVerRange.TryParse grammar."""
    if not isinstance(expr, str) or not expr.strip():
        return False
    clauses = [part.strip() for part in expr.split("||")]
    if not clauses or any(not part for part in clauses):
        return False
    ops = (">=", "<=", "==", ">", "<", "=", "^", "~")
    for clause in clauses:
        tokens = [token for token in re.split(r"[ ,]+", clause) if token]
        if not tokens:
            return False
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in ops:
                index += 1
                if index >= len(tokens):
                    return False
                token += tokens[index]
            index += 1
            if token in ("*", "x", "X"):
                continue
            for prefix in ops:
                if token.startswith(prefix):
                    token = token[len(prefix):]
                    break
            if not _valid_semver(token):
                return False
    return True


def _safe_rel_path(path, payload):
    if not isinstance(path, str) or not path or path.startswith("/") or path.endswith("/") or "\\" in path:
        return False
    if len(payload) + 1 + len(path) > MAX_PATH:
        return False
    parts = path.split("/")
    return len(parts) <= MAX_DEPTH and all(_safe_segment(part) for part in parts)


def _check_sprites(items, name):
    if not isinstance(items, list):
        raise ClientRelease(f"{name}: expected a nativeClient spritePatches array")
    seen = set()
    for sprite in items:
        if not isinstance(sprite, dict):
            raise ClientRelease(f"{name}: expected a spritePatches object")
        # Waypoint binds these fields case-insensitively. A second spelling can
        # otherwise override a checked value when the package is installed.
        fields = ("name", "texture", "x1", "y1", "x2", "y2")
        if (len({k.lower() for k in sprite}) != len(sprite)
                or any(k.lower() in fields and k not in fields for k in sprite)):
            raise ClientRelease(f"{name}: use exact lowercase spritePatches property names")
        label, texture = sprite.get("name"), sprite.get("texture")
        if (not isinstance(label, str) or not label.strip() or any(c in label for c in '"\r\n')
                or _ordinal_key(label) in seen):
            raise ClientRelease(f"{name}: invalid or duplicate spritePatches name")
        seen.add(_ordinal_key(label))
        if (not isinstance(texture, str) or not texture.strip() or ":" in texture
                or any(c in texture for c in '"\r\n')
                or any(part in ("", ".", "..") for part in texture.replace("\\", "/").split("/"))):
            raise ClientRelease(f"{name}: invalid spritePatches texture")
        coords = [sprite.get(k, 0) for k in ("x1", "y1", "x2", "y2")]
        x1, y1, x2, y2 = coords
        if (any(type(v) is not int or not 0 <= v <= 2147483647 for v in coords)
                or x2 < x1 or y2 < y1):
            raise ClientRelease(f"{name}: invalid spritePatches coordinates")


def _valid_action_id(value):
    return isinstance(value, str) and 0 < len(value) < 256 and all(32 < ord(c) < 127 for c in value)


def _check_action_aliases(items, name):
    if not isinstance(items, list):
        raise ClientRelease(f"{name}: expected a nativeClient actionAliases array")
    canonical = {k.lower(): k for k in ("newActionId", "baseActionId", "mode")}
    seen = set()
    for alias in items:
        if not isinstance(alias, dict):
            raise ClientRelease(f"{name}: expected an actionAliases object")
        if (len({k.lower() for k in alias}) != len(alias)
                or any(canonical.get(k.lower(), k) != k for k in alias)):
            raise ClientRelease(f"{name}: use exact camelCase actionAliases property names")
        new_id, base_id = alias.get("newActionId"), alias.get("baseActionId")
        if (not _valid_action_id(new_id) or not _valid_action_id(base_id)
                or new_id == base_id or new_id in seen):
            raise ClientRelease(f"{name}: invalid or duplicate actionAliases ID")
        seen.add(new_id)
        if "mode" in alias:
            mode = alias["mode"]
            if not (isinstance(mode, str) and mode.lower() in ("both", "ranged0", "ranged1")
                    or type(mode) is int and mode in (0, 1, 2)):
                raise ClientRelease(f"{name}: invalid actionAliases mode")


def client_summary(manifest, name):
    """Project only display/compatibility data. The ZIP is bound by its own digest."""
    if not declares_client(manifest):
        return None
    nc = manifest.get("nativeClient")
    if not isinstance(nc, dict) or sum(k.lower() == "nativeclient" for k in manifest) != 1:
        raise ClientRelease(f"{name}: expected one nativeClient object")
    canonical = {k.lower(): k for k in CLIENT_FIELDS}
    summary_only = {k.lower() for k in CLIENT_SUMMARY_ONLY}
    if (len({k.lower() for k in nc}) != len(nc)
            or any(canonical.get(k.lower(), k) != k for k in nc)
            or any(k.lower() in summary_only for k in nc)):
        raise ClientRelease(f"{name}: ambiguous nativeClient keys")
    if nc.get("rawAccess", False) is not False:
        raise ClientRelease(f"{name}: nativeClient RawAccess is not eligible")
    payload = nc.get("payloadDir", "client")
    if (not isinstance(payload, str) or not _safe_segment(payload) or not _clean_segment(payload)
            or payload.lower() in ("mod.json", "settings.json")):
        raise ClientRelease(f"{name}: nativeClient payloadDir must be one folder name")
    bundle = nc.get("bundleFile") if "bundleFile" in nc else None
    if "bundleFile" in nc:
        if (not isinstance(bundle, str) or not _safe_segment(bundle)
                or bundle.lower() in ("mod.json", "settings.json", payload.lower())
                or bundle.lower().endswith((".cs", ".dll", ".csproj"))):
            raise ClientRelease(f"{name}: nativeClient bundleFile must name a bundle file at the root of the ZIP")
    if "spritePatches" in nc:
        _check_sprites(nc["spritePatches"], name)
    if "actionAliases" in nc:
        _check_action_aliases(nc["actionAliases"], name)
    for field, suffix in CLIENT_FILES.items():
        if field in nc:
            items = nc[field]
            if (not isinstance(items, list) or len(items) > MAX_FILES
                    or any(not _safe_rel_path(v, payload) or (suffix and not v.lower().endswith(suffix))
                           or (field == "animationPatches" and not all(_clean_segment(p) for p in v.split("/")))
                           for v in items)):
                raise ClientRelease(f"{name}: invalid nativeClient {field} entries")
    summary = {k: nc[k] for k in ("required", "sdkVersionRange", "supportedBuilds", "assembly") if k in nc}
    summary.update(replacesCount=len(nc.get("replaces", [])), datPatchesCount=len(nc.get("datPatches", [])))
    builds = nc.get("supportedBuilds")
    client_assembly = summary.get("assembly")
    if (not isinstance(builds, list) or len(builds) > 64 or not CLIENT.is_valid(summary)
            or not _valid_sdk_range(summary["sdkVersionRange"])
            or (client_assembly is not None and (not _safe_segment(client_assembly)
                                                 or client_assembly.lower() in (payload.lower(), (bundle or "").lower())))):
        raise ClientRelease(f"{name}: nativeClient requires required, a valid SemVer sdkVersionRange, "
                            "supportedBuilds and a safe *.Client.dll name if an assembly is declared")
    return summary


def listing_meta(manifest, mod_id, version, name="mod.json"):
    """Catalogue metadata from a manifest that must describe exactly this ID and version."""
    client = client_summary(manifest, name)
    check_keys(manifest, name)
    if manifest.get("id") != mod_id:
        raise Reject(f"{name} id must be {mod_id!r}")
    if manifest.get("version") != version:
        raise Reject(f"{name} version must be {version!r} to match the release tag and ZIP name")
    if not VERSION.match(version):
        raise Reject(f"{name} version: {HINTS['version']} (no leading zeros)")
    for flag in ("enabled", "preload"):
        if flag in manifest and type(manifest[flag]) is not bool:
            raise Reject(f"{name}: {flag} must be true or false")
    kind = manifest.get("kind", "feature")
    meta = {"id": mod_id, "name": manifest.get("name"), "author": manifest.get("author"),
            "description": manifest.get("description", ""), "version": version,
            "kind": kind.lower() if isinstance(kind, str) else kind,
            "depends": manifest.get("depends", []), "leagues": manifest.get("leagues", "all"),
            "compatibleClientVersions": manifest.get("compatibleClientVersions")}
    for field in ("name", "author", "compatibleClientVersions"):
        if meta[field] is None:
            raise Reject(f"{name} needs {field}: {HINTS[field]}")
    server_assembly = assembly_of(manifest, mod_id, name)
    if client is not None:
        nc = manifest["nativeClient"]
        if (client.get("assembly") and server_assembly.lower() == client["assembly"].lower()
                or nc.get("payloadDir", "client").lower() == server_assembly.lower()
                or (nc.get("bundleFile") or "").lower() == server_assembly.lower()):
            raise ClientRelease(f"{name}: nativeClient declarations must stay separate from the server assembly")
        meta["nativeClient"] = client
    return meta


def read_index(text, name="mods.json", *, mod_id=None):
    """The rows of a collection index."""
    data = read_manifest(text, name, mod_id=mod_id)
    err = ClientRelease if _index_declares_client(data, mod_id) else Reject
    try:
        check_keys(data, name)
    except Reject as error:
        raise err(str(error)) from error
    rows = data.get("mods")
    if type(data.get("version")) is not int or data["version"] != 1 or not isinstance(rows, list):
        raise err(f'{name} must be {{"version": 1, "mods": [...]}}')
    return rows


def index_row(text, mod_id, name="mods.json", client=None):
    """Find a mod's single row in a collection index and check optional client metadata."""
    rows = read_index(text, name, mod_id=mod_id)
    mine = [row for row in rows if isinstance(row, dict)
            and any(k.lower() == "id" and isinstance(v, str) and v.lower() == mod_id for k, v in row.items())]
    if len(mine) != 1:
        err = ClientRelease if any(declares_client(row) for row in mine) else Reject
        raise err(f"{name} must list {mod_id} exactly once")
    if declares_client(mine[0]):
        info = mine[0].get("nativeClient")
        allowed = {k.lower(): k for k in CLIENT_FIELDS + CLIENT_SUMMARY_ONLY}
        if (client is None or not isinstance(info, dict) or not info
                or sum(k.lower() == "nativeclient" for k in mine[0]) != 1
                or len({k.lower() for k in info}) != len(info)
                or any(allowed.get(k.lower(), k) != k for k in info)
                or not (info.keys() & set(allowed.values()))
                or info.get("rawAccess", False) is not False
                or any(not isinstance(info[k], str) for k in ("payloadDir", "bundleFile") if k in info)
                or any(not isinstance(info[k], list) for k in ("spritePatches", "actionAliases") if k in info)
                or any(info[k] != client[k] or type(info[k]) is not type(client[k]) for k in info.keys() & client.keys())
                or "assembly" in info and "assembly" not in client
                or "hasClientAssembly" in info and info["hasClientAssembly"] is not ("assembly" in client)
                or any(not isinstance(info[k], list) or len(info[k]) != client[count_k]
                       for k, count_k in (("replaces", "replacesCount"), ("datPatches", "datPatchesCount")) if k in info)
                or any(not isinstance(info[k], list) or any(not isinstance(v, str) for v in info[k])
                       for k in CLIENT_FILES if k in info)):
            raise ClientRelease(f"{name} nativeClient disagrees with mod.json")
    return mine[0]


def check_index(text, mod_id, version, meta, name="mods.json", *, tagged_client=None):
    """A collection index must list the mod once and agree with its mod.json."""
    row = index_row(text, mod_id, name, meta.get("nativeClient"))
    # Collections may include full patch declarations instead of a compact
    # summary. Compare those to the tag without adding them to the feed.
    if tagged_client is not None and "nativeClient" in row:
        info = row["nativeClient"]
        for field in (*CLIENT_FILES, "spritePatches", "actionAliases"):
            if (field in info and json.dumps(info[field], sort_keys=True)
                    != json.dumps(tagged_client.get(field, []), sort_keys=True)):
                raise ClientRelease(f"{name} nativeClient disagrees with mod.json on {field}")
        if "payloadDir" in info and info["payloadDir"] != tagged_client.get("payloadDir", "client"):
            raise ClientRelease(f"{name} nativeClient disagrees with mod.json on payloadDir")
        if "bundleFile" in info and info["bundleFile"] != tagged_client.get("bundleFile"):
            raise ClientRelease(f"{name} nativeClient disagrees with mod.json on bundleFile")
    check_keys(row, name)
    for field, expected in (("id", mod_id), ("path", "mods/" + mod_id), ("version", version),
                            ("compatibleClientVersions", meta["compatibleClientVersions"])):
        if row.get(field) != expected:
            raise Reject(f"{name} disagrees with mod.json on {field} (expected {json.dumps(expected)[:80]})")


def check_row(row):
    """Reject a listing that the v1 catalogue would refuse, naming the field."""
    for field, limit in (("depends", 128), ("compatibleClientVersions", 64)):
        if isinstance(row.get(field), list) and len(row[field]) > limit:
            raise Reject(f"{field}: {HINTS[field]}")
    client = row.get("nativeClient")
    if isinstance(client, dict):
        builds = client.get("supportedBuilds")
        if isinstance(builds, list) and len(builds) > 64:
            raise Reject("nativeClient: too many supported builds")
        if any(type(client.get(k)) is not int for k in ("replacesCount", "datPatchesCount")):
            raise Reject("nativeClient: invalid LECE counts")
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
    at = data.rfind(b"PK\x05\x06", max(0, len(data) - 65557))
    if at < 0 or len(data) - at < 22:
        raise Reject("the asset is not a ZIP archive")
    if struct.unpack_from("<H", data, at + 20)[0] != len(data) - at - 22:
        raise Reject("the ZIP has an ambiguous end record")
    count, size, offset = struct.unpack_from("<HLL", data, at + 10)
    if data[max(0, at - 20):at][:4] == b"PK\x06\x07" or count == 0xFFFF or size == 0xFFFFFFFF or offset == 0xFFFFFFFF:
        raise Reject("ZIP64 archives are not accepted")
    if size > MAX_FILES * 1024:
        raise Reject("the ZIP directory is too large")
    return count


def _has_zip64_extra(extra):
    """True when a ZIP extra-field sequence contains a ZIP64 extended information block (0x0001)."""
    pos = 0
    while pos + 4 <= len(extra):
        header_id, size = struct.unpack_from("<HH", extra, pos)
        if header_id == 0x0001:
            return True
        pos += 4 + size
    return False


def _verify_entry(data, info, upper_bound, remaining, capture=False):
    """Verify an entry's local header, non-overlapping bounds, real decompressed size and CRC."""
    offset = info.header_offset
    if offset < 0 or offset + 30 > upper_bound or data[offset:offset + 4] != b"PK\x03\x04":
        raise Reject(f"{info.filename[:80]!r} in the ZIP has a damaged header")
    _, lfh_flags, lfh_method, _, _, lfh_crc, lfh_comp, lfh_uncomp, fname_len, extra_len = \
        struct.unpack_from("<HHHHHLLLHH", data, offset + 4)
    name_start = offset + 30
    extra_start = name_start + fname_len
    data_start = extra_start + extra_len
    data_end = data_start + info.compress_size
    if (info.compress_size < 0 or info.file_size < 0 or data_end > upper_bound
            or lfh_method != info.compress_type or (lfh_flags & 0x0869) != (info.flag_bits & 0x0869)):
        raise Reject(f"{info.filename[:80]!r} in the ZIP has a mismatched header")
    expected_sizes = (info.CRC, info.compress_size, info.file_size)
    if (lfh_crc, lfh_comp, lfh_uncomp) != expected_sizes and not (
            (info.flag_bits & 0x08) and (lfh_crc, lfh_comp, lfh_uncomp) == (0, 0, 0)):
        raise Reject(f"{info.filename[:80]!r} in the ZIP has a mismatched header")
    if _has_zip64_extra(data[extra_start:data_start]):
        raise Reject(f"ZIP64 and newer ZIP features are not accepted: {info.filename[:80]!r}")
    try:
        raw_name = info.orig_filename.encode("utf-8" if info.flag_bits & 0x800 else "cp437")
    except UnicodeEncodeError as error:
        raise Reject(f"unsafe path in ZIP: {info.filename[:80]!r}") from error
    if data[name_start:extra_start] != raw_name:
        raise Reject(f"{info.filename[:80]!r} in the ZIP has a mismatched header")
    view = memoryview(data)[data_start:data_end]
    if info.compress_type == zipfile.ZIP_STORED:
        if info.compress_size != info.file_size:
            raise Reject(f"{info.filename[:80]!r} in the ZIP has a mismatched size")
        if info.file_size > remaining:
            raise Reject("the ZIP unpacks to more than 64 MiB")
        if (zlib.crc32(view) & 0xFFFFFFFF) != info.CRC:
            raise Reject(f"{info.filename[:80]!r} in the ZIP is corrupted")
        return bytes(view) if capture else b""
    dec = zlib.decompressobj(-zlib.MAX_WBITS)
    pos, actual, crc, chunks = 0, 0, 0, []
    cap = min(info.file_size, remaining)
    try:
        while pos < len(view) or dec.unconsumed_tail:
            feed = dec.unconsumed_tail if dec.unconsumed_tail else view[pos:pos + 65536]
            if not dec.unconsumed_tail:
                pos += len(feed)
            out = dec.decompress(feed, min(65536, cap - actual + 1))
            actual += len(out)
            if actual > info.file_size or actual > remaining:
                raise Reject(f"{info.filename[:80]!r} in the ZIP unpacks larger than declared")
            if out:
                crc = zlib.crc32(out, crc)
                if capture:
                    chunks.append(out)
            if dec.eof:
                break
        if not dec.eof:
            out = dec.flush(min(65536, cap - actual + 1))
            actual += len(out)
            if actual > info.file_size or actual > remaining:
                raise Reject(f"{info.filename[:80]!r} in the ZIP unpacks larger than declared")
            if out:
                crc = zlib.crc32(out, crc)
                if capture:
                    chunks.append(out)
    except zlib.error as error:
        raise Reject(f"{info.filename[:80]!r} in the ZIP cannot be read") from error
    if not dec.eof or dec.unused_data or pos < len(view) or actual != info.file_size or (crc & 0xFFFFFFFF) != info.CRC:
        raise Reject(f"{info.filename[:80]!r} in the ZIP is corrupted or truncated")
    return b"".join(chunks) if capture else b""


def _managed(data):
    """True when a DLL is an IL-only .NET assembly: its CLR header and metadata are really there.

    This tells a .NET library from a native one. It is not a review of what the code does.
    """
    try:
        pe = struct.unpack_from("<L", data, 0x3C)[0]
        if data[:2] != b"MZ" or data[pe:pe + 4] != b"PE\0\0":
            return False
        sections, optional_size, chars = (
            struct.unpack_from("<H", data, pe + 6)[0],
            struct.unpack_from("<H", data, pe + 20)[0],
            struct.unpack_from("<H", data, pe + 22)[0],
        )
        if not chars & 0x2000:  # IMAGE_FILE_DLL
            return False
        optional = pe + 24
        if optional + optional_size + 40 * sections > len(data):
            return False
        directories = optional + {0x10B: 96, 0x20B: 112}[struct.unpack_from("<H", data, optional)[0]]
        if directories + 15 * 8 > optional + optional_size or struct.unpack_from("<L", data, directories - 4)[0] < 15:
            return False
        if struct.unpack_from("<LL", data, directories) != (0, 0):  # native export table
            return False

        def mapped(rva, size):
            """File bytes behind a virtual address range, or b'' when no section holds all of it."""
            if rva == 0 or size == 0:
                return b""
            for number in range(sections):
                address, stored, offset = struct.unpack_from("<LLL", data, optional + optional_size + 40 * number + 12)
                if address <= rva and rva + size <= address + stored and offset + rva - address + size <= len(data):
                    return data[offset + rva - address:offset + rva - address + size]
            return b""

        clr_rva, clr_size = struct.unpack_from("<LL", data, directories + 14 * 8)
        if clr_size < 72:
            return False
        clr = mapped(clr_rva, 72)
        if len(clr) != 72 or struct.unpack_from("<L", clr)[0] != 72:
            return False
        flags = struct.unpack_from("<L", clr, 16)[0]
        if not flags & 0x1 or flags & 0x10:  # require IL-only, reject native entrypoint
            return False
        meta_rva, meta_size = struct.unpack_from("<LL", clr, 8)
        if meta_size < 20:
            return False
        meta = mapped(meta_rva, meta_size)
        if len(meta) != meta_size or meta[:4] != b"BSJB":
            return False
        ver_len = struct.unpack_from("<L", meta, 12)[0]
        ver_padded = (ver_len + 3) & ~3
        pos = 16 + ver_padded + 4
        if pos > meta_size:
            return False
        streams = struct.unpack_from("<H", meta, pos - 2)[0]
        if streams == 0:
            return False
        parsed_streams = []
        for _ in range(streams):
            if pos + 12 > meta_size:
                return False
            s_off, s_size = struct.unpack_from("<LL", meta, pos)
            nul = meta.find(b"\0", pos + 8, min(meta_size, pos + 40))
            if nul <= pos + 8 or s_off + s_size > meta_size:
                return False
            s_name = meta[pos + 8:nul]
            if not all(32 <= byte < 127 for byte in s_name):
                return False
            parsed_streams.append((s_off, s_size, s_name))
            pos = (nul + 4) & ~3
            if pos > meta_size:
                return False
        if any(s_size > 0 and s_off < pos for s_off, s_size, _ in parsed_streams):
            return False
        return any(s_name in (b"#~", b"#-") and s_size >= 24 for _, s_size, s_name in parsed_streams)
    except (struct.error, KeyError):
        return False


def inspect_package(data, mod_id, version, meta, kind, settings, assembly, source="mod.json at the release tag",
                    tagged_client=None):
    """Check a downloaded release ZIP against its tagged metadata without extracting it."""
    declared = _entry_count(data)
    if not 0 < declared <= MAX_FILES:
        raise Reject(f"the ZIP must hold 1 to {MAX_FILES} entries")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError, NotImplementedError, OSError, struct.error, OverflowError) as error:
        raise Reject("the asset is not a readable ZIP archive") from error
    if len(infos) != declared:
        raise Reject("the ZIP does not hold the number of entries it declares")
    client_assembly = meta.get("nativeClient", {}).get("assembly")
    # Check client payload markers across all entries before ordinary path or header faults can mask them.
    for info in infos:
        raw_name = info.filename
        norm = raw_name.replace("\\", "/")
        parts = norm.lstrip("/").rstrip("/").split("/")
        if tagged_client is None and parts[0].lower() == "client" and (norm.endswith("/") or len(parts) > 1):
            raise ClientRelease(f"client-side payload is not accepted: {raw_name[:80]!r}")
        if not norm.endswith("/") and norm.lower().endswith(".client.dll") and raw_name != client_assembly:
            raise ClientRelease(f"client-side payload is not accepted: {raw_name[:80]!r}")
    files, seen, folders, total = {}, set(), set(), 0
    for info in infos:
        name = info.filename
        if "\\" in name:
            raise Reject(f"unsafe path in ZIP (uses backslashes; zip with 7-Zip, zip or PowerShell 7): {name[:80]!r}")
        if info.orig_filename != name or name.startswith("/") or len(name) > MAX_PATH:
            raise Reject(f"unsafe path in ZIP: {name[:80]!r}")
        parts = name.rstrip("/").split("/")
        depth = len(parts) - (0 if name.endswith("/") else 1)
        if depth > MAX_DEPTH or not all(_safe_segment(part) for part in parts):
            raise Reject(f"unsafe path in ZIP: {name[:80]!r}")
        mode = info.external_attr >> 16
        kind_bits = stat.S_IFMT(mode)
        bad_mode = kind_bits and (not stat.S_ISDIR(mode) if name.endswith("/") else not stat.S_ISREG(mode))
        if info.flag_bits & 0x61 or bad_mode:
            raise Reject(f"encrypted entries and links are not accepted: {name[:80]!r}")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Reject(f"only stored or deflated ZIP entries are accepted: {name[:80]!r}")
        if info.extract_version > 20 or _has_zip64_extra(info.extra):
            raise Reject(f"ZIP64 and newer ZIP features are not accepted: {name[:80]!r}")
        if name.endswith("/") and info.file_size != 0:
            raise Reject(f"directory entry carries data in ZIP: {name[:80]!r}")
        if "/".join(parts).lower() in seen:
            raise Reject(f"duplicate path in ZIP: {name[:80]!r}")
        seen.add("/".join(parts).lower())
        folders.update("/".join(parts[:depth]).lower() for depth in range(1, len(parts)))
        total += info.file_size
        if not name.endswith("/"):
            files[name] = info
    if client_assembly and (client_assembly not in files or assembly.lower() == client_assembly.lower()):
        raise ClientRelease("nativeClient assembly must exist separately from the server assembly")
    early_error = None
    for name in files:
        if name.lower() == "client":
            early_error = Reject(f"client-side payload is not accepted: {name[:80]!r}")
            break
    if early_error is None:
        clash = next((name for name in files if name.lower() in folders), None)
        if clash:
            early_error = Reject(f"a file and a folder share one name in the ZIP: {clash[:80]!r}")
    if early_error is None and total > MAX_ZIP:
        early_error = Reject("the ZIP unpacks to more than 64 MiB")
    if "mod.json" not in files:
        if early_error is not None:
            raise early_error
        raise Reject("mod.json must be at the top level of the ZIP, not inside a folder "
                     "(zip the files, not the folder that holds them)")
    if files["mod.json"].file_size > MAX_MANIFEST:
        if early_error is not None:
            raise early_error
        raise Reject("mod.json in the ZIP is larger than 128 KiB")

    # Compute non-overlapping entry boundaries from sorted header offsets and the central directory start.
    ordered = sorted(infos, key=lambda item: item.header_offset)
    if ordered[0].header_offset < 0 or archive.start_dir < 0 or archive.start_dir > len(data):
        raise Reject("the ZIP has damaged entry offsets")
    bounds = {}
    for index, item in enumerate(ordered):
        upper = ordered[index + 1].header_offset if index + 1 < len(ordered) else archive.start_dir
        if upper <= item.header_offset:
            raise Reject(f"{item.filename[:80]!r} in the ZIP overlaps another entry")
        bounds[id(item)] = upper

    # Inspect the bounded root mod.json before failing on ordinary packaging errors so packaged
    # nativeClient declarations still prevent fallback to stale server-only versions.
    manifest_info = files["mod.json"]
    if early_error is not None:
        try:
            raw_manifest = _verify_entry(data, manifest_info, bounds[id(manifest_info)], MAX_MANIFEST, capture=True)
            manifest = read_manifest(raw_manifest.decode("utf-8-sig"), "mod.json in the ZIP")
        except ClientRelease:
            raise
        except (Reject, UnicodeDecodeError):
            raise early_error
        if declares_client(manifest) or json.dumps(manifest.get("nativeClient"), sort_keys=True) != json.dumps(tagged_client, sort_keys=True):
            raise ClientRelease(f"nativeClient in the ZIP differs from {source}"
                                if json.dumps(manifest.get("nativeClient"), sort_keys=True) != json.dumps(tagged_client, sort_keys=True)
                                else str(early_error))
        raise early_error

    # Verify every entry's header, real decompressed size and CRC; capture only mod.json and DLLs.
    remaining, raw_manifest, dlls = MAX_ZIP, b"", {}
    for info in infos:
        name = info.filename
        low = name.lower()
        need = name == "mod.json" or (not name.endswith("/") and low.endswith(".dll"))
        content = _verify_entry(data, info, bounds[id(info)], remaining, capture=need)
        remaining -= info.file_size
        if name == "mod.json":
            raw_manifest = content
        elif need:
            dlls[name] = content

    try:
        manifest = read_manifest(raw_manifest.decode("utf-8-sig"), "mod.json in the ZIP")
    except UnicodeDecodeError as error:
        raise Reject("mod.json in the ZIP is not UTF-8 text") from error
    if json.dumps(manifest.get("nativeClient"), sort_keys=True) != json.dumps(tagged_client, sort_keys=True):
        raise ClientRelease(f"nativeClient in the ZIP differs from {source}")
    packed = listing_meta(manifest, mod_id, version, "mod.json in the ZIP")
    if tagged_client is not None:
        payload = tagged_client.get("payloadDir", "client")
        if any("/" not in n and n.lower() == payload.lower() for n in files):
            raise ClientRelease("nativeClient payloadDir cannot name a file at the root of the ZIP")
        if "bundleFile" in tagged_client and tagged_client["bundleFile"] not in files:
            raise ClientRelease("nativeClient bundleFile must name a file at the root of the ZIP")
        for field in CLIENT_FILES:
            for path in tagged_client.get(field, []):
                if payload + "/" + path not in files:
                    raise ClientRelease(f"missing nativeClient {field} file: {path[:80]!r}")
        has_assets = any(n.startswith(payload + "/") for n in files)
        if not client_assembly and not has_assets:
            raise ClientRelease("nativeClient needs a managed client assembly or client assets")
    # A packaged client declaration takes precedence over ordinary binary rejection.
    for name in files:
        if name.lower().endswith(NATIVE):
            raise Reject(f"native binaries are not accepted (only .NET assemblies): {name[:80]!r}")
    different = [field for field in META if packed[field] != meta[field]]
    if assembly_of(manifest, mod_id, "mod.json in the ZIP") != assembly:
        different.append("assembly")
    if different:
        raise Reject(f"mod.json in the ZIP differs from {source}: " + ", ".join(different))
    for name, content in dlls.items():
        if not _managed(content):
            raise Reject(f"native binaries are not accepted (only .NET assemblies): {name[:80]!r}")
    top = [name for name in files if "/" not in name]
    excluded_top = set()
    if tagged_client is not None:
        excluded_top.add(tagged_client.get("payloadDir", "client").lower())
        if client_assembly:
            excluded_top.add(client_assembly.lower())
        if "bundleFile" in tagged_client:
            excluded_top.add(tagged_client["bundleFile"].lower())
    server_top = [name for name in top if name.lower() not in excluded_top]
    if kind == "project":
        if assembly not in server_top:
            raise Reject(f"the repository has a server project (.csproj), so the ZIP must contain the built "
                         f"{assembly[:80]} at its top level, with exactly that name (case matters)")
    elif not any(name.lower().endswith(".cs") for name in server_top) or \
            any(name.lower().endswith((".dll", ".csproj")) for name in files if name != client_assembly):
        raise Reject("the repository holds loose scripts, so the ZIP must contain the .cs files at its top "
                     "level (move them out of Server/ when zipping) and no .dll or .csproj "
                     "(other than a declared nativeClient assembly)")
    if ("settings.json" in server_top) != settings:
        raise Reject("settings.json must be present in both the mod folder and the ZIP, or in neither")
