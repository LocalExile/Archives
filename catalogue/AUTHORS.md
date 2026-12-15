# Listing your mod in the community catalogue

You keep your mod in your own public GitHub repository. You never send it to LocalExile,
register it anywhere or use a particular template. A scheduled job finds repositories that
carry the GitHub topic `localexile-mod`, checks their latest release and adds the ones that
pass to the catalogue that Waypoint and the Archives website read.

Discovery is being introduced in stages. You can prepare and check your repository today.
The catalogue only covers **server-side** mods for now. A mod with a `nativeClient` section,
a `Client/` folder or client DLLs is not listed.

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
([example](examples/collection/mods.json)). Each row in `mods.json` needs the mod's `id`,
`version`, `compatibleClientVersions` and `"path": "mods/<id>"`, matching that mod's `mod.json`.

```text
mods.json
mods/winter/mod.json
mods/winter/Server/Winter.csproj
mods/orchard/mod.json
mods/orchard/Server/Orchard.cs
```

`mod.json` must be plain JSON (no comments or trailing commas) with at least:

| Field | Meaning |
|---|---|
| `id` | Lowercase letters, digits, `.`, `_` or `-`. Never change it after release. |
| `name`, `author` | Shown to players. `author` is a credit; the publisher is always your GitHub account. |
| `version` | Three numbers, such as `1.2.0`. |
| `compatibleClientVersions` | The LocalExile releases you tested, such as `["0.8.0-beta"]`. |

Optional: `description`, `kind` (`feature` or `script`), `depends`, `leagues` (`all` or `listed`).

## 2. Publish a release

1. Set `version` in `mod.json` (and in `mods.json` for a collection) and commit.
2. Build a ZIP named `<id>-<version>.zip`, for example `orchard-1.2.0.zip`. Put `mod.json`
   at the top of the ZIP, **not** inside a folder. Scripts: include the `.cs` files beside it.
   Compiled mod: include the built `<id>.dll` instead of the source. Include `settings.json`
   if the repository has one. Keep it under 64 MiB and 2000 files.
3. Create a GitHub release with the tag `<id>-v<version>`, for example `orchard-v1.2.0`,
   on that commit. Attach the ZIP. Publish it as a normal release, not a draft or pre-release.

GitHub records a SHA-256 for the ZIP automatically. If the check below says none was found,
attach a second file named `<id>-<version>.zip.sha256` that contains the hash.

## 3. Check before you publish, and after

You need Python 3.12 and this repository. From the `catalogue` folder:

```sh
python -m pip install -r requirements.txt

# Before publishing: check a mod folder, and the ZIP you built
python discover.py check --local path/to/mod-folder --zip path/to/orchard-1.2.0.zip

# After publishing: check the repository exactly as discovery will see it
python discover.py check your-name/your-repository
```

The check uses the same rules as discovery and explains every problem in a sentence. It
only reads; it never changes your repository. Without a GitHub token it can make about 60
requests an hour, enough for a small repository. Set `GITHUB_TOKEN` to raise the limit.

## 4. Opt in

Open your repository on GitHub, click the gear beside **About**, add the topic
`localexile-mod` and save. The next scan picks it up. Nothing else is required.

## Updates, opting out and identity

- **Update**: publish a new release with a higher version, the same way. The catalogue lists
  the highest valid stable version. If the newest release has a problem, the previous valid
  one stays listed. Do not replace the ZIP of an existing release; publish a new version.
- **Opt out**: remove the topic. The listing disappears at the next scan. Copies that players
  already installed stay on their machines. Archiving, deleting or making the repository
  private also removes the listing.
- **Remove one mod from a collection**: delete its row from `mods.json`.
- **Renaming or transferring the repository** is safe. Listings follow GitHub's permanent
  repository number, not the name. After a transfer to a different owner, Waypoint asks
  players to confirm the new publisher before it updates their copy.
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
| client-side payload / nativeClient | Client-side mods are not part of community discovery yet. |
| excluded by maintainers | Open an issue in the Archives repository to ask why. |

Scans run about once an hour when discovery is enabled, and GitHub's search can lag a few
minutes behind a new topic. If the check passes and the mod is still missing a few hours
later, open an issue in the Archives repository with your repository name.
