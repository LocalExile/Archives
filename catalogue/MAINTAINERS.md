# Operating the community catalogue

[Community discovery](../.github/workflows/discover.yml) runs on Archives `main`.
It reads public repositories and releases as data. It never builds or runs a mod.
Only `catalogue.json` goes to the `catalogue` branch. Waypoint reads
[the public URL](https://raw.githubusercontent.com/LocalExile/Archives/catalogue/catalogue.json)
over anonymous HTTPS without a GitHub API call. Installation still has separate checks.
The official LocalExile-Mods indexes and website deployment are independent.

## Before activation

1. In **Settings → Actions → General**, allow Actions and the pinned GitHub actions
   `checkout`, `setup-python`, `upload-artifact` and `download-artifact`. Check organization
   restrictions and allow at least 14 days of artifact retention. Leave the default token
   read-only. No PAT, deploy key, Pages, PR write access or secrets are needed.
2. In **Settings → Rules → Rulesets**, protect `main` with an active branch ruleset.
   Require pull requests and the `contract` check once available. Block deletions and
   force pushes. Give the workflow no bypass. Review workflow, tooling and policy changes
   carefully and limit repository write access.
3. Protect `catalogue` from deletion and force pushes. Allow the Actions token to create
   it and push fast-forwards directly. A PR requirement or blanket update restriction there
   can block publishing. Reserve the name `catalogue` against tag creation too.
   GitHub's `contents: write` spans the repository. Branch naming alone offers no isolation.
4. Under **Settings → Secrets and variables → Actions → Variables**, check repository
   and inherited values. Both switches default to off. Use the exact string `true` to enable.

| Variable | What it enables |
|---|---|
| `CATALOGUE_DISCOVERY_ENABLED` | Hourly checks at minute 17. With publication off these only update reports and recheck state. |
| `CATALOGUE_PUBLICATION_ENABLED` | The write job for eligible manual and scheduled runs. Leave off until previewed. |

## First publication and verification

1. With both switches off, choose **Actions → Community discovery → Run workflow** on
   `main`. Keep **Dry run** checked, select **First publication** (`bootstrap`) and
   leave all other inputs at their defaults. Manual previews need no switch.
2. Require a complete search, an `ok` report and the expected publishers, versions and
   listing count. Inspect `catalogue.json` and `report.json` in `catalogue-diagnostics`.
   A genuinely empty first feed is valid. Confirm no eligible releases were missed.
   Never add placeholders or official mods. Copy the **Review code** from the summary.
3. Enable **only publication**. Start a **new** run on `main` with the same options,
   uncheck **Dry run** and paste the code into `reviewed`. This rebuilds the snapshot.
   The code binds the rows, policy revision, branch tip, restore target and loss override.
   Only generation time and download counts may differ. Preview again on a mismatch.
4. Check that **publish** succeeded and the `catalogue` branch contains just the one
   regular file. The first commit has no parent. Compare the downloaded SHA-256 with
   the candidate hash in the run summary. In a shell at the repository root, with
   [the Python requirements](../CONTRIBUTING.md) installed, run

   ```sh
   file=$(mktemp)
   curl -fsSL https://raw.githubusercontent.com/LocalExile/Archives/catalogue/catalogue.json -o "$file"
   python catalogue/validate.py "$file"
   sha256sum "$file"
   ```

5. Allow several minutes for GitHub's CDN, including cached 404s. In a current Waypoint
   open **Mods → Browse → Community mods (LocalExile/Archives)** and refresh. Compare
   listings and publishers, or confirm zero listings without an unpublished/error message.
   Check Official mods separately. No installation is needed. Waypoint can reuse a fresh
   browse cache for 15 minutes. A 404 means unpublished and clears the community cache.
6. Only then enable **scheduled discovery**. Inspect the next scheduled report and
   confirm that unchanged data leaves the branch alone. Never bootstrap an existing feed.

## Routine operation

- The read-only job uses `contents: read` and `actions: read`. It searches for
  `localexile-mod`, rechecks every published repository by numeric ID and validates
  layouts, tags, release assets, SHA-256 and ZIP contents. It tries up to three stable
  releases per mod, newest first. A broken new release can fall back to a valid older one.
  Valid dual-side packages go in the optional `leceV1` array. Older readers see
  only `mods`. Review both arrays together for additions, exclusions and rollbacks.
  A detected client declaration or client payload stops fallback even if invalid.
  A package requesting RawAccess is ineligible. The first scan with the new rules
  rechecks previous verdicts, including rejected client releases.
  Existing listings removed this way still count toward the loss guard. Maintainer
  release, asset or digest exclusions still run first and can fall back to an older
  version; exclude the mod or repository to keep it unlisted.
- It applies current exclusions, validates v1 again on disk, checks for unexpected fields,
  verifies the report and enforces **10 MiB of UTF-8**. It never truncates to fit.
  Incomplete searches, missing answers, budget exhaustion and degraded runs issue
  no publication digest, even with `allow_drop`. Check the summary even on green runs.
- Only the separate `publish` job gets `contents: write`. It checks the exact same-run
  artifact ID, file list, size and validated digest. It rechecks both tips. A Git lease
  requires the remote tip to match the new commit's sole parent, or to be absent for
  bootstrap. Only creation and fast-forwards are possible. Never rewrite history or
  merge `catalogue` into `main`. Pause and drain runs before urgent policy changes
  because moving `main` and updating `catalogue` are separate operations.
- `generatedUtc` dates the published snapshot. Check the summary for the latest complete
  scan. Timestamp changes alone produce no commits. Scheduled changes to download counts
  alone wait until the next UTC day. Other changes, including edited notes, can publish
  on the next complete scan. Git retains earlier public content, including old descriptions.
- Investigate over two hours without a complete scan. GitHub can delay schedules or
  disable them after 60 days of repository inactivity. Check **Actions** for an enable
  prompt. Discovery budgets 900 API calls, reserves two thirds for rechecks and prioritizes
  listed repositories. Long-running gaps may require reducing load or resolving a stuck
  repository before a complete scan can publish. Only the newest 1,000 releases per
  repository are scanned (previously listed mods beyond that window are rechecked by tag),
  and collections listing over 500 mods are refused as a whole. Even cached tag checks must
  fit the run budget and each repository's quarter share (225 requests). If the same
  collection stops there despite saved progress, review its size and tag history before
  retrying. An incomplete run cannot be approved for publication.

## Excluding something

Edit [policy.json](policy.json). Every rule needs a `reason`, which is shown in reports and
to the author. Use GitHub's numeric IDs, which survive renames. `discover.py check owner/name`
prints the repository ID. Release and asset IDs are in `catalogue.json`.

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

A release, asset or digest rule hides that version. An older valid version can take its place.
Exclusions are applied on every run, to cached and kept listings, and on restore. Removing a
rule lets it qualify again. `allowedForkIds` lists forks approved as independent mods.
A malformed policy stops the run rather than running without exclusions.

## Pause, recover or roll back

- **Freeze publication** by setting `CATALOGUE_PUBLICATION_ENABLED` to `false`.
  Turn off `CATALOGUE_DISCOVERY_ENABLED` too for a full pause. Cancel pending runs,
  wait for active writes to settle and inspect the branch tip. Never delete the branch.
- **Retry** with a new **Run workflow** on `main`. A pending run can be replaced by
  another queued run. Never use **Re-run jobs** to publish. Check the actual branch
  even after a failed or cancelled upload. Preview with **Dry run** on and bootstrap off.
  Inspect the report, enable publication and repeat with **Dry run** off. Paste the
  review code to require the reviewed listings. Verify before resuming schedules.
- **Rebuild missing state** if the first scan needs multiple passes. With both switches
  off, uncheck **Dry run** to save progress only. Leave the code, restore and loss inputs
  empty. Check bootstrap only if the branch has never existed. Repeat as needed, then
  run a dry preview before enabling publication. Investigate persistent failures.
- **Unexpected loss** of more than five listings and over a quarter of the previous
  catalogue, or any unexplained drop to zero, blocks publication. Check every removal.
  The guard discounts only exclusions matching the actual previous listing. If intentional,
  preview with `allow_drop` checked, then repeat with the code and **Dry run** off.
- **Rollback** with schedules paused. In **Code → catalogue → Commits**, copy the full
  40-character SHA of a known-good snapshot. Enter it in `restore` for a dry run.
  Use the current tip to reapply exclusions without scanning releases. Only first-parent
  catalogue history qualifies. The workflow rebuilds under today's policy, checks current
  repository identity, topic and fork eligibility and compares removals to the live tip.
  It reuses historical package verdicts. Inspect old versions and digests. If a publisher
  changed, opted out or cannot be verified, resolve that first or run fresh discovery.
  If the loss guard stops the preview, inspect all removals and preview again with
  `allow_drop` checked. Keep that selection for the confirmed run. Enable only publication
  and repeat with the code, same inputs and **Dry run** off. A changed result appends a
  restore commit. Verify as above. Fix the cause or exclude the bad version before
  resuming discovery, which otherwise selects the latest qualifying release again.

### What survives failure

The branch is the durable list and history. There is no generated data on `main`.
Actions artifacts are working data, **visible to repository readers**. Never include secrets.

| Artifact | Retention | Purpose |
|---|---|---|
| `catalogue-state` | 14 days | `state.json` with package checks, queue, missing counts and validation times |
| `catalogue-diagnostics` | 7 days | Reports and the preview JSON for dry runs |
| `catalogue-public` | 1 day | Only the validated file for the same run's write job |

Look back at most ten successful runs of this workflow at the same `main` revision.
Only first attempts can supply state. Previews never supply it.
The archive digest, structure, rules version and hash of the live file must match.
A failed push leaves the old baseline. If a push succeeded before a later failure,
use the actual branch tip. Missing, expired, corrupt or mismatched state triggers a full
recheck from that tip. Never bootstrap after an outage or promote an old artifact.
Partial scans save queue progress, missing counts and checks of new packages separately
from the live rows. Reuse requires the same release, asset and tag key. Two missing
responses normally confirm deletion. Losing state restarts that count. Discovery can
propose removals after seven days without confirmation, but a degraded proposal never
replaces the public catalogue.

**Damaged branch** — Freeze both switches and have an administrator investigate the
last push and permissions. For broken JSON or an oversized file, inspect the damaged
commit in **Code → catalogue → Commits**. Verify its sole parent was published by the
trusted workflow, then use that parent's SHA in the rollback procedure. This appends
a reviewed repair, even when listings match. For extra files, an invalid schema,
untrusted history or multiple damaged commits, keep publishing paused. Have maintainers
review a targeted repair through protected `main` using a verified comparison snapshot
and current policy. Never reset the branch to old, unfiltered bytes. Policy changes
cannot purge public history or files players already downloaded.

## Local checks

Run from `catalogue/`. The CLI writes local files only. Set a read token in
`GITHUB_TOKEN` for online commands (`check` can also run anonymously on small repositories).
Use synthetic data for tests. A local offline restore reapplies exclusions
without the hosted publisher check and cannot publish.

```sh
python discover.py check owner/name
python discover.py run --previous snapshots/current --out snapshots/next --dry-run
python discover.py run --offline --previous snapshots/earlier --out snapshots/restored
python -m unittest -v
```
