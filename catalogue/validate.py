"""Offline validation of a complete community catalogue, including cross-entry rules."""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from jsonschema import Draft202012Validator

from feed import MAX_BYTES, Oversize

ROOT = Path(__file__).parent
SCHEMA = json.loads((ROOT / "catalogue.schema.json").read_text("utf-8"))
Draft202012Validator.check_schema(SCHEMA)
VALIDATOR = Draft202012Validator(SCHEMA)


def listings(snapshot):
    """One identity space across the server list and optional versioned LECE extension."""
    return snapshot["mods"] + snapshot.get("leceV1", []) if snapshot else []


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate property {key!r}")
        result[key] = value
    return result


def invalid_constant(token):
    raise ValueError(token)


def check_json(value, depth=0):
    # Keep extension fields within the same JSON limits as Waypoint.
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, (list, dict)):
        if depth >= 64:
            raise ValueError("maximum nesting depth is 64")
        if isinstance(value, dict):
            for key in value:
                key.encode("utf-8")
            value = value.values()
        for item in value:
            check_json(item, depth + 1)


def read_catalogue(text):
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise Oversize("catalogue exceeds Waypoint's 10 MiB UTF-8 limit")
    try:
        data = json.loads(text, object_pairs_hook=unique_object,
                          parse_constant=invalid_constant)
    except RecursionError as error:
        raise ValueError("maximum nesting depth is 64") from error
    check_json(data)
    # Bound array lengths before jsonschema uniqueItems can fall back to O(n^2) comparisons.
    if isinstance(data, dict) and isinstance(data.get("mods"), list):
        if not isinstance(data.get("leceV1", []), list):
            raise ValueError("leceV1 must be an array")
        if len(data["mods"]) + len(data.get("leceV1", [])) > 10000:
            raise ValueError("$.mods: exceeds 10000 listings")
        for index, mod in enumerate(listings(data)):
            if isinstance(mod, dict):
                client = mod.get("nativeClient")
                if isinstance(client, dict):
                    builds = client.get("supportedBuilds")
                    if isinstance(builds, list) and len(builds) > 64:
                        raise ValueError("Too many supported builds")
                    if any(type(client.get(k)) is not int for k in ("replacesCount", "datPatchesCount")):
                        raise ValueError("Invalid LECE counts")
                for field, limit in (("depends", 128), ("compatibleClientVersions", 64)):
                    if isinstance(mod.get(field), list) and len(mod[field]) > limit:
                        raise ValueError(f"mods[{index}].{field}: exceeds {limit} items")
    error = next(VALIDATOR.iter_errors(data), None)
    if error:
        raise ValueError(f"{error.json_path}: {error.message[:240]}")
    if type(data["version"]) is not int:
        raise ValueError("version must be an integer")
    datetime.strptime(data["generatedUtc"], "%Y-%m-%dT%H:%M:%SZ")
    repos, names, owners, logins = {}, {}, {}, {}
    keys, releases, assets = set(), set(), set()
    for index, mod in enumerate(listings(data)):
        repo, owner = mod["repositoryId"], mod["ownerId"]
        name = mod["repository"].lower()
        login = name.split("/")[0]
        identity = (name, owner, mod["layout"])
        key = (repo, mod["id"])
        if any(type(mod[k]) is not int for k in ("repositoryId", "ownerId", "releaseId", "assetId")):
            raise ValueError(f"mods[{index}]: expected integer IDs")
        if any(k in mod and type(mod[k]) is not int for k in ("zipBytes", "downloadCount")):
            raise ValueError(f"mods[{index}]: expected integer release metadata")
        if "publishedUtc" in mod:
            datetime.strptime(mod["publishedUtc"], "%Y-%m-%dT%H:%M:%SZ")
        if repo == 1449354012 or name == "localexile/localexile-mods" or mod["id"] in mod["depends"]:
            raise ValueError(f"mods[{index}]: official repository or self-dependency")
        if owners.setdefault(owner, login) != login or logins.setdefault(login, owner) != owner:
            raise ValueError(f"mods[{index}]: inconsistent publisher identity")
        if mod["releaseId"] in releases or mod["assetId"] in assets:
            raise ValueError(f"mods[{index}]: reused release or asset")
        releases.add(mod["releaseId"])
        assets.add(mod["assetId"])
        if key in keys or (repo in repos and mod["layout"] == "single"):
            raise ValueError(f"mods[{index}]: duplicate listing or multiple root mods")
        if repos.setdefault(repo, identity) != identity or names.setdefault(name, repo) != repo:
            raise ValueError(f"mods[{index}]: inconsistent repository identity")
        keys.add(key)
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalogue", type=Path, help="Catalogue JSON file")
    args = parser.parse_args(argv)
    try:
        snapshot = read_catalogue(args.catalogue.read_bytes().decode("utf-8"))
    except (ValueError, OSError) as error:
        sys.exit(f"Invalid catalogue: {error}")
    print(f"Valid v1 catalogue, {len(listings(snapshot))} listings")


if __name__ == "__main__":
    main()
