"""Discover community mods by GitHub topic and generate a catalogue v1 snapshot.

run    scan GitHub (or restore offline) and write catalogue.json, state.json and a report
check  tell an author whether a repository, or a local mod folder and ZIP, qualifies
"""
import argparse
import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

import github
import mods
from github import Fatal, GitHub, NotFound, TooLarge, Unavailable
from mods import Reject
from validate import listings, SCHEMA, check_json, read_catalogue, unique_object

ROOT = Path(__file__).parent
TOPIC = "localexile-mod"
REPOSITORY = re.compile(SCHEMA["$defs"]["mod"]["properties"]["repository"]["pattern"])
TAG = re.compile(r"(.+)-v((?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8}))")
DIGEST = re.compile(r"[0-9a-f]{64}")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
ISO_STAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?"
    r"(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?)"
)
MAX_ID = (1 << 63) - 1
OPTIONAL = ("publishedUtc", "zipBytes", "downloadCount", "notes")
MAX_NOTES = 4096
NOTES_STRIP = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ud800-\udfff]")
RULES_VERSION = 5      # bump whenever validation semantics change so cached verdicts revalidate
MAX_COLLECTION = 500   # a collection index listing more mods than this is refused
MAX_RELEASE_PAGES = 20  # newest 1000 releases of one repository
MAX_TRIES = 3          # newest releases examined per mod in one run
GONE_RUNS = 2          # "not found" answers before a listing is removed
RETAIN_DAYS = 7        # how long a listing survives without a successful recheck


class Skip(Exception):
    """A whole repository is not listed. status says why in one word."""

    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status


class Excluded(Reject):
    """A maintainer exclusion, as opposed to a defect the author can fix."""


class RunFailed(Exception):
    """The run must not replace the previous snapshot."""

    def __init__(self, message, report=None):
        super().__init__(message)
        self.report = report


# ---- maintainer policy -------------------------------------------------------------------

def load_policy(path):
    """Read exclusions and trusted identities. A malformed policy stops the run."""
    def number(value):
        if type(value) is not int or not 1 <= value <= MAX_ID:
            raise ValueError(f"expected a positive integer, got {value!r}")
        return value

    data = json.loads(Path(path).read_text("utf-8"), object_pairs_hook=unique_object)
    check_json(data)
    fields = {"officialRepositoryIds", "allowedForkIds", "exclude"}
    if not isinstance(data, dict) or set(data) != fields or not all(isinstance(data[k], list) for k in fields):
        raise ValueError("policy must contain exactly three arrays: officialRepositoryIds, allowedForkIds, exclude")
    policy = {"official": {number(v) for v in data["officialRepositoryIds"]},
              "forks": {number(v) for v in data["allowedForkIds"]},
              "repos": {}, "mods": {}, "releaseId": {}, "assetId": {}, "sha256": {}}
    for rule in data["exclude"]:
        if not isinstance(rule, dict):
            raise ValueError("each exclusion must be an object")
        reason = rule.get("reason")
        keys = set(rule) - {"reason"}
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"exclusion needs a reason: {rule!r}")
        if keys == {"repositoryId"}:
            policy["repos"][number(rule["repositoryId"])] = reason
        elif (keys == {"repositoryId", "mod"} and isinstance(rule["mod"], str)
              and mods.ID.fullmatch(rule["mod"])):
            policy["mods"][number(rule["repositoryId"]), rule["mod"]] = reason
        elif keys in ({"releaseId"}, {"assetId"}):
            policy[keys.pop()][number(next(v for k, v in rule.items() if k != "reason"))] = reason
        elif keys == {"sha256"} and isinstance(rule["sha256"], str) and DIGEST.fullmatch(rule["sha256"]):
            policy["sha256"][rule["sha256"]] = reason
        else:
            raise ValueError(f"unrecognised exclusion: {rule!r}")
    return policy


def excluded(policy, row):
    """Why maintainers keep this listing out, or None. Applied to every row of every snapshot."""
    if row["repositoryId"] in policy["official"]:
        return "official mods are served by the LocalExile-Mods feed"
    for reason in (policy["repos"].get(row["repositoryId"]), policy["mods"].get((row["repositoryId"], row["id"])),
                   policy["releaseId"].get(row["releaseId"]), policy["assetId"].get(row["assetId"]),
                   policy["sha256"].get(row["sha256"])):
        if reason:
            return "excluded by maintainers: " + reason
    return None


# ---- one repository ----------------------------------------------------------------------

def fetch_text(gh, path, what, limit=mods.MAX_MANIFEST):
    try:
        return gh.get(path, accept=github.RAW, limit=limit).decode("utf-8-sig")
    except NotFound:
        return None
    except TooLarge as error:
        size = "1 MiB" if limit == mods.MAX_INDEX else "128 KiB"
        raise Reject(f"{what} is larger than {size}") from error
    except UnicodeDecodeError as error:
        raise Reject(f"{what} is not UTF-8 text") from error


def list_files(gh, path):
    try:
        items = gh.json(path)
    except NotFound:
        return []
    except TooLarge as error:
        raise Reject("the mod folder holds too many files to check") from error
    if not isinstance(items, list):
        return []
    if len(items) >= 1000:
        raise Reject("the mod folder holds too many files to check")
    return [item["name"] for item in items
            if isinstance(item, dict) and item.get("type") == "file" and isinstance(item.get("name"), str)]


def identity(meta):
    """Stable identity of a repository from GitHub's own answer, never from mod metadata."""
    try:
        name, repo, owner = meta["full_name"], meta["id"], meta["owner"]["id"]
        login = meta["owner"]["login"]
    except (KeyError, TypeError) as error:
        raise Unavailable("GitHub returned an incomplete repository record") from error
    if (type(repo) is not int or type(owner) is not int or not 1 <= repo <= MAX_ID or not 1 <= owner <= MAX_ID
            or not isinstance(name, str) or not isinstance(login, str)):
        raise Unavailable("GitHub returned an incomplete repository record")
    if not REPOSITORY.match(name) or name.split("/")[0] != login:
        raise Skip("invalid", mods.HINTS["repository"])
    return name, repo, owner


def gate(meta, policy, require_topic=True):
    """Raise Skip unless this repository may be listed at all."""
    name, repo, _ = identity(meta)
    if (any(type(meta.get(k)) is not bool for k in ("private", "fork", "archived", "disabled"))
            or not isinstance(meta.get("topics"), list)):
        raise Unavailable("GitHub returned an incomplete repository record")  # never read as an opt-out
    if repo in policy["official"] or name.lower() == "localexile/localexile-mods":
        raise Skip("official", "official mods are served by the LocalExile-Mods feed, not the community catalogue")
    if repo in policy["repos"]:
        raise Skip("excluded", "excluded by maintainers: " + policy["repos"][repo])
    if meta["private"] or meta.get("visibility", "public") != "public":
        raise Skip("private", "the repository is not public")
    if meta.get("disabled"):
        raise Skip("disabled", "GitHub has disabled the repository")
    if meta.get("archived"):
        raise Skip("archived", "archived repositories are not listed")
    if meta.get("fork") and repo not in policy["forks"]:
        raise Skip("fork", "forks are not listed unless maintainers approve the fork as an independent mod")
    if require_topic and TOPIC not in meta["topics"]:
        raise Skip("opted-out", f"the repository does not have the {TOPIC} topic")


def _release_record(item):
    assets = item.get("assets") if isinstance(item, dict) else None
    # An incomplete record is GitHub's problem, never evidence against the author.
    if (not isinstance(assets, list) or type(item.get("id")) is not int
            or not isinstance(item.get("tag_name"), str)
            or type(item.get("draft")) is not bool or type(item.get("prerelease")) is not bool
            or not all(isinstance(a, dict) and type(a.get("id")) is int
                       and isinstance(a.get("name"), str)
                       and isinstance(a.get("state"), str) and type(a.get("size")) is int
                       for a in assets)):
        raise Unavailable("GitHub returned an incomplete release record")
    return item


def releases_of(gh, base, notes):
    found, seen = [], set()
    for page in range(1, MAX_RELEASE_PAGES + 1):
        try:
            batch = gh.json(f"{base}/releases?per_page=50&page={page}", limit=16 << 20)
        except (NotFound, TooLarge) as error:
            # Only the repository lookup itself may say "gone"; anything odd here keeps the listing.
            raise Unavailable("the release list could not be read") from error
        if not isinstance(batch, list):
            raise Unavailable("GitHub returned an unexpected release list")
        for item in batch:
            _release_record(item)
            if item["id"] not in seen:
                seen.add(item["id"])
                found.append(item)
        if len(batch) < 50:
            return found, False
    notes.append((None, None, "note", "only the newest 1000 releases were examined"))
    return found, True


def release_by_tag(gh, base, tag):
    """Look up a previously listed release by tag when the 1000-release scan cap was reached."""
    try:
        item = gh.json(f"{base}/releases/tags/{quote(tag, safe='')}", limit=16 << 20)
    except NotFound:
        return None
    except TooLarge as error:
        raise Unavailable("the release could not be read") from error
    return _release_record(item)


def tag_commit(gh, base, tag):
    try:
        return gh.json(f"{base}/git/ref/tags/{quote(tag, safe='')}")["object"]["sha"]
    except NotFound as error:
        raise Reject(f"the tag {tag} no longer exists") from error
    except (KeyError, TypeError) as error:
        raise Unavailable("GitHub returned an unexpected tag record") from error


def download(gh, base, asset, limit, what):
    try:
        data = gh.get(f"{base}/releases/assets/{asset['id']}", accept=github.BINARY, limit=limit, download=True)
    except NotFound as error:
        # The release list just named this asset, so a 404 is a hiccup, not a verdict to remember.
        raise Unavailable(f"{what} could not be downloaded") from error
    except TooLarge as error:
        raise Reject(f"{what} is larger than allowed") from error
    if type(asset.get("size")) is int and len(data) != asset["size"]:
        raise Unavailable(f"{what} arrived incomplete")  # a cut-off download is not a bad package
    return data


def _utc_stamp(value):
    """Normalize an explicit-offset ISO-8601 timestamp to UTC whole seconds, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not ISO_STAMP.fullmatch(text):
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        when = datetime.fromisoformat(text).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    if not 1 <= when.year <= 9999:
        return None
    return f"{when.year:04d}-{when.month:02d}-{when.day:02d}T{when.hour:02d}:{when.minute:02d}:{when.second:02d}Z"


def optional_meta(release, asset):
    """Optional v1 informational release metadata derived from GitHub's release and verified asset."""
    extra = {}
    published = _utc_stamp(release.get("published_at"))
    if published is not None:
        extra["publishedUtc"] = published
    size = asset.get("size")
    if type(size) is int and 1 <= size <= mods.MAX_ZIP:
        extra["zipBytes"] = size
    downloads = asset.get("download_count")
    if type(downloads) is int and 0 <= downloads <= MAX_ID:
        extra["downloadCount"] = downloads
    body = release.get("body")
    if isinstance(body, str):
        text = NOTES_STRIP.sub("", body.replace("\r\n", "\n").replace("\r", "\n")).strip()[:MAX_NOTES].strip()
        if text:
            extra["notes"] = text
    return extra


def check_release(gh, base, layout, mod_id, version, release, policy, known, old_rejects, rejects):
    """Return (row fields, cache key) for one release, or raise Reject with the reason."""
    tag, zip_name = release["tag_name"], f"{mod_id}-{version}.zip"
    if release["id"] in policy["releaseId"]:
        raise Excluded("excluded by maintainers: " + policy["releaseId"][release["id"]])
    assets = [a for a in release["assets"] if a.get("state") == "uploaded"]
    packages = [a for a in assets if a["name"] == zip_name]
    asset = packages[0] if len(packages) == 1 else None
    if asset and asset["id"] in policy["assetId"]:
        raise Excluded("excluded by maintainers: " + policy["assetId"][asset["id"]])
    raw_digest = asset.get("digest") if asset and isinstance(asset.get("digest"), str) else ""
    digest = raw_digest[7:].lower() if raw_digest.lower().startswith("sha256:") else ""
    if digest in policy["sha256"]:
        raise Excluded("excluded by maintainers: " + policy["sha256"][digest])
    companion = next((a for a in assets if a["name"] == zip_name + ".sha256"), None) if asset else None
    commit = tag_commit(gh, base, tag)
    key = [layout, tag, commit, release["id"],
           asset["id"] if asset else None,
           asset["size"] if asset else None,
           asset.get("updated_at") if asset else None,
           asset.get("digest") if asset else None,
           companion and [companion["id"], companion.get("updated_at")]]
    # Nothing changed since this exact release was last validated, and the row really is this release.
    if asset and known and known[0] == key and (known[1]["version"], known[1]["releaseId"], known[1]["assetId"]) == (
            version, release["id"], asset["id"]):
        if known[1]["sha256"] in policy["sha256"]:
            raise Excluded("excluded by maintainers: " + policy["sha256"][known[1]["sha256"]])
        # Refresh volatile/edited optional release fields without re-downloading the verified ZIP.
        cached = {k: v for k, v in known[1].items() if k not in OPTIONAL}
        cached.update(optional_meta(release, asset))
        return cached, key
    marker = json.dumps(key)
    # Preserve the rejection type without interpreting author-facing messages.
    client_marker = "client:" + marker

    def reuse_reject():
        if client_marker in old_rejects:
            rejects[client_marker] = old_rejects[client_marker]
            raise mods.ClientRelease(old_rejects[client_marker])
        if marker in old_rejects:
            rejects[marker] = old_rejects[marker]
            raise Reject(old_rejects[marker])

    # Companion-only digests are not in key, so check policy["sha256"] before reusing a cached reject.
    check_companion_sha = bool(asset and not digest and companion and policy["sha256"])
    if not check_companion_sha:
        reuse_reject()
    manifest = None
    try:
        asset_error = None
        if asset is None:
            asset_error = Reject(f"the release needs one uploaded asset named {zip_name}")
        elif type(asset.get("size")) is not int or not 0 < asset["size"] <= mods.MAX_ZIP:
            asset_error = Reject(f"{zip_name} must be between 1 byte and 64 MiB")
        else:
            if companion:
                try:
                    raw = download(gh, base, companion, 4096, zip_name + ".sha256")
                except Reject as error:
                    # An oversized sidecar must not hide a tagged client declaration.
                    asset_error = error
                else:
                    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", "replace")
                    stated = re.search(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])", text)
                    if not stated:
                        asset_error = Reject(f"{zip_name}.sha256 must contain the 64-character SHA-256 of the ZIP as plain text")
                    elif digest and stated[0].lower() != digest:
                        asset_error = Reject(f"{zip_name}.sha256 disagrees with the digest GitHub recorded for the ZIP")
                    else:
                        digest = stated[0].lower()
            if asset_error is None and not DIGEST.fullmatch(digest):
                asset_error = Reject(f"no SHA-256 for {zip_name}: re-upload the ZIP so GitHub records a digest, "
                                     f"or attach {zip_name}.sha256")
            if asset_error is None and digest in policy["sha256"]:
                raise Excluded("excluded by maintainers: " + policy["sha256"][digest])
        if check_companion_sha:
            reuse_reject()
        ref = "?ref=" + quote("refs/tags/" + tag, safe="")
        folder = "" if layout == "single" else f"mods/{mod_id}/"
        manifest = meta = manifest_error = None
        try:
            text = fetch_text(gh, f"{base}/contents/{folder}mod.json{ref}", "mod.json")
            if text is None:
                raise Reject(f"{folder}mod.json is missing at tag {tag}")
            manifest = mods.read_manifest(text)
            meta = mods.listing_meta(manifest, mod_id, version)
        except mods.ClientRelease:
            raise
        except Reject as error:
            manifest_error = error
        if layout == "collection":
            try:
                index = fetch_text(gh, f"{base}/contents/mods.json{ref}", "mods.json", mods.MAX_INDEX)
                if index is None:
                    raise Reject(f"mods.json is missing at tag {tag}")
                if meta is not None:
                    mods.check_index(index, mod_id, version, meta, f"mods.json at tag {tag}",
                                     tagged_client=manifest.get("nativeClient"))
                else:
                    client = mods.client_summary(manifest, "mod.json") if manifest is not None else None
                    mods.index_row(index, mod_id, f"mods.json at tag {tag}", client)
            except mods.ClientRelease:
                raise
            except Reject as error:
                if manifest_error is None:
                    manifest_error = error
        if asset_error is not None:
            raise asset_error
        if manifest_error is not None:
            raise manifest_error
        kind, settings = mods.tree_type(
            list_files(gh, f"{base}/contents/{folder}".rstrip("/") + ref),
            list_files(gh, f"{base}/contents/{folder}Server{ref}"))
        fields = dict(meta, type=kind, settings=settings, releaseId=release["id"],
                      assetId=asset["id"], sha256=digest, **optional_meta(release, asset))
        mods.check_row(dict(fields, repository="check/check", repositoryId=1, ownerId=1, layout=layout))
        data = download(gh, base, asset, mods.MAX_ZIP, zip_name)
        if hashlib.sha256(data).hexdigest() != digest:
            raise Reject(f"{zip_name} does not match its published SHA-256")
        mods.inspect_package(data, mod_id, version, meta, kind, settings, mods.assembly_of(manifest, mod_id),
                             tagged_client=manifest.get("nativeClient"))
    except Excluded:
        raise  # policy can change, so maintainer decisions are never cached
    except Reject as error:
        # A broken dual-side release still stops fallback to a stale server-only version.
        verdict = mods.ClientRelease(str(error)) if manifest and mods.declares_client(manifest) else error
    else:
        verdict = None
    # Everything above was read through the tag name. Only trust it if the tag stayed put.
    try:
        moved = tag_commit(gh, base, tag) != commit
    except Reject:
        moved = True
    if moved:
        raise Unavailable(f"the tag {tag} moved during the scan")
    if verdict:
        rejects[client_marker if isinstance(verdict, mods.ClientRelease) else marker] = str(verdict)[:500]
        raise verdict
    return fields, key


def evaluate(gh, meta, policy, cache):
    """Validate every mod of one repository independently.

    cache holds package checks ("keys"), public rows ("live"), rejects and check times.
    Returns (layout, {mod: (fields, key)}, notes, rejects, pending). notes are (mod, version,
    status, reason). pending lists mods GitHub could not answer for in this run.
    """
    base = "/repos/" + meta["full_name"]
    notes, rejects, accepted, pending = [], {}, {}, []
    try:
        single = fetch_text(gh, base + "/contents/mod.json", "mod.json")
        index = fetch_text(gh, base + "/contents/mods.json", "mods.json", mods.MAX_INDEX)
        if single is not None and index is not None:
            raise Reject("the repository has both mod.json and mods.json at its root; keep one layout")
        if single is None and index is None:
            raise Reject("no mod.json (single mod) or mods.json (collection) at the repository root "
                         "(names are case-sensitive)")
        if single is not None:
            layout, ids = "single", [mods.read_manifest(single).get("id")]
        else:
            rows = mods.read_index(index)
            if len(rows) > MAX_COLLECTION:
                raise Reject(f"mods.json lists more than {MAX_COLLECTION} mods")
            layout, ids = "collection", [row.get("id") if isinstance(row, dict) else None for row in rows]
    except Reject as error:
        raise Skip("invalid", str(error)) from error
    valid = []
    for mod_id in ids:
        if not isinstance(mod_id, str) or not mods.ID.match(mod_id):
            notes.append((str(mod_id)[:60] if mod_id is not None else "(no id)", None, "skipped",
                          "id: " + mods.HINTS["id"]))
        elif mod_id in valid:
            notes.append((mod_id, None, "skipped", "listed more than once in mods.json"))
        else:
            valid.append(mod_id)
    candidates = {mod_id: [] for mod_id in valid}
    releases, truncated = releases_of(gh, base, notes)
    for release in releases:
        tag = release.get("tag_name")
        match = TAG.fullmatch(tag) if isinstance(tag, str) else None
        if match and match[1] in candidates and not release.get("draft") and not release.get("prerelease"):
            order = tuple(int(part) for part in match[2].split("."))
            candidates[match[1]].append((order, match[2], release))
    # Least recently checked first, so a short budget reaches every mod in turn. Mods not listed yet may
    # use the first half of what this repository can spend; the rest belongs to its listed mods, so adding
    # mods can neither stall behind listed ones nor push them past their expiry. When even that half could
    # not pay for one new release (about seven requests), listed mods simply go first.
    waited = lambda m: (cache.get("checked", {}).get(m, ""), m)
    queues = [sorted((m for m in valid if m not in cache["keys"]), key=waited),
              sorted((m for m in valid if m in cache["keys"]), key=waited)]
    start, allowance = gh.requests, gh.max_requests - gh.requests
    early = allowance // 2 if allowance >= 16 else 0
    while queues[0] or queues[1]:
        if gh.exhausted:
            notes.append((None, None, "note", f"stopped early: {gh.exhausted}"))
            pending += queues[0] + queues[1]
            break
        mod_id = queues[not (queues[0] and (not queues[1] or gh.requests - start < early))].pop(0)
        if (meta["id"], mod_id) in policy["mods"]:
            notes.append((mod_id, None, "excluded",
                          "excluded by maintainers: " + policy["mods"][meta["id"], mod_id]))
            continue
        try:
            mod_candidates = list(candidates[mod_id])
            known = cache["keys"].get(mod_id)
            if truncated and known:
                # An incomplete run may have checked a replacement that was never published.
                # Keep the live tag eligible even if the author has withdrawn that replacement.
                seen = {r["id"] for _, _, r in mod_candidates}
                rows = (known[1], cache["live"].get(mod_id))
                missing = {row["version"] for row in rows if row and row["releaseId"] not in seen}
                for version in sorted(missing):
                    tag = f"{mod_id}-v{version}"
                    extra = release_by_tag(gh, base, tag)
                    if (extra and extra["id"] not in seen and extra["tag_name"] == tag
                            and not extra["draft"] and not extra["prerelease"] and TAG.fullmatch(tag)):
                        mod_candidates.append((tuple(map(int, version.split("."))), version, extra))
                        seen.add(extra["id"])
            ordered = sorted(mod_candidates, key=lambda c: (c[0], c[1]), reverse=True)
            if not ordered:
                notes.append((mod_id, None, "skipped", f"no published stable release tagged {mod_id}-v<version>"))
            for _, version, release in ordered[:MAX_TRIES]:
                try:
                    accepted[mod_id] = check_release(gh, base, layout, mod_id, version, release, policy,
                                                     known, cache["rejects"], rejects)
                    notes.append((mod_id, version, "accepted", "qualifies"))
                    break
                except mods.ClientRelease as error:
                    notes.append((mod_id, version, "skipped", f"{error}. No fallback to older releases."))
                    break
                except Reject as error:
                    notes.append((mod_id, version, "excluded" if isinstance(error, Excluded) else "skipped",
                                  str(error)))
            else:
                if len(ordered) > MAX_TRIES:
                    notes.append((mod_id, None, "skipped", f"the {MAX_TRIES} newest releases did not qualify; "
                                  "older releases were not examined"))
        except Unavailable as error:
            # No answer for this mod in this run. Its earlier listing is kept and the others go on.
            notes = [n for n in notes if n[0] != mod_id]
            notes.append((None, None, "note", f"{mod_id} could not be checked: {error}"))
            pending.append(mod_id)
    return layout, accepted, notes, rejects, pending


# ---- the whole scan ----------------------------------------------------------------------

def search(gh, today):
    """Repository IDs carrying the topic. Raises Unavailable unless the result is complete."""
    found = set()

    def window(start, end):
        ids, page = set(), 1
        while True:
            query = urlencode({"q": f"topic:{TOPIC} fork:true created:{start}..{end}",
                               "per_page": 100, "page": page, "sort": "updated", "order": "asc"})
            data = gh.json("/search/repositories?" + query, limit=8 << 20)
            total, items = data["total_count"], data["items"]
            if data.get("incomplete_results") or type(total) is not int or not isinstance(items, list):
                raise Unavailable("GitHub reported an incomplete search")
            if page == 1 and total > 1000:
                if start == end:
                    raise Unavailable(f"more than 1000 repositories were created on {start}")
                middle = start + (end - start) // 2
                window(start, middle)
                window(middle + timedelta(days=1), end)
                return
            ids.update(item["id"] for item in items)
            if len(items) < 100 or page == 10:
                break
            page += 1
        if len(ids) < total or not all(type(i) is int and 0 < i <= MAX_ID for i in ids):
            raise Unavailable("the search returned fewer repositories than it counted")
        found.update(ids)

    try:
        window(date(2008, 1, 1), today + timedelta(days=1))
    except (KeyError, TypeError, AttributeError, TooLarge, NotFound) as error:
        raise Unavailable("GitHub returned an unexpected search result") from error
    return found


def row_of(name, repo, owner, layout, fields):
    row = {"repository": name, "repositoryId": repo, "ownerId": owner, "layout": layout,
           **{key: fields[key] for key in (
               "id", "name", "author", "description", "version", "kind", "type", "settings", "depends",
               "leagues", "compatibleClientVersions", "releaseId", "assetId", "sha256")}}
    for key in (*OPTIONAL, "nativeClient"):
        if key in fields:
            row[key] = fields[key]
    return row


def guard_loss(policy, previous, rows, report, *, allow_drop=False, protect_last=False):
    """Compare identities, including the exact release that was excluded, against the chosen baseline."""
    if previous is None or allow_drop:
        return
    current = {(row["repositoryId"], row["id"]) for row in rows}
    old = listings(previous)
    # An exclusion of an older candidate does not explain the loss of the listed release.
    lost = sum((row["repositoryId"], row["id"]) not in current and not excluded(policy, row)
               for row in old)
    if lost > max(5, len(old) // 4) or (lost and not rows and (protect_last or len(old) > 1)):
        raise RunFailed(f"{lost} of {len(old)} listings would disappear in one run; "
                        "check the report, then rerun with --allow-drop if this is expected", report=report)


def run(gh, policy, previous, state, now, offline=False, bootstrap=False, allow_drop=False):
    """One discovery pass. Returns (catalogue, state, report) or raises RunFailed.

    previous is the last good catalogue (or None) and state its companion (or None).
    Nothing is written here, so an interrupted or failed run leaves the last snapshot alone.
    """
    catalogue, state, report = scan(gh, policy, previous, state, now, offline, bootstrap)
    guard_loss(policy, previous, listings(catalogue), report, allow_drop=allow_drop)
    return catalogue, state, report


def scan(gh, policy, previous, state, now, offline=False, bootstrap=False):
    """Build a proposal. Callers apply guard_loss against the snapshot they would replace."""
    stamp = now.strftime(STAMP)
    if previous is None and not bootstrap:
        raise RunFailed("no previous snapshot was supplied; pass --bootstrap to start a new catalogue")
    old_rows = {(row["repositoryId"], row["id"]): row for row in listings(previous)}
    old_state = (state or {}).get("repos", {})
    known = sorted({repo for repo, _ in old_rows})
    entries, fresh, retained, new_state, unconfirmed = [], [], [], {}, []

    def note(repo, name, mod, version, status, reason):
        entries.append({"repositoryId": repo, "repository": name, "mod": mod, "version": version,
                        "status": status, "reason": str(reason)[:500]})

    found, search_detail = set(), "offline"
    if not offline:
        # Search only finds new repositories, so it may use at most a third of the request budget.
        budget = gh.max_requests
        gh.max_requests = min(budget, gh.requests + max(1, budget // 3))
        for attempt in (1, 2):
            try:
                found, search_detail = search(gh, now.date()), ""
                break
            except Unavailable as error:
                search_detail = str(error)
        gh.max_requests = budget
        if search_detail and not known:
            raise RunFailed(f"topic search failed and there is no earlier snapshot to keep: {search_detail}")

    # Listed repositories first, so nothing unlisted can crowd out a listing; within each group the one
    # that has waited longest for its turn. No repository may spend more than a share of the budget.
    def turn(repo):
        return repo not in known, old_state.get(str(repo), {}).get("triedUtc") or "", repo

    known, first = set(known), True
    budget = 0 if offline else gh.max_requests
    share = max(20, budget // 4)
    for repo in sorted(known | found, key=turn):
        if not offline:
            gh.max_requests = budget
        mine = {mod: row for (owner_repo, mod), row in old_rows.items() if owner_repo == repo}
        memory = old_state.get(str(repo), {})
        name = next(iter(mine.values()))["repository"] if mine else None
        checked = memory.get("checked", {})

        def seen(mod):
            """When this listing was last fully validated."""
            return checked.get(mod) or (previous or {}).get("generatedUtc", stamp)

        def keep(reason, only=None, misses=None, contacted=True, shape=None):
            """Carry this repository's previous listings (or just the mods in only) forward.

            shape is the repository's confirmed (name, owner), never rewriting layout without revalidation.
            """
            unconfirmed.append(repo)
            for mod, row in sorted(mine.items()):
                if only is not None and mod not in only:
                    continue
                age = now - datetime.strptime(seen(mod), STAMP).replace(tzinfo=timezone.utc)
                if not offline and age > timedelta(days=RETAIN_DAYS):
                    note(repo, name, mod, row["version"], "removed",
                         f"not confirmed for more than {RETAIN_DAYS} days: {reason}")
                else:
                    retained.append((dict(row, **dict(zip(("repository", "ownerId"), shape or ()))), reason))
            for mod in sorted(set(only or ()) - set(mine)) or ([None] if not mine else []):
                note(repo, name, mod, None, "deferred", reason)
            if only is None:
                new_state[str(repo)] = dict(memory, checked={**checked, **{mod: seen(mod) for mod in mine}},
                                            triedUtc=stamp if contacted else memory.get("triedUtc"),
                                            misses=memory.get("misses", 0) if misses is None else misses)

        if repo in policy["repos"] or repo in policy["official"]:
            note(repo, name, None, None, "excluded", excluded(policy, {
                "repositoryId": repo, "id": None, "releaseId": None, "assetId": None, "sha256": None}))
            continue
        if offline:
            keep("restored from the earlier snapshot without contacting GitHub")
            continue
        if gh.exhausted:  # not contacted, so it keeps its place at the front of the next run
            keep(f"not checked in this run: {gh.exhausted}", contacted=False)
            continue
        # A real turn is the first place in a run or a full share of requests. After one, the repository
        # goes to the back whatever happened; cut short at the tail of a run, it keeps its place.
        turned, first = first or budget - gh.requests >= share, False
        gh.max_requests = min(budget, gh.requests + share)
        try:
            meta = gh.json(f"/repositories/{repo}")
            if not isinstance(meta, dict) or meta.get("id") != repo:
                raise Unavailable("GitHub returned a different repository")
            name, _, owner = identity(meta)
            gate(meta, policy)
            cache = {"keys": {mod: [memory.get("keys", {}).get(mod), mine[mod]] for mod in mine},
                     "live": mine, "rejects": memory.get("rejects", {}), "checked": checked}
            # A prior, incomplete scan may already have checked a replacement package.
            # Use its own fields only if check_release finds the exact same release again.
            cache["keys"].update(memory.get("staged", {}))
            layout, accepted, notes, rejects, pending = evaluate(gh, meta, policy, cache)
        except NotFound:
            misses = memory.get("misses", 0) + 1
            if mine and misses < GONE_RUNS:
                keep("GitHub reported the repository missing once; it is removed if that happens again", misses=misses)
            else:
                note(repo, name, None, None, "removed", "the repository no longer exists or is no longer public")
                if mine:  # Another outage may prevent publishing this removal until a later run.
                    new_state[str(repo)] = {"triedUtc": stamp, "misses": GONE_RUNS, "checked": checked}
            continue
        except (Unavailable, TooLarge, KeyError, TypeError, AttributeError, ValueError) as error:
            # Malformed GitHub data is treated like an outage: keep what was already validated.
            keep(f"GitHub could not be read ({str(error) or type(error).__name__}); the earlier listing is kept",
                 contacted=turned or not gh.exhausted)
            continue
        except Skip as error:
            note(repo, name, None, None, "removed" if mine else "skipped", f"{error.status}: {error}")
            new_state[str(repo)] = {"triedUtc": stamp, "misses": 0}  # takes its turn like any other repository
            continue
        for mod, version, status, reason in notes:
            if status != "accepted":
                note(repo, name, mod, version, status, reason)
        if pending:
            keep("GitHub could not be asked about this mod in this run; it is checked next time", only=pending,
                 shape=(name, owner))
        # Avoid a second status for mods already reported as excluded.
        shut = {mod for mod, _, status, _ in notes if status == "excluded"} - set(accepted)
        for mod in sorted(set(mine) - set(accepted) - set(pending) - shut):
            note(repo, name, mod, mine[mod]["version"], "removed", "no release of this mod qualifies any more")
        for mod, (fields, key) in accepted.items():
            fresh.append((row_of(name, repo, owner, layout, fields), "qualifies"))
        keys = {mod: key for mod, (fields, key) in accepted.items()}
        keys.update({mod: memory["keys"][mod] for mod in pending if mod in memory.get("keys", {})})
        done = {n[0] for n in notes if n[0] and mods.ID.match(n[0])} - set(pending)
        waiting = {mod: seen(mod) for mod in pending if mod in mine or mod in checked}
        merged = dict(memory.get("rejects", {}), **rejects) if pending else rejects
        new_state[str(repo)] = {"triedUtc": stamp if turned or not pending else memory.get("triedUtc"),
                                "misses": 0, "keys": keys,
                                "checked": {**waiting, **{mod: stamp for mod in done}},
                                "rejects": dict(list(merged.items())[-3 * MAX_COLLECTION:])}
        staged = {m: memory["staged"][m] for m in pending if m in memory.get("staged", {})}
        if staged:
            new_state[str(repo)]["staged"] = staged

    if not offline:
        gh.max_requests = budget
    # Fresh answers win. A kept listing that now contradicts one is dropped, not published.
    rows, logins, owners, names, repos, releases, assets = [], {}, {}, {}, {}, set(), set()
    order = lambda row: (row["repositoryId"], row["id"])
    for source, group in (("accepted", fresh), ("retained", retained)):
        for row, why in sorted(group, key=lambda pair: order(pair[0])):
            reason = excluded(policy, row)
            lower = row["repository"].lower()
            login, shape = lower.split("/")[0], (lower, row["ownerId"], row["layout"])
            if reason:
                note(row["repositoryId"], row["repository"], row["id"], row["version"], "excluded", reason)
            elif (logins.get(login, row["ownerId"]) != row["ownerId"] or owners.get(row["ownerId"], login) != login
                  or names.get(lower, row["repositoryId"]) != row["repositoryId"]
                  or repos.get(row["repositoryId"], shape) != shape
                  or row["releaseId"] in releases or row["assetId"] in assets):
                note(row["repositoryId"], row["repository"], row["id"], row["version"], "removed",
                     "this listing conflicts with another repository's current identity")
            else:
                logins[login], owners[row["ownerId"]] = row["ownerId"], login
                names[lower], repos[row["repositoryId"]] = row["repositoryId"], shape
                releases.add(row["releaseId"])
                assets.add(row["assetId"])
                rows.append(row)
                note(row["repositoryId"], row["repository"], row["id"], row["version"], source, why)
    rows.sort(key=order)
    catalogue = {"version": 1, "generatedUtc": stamp, "mods": [r for r in rows if "nativeClient" not in r]}
    clients = [r for r in rows if "nativeClient" in r]
    if clients:
        catalogue["leceV1"] = clients
    text = dump(catalogue)
    try:
        read_catalogue(text)
    except ValueError as error:
        raise RunFailed(f"the generated snapshot failed catalogue v1 validation: {error}") from error

    # "ok" means every repository gave a complete, fresh answer in this run.
    status = "offline" if offline else "degraded" if search_detail or unconfirmed else "ok"
    full = stamp if status == "ok" else (state or {}).get("lastFullSuccessUtc")
    counts = {name: sum(e["status"] == name for e in entries)
              for name in ("accepted", "retained", "skipped", "excluded", "removed", "deferred")}
    spent = gh and gh.exhausted
    report = {
        "version": 1, "generatedUtc": stamp, "status": status, "listed": len(rows),
        "search": {"complete": not search_detail, "found": len(found), "detail": search_detail},
        "requests": gh.requests if gh else 0, "stopped": spent or None,
        "previousGeneratedUtc": (previous or {}).get("generatedUtc"), "lastFullSuccessUtc": full,
        "counts": counts,
        "changes": changes_since(previous, rows),
        "entries": sorted(entries, key=lambda e: (e["repositoryId"], e["mod"] or "", e["version"] or "")),
    }
    return catalogue, {"version": 1, "rulesVersion": RULES_VERSION,
                       "catalogueSha256": hashlib.sha256(text.encode()).hexdigest(),
                       "lastFullSuccessUtc": full, "repos": new_state}, report


def changes_since(previous, rows):
    old_rows = {(r["repositoryId"], r["id"]): r for r in listings(previous)}
    new_rows = {(r["repositoryId"], r["id"]): r for r in rows}
    changes = []
    for key in sorted(set(old_rows) | set(new_rows)):
        old, new = old_rows.get(key), new_rows.get(key)
        if old is None or new is None:
            changes.append((key, "added" if new else "removed", (new or old)["version"]))
            continue
        if old["ownerId"] != new["ownerId"]:
            changes.append((key, "owner-changed", f"{old['repository']} -> {new['repository']}"))
        elif old["repository"] != new["repository"]:
            changes.append((key, "renamed", f"{old['repository']} -> {new['repository']}"))
        if old["version"] != new["version"]:
            changes.append((key, "updated", f"{old['version']} -> {new['version']}"))
        elif (old["assetId"], old["sha256"]) != (new["assetId"], new["sha256"]):
            changes.append((key, "asset-replaced", f"version {new['version']} now has a different package"))
        old_client, new_client = old.get("nativeClient"), new.get("nativeClient")
        if old_client != new_client:
            if old_client is None:
                changes.append((key, "client-added", f"version {new['version']} now declares a LECE client component"))
            elif new_client is None:
                changes.append((key, "client-removed", f"version {new['version']} is now server-only"))
            else:
                changes.append((key, "client-changed", f"version {new['version']} updated its LECE client summary"))
    return [{"repositoryId": key[0], "mod": key[1], "change": change, "detail": detail}
            for key, change, detail in changes]


# ---- output ------------------------------------------------------------------------------

def dump(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def cell(value):
    """Untrusted text made safe for a Markdown table cell."""
    text = "".join(char if char.isprintable() else " " for char in str(value if value is not None else ""))[:200]
    for char in "\\`*_[]<>|#!~":
        text = text.replace(char, "\\" + char)
    return text


def markdown(report, limit=300):
    counts = report["counts"]
    lines = [f"# Community catalogue discovery: {report['status']}", "",
             f"- Snapshot time: {report['generatedUtc']} with {report['listed']} listings",
             f"- Last fully successful scan: {report['lastFullSuccessUtc'] or 'never'}",
             f"- Topic search: {'complete' if report['search']['complete'] else 'INCOMPLETE - ' + cell(report['search']['detail'])}"
             f" ({report['search']['found']} repositories)",
             f"- GitHub requests: {report['requests']}" + (f", stopped early: {cell(report['stopped'])}" if report["stopped"] else ""),
             "- " + ", ".join(f"{name} {count}" for name, count in counts.items()), ""]
    if report["changes"]:
        lines += ["## Changes since the previous snapshot", "", "| Repository ID | Mod | Change | Detail |", "|---|---|---|---|"]
        lines += [f"| {c['repositoryId']} | {cell(c['mod'])} | {c['change']} | {cell(c['detail'])} |"
                  for c in report["changes"][:limit]]
        lines.append("")
    rest = [e for e in report["entries"] if e["status"] != "accepted"]
    if rest:
        lines += ["## Not listed, kept or excluded", "", "| Repository | Mod | Version | Status | Reason |", "|---|---|---|---|---|"]
        lines += [f"| {cell(e['repository'] or e['repositoryId'])} | {cell(e['mod'])} | {cell(e['version'])} | "
                  f"{e['status']} | {cell(e['reason'])} |" for e in rest[:limit]]
        lines.append("")
    if len(rest) > limit or len(report["changes"]) > limit:
        lines.append(f"Only the first {limit} rows of each table are shown. report.json has everything.")
    return "\n".join(lines) + "\n"


def write(folder, files):
    """Replace each file atomically, in the order given."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files:
        temporary = folder / (name + ".tmp")
        temporary.write_text(text, "utf-8", newline="\n")
        os.replace(temporary, folder / name)


def usable_state(state, text):
    """state.json is a disposable cache: use it only when it is well formed and belongs to this catalogue."""
    try:
        if (type(state["version"]) is not int or state["version"] != 1
                or type(state.get("rulesVersion")) is not int or state["rulesVersion"] != RULES_VERSION
                or state["catalogueSha256"] != hashlib.sha256(text.encode()).hexdigest()):
            return None  # for example a write interrupted between the two files, or updated validation rules
        for stamp in [state["lastFullSuccessUtc"]] + [m.get("triedUtc") for m in state["repos"].values()]:
            if stamp is not None:
                datetime.strptime(stamp, STAMP)
        for repo, memory in state["repos"].items():
            for mod, (key, row) in memory.get("staged", {}).items():
                mods.check_row(row)
                if (str(row["repositoryId"]) != repo or row["id"] != mod or not isinstance(key, list)
                        or len(key) != 9 or key[:2] != [row["layout"], f"{mod}-v{row['version']}"]
                        or key[3:5] != [row["releaseId"], row["assetId"]] or mod in memory.get("keys", {})):
                    return None
            for stamp in memory.get("checked", {}).values():
                datetime.strptime(stamp, STAMP)
            if (type(memory.get("misses", 0)) is not int or not 0 <= memory.get("misses", 0) <= GONE_RUNS
                    or not all(isinstance(key, list) and len(key) == 9 for key in memory.get("keys", {}).values())
                    or not all(isinstance(v, str) for v in memory.get("rejects", {}).values())):
                return None
        return state
    except (KeyError, TypeError, AttributeError, ValueError, Reject):
        return None


def load_previous(folder):
    """(catalogue, state) from an earlier output folder. A damaged snapshot stops the run."""
    if folder is None:
        return None, None
    try:
        text = (folder / "catalogue.json").read_bytes().decode("utf-8")
        catalogue = read_catalogue(text)
    except (OSError, ValueError) as error:
        raise RunFailed(f"the previous snapshot in {folder} cannot be used: {error}") from error
    try:
        state = json.loads((folder / "state.json").read_text("utf-8"))
    except (OSError, ValueError):
        state = None  # the catalogue alone is enough; everything is revalidated in full
    return catalogue, usable_state(state, text)


# ---- commands ----------------------------------------------------------------------------

def token():
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


def command_run(args):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    gh = None if args.offline else GitHub(token(), max_requests=args.max_requests)
    prefix = "dry-run-" if args.dry_run else ""
    try:
        policy = load_policy(args.policy)
        previous, state = load_previous(args.previous)
        catalogue, state, report = run(gh, policy, previous, state, now, offline=args.offline,
                                       bootstrap=args.bootstrap, allow_drop=args.allow_drop)
    except (RunFailed, Fatal, ValueError, KeyError, TypeError, AttributeError, OSError) as error:
        message = f"Discovery failed at {now.strftime(STAMP)}. The previous snapshot was left unchanged.\n\n{error}\n"
        failed = getattr(error, "report", None)
        out_files = [(prefix + "last-failure.md", message + ("\n" + markdown(failed) if failed else ""))]
        if failed:
            out_files.append((prefix + "last-failure.json", dump(failed)))
        write(args.out, out_files)
        sys.exit("Discovery failed: " + str(error))
    files = [(prefix + "report.json", dump(report)), (prefix + "report.md", markdown(report)),
             (prefix + "catalogue.json", dump(catalogue))]
    # state.json first and catalogue.json last: a half-finished write is detected by the digest in state.json.
    write(args.out, files if args.dry_run else [("state.json", dump(state))] + files)
    (args.out / (prefix + "last-failure.md")).unlink(missing_ok=True)
    (args.out / (prefix + "last-failure.json")).unlink(missing_ok=True)
    print(markdown(report, limit=40))
    print(("Dry run: no snapshot was replaced. " if args.dry_run else "") + f"Output is in {args.out}")


def command_check(args):
    if args.local:
        return check_local(args.local, args.zip)
    text = args.repository or ""
    if not REPOSITORY.match(text):
        sys.exit("Give the repository as owner/name (not a web address and without .git), "
                 "or use --local <folder that contains mod.json>.")
    auth = token()
    limit = args.max_requests if args.max_requests is not None else (4000 if auth else 200)
    gh = GitHub(auth, max_requests=limit)
    try:
        policy = load_policy(args.policy)
        meta = gh.json("/repos/" + text)
        name = identity(meta)[0]
        print(f"{name} (repository ID {meta['id']}, publisher ID {meta['owner']['id']})")
        gate(meta, policy, require_topic=False)
        layout, accepted, notes, _, pending = evaluate(gh, meta, policy, {"keys": {}, "live": {}, "rejects": {}})
    except NotFound:
        sys.exit("GitHub cannot find that public repository. Check the spelling and that it is public.")
    except Skip as error:
        sys.exit(f"Not eligible ({error.status}): {error}")
    except (Unavailable, Fatal, TooLarge) as error:
        hint = " Try again later." if auth else " Without a token GitHub allows about 60 requests an hour; set GITHUB_TOKEN or try again later."
        sys.exit(f"GitHub could not be read right now ({error}).{hint}")
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"The policy file {args.policy} cannot be used: {error}")
    print(f"Layout: {layout}")
    first, problems = {}, 0
    for mod, version, status, reason in notes:
        print(f"  [{'ok' if status == 'accepted' else status}] {mod or 'repository'}"
              f"{' ' + version if version else ''}: {reason}")
        if mod is not None and first.setdefault(mod, status) != "accepted" and status == "accepted":
            print(f"  [todo] {mod}: the newest release was not accepted, so {version} is the version that is listed.")
        problems += status != "accepted" and status != "note"
    if pending:
        reason = gh.exhausted or "GitHub could not answer for every mod"
        hint = " Pass --max-requests with a higher number (and set GITHUB_TOKEN for large collections)." \
            if gh.requests >= gh.max_requests else ""
        sys.exit(f"Check did not finish ({len(pending)} mod(s) unchecked: {reason}).{hint}")
    if not notes:
        print("  [todo] mods.json lists no mods.")
    good = bool(accepted) and not problems
    topic = TOPIC in meta["topics"]
    if not topic:
        print(f"  [todo] The repository does not have the {TOPIC} topic yet. Add it to opt in.")
    print("Result: " + ("this repository qualifies for discovery." if good and topic else
                        "every mod qualifies; add the topic to be listed." if good else
                        "not everything qualifies yet. Fix the items above and run the check again."))
    sys.exit(0 if good else 1)


def check_local(folder, package):
    """Check a mod folder (and optionally its release ZIP) before anything is published."""
    try:
        if not folder.is_dir():
            raise Reject(f"--local takes the folder that contains mod.json; {folder} is not a folder")
        folder = folder.resolve()  # so "." inside mods/<id> still finds the collection's mods.json

        def text_of(path, limit=mods.MAX_MANIFEST):
            if path.stat().st_size > limit:
                size = "1 MiB" if limit == mods.MAX_INDEX else "128 KiB"
                raise Reject(f"{path.name} is larger than {size}")
            return path.read_text("utf-8-sig")
        files = [p.name for p in folder.iterdir() if p.is_file()]
        folders = [p.name for p in folder.iterdir() if p.is_dir()]
        if "mod.json" not in files:
            raise Reject("this folder is a collection; run the check on each mods/<id> folder inside it"
                         if "mods.json" in files else
                         f"there is no mod.json in {folder} (the name must be exactly mod.json, in lowercase)")
        if "mods.json" in files:
            raise Reject("the folder has both mod.json and mods.json; keep one layout")
        if "Server" not in folders and any(name.lower() == "server" for name in folders):
            raise Reject("rename the scripts folder to exactly Server (GitHub is case-sensitive)")
        manifest = mods.read_manifest(text_of(folder / "mod.json"))
        mod_id, version = manifest.get("id"), manifest.get("version")
        if not isinstance(mod_id, str) or not mods.ID.match(mod_id):
            raise Reject("id: " + mods.HINTS["id"])
        if not isinstance(version, str) or not mods.VERSION.match(version):
            raise Reject("version: " + mods.HINTS["version"])
        meta = mods.listing_meta(manifest, mod_id, version)
        server = [p.name for p in (folder / "Server").iterdir() if p.is_file()] if "Server" in folders else []
        kind, settings = mods.tree_type(files, server)
        mods.check_row(dict(meta, type=kind, settings=settings, repository="check/check", repositoryId=1,
                            ownerId=1, layout="single", releaseId=1, assetId=1, sha256="0" * 64))
        print(f"mod.json is valid: {mod_id} {version} ({kind} mod, settings.json {'present' if settings else 'absent'})")
        parent_name = folder.parent.name
        if parent_name.lower() == "mods" and not (folder / ".git").exists():
            grandparent = folder.parent.parent
            root_files = [p.name for p in grandparent.iterdir() if p.is_file()] if grandparent.is_dir() else []
            has_index = any(name.lower() == "mods.json" for name in root_files)
            if has_index or (grandparent / ".git").exists():
                if parent_name != "mods":
                    raise Reject("rename the collection folder to exactly mods (GitHub is case-sensitive)")
                if "mods.json" in root_files:
                    if "mod.json" in root_files:
                        raise Reject("the repository root has both mod.json and mods.json; keep one layout")
                    if folder.name != mod_id:
                        raise Reject(f"the folder must be named mods/{mod_id} to match the mod's id")
                    index_text = text_of(grandparent / "mods.json", mods.MAX_INDEX)
                    if len(mods.read_index(index_text)) > MAX_COLLECTION:
                        raise Reject(f"mods.json lists more than {MAX_COLLECTION} mods")
                    mods.check_index(index_text, mod_id, version, meta, tagged_client=manifest.get("nativeClient"))
                    print("mods.json lists this mod and agrees with its mod.json")
                elif has_index:
                    raise Reject("rename the collection index to exactly mods.json (GitHub is case-sensitive)")
                else:
                    raise Reject("this folder is inside mods/, so the repository root needs mods.json")
        print(f"Tag the release commit {mod_id}-v{version} and attach {mod_id}-{version}.zip")
        if package:
            if package.name != f"{mod_id}-{version}.zip":
                raise Reject(f"the ZIP must be named {mod_id}-{version}.zip")
            if not 0 < package.stat().st_size <= mods.MAX_ZIP:
                raise Reject("the ZIP must be between 1 byte and 64 MiB")
            data = package.read_bytes()
            mods.inspect_package(data, mod_id, version, meta, kind, settings,
                                 mods.assembly_of(manifest, mod_id), "mod.json in the mod folder", manifest.get("nativeClient"))
            print(f"{package.name} is valid. SHA-256 {hashlib.sha256(data).hexdigest()}")
        print("This checks your files as they are now. Discovery reads the commit you tag, so commit first.")
    except OSError as error:
        sys.exit(f"Cannot read {error.filename}: {error.strerror}")
    except UnicodeDecodeError:
        sys.exit("Not eligible: mod.json and mods.json must be UTF-8 text")
    except Reject as error:
        sys.exit(f"Not eligible: {error}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("run", help="scan GitHub and write a snapshot")
    scan.add_argument("--out", type=Path, required=True, help="folder for the new snapshot and report")
    scan.add_argument("--previous", type=Path, help="folder holding the last good catalogue.json and state.json")
    scan.add_argument("--bootstrap", action="store_true", help="allow starting without a previous snapshot")
    scan.add_argument("--dry-run", action="store_true", help="write dry-run-* files only; replace nothing")
    scan.add_argument("--offline", action="store_true",
                      help="do not contact GitHub: rebuild from --previous with current exclusions (restore)")
    scan.add_argument("--allow-drop", action="store_true", help="accept an unusually large loss of listings")
    scan.add_argument("--max-requests", type=int, default=900, help="GitHub requests allowed in this run")
    scan.set_defaults(handler=command_run)
    check = commands.add_parser(
        "check", help="check one repository or a local mod folder", formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="examples:\n  python discover.py check your-name/your-repository\n"
               "  python discover.py check --local path/to/mod-folder --zip path/to/orchard-1.2.0.zip")
    check.add_argument("repository", nargs="?", help="owner/name on GitHub")
    check.add_argument("--local", type=Path, help="mod folder containing mod.json (instead of a repository)")
    check.add_argument("--zip", type=Path, help="release ZIP to check; needs --local")
    check.add_argument("--max-requests", type=int, help="GitHub requests allowed for repository checks")
    check.set_defaults(handler=command_check)
    for command in (scan, check):
        command.add_argument("--policy", type=Path, default=ROOT / "policy.json", help="maintainer policy file")
    args = parser.parse_args(argv)
    if args.command == "check" and (bool(args.local) == bool(args.repository) or args.zip and not args.local):
        check.error("give either a repository (owner/name) or --local <folder>; --zip needs --local")
    args.handler(args)


if __name__ == "__main__":
    main()
