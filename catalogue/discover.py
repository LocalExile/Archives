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
from validate import SCHEMA, read_catalogue

ROOT = Path(__file__).parent
TOPIC = "localexile-mod"
REPOSITORY = re.compile(SCHEMA["$defs"]["mod"]["properties"]["repository"]["pattern"])
TAG = re.compile(r"(.+)-v([0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9})")
DIGEST = re.compile(r"[0-9a-f]{64}")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
MAX_COLLECTION = 500   # mods read from one collection index
MAX_RELEASE_PAGES = 20  # newest 1000 releases of one repository
MAX_TRIES = 3          # releases downloaded per mod before giving up for this run
GONE_RUNS = 2          # consecutive "not found" answers before a listing is removed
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


# ---- maintainer policy -------------------------------------------------------------------

def load_policy(path):
    """Read exclusions and trusted identities. A malformed policy stops the run."""
    def number(value):
        if type(value) is not int or value < 1:
            raise ValueError(f"expected a positive integer, got {value!r}")
        return value

    data = json.loads(Path(path).read_text("utf-8"))
    policy = {"official": {number(v) for v in data["officialRepositoryIds"]},
              "forks": {number(v) for v in data["allowedForkIds"]},
              "repos": {}, "mods": {}, "releaseId": {}, "assetId": {}, "sha256": {}}
    for rule in data["exclude"]:
        reason = rule.get("reason")
        keys = set(rule) - {"reason"}
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(f"exclusion needs a reason: {rule!r}")
        if keys == {"repositoryId"}:
            policy["repos"][number(rule["repositoryId"])] = reason
        elif keys == {"repositoryId", "mod"} and isinstance(rule["mod"], str):
            policy["mods"][number(rule["repositoryId"]), rule["mod"]] = reason
        elif keys in ({"releaseId"}, {"assetId"}):
            policy[keys.pop()][number(next(v for k, v in rule.items() if k != "reason"))] = reason
        elif keys == {"sha256"} and isinstance(rule["sha256"], str) and DIGEST.fullmatch(rule["sha256"]):
            policy["sha256"][rule["sha256"]] = reason
        else:
            raise ValueError(f"unrecognised exclusion: {rule!r}")
    return policy


def excluded(policy, row):
    """Why maintainers excluded this listing, or None."""
    for reason in (policy["repos"].get(row["repositoryId"]), policy["mods"].get((row["repositoryId"], row["id"])),
                   policy["releaseId"].get(row["releaseId"]), policy["assetId"].get(row["assetId"]),
                   policy["sha256"].get(row["sha256"])):
        if reason:
            return reason
    return None


# ---- one repository ----------------------------------------------------------------------

def fetch_text(gh, path, what):
    try:
        return gh.get(path, accept=github.RAW, limit=mods.MAX_MANIFEST).decode("utf-8-sig")
    except NotFound:
        return None
    except TooLarge as error:
        raise Reject(f"{what} is larger than 1 MiB") from error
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
    return [item["name"] for item in items
            if isinstance(item, dict) and item.get("type") == "file" and isinstance(item.get("name"), str)]


def identity(meta):
    """Stable identity of a repository from GitHub's own answer, never from mod metadata."""
    try:
        name, repo, owner = meta["full_name"], meta["id"], meta["owner"]["id"]
        login = meta["owner"]["login"]
    except (KeyError, TypeError) as error:
        raise Unavailable("GitHub returned an incomplete repository record") from error
    if type(repo) is not int or type(owner) is not int or repo < 1 or owner < 1 or not isinstance(name, str):
        raise Unavailable("GitHub returned an incomplete repository record")
    if not REPOSITORY.match(name) or name.split("/")[0] != login:
        raise Skip("invalid", mods.HINTS["repository"])
    return name, repo, owner


def gate(meta, policy, require_topic=True):
    """Raise Skip unless this repository may be listed at all."""
    name, repo, _ = identity(meta)
    if repo in policy["official"] or name.lower() == "localexile/localexile-mods":
        raise Skip("official", "official mods are served by the LocalExile-Mods feed, not the community catalogue")
    if repo in policy["repos"]:
        raise Skip("excluded", "excluded by maintainers: " + policy["repos"][repo])
    if meta.get("private") is not False or meta.get("visibility", "public") != "public":
        raise Skip("private", "the repository is not public")
    if meta.get("disabled"):
        raise Skip("disabled", "GitHub has disabled the repository")
    if meta.get("archived"):
        raise Skip("archived", "archived repositories are not listed")
    if meta.get("fork") and repo not in policy["forks"]:
        raise Skip("fork", "forks are not listed unless maintainers approve the fork as an independent mod")
    if require_topic and TOPIC not in (meta.get("topics") or []):
        raise Skip("opted-out", f"the repository does not have the {TOPIC} topic")


def releases_of(gh, base, notes):
    found = []
    for page in range(1, MAX_RELEASE_PAGES + 1):
        try:
            batch = gh.json(f"{base}/releases?per_page=50&page={page}", limit=16 << 20)
        except TooLarge as error:
            raise Skip("invalid", "the release list is too large to read; shorten the release notes") from error
        if not isinstance(batch, list):
            raise Unavailable("GitHub returned an unexpected release list")
        found += [item for item in batch if isinstance(item, dict)]
        if len(batch) < 50:
            return found
    notes.append((None, None, "note", "only the newest 1000 releases were examined"))
    return found


def check_release(gh, base, layout, mod_id, version, release, policy, known, old_rejects, rejects):
    """Return (row fields, cache key) for one release, or raise Reject with the reason."""
    tag, zip_name = release["tag_name"], f"{mod_id}-{version}.zip"
    assets = [a for a in release.get("assets") or [] if isinstance(a, dict) and type(a.get("id")) is int]
    packages = [a for a in assets if a.get("name") == zip_name and a.get("state") == "uploaded"]
    if type(release.get("id")) is not int or len(packages) != 1:
        raise Reject(f"the release needs one uploaded asset named {zip_name}")
    asset = packages[0]
    for field, value in (("releaseId", release["id"]), ("assetId", asset["id"])):
        if value in policy[field]:
            raise Excluded("excluded by maintainers: " + policy[field][value])
    if type(asset.get("size")) is not int or not 0 < asset["size"] <= mods.MAX_ZIP:
        raise Reject(f"{zip_name} must be between 1 byte and 64 MiB")
    companion = next((a for a in assets if a.get("name") == zip_name + ".sha256"), None)
    try:
        commit = gh.json(f"{base}/git/ref/tags/{quote(tag, safe='')}")["object"]["sha"]
    except NotFound as error:
        raise Reject(f"the tag {tag} no longer exists") from error
    except (KeyError, TypeError) as error:
        raise Unavailable("GitHub returned an unexpected tag record") from error
    key = [commit, release["id"], asset["id"], asset["size"], asset.get("updated_at"), asset.get("digest"),
           companion and [companion["id"], companion.get("updated_at")]]
    if known and known[0] == key:  # nothing changed since this exact release was last validated
        if known[1]["sha256"] in policy["sha256"]:
            raise Excluded("excluded by maintainers: " + policy["sha256"][known[1]["sha256"]])
        return known[1], key
    marker = json.dumps(key)
    if marker in old_rejects:
        rejects[marker] = old_rejects[marker]
        raise Reject(old_rejects[marker])
    try:
        digest = asset.get("digest") if isinstance(asset.get("digest"), str) else ""
        digest = digest[7:].lower() if digest.lower().startswith("sha256:") else ""
        if companion:
            try:
                text = gh.get(f"{base}/releases/assets/{companion['id']}", accept=github.BINARY,
                              limit=1024, download=True).decode("ascii", "replace")
            except (NotFound, TooLarge) as error:
                raise Reject(f"{zip_name}.sha256 cannot be read") from error
            stated = (text.split() or [""])[0].lower()
            if digest and stated != digest:
                raise Reject(f"{zip_name}.sha256 disagrees with the digest GitHub recorded for the ZIP")
            digest = stated
        if not DIGEST.fullmatch(digest):
            raise Reject(f"no SHA-256 for {zip_name}: re-upload the ZIP so GitHub records a digest, "
                         f"or attach {zip_name}.sha256")
        if digest in policy["sha256"]:
            raise Excluded("excluded by maintainers: " + policy["sha256"][digest])
        ref = "?ref=" + quote("refs/tags/" + tag, safe="")
        folder = "" if layout == "single" else f"mods/{mod_id}/"
        text = fetch_text(gh, f"{base}/contents/{folder}mod.json{ref}", "mod.json")
        if text is None:
            raise Reject(f"{folder}mod.json is missing at tag {tag}")
        meta = mods.listing_meta(mods.read_manifest(text), mod_id, version)
        if layout == "collection":
            index = fetch_text(gh, f"{base}/contents/mods.json{ref}", "mods.json")
            if index is None:
                raise Reject(f"mods.json is missing at tag {tag}")
            rows = mods.read_manifest(index, "mods.json").get("mods")
            row = next((r for r in rows if isinstance(r, dict) and r.get("id") == mod_id), None) \
                if isinstance(rows, list) else None
            if row is None:
                raise Reject(f"mods.json at tag {tag} does not list {mod_id}")
            if any(name.lower() == "nativeclient" for name in row):
                raise Reject("mods.json declares nativeClient; client-side mods are not listed")
            for field, expected in (("path", "mods/" + mod_id), ("version", version),
                                    ("compatibleClientVersions", meta["compatibleClientVersions"])):
                if row.get(field) != expected:
                    raise Reject(f"mods.json at tag {tag} disagrees with mod.json on {field}")
        kind, settings = mods.tree_type(
            list_files(gh, f"{base}/contents/{folder}".rstrip("/") + ref),
            list_files(gh, f"{base}/contents/{folder}Server{ref}"))
        fields = dict(meta, type=kind, settings=settings, releaseId=release["id"],
                      assetId=asset["id"], sha256=digest)
        mods.check_row(dict(fields, repository="check/check", repositoryId=1, ownerId=1, layout=layout))
        try:
            data = gh.get(f"{base}/releases/assets/{asset['id']}", accept=github.BINARY,
                          limit=mods.MAX_ZIP, download=True)
        except NotFound as error:
            raise Reject(f"{zip_name} can no longer be downloaded") from error
        except TooLarge as error:
            raise Reject(f"{zip_name} is larger than 64 MiB") from error
        if hashlib.sha256(data).hexdigest() != digest:
            raise Reject(f"{zip_name} does not match its published SHA-256")
        mods.inspect_package(data, mod_id, version, meta, kind, settings)
    except Excluded:
        raise  # policy can change, so maintainer decisions are never cached
    except Reject as error:
        rejects[marker] = str(error)
        raise
    return fields, key


def evaluate(gh, meta, policy, cache):
    """Validate every mod of one repository independently.

    cache is {"keys": {mod: [key, fields]}, "rejects": {key: reason}} from the previous run.
    Returns (layout, {mod: (fields, key)}, notes, rejects). notes are (mod, version, status, reason).
    """
    base = "/repos/" + meta["full_name"]
    notes, rejects, accepted = [], {}, {}
    try:
        single = fetch_text(gh, base + "/contents/mod.json", "mod.json")
        index = fetch_text(gh, base + "/contents/mods.json", "mods.json")
        if single is not None and index is not None:
            raise Reject("the repository has both mod.json and mods.json at its root; keep one layout")
        if single is None and index is None:
            raise Reject("no mod.json (single mod) or mods.json (collection) at the repository root")
        if single is not None:
            layout, ids = "single", [mods.read_manifest(single).get("id")]
        else:
            data = mods.read_manifest(index, "mods.json")
            rows = data.get("mods")
            if type(data.get("version")) is not int or data["version"] != 1 or not isinstance(rows, list):
                raise Reject('mods.json must be {"version": 1, "mods": [...]}')
            if len(rows) > MAX_COLLECTION:
                raise Reject(f"mods.json lists more than {MAX_COLLECTION} mods")
            layout, ids = "collection", [row.get("id") if isinstance(row, dict) else None for row in rows]
    except Reject as error:
        raise Skip("invalid", str(error)) from error
    valid = []
    for mod_id in ids:
        if not isinstance(mod_id, str) or not mods.ID.match(mod_id):
            notes.append((str(mod_id)[:60], None, "skipped", "id: " + mods.HINTS["id"]))
        elif mod_id in valid:
            notes.append((mod_id, None, "skipped", "listed more than once in mods.json"))
        else:
            valid.append(mod_id)
    candidates = {mod_id: [] for mod_id in valid}
    for release in releases_of(gh, base, notes):
        tag = release.get("tag_name")
        match = TAG.fullmatch(tag) if isinstance(tag, str) else None
        if match and match[1] in candidates and not release.get("draft") and not release.get("prerelease"):
            order = tuple(int(part) for part in match[2].split("."))
            candidates[match[1]].append((order, match[2], release))
    for mod_id in valid:
        if (meta["id"], mod_id) in policy["mods"]:
            notes.append((mod_id, None, "excluded",
                          "excluded by maintainers: " + policy["mods"][meta["id"], mod_id]))
            continue
        ordered = sorted(candidates[mod_id], key=lambda c: (c[0], c[1]), reverse=True)
        if not ordered:
            notes.append((mod_id, None, "skipped", f"no published stable release tagged {mod_id}-v<version>"))
        for _, version, release in ordered[:MAX_TRIES]:
            try:
                accepted[mod_id] = check_release(gh, base, layout, mod_id, version, release, policy,
                                                 cache["keys"].get(mod_id), cache["rejects"], rejects)
                notes.append((mod_id, version, "accepted", "listed"))
                break
            except Reject as error:
                notes.append((mod_id, version, "excluded" if isinstance(error, Excluded) else "skipped", str(error)))
        else:
            if len(ordered) > MAX_TRIES:
                notes.append((mod_id, None, "skipped", f"the {MAX_TRIES} newest releases did not qualify; "
                              "older releases were not examined"))
    return layout, accepted, notes, rejects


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
        if len(ids) < total or not all(type(i) is int and i > 0 for i in ids):
            raise Unavailable("the search returned fewer repositories than it counted")
        found.update(ids)

    try:
        window(date(2008, 1, 1), today + timedelta(days=1))
    except (KeyError, TypeError, AttributeError, TooLarge, NotFound) as error:
        raise Unavailable("GitHub returned an unexpected search result") from error
    return found


def row_of(name, repo, owner, layout, fields):
    return {"repository": name, "repositoryId": repo, "ownerId": owner, "layout": layout,
            **{key: fields[key] for key in (
                "id", "name", "author", "description", "version", "kind", "type", "settings", "depends",
                "leagues", "compatibleClientVersions", "releaseId", "assetId", "sha256")}}


def run(gh, policy, previous, state, now, offline=False, bootstrap=False, allow_drop=False):
    """One discovery pass. Returns (catalogue, state, report) or raises RunFailed.

    previous is the last good catalogue (or None) and state its companion (or None).
    Nothing is written here, so an interrupted or failed run leaves the last snapshot alone.
    """
    stamp = now.strftime(STAMP)
    if previous is None and not bootstrap:
        raise RunFailed("no previous snapshot was supplied; pass --bootstrap to start a new catalogue")
    old_rows = {(row["repositoryId"], row["id"]): row for row in (previous or {"mods": []})["mods"]}
    old_state = (state or {}).get("repos", {})
    known = sorted({repo for repo, _ in old_rows})
    entries, fresh, retained, new_state = [], [], [], {}

    def note(repo, name, mod, version, status, reason):
        entries.append({"repositoryId": repo, "repository": name, "mod": mod, "version": version,
                        "status": status, "reason": reason})

    found, search_detail = set(), "offline"
    if not offline:
        for attempt in (1, 2):
            try:
                found, search_detail = search(gh, now.date()), ""
                break
            except Unavailable as error:
                search_detail = str(error)
        if search_detail and not known:
            raise RunFailed(f"topic search failed and there is no earlier snapshot to keep: {search_detail}")

    # Least recently confirmed first, so a rate limit never starves the same repositories.
    queue = sorted(set(known) | found, key=lambda r: (old_state.get(str(r), {}).get("lastOkUtc", ""), r))
    for repo in queue:
        mine = {mod: row for (owner_repo, mod), row in old_rows.items() if owner_repo == repo}
        memory = old_state.get(str(repo), {})
        name = next(iter(mine.values()))["repository"] if mine else None

        def keep(reason, misses=0):
            """Carry this repository's previous listings forward unchanged."""
            last = memory.get("lastOkUtc") or (previous or {}).get("generatedUtc", stamp)
            age = now - datetime.strptime(last, STAMP).replace(tzinfo=timezone.utc)
            for mod, row in sorted(mine.items()):
                if not offline and age > timedelta(days=RETAIN_DAYS):
                    note(repo, name, mod, row["version"], "removed",
                         f"not confirmed for more than {RETAIN_DAYS} days: {reason}")
                else:
                    retained.append(row)
                    note(repo, name, mod, row["version"], "retained", reason)
            if not mine:
                note(repo, name, None, None, "deferred", reason)
            new_state[str(repo)] = dict(memory, lastOkUtc=last, misses=misses)

        if repo in policy["repos"]:
            note(repo, name, None, None, "excluded", "excluded by maintainers: " + policy["repos"][repo])
            continue
        if offline:
            keep("restored from the earlier snapshot without contacting GitHub")
            continue
        try:
            meta = gh.json(f"/repositories/{repo}")
            if not isinstance(meta, dict) or meta.get("id") != repo:
                raise Unavailable("GitHub returned a different repository")
            name, _, owner = identity(meta)
            if not isinstance(meta.get("topics") or [], list):
                raise Unavailable("GitHub returned an incomplete repository record")
            gate(meta, policy)
            cache = {"keys": {mod: [memory.get("keys", {}).get(mod), mine[mod]] for mod in mine},
                     "rejects": memory.get("rejects", {})}
            layout, accepted, notes, rejects = evaluate(gh, meta, policy, cache)
        except NotFound:
            misses = memory.get("misses", 0) + 1
            if mine and misses < GONE_RUNS:
                keep("GitHub reported the repository missing once; it is removed if still missing next run", misses)
            else:
                note(repo, name, None, None, "removed", "the repository no longer exists or is no longer public")
            continue
        except (Unavailable, TooLarge, KeyError, TypeError, AttributeError, ValueError) as error:
            # Malformed GitHub data is treated like an outage: keep what was already validated.
            keep(f"GitHub could not be read ({str(error) or type(error).__name__}); the earlier listing is kept")
            continue
        except Skip as error:
            note(repo, name, None, None, "removed" if mine else "skipped", f"{error.status}: {error}")
            continue
        for mod, version, status, reason in notes:
            note(repo, name, mod, version, status, reason)
        for mod in sorted(set(mine) - set(accepted)):
            note(repo, name, mod, mine[mod]["version"], "removed", "no release of this mod qualifies any more")
        for mod, (fields, key) in accepted.items():
            fresh.append(row_of(name, repo, owner, layout, fields))
        new_state[str(repo)] = {"lastOkUtc": stamp, "misses": 0, "rejects": rejects,
                                "keys": {mod: key for mod, (fields, key) in accepted.items()}}

    # Fresh answers win. A kept listing that now contradicts one is dropped, not published.
    rows, logins, owners, names, repos, releases, assets = [], {}, {}, {}, {}, set(), set()
    order = lambda row: (row["repositoryId"], row["id"])
    for row, source in [(r, "fresh") for r in sorted(fresh, key=order)] + \
                       [(r, "retained") for r in sorted(retained, key=order)]:
        reason = excluded(policy, row)
        lower = row["repository"].lower()
        login, shape = lower.split("/")[0], (lower, row["ownerId"], row["layout"])
        if reason:
            note(row["repositoryId"], row["repository"], row["id"], row["version"], "excluded",
                 "excluded by maintainers: " + reason)
        elif (logins.get(login, row["ownerId"]) != row["ownerId"] or owners.get(row["ownerId"], login) != login
              or names.get(lower, row["repositoryId"]) != row["repositoryId"]
              or repos.get(row["repositoryId"], shape) != shape
              or row["releaseId"] in releases or row["assetId"] in assets):
            note(row["repositoryId"], row["repository"], row["id"], row["version"], "removed",
                 f"this {source} listing conflicts with another repository's current identity")
        else:
            logins[login], owners[row["ownerId"]] = row["ownerId"], login
            names[lower], repos[row["repositoryId"]] = row["repositoryId"], shape
            releases.add(row["releaseId"])
            assets.add(row["assetId"])
            rows.append(row)
    rows.sort(key=order)
    catalogue = {"version": 1, "generatedUtc": stamp, "mods": rows}
    try:
        read_catalogue(dump(catalogue))
    except ValueError as error:
        raise RunFailed(f"the generated snapshot failed catalogue v1 validation: {error}") from error

    new_rows = {order(row): row for row in rows}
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
    hidden = {(e["repositoryId"], e["mod"]) for e in entries if e["status"] == "excluded"} | \
        {key for key in old_rows if key[0] in policy["repos"]}
    lost = [key for key in old_rows if key not in new_rows and key not in hidden]
    if not allow_drop and (len(lost) > max(5, len(old_rows) // 4) or (len(old_rows) > 1 and not rows and lost)):
        raise RunFailed(f"{len(lost)} of {len(old_rows)} listings would disappear in one run; "
                        "check the report, then rerun with --allow-drop if this is expected")

    waiting = sum(e["status"] in ("retained", "deferred") for e in entries)
    status = "offline" if offline else "degraded" if search_detail or waiting else "ok"
    full = stamp if status == "ok" else (state or {}).get("lastFullSuccessUtc")
    counts = {name: sum(e["status"] == name for e in entries)
              for name in ("accepted", "retained", "skipped", "excluded", "removed", "deferred")}
    report = {
        "version": 1, "generatedUtc": stamp, "status": status, "listed": len(rows),
        "search": {"complete": not search_detail, "found": len(found), "detail": search_detail},
        "requests": gh.requests if gh else 0, "stopped": gh.down if gh else None,
        "previousGeneratedUtc": (previous or {}).get("generatedUtc"), "lastFullSuccessUtc": full,
        "counts": counts,
        "changes": [{"repositoryId": key[0], "mod": key[1], "change": change, "detail": detail}
                    for key, change, detail in changes],
        "entries": sorted(entries, key=lambda e: (e["repositoryId"], e["mod"] or "", e["version"] or "")),
    }
    return catalogue, {"version": 1, "generatedUtc": stamp, "lastFullSuccessUtc": full, "repos": new_state}, report


# ---- output ------------------------------------------------------------------------------

def dump(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def cell(value):
    """Untrusted text made safe for a Markdown table cell."""
    text = "".join(char if char.isprintable() else " " for char in str(value if value is not None else ""))
    for char in "\\`*_[]<>|#!~":
        text = text.replace(char, "\\" + char)
    return text[:200]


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
    """Replace each file atomically, catalogue.json last."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files:
        temporary = folder / (name + ".tmp")
        temporary.write_text(text, "utf-8", newline="\n")
        os.replace(temporary, folder / name)


def load_previous(folder):
    """(catalogue, state) from an earlier output folder. A damaged snapshot stops the run."""
    if folder is None:
        return None, None
    try:
        catalogue = read_catalogue((folder / "catalogue.json").read_text("utf-8"))
    except (OSError, ValueError) as error:
        raise RunFailed(f"the previous snapshot in {folder} cannot be used: {error}") from error
    try:
        state = json.loads((folder / "state.json").read_text("utf-8"))
        if not isinstance(state, dict) or not isinstance(state.get("repos"), dict):
            state = None
    except (OSError, ValueError):
        state = None  # the catalogue alone is enough; everything is revalidated in full
    return catalogue, state


# ---- commands ----------------------------------------------------------------------------

def command_run(args):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    gh = None if args.offline else GitHub(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
                                          max_requests=args.max_requests)
    try:
        policy = load_policy(args.policy)
        previous, state = load_previous(args.previous)
        catalogue, state, report = run(gh, policy, previous, state, now, offline=args.offline,
                                       bootstrap=args.bootstrap, allow_drop=args.allow_drop)
    except (RunFailed, Fatal, ValueError, KeyError, OSError) as error:
        message = f"Discovery failed at {now.strftime(STAMP)}. The previous snapshot was left unchanged.\n\n{error}\n"
        write(args.out, [("last-failure.md", message)])
        sys.exit("Discovery failed: " + str(error))
    prefix = "dry-run-" if args.dry_run else ""
    files = [(prefix + "report.json", dump(report)), (prefix + "report.md", markdown(report)),
             (prefix + "catalogue.json", dump(catalogue))]
    write(args.out, files if args.dry_run else [("state.json", dump(state))] + files)
    if not args.dry_run:
        (args.out / "last-failure.md").unlink(missing_ok=True)
    print(markdown(report, limit=40))
    print(("Dry run: no snapshot was replaced. " if args.dry_run else "") + f"Output is in {args.out}")


def show(notes):
    for mod, version, status, reason in notes:
        print(f"  [{status}] {mod or 'repository'}{' ' + version if version else ''}: {reason}")
    return any(status == "accepted" for _, _, status, _ in notes) and \
        not any(status in ("skipped", "excluded") and version is None for _, version, status, _ in notes)


def command_check(args):
    policy = load_policy(args.policy)
    if args.local:
        return check_local(args.local, args.zip)
    if not args.repository or not REPOSITORY.match(args.repository):
        sys.exit("Give a repository as owner/name, or --local <mod folder>.")
    gh = GitHub(os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"), max_requests=200)
    try:
        meta = gh.json("/repos/" + args.repository)
        name = identity(meta)[0]
        print(f"{name} (repository ID {meta['id']}, publisher ID {meta['owner']['id']})")
        gate(meta, policy, require_topic=False)
        layout, accepted, notes, _ = evaluate(gh, meta, policy, {"keys": {}, "rejects": {}})
    except NotFound:
        sys.exit("GitHub cannot find that public repository. Check the spelling and that it is public.")
    except Skip as error:
        sys.exit(f"Not eligible ({error.status}): {error}")
    except (Unavailable, Fatal) as error:
        sys.exit(f"GitHub could not be read right now ({error}). Without a token GitHub allows about 60 "
                 "requests an hour; set GITHUB_TOKEN or try again later.")
    print(f"Layout: {layout}")
    good = show(notes)
    topic = TOPIC in (meta.get("topics") or [])
    if not topic:
        print(f"  [todo] The repository does not have the {TOPIC} topic yet. Add it to opt in.")
    print("Result: " + ("this repository qualifies for discovery." if good and topic else
                        "every mod qualifies; add the topic to be listed." if good else
                        "not everything qualifies yet. Fix the items above and run the check again."))
    sys.exit(0 if good else 1)


def check_local(folder, package):
    """Check a mod folder (and optionally its release ZIP) before anything is published."""
    try:
        manifest = mods.read_manifest((folder / "mod.json").read_text("utf-8-sig"))
        mod_id, version = manifest.get("id"), manifest.get("version")
        if not isinstance(mod_id, str) or not mods.ID.match(mod_id):
            raise Reject("id: " + mods.HINTS["id"])
        if not isinstance(version, str) or not mods.VERSION.match(version):
            raise Reject("version: " + mods.HINTS["version"])
        meta = mods.listing_meta(manifest, mod_id, version)
        names = lambda path: [p.name for p in path.iterdir() if p.is_file()] if path.is_dir() else []
        kind, settings = mods.tree_type(names(folder), names(folder / "Server"))
        mods.check_row(dict(meta, type=kind, settings=settings, repository="check/check", repositoryId=1,
                            ownerId=1, layout="single", releaseId=1, assetId=1, sha256="0" * 64))
        print(f"mod.json is valid: {mod_id} {version} ({kind} mod, settings.json {'present' if settings else 'absent'})")
        print(f"Tag the release commit {mod_id}-v{version} and attach {mod_id}-{version}.zip")
        if package:
            data = package.read_bytes()
            if package.name != f"{mod_id}-{version}.zip":
                raise Reject(f"the ZIP must be named {mod_id}-{version}.zip")
            if not 0 < len(data) <= mods.MAX_ZIP:
                raise Reject("the ZIP must be between 1 byte and 64 MiB")
            mods.inspect_package(data, mod_id, version, meta, kind, settings)
            print(f"{package.name} is valid. SHA-256 {hashlib.sha256(data).hexdigest()}")
    except OSError as error:
        sys.exit(f"Cannot read {error.filename}: {error.strerror}")
    except UnicodeDecodeError:
        sys.exit("Not eligible: mod.json is not UTF-8 text")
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
    check = commands.add_parser("check", help="check one repository or a local mod folder")
    check.add_argument("repository", nargs="?", help="owner/name on GitHub")
    check.add_argument("--local", type=Path, help="mod folder containing mod.json")
    check.add_argument("--zip", type=Path, help="release ZIP to check together with --local")
    check.set_defaults(handler=command_check)
    for command in (scan, check):
        command.add_argument("--policy", type=Path, default=ROOT / "policy.json", help="maintainer policy file")
    args = parser.parse_args(argv)
    args.handler(args)


if __name__ == "__main__":
    main()
