# Listing your mod in the community catalogue

You keep your mod in your own public GitHub repository. You never send it to LocalExile,
register it anywhere or use a particular template. A scheduled job finds repositories that
carry the GitHub topic `localexile-mod`, checks their latest release and adds the ones that
pass to the community catalogue in Waypoint.

> **Rollout** depends on maintainers enabling publication. You can check your repository
> before the [feed](https://raw.githubusercontent.com/LocalExile/Archives/catalogue/catalogue.json)
> goes live. Website browsing is a separate project.

The catalogue accepts server mods and server mods with a LocalExile Client Extender
(LECE) component. Standalone client plugins and packages requesting RawAccess are
outside community discovery. All DLLs must be IL-only .NET assemblies. Leave out native
binaries (`.exe`, `.so`, `.dylib`, `.sys`).

Being listed is not a review or endorsement. Players see your GitHub account as the publisher.

## 1. Lay out the repository

Pick **one** of two layouts.

**One mod** — put `mod.json` at the top of the repository ([example](examples/single/mod.json)).

```text
mod.json
settings.json        optional
Server/YourMod.cs    scripts, or a Server/YourMod.csproj for a compiled mod
```

**Several mods (a collection)** — put `mods.json` at the top and each mod in `mods/<id>/`
([example](examples/collection/mods.json)). `mods.json` is
`{"version": 1, "mods": [ one row per mod ]}`. Each row needs the mod's `id`, `version`,
`compatibleClientVersions` and `"path": "mods/<id>"`, matching that mod's `mod.json`. List
each mod once and no more than 500 in total.

```text
mods.json
mods/winter/mod.json
mods/winter/Server/Winter.csproj
mods/orchard/mod.json
mods/orchard/Server/Orchard.cs
```

Names are case-sensitive on GitHub: use exactly `mod.json`, `mods.json` and `Server`. A
`.csproj` file in the mod folder or its `Server/` folder makes it a compiled mod, even when
`.cs` files sit beside it, so remove stray project files from a script mod.

`mod.json` must be plain JSON (no comments or trailing commas, at most 128 KiB) with at least:

| Field | Meaning |
|---|---|
| `id` | 1 to 128 lowercase letters, digits, `.`, `_` or `-`, starting with a letter or digit. No `..`, no trailing `.`, and not a Windows device name such as `con` or `nul`. Never change it after release. |
| `name`, `author` | Shown to players. `author` is a credit; the publisher is always your GitHub account. |
| `version` | Three numbers with no leading zeros, such as `1.2.0`. |
| `compatibleClientVersions` | The LocalExile releases you tested, such as `["0.8.0-beta"]`. |

Optional: `description`, `kind` (`feature` or `script`), `depends`, `leagues` (`all` or `listed`),
`enabled` (`true` or `false`), `preload` (`true` or `false`), and `assembly` when a compiled mod's
DLL is not named `<id>.dll`. Write each field name once, spelled exactly as shown here.

## 2. Publish a release

1. Set `version` in `mod.json` (and in `mods.json` for a collection) and commit.
2. Build a ZIP named `<id>-<version>.zip`, for example `orchard-1.2.0.zip`. Put `mod.json`
   at the top of the ZIP, **not** inside a folder. Include `settings.json` if the repository
   has one, and leave it out if it does not.
   - **Script mod**: put the `.cs` files at the top of the ZIP beside `mod.json`, moved out
     of `Server/`. No server DLL or `.csproj`.
   - **Compiled mod**: put the built DLL at the top of the ZIP (leave out `.cs` source files
     unless you want the server to compile them alongside the DLL). The DLL must be named
     exactly `<id>.dll` (or the `assembly` name from `mod.json`), capitals included, and be an
     IL-only .NET assembly. For example, if your project is `Winter.csproj`, either set
     `<AssemblyName>winter</AssemblyName>` so it builds `winter.dll`, or add
     `"assembly": "Winter.dll"` to `mod.json`.

   ```text
   orchard-1.2.0.zip          winter-2.0.0.zip
     mod.json                   mod.json
     Orchard.cs                 winter.dll
   ```

   Keep it within 64 MiB, both zipped and unpacked, 2000 entries (folders count), paths within
   240 characters and 32 folders deep, and Windows-safe names (forward slashes, no reserved
   names such as `con` or `nul`, and no `< > : " | ? *`). Use 7-Zip, `zip`, Windows File
   Explorer or PowerShell 7 (`pwsh`) `Compress-Archive`; Windows PowerShell 5.1's
   `Compress-Archive` writes backslashes (`\`) for subfolders, which discovery rejects.
3. Create a GitHub release with the tag `<id>-v<version>`, for example `orchard-v1.2.0`,
   on that commit. Attach the ZIP. Publish it as a normal release, not a draft or pre-release.

Discovery also copies the release's publication time, ZIP size, ZIP download count and up to
4,096 characters of release notes as optional display metadata.

GitHub records a SHA-256 for the ZIP automatically. If the check below says none was found,
attach a second file named `<id>-<version>.zip.sha256` that contains the hash. The local
check in step 3 prints that hash for you to paste in.

## 3. Check before you publish, and after

You need Python 3.12 and a copy of this repository: on its GitHub page choose **Code**, then
**Download ZIP**, and unpack it. Open a terminal in its `catalogue` folder:

```sh
python -m pip install -r requirements.txt

# Before publishing: check a mod folder, and the ZIP you built
python discover.py check --local path/to/mod-folder --zip path/to/orchard-1.2.0.zip

# After publishing: check the repository exactly as discovery will see it
python discover.py check your-name/your-repository
```

The check uses the same rules as discovery and names the first problem it finds in each
release, so fix that and run the check again. It only reads; it never changes your
repository. `[ok]` lines are fine. `[skipped]` and `[todo]` lines need attention.

Without a GitHub token it can make about 60 requests an hour (capped at 200 per check), enough
for a small repository. For a large collection, create a token under GitHub **Settings > Developer
settings > Personal access tokens** (it needs no permissions) and set it in the terminal first:
`$env:GITHUB_TOKEN = "<token>"` in PowerShell, or `export GITHUB_TOKEN=<token>` elsewhere. With a
token, `check` allows up to 4,000 requests by default (raise with `--max-requests` if needed).

## 4. Opt in

Open your repository on GitHub, click the gear beside **About**, add the topic
`localexile-mod` and save. A successful scan can then pick it up when discovery is enabled.
Listings, release descriptions and previous versions of the feed are public.

## LECE client components

Use the same topic, tag and release process. Keep the same `nativeClient` object in
the tagged and packaged `mod.json`, using exact camelCase property names. A collection
may omit the client summary from `mods.json`, or include one that matches `mod.json`.
Include `required` (boolean), a SemVer `sdkVersionRange` (for example `>=1.6.0 <2.0.0`)
and a nonempty `supportedBuilds` list. These are the game builds, separate from LocalExile versions.

- For managed code, name the top-level DLL in `assembly`; it must end in `.Client.dll`
  (exact case, for example `orchard.Client.dll`) and stay separate from any server DLL.
- For assets or patches, put the files under `client/` or the single folder named
  by `payloadDir`. List paths relative to that folder with matching case (`.datpatch.json`
  for DAT, `.textpatch.json` for text and `.animpatch.json` for animation patches).
  Each declared patch file must be present in the ZIP. A mod with loose assets under
  `payloadDir/` can omit the client assembly. Keep any `bundleFile` at the ZIP root,
  separate from server files; a `bundleFile` alone does not replace `assembly` or files
  under `payloadDir/`.
- Use lowercase sprite fields (`name`, `texture`, `x1`, `y1`, `x2`, `y2`), non-empty
  names that are unique after trimming (case-insensitively), relative game texture
  paths without quotes or newlines, and ordered nonnegative 32-bit integer coordinates
  (`x2 >= x1`, `y2 >= y1`; omitted coordinates default to `0`). The texture can come
  from the game, but the ZIP still needs a client assembly or a file under `payloadDir/`.
- For `actionAliases`, use exact camelCase keys (`newActionId`, `baseActionId`,
  optional `mode`: `Both`, `Ranged0` or `Ranged1`), unique printable ASCII IDs without
  spaces and distinct from `baseActionId`. If `mods.json` includes full client file,
  patch, sprite or action alias declarations instead of a compact summary, they must
  match the tagged `mod.json`.
- Include the server scripts or built server DLL as usual. Run the package check
  above. Waypoint also checks the package against the player's installation and
  asks for confirmation before deploying client files.

## Updates, opting out and identity

- **Update** by publishing a higher version. Keep existing ZIPs and tags intact.
  Discovery tries up to three stable versions, newest first. A broken server release
  can fall back to an older one. When discovery detects a client component, it lists
  that version if eligible and stops looking at older versions even if validation fails.
- **Opt out** by removing the topic or archiving the repository. For deleted or private
  repositories discovery normally needs two missing responses. Changes appear after the
  next successful publication and cache refresh. Outages or review of unusually large
  removals can delay that. Previous snapshots and installed copies remain.
- **Remove one mod from a collection**: delete its row from `mods.json`.
- **Renaming or transferring the repository** is safe. Listings follow GitHub's permanent
  repository number, not the name. A transfer to a different owner is recorded as a change
  of publisher.
- **Same mod ID as someone else** is allowed. Listings are told apart by repository, and
  players only get updates from the repository they installed from.
- **Forks** are not listed, so a fork of your repository cannot appear as your mod. To publish
  a fork as an independent mod, ask the Archives maintainers to approve it.
- Nothing in your files can mark a mod as official or change who the publisher is.

## My mod is not listed

Run `python discover.py check your-name/your-repository`. Common answers:

| Message | Fix |
|---|---|
| does not have the localexile-mod topic | Add the topic (step 4). |
| no published stable release tagged `<id>-v<version>` | Publish a release with exactly that tag. Drafts and pre-releases do not count. |
| the release needs one uploaded asset named … | Attach the ZIP with exactly that name. |
| mod.json version must be … to match the release tag | The tag, the `mod.json` at that tag and the ZIP must all carry the same version. |
| mod.json in the ZIP differs from mod.json at the release tag | Rebuild the ZIP from the tagged commit. |
| mod.json must be at the top level of the ZIP | Zip the contents of the mod folder, not the folder itself. |
| the ZIP must contain the .cs files at its top level | Script mod: move the scripts out of `Server/` when zipping, and leave out any server `.dll` or `.csproj`. |
| the ZIP must contain the built … at its top level | Compiled mod: add the built DLL with exactly that name, or set `assembly` in `mod.json`. |
| settings.json must be present in both … or in neither | Add `settings.json` to the ZIP, or remove it from the ZIP if the repository has none. |
| no SHA-256 for … | Attach `<id>-<version>.zip.sha256` containing the hash (step 2). |
| mods.json must list … exactly once | Give the mod one row in `mods.json`, with `version`, `path` and `compatibleClientVersions` matching its `mod.json`. |
| the newest releases did not qualify; older releases were not examined | Publish a new, valid release. |
| client-side payload / nativeClient / native binaries | Declare the LECE component in both manifests, check its files and remove native binaries or RawAccess requests. |
| excluded by maintainers | Open an issue in the Archives repository to ask why. |

Scans run about once an hour when discovery is enabled, and GitHub's search can lag a few
minutes behind a new topic. If the check passes and the mod is still missing a few hours
later, open an issue in the Archives repository with your repository name.
