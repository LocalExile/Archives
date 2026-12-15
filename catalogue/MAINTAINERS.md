# Operating community discovery

`discover.py run` finds repositories with the `localexile-mod` topic and writes a catalogue
v1 snapshot. It reads GitHub's API and release ZIPs as data. It never checks out, builds or
runs anything from a discovered repository, and it never publishes.

## What a run does

1. **Search** the topic across GitHub, in date windows when there are more than 1000 results.
   A search GitHub marks incomplete, or that returns fewer repositories than it counted, is
   retried once and then treated as failed.
2. **Recheck every repository** from the search *and* from the previous snapshot directly by
   its numeric ID. Search only finds new repositories. Whether a listing stays is decided by
   this direct answer, so a failed search can delay additions but cannot delist anything.
3. **Validate each mod on its own**: layout on the default branch, then `mod.json` at the
   release tag, the release asset name, its SHA-256, and the ZIP contents. Up to three
   releases per mod are tried, newest first, so a broken release falls back to the last good
   one. The tag is read again after the ZIP is checked; a tag that moved meanwhile is skipped
   until the next run. A problem in one mod of a collection does not affect the others.
4. **Assemble** the snapshot sorted by repository ID and mod ID, apply `policy.json`, validate
   the result with `validate.py`, and compare it with the previous snapshot.
5. **Write** `catalogue.json` (last), `state.json`, `report.json` and `report.md`. Each file is
   replaced atomically. A failed run writes only `last-failure.md` (and `last-failure.json` when
   the loss guard tripped, carrying the full diagnostic report of proposed removals).

| Situation | Result |
|---|---|
| Topic removed, repository archived, disabled or a fork | Removed at once (GitHub answered clearly) |
| Repository deleted or made private (GitHub normally answers "not found" for both) | Kept after the first "not found" answer, removed at the second |
| GitHub error, timeout, rate limit, request budget used, or an answer missing expected fields | Earlier listing kept and marked `retained`; run status `degraded` |
| Request budget ran out partway through a collection | Mods already checked are updated; the rest are kept and go first next run |
| One mod's release cannot be read (for example its download fails) | That mod's earlier listing is kept; the other mods are still checked |
| GitHub's release list is incomplete or a download arrives cut off | Treated as a GitHub error: the earlier listing is kept and nothing is remembered against the release |
| ZIP with a native or mixed-mode DLL, an executable, a `client` folder, ZIP64 fields or an unusual compression method | That release is skipped |
| Not confirmed for 7 days | Removed, with the reason in the report |
| Renamed, or transferred to another owner | Listing follows the repository ID; reported as `renamed` or `owner-changed` |
| ZIP replaced under the same version | Listed with the new digest; reported as `asset-replaced` |
| More than 5 listings and more than a quarter of the catalogue would vanish, or a catalogue of more than one listing would become empty | Run fails; nothing is replaced. Rerun with `--allow-drop` once you have confirmed the loss is genuine |
| No previous snapshot | Run fails unless `--bootstrap` is given |
| Official LocalExile-Mods repository | Never listed here. It keeps its own feed, so the two cannot overlap |

Unchanged releases are recognised by tag commit, release, asset and digest and are not
downloaded again, so a steady-state run costs a handful of requests per repository.
`state.json` holds that memory. It is used only when its `rulesVersion` matches the current
code and its digest matches the SHA-256 of the `catalogue.json` beside it; otherwise it is
ignored and everything is checked in full.

## Commands

Run from the `catalogue` folder with `GITHUB_TOKEN` set (a token with no scopes is enough).

```sh
# See what a scan would produce. Writes dry-run-* files only.
python discover.py run --previous snapshots/current --out snapshots/next --dry-run

# Real run. Point --previous at the last good folder and --out at a new one.
python discover.py run --previous snapshots/current --out snapshots/next

# First ever run
python discover.py run --bootstrap --out snapshots/first

# Check one repository the way an author would
python discover.py check owner/name
```

Read `report.md` first. `status` is `ok`, `degraded` (some listings were kept without a fresh
check, or the search failed) or `offline`. "Last fully successful scan" shows how stale the
data may be: investigate when it is more than two hours old. `ok` means every repository gave
a complete, fresh answer in that run. `report.json` lists every
repository and mod with `accepted`, `retained`, `skipped`, `excluded`, `removed` or `deferred`
and a reason written for the author.

## Excluding something

Edit [policy.json](policy.json). Every rule needs a `reason`, which is shown in reports and
to the author. Use GitHub's numeric IDs, which survive renames. `discover.py check owner/name`
prints the repository ID; release and asset IDs are in `catalogue.json`.

```json
{
  "officialRepositoryIds": [1449354012],
  "allowedForkIds": [],
  "exclude": [
    {"repositoryId": 123, "reason": "malware report #45"},
    {"repositoryId": 123, "mod": "orchard", "reason": "impersonates another mod"},
    {"releaseId": 456, "reason": "crashes servers; fixed in the next version"},
    {"assetId": 789, "reason": "tampered package"},
    {"sha256": "<64 lowercase hex>", "reason": "known bad file under any name"}
  ]
}
```

A release, asset or digest rule hides that version; an older valid version can take its place.
Exclusions are applied on every run, to cached and kept listings, and on restore. Removing a
rule relists the mod at the next run. `allowedForkIds` lists forks approved as independent mods.
A malformed policy stops the run rather than running without exclusions.

## Roll back

Keep earlier output folders. To go back, rebuild from one without contacting GitHub. Current
exclusions are still applied:

```sh
python discover.py run --offline --previous snapshots/2026-12-14 --out snapshots/restored
```

Use the restored folder as `--previous` for the next normal run. `state.json` is optional:
without it everything is simply revalidated in full.

## The workflow

[discover.yml](../.github/workflows/discover.yml) runs the same command hourly and on demand.

- Scheduled runs do nothing until the repository variable `CATALOGUE_DISCOVERY_ENABLED` is
  `true`. Manual runs default to a dry run.
- Permissions are `contents: read` and `actions: read`. There is no publishing step. The
  snapshot is stored as the `catalogue-snapshot` artifact, and the next run paginates all
  matching artifacts to find the newest trusted one recorded on the default branch as its
  previous snapshot. If that artifact exists but cannot be downloaded, the run fails instead of
  continuing from an older one.
- **First enable**: start the workflow by hand with *bootstrap* on and *dry run* off, read
  the summary, and only then set `CATALOGUE_DISCOVERY_ENABLED`. Until a snapshot exists,
  scheduled runs fail with "no previous snapshot". Snapshots expire after 90 days, so repeat
  this step after a longer pause.
- GitHub pauses schedules in repositories with no activity for 60 days and can delay them
  under load. A failed run notifies the person who last edited the schedule.
- The workflow token allows 1000 requests an hour. The run stops asking at 900 and keeps the
  remaining listings as they were. The topic search may use at most a third of that, so it cannot
  starve the rechecks. Listed repositories go before unlisted ones, and within
  each group, as inside a collection, the least recently checked goes first. One repository
  may use at most a quarter of the budget per run. A short budget therefore still reaches
  every listing in turn, and unlisted repositories cannot crowd out listed ones.
- This is a capacity limit, not a guarantee. One token allows roughly 900 requests an hour, an
  unchanged mod costs one and a new release about seven. If "Last fully successful scan" keeps
  falling behind, the catalogue has outgrown one token: several hundred large listed
  collections, or one collection that needs more than a week of turns to check, would let
  listings reach the 7-day limit. The loss guard then stops the run instead of publishing a
  mass removal.
- Many unlisted repositories that are expensive to check can delay *new* listings. Exclude
  them by repository ID; excluded repositories cost no requests.

## Limits worth knowing

- A SHA-256 proves the file is the one the author uploaded. It says nothing about what the
  code does. Listings are not reviewed. The DLL check only tells a .NET assembly from a native
  library; .NET code can still do anything the server process can.
- A catalogue with a single listing may become empty without tripping the loss guard, so its
  author can opt out without a maintainer.
- A dry run that fails writes `dry-run-last-failure.md`.
- GitHub lookups by repository ID (`/repositories/<id>`) are how renames are followed. That
  route is stable but not in GitHub's reference documentation.
- Only the newest 1000 releases of a repository are read. A collection that lists more than
  500 mods is refused as a whole.
- When the request budget is short, a large catalogue is rechecked over several runs. Nothing
  is delisted for that reason until the 7-day limit.
