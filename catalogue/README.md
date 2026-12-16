# LocalExile community catalogue

This directory defines the Waypoint v1 community catalogue and generates it from public
GitHub repositories. Discovery and publication are off by default. Once enabled, the
only file on the `catalogue` branch is served anonymously at
[catalogue.json](https://raw.githubusercontent.com/LocalExile/Archives/catalogue/catalogue.json).
A 404 means unpublished. A valid snapshot with zero mods is an available, empty catalogue.
LocalExile-Mods keeps its own `mods.json`, `releases.json` and release process.

- Mod authors: start with the [author guide](AUTHORS.md) and `python discover.py check`.
- Maintainers: see [operating discovery](MAINTAINERS.md) for runs, exclusions and rollback.

## Publishing a server mod

1. Choose a public GitHub repository. Put one [mod.json](examples/single/mod.json) in the root,
   or use a [collection index](examples/collection/mods.json) with a manifest in each
   `mods/<id>/` folder. Use one layout per repository. Keep the mod ID lowercase and stable.
2. List the LocalExile releases you tested in `compatibleClientVersions`. Preserve the exact
   version including a beta suffix. Use `leagues: "listed"` for a mod restricted to leagues that select it.
3. Tag the release commit `<id>-v<version>`. Attach `<id>-<version>.zip` to a published stable
   GitHub release. For the single example these are `orchard-v1.0.0` and `orchard-1.0.0.zip`.
   The archive root is the installed mod folder with its matching manifest, scripts or compiled
   server assembly, and any required settings and data. Do not wrap it in another directory.
   Supply a SHA-256 via the GitHub asset digest or a matching `<id>-<version>.zip.sha256` companion.
4. Add the GitHub topic `localexile-mod` to opt the repository in.
   Removing it requests delisting. Existing installations remain in place.

A collection releases each mod separately. A development branch, draft, prerelease, missing
package or missing digest does not provide a new catalogue version. A server mod may include a declared LECE
client component. See [packaging requirements](AUTHORS.md#lece-client-components).
Official and manually selected repositories keep their own paths.

## From a release to a listing

[Example snapshot](examples/catalogue.json) - [JSON Schema](catalogue.schema.json)

- Use the default branch for discovery. Resolve each candidate against its release tag.
  Read metadata from the tagged manifest. A collection's tagged index must agree on ID,
  version, path and compatibility. Reject ambiguous layouts and mismatches.
  Check the tagged manifest and package for client components even when the index
  has no native summary. An omitted summary does not establish a server-only package.
- Copy the manifest's ID, name, credited author, description, version, kind, dependencies,
  league scope (`all` or `listed`; optional `only` and `conflicts` limits remain in the tagged manifest)
  and compatibility. Normalize absent description to empty text, kind to
  `feature`, dependencies to an empty list and league scope to `all`. Require a name and author without control characters.
  Determine script/project and settings from the tagged layout (server project at the mod root or under Server/, or loose scripts,
  settings.json present or absent). Verify the installed package agrees before installation.
- Use GitHub's numeric repository, owner, release and ZIP asset IDs. Record the owner/name
  separately for display. Normalize SHA-256 to 64 lowercase hex characters without a prefix.
  Never take identity or trust from author-supplied manifest fields. Listings may also carry
  optional informational release metadata: `publishedUtc` (UTC ISO-8601 whole seconds),
  `zipBytes` (verified ZIP byte size, `1..67108864`), `downloadCount` (download count of the
  listed release ZIP asset, non-negative 64-bit integer) and `notes` (release notes text, at
  most 4,096 characters).
- Include the highest eligible stable three-part version per (repository ID, mod ID)
  among the three newest stable releases. Stop at the first detected client release
  so an older server-only build cannot represent a mod that has moved to LECE.
  Different publishers can use the same ID. A single repository has one root mod or
  multiple collection entries with distinct IDs. One repository ID maps to one owner,
  layout and case-insensitive name, and vice versa for repository names.
  Within one snapshot a case-insensitive owner login maps to one owner ID and vice versa.
  Release and asset IDs are each unique across listings. Preserve positive signed 64-bit
  integers exactly, including in web clients. Use a lossless decoder before converting to text.
- Use feature or script for kind. Type describes packaging independently.
  Reject duplicate dependencies, exact self-dependencies and duplicate compatibility entries.
  Dependency IDs are case-sensitive and do not select a publisher. Mod IDs must also work
  as Windows folder names and Git release tags (no trailing period, consecutive periods `..`,
  reserved Windows device basename or reserved `mod-state.txt`).
- Derive folder, tag and filename from layout, ID and version. Do not accept paths,
  arbitrary download URLs or official status from the community feed.
- Keep `mods` server-only. The optional [`leceV1` array](examples/lece.json) contains
  dual-side releases with a required `nativeClient` summary. Readers without LECE support
  ignore that array. Apply all identity, size and publication rules to the combined set.
  The summary carries `required`, `sdkVersionRange`, `supportedBuilds`, `replacesCount`,
  `datPatchesCount` and, if shipped, `assembly`. Never use it to authorize client changes.
  Waypoint checks the digest and staged manifest and asks the player to review the audit.
  A digest describes file integrity. It does not certify the publisher or code.
- Emit UTF-8 JSON with integer version 1, UTC creation time to whole seconds and at most
  10,000 listings and 10 MiB (10,485,760 bytes). Limit nesting to 64 containers. Never truncate
  a scan to fit. Reject duplicate properties, malformed
  entries and unsupported versions as a whole. Readers may ignore new informational fields.
  Changes to required behaviour need a new format version. A valid empty example alone
  does not authorize replacing a live cache after a failed scan.

## Check the contract locally

From the catalogue directory with Python 3.12, run

```sh
python -m pip install -r requirements.txt
python validate.py examples/catalogue.json
python validate.py examples/lece.json
python -m unittest -v
```

The validator checks the schema and cross-entry rules offline. It does not fetch releases,
inspect ZIPs or execute mods. Discovery (`discover.py`, `mods.py`, `github.py`) does fetch and
inspect releases; its tests in `test_discover.py` run against a fake GitHub and stay offline. Example IDs and digests are fictional. The two Orchard rows
intentionally share a runtime ID. Winter deliberately targets an older LocalExile version.

Keep `examples/catalogue.json`, `examples/lece.json` and `examples/rejections.json` synchronized with the copies
under Waypoint's `tests/Waypoint.Tests/Catalogue/`. Each rejection replaces one field on
the snapshot or its first mod. From the `catalogue/` directory, compare both copies
(line endings ignored) with `python check_waypoint.py <Waypoint-checkout>` and run both suites when changing v1.
The schema covers structure. The validator also checks the JSON encoding, integer tokens,
actual calendar dates, publisher consistency, reserved official name and ID and cross-field rules.
Identity checks only establish internal consistency. Discovery takes identities from GitHub's
own answers and keeps the official repository out by its numeric ID in `policy.json`,
including after renames and transfers.
