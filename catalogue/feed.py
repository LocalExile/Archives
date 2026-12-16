"""Git transport for the public feed. Standard library only, including in the write job."""
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

BRANCH = "refs/heads/catalogue"
FILE = "catalogue.json"
MAX_BYTES = 10 << 20  # CommunityCatalogue.MaxSnapshotBytes
SHA = re.compile("[0-9a-f]{40}")


class Oversize(ValueError):
    """The stored file cannot be served to Waypoint."""


def git(*args, data=None):
    return subprocess.run(["git", *args], input=data, stdout=subprocess.PIPE, check=True).stdout


def head(main):
    """Read both refs together. A failed lookup must never look like an empty repository."""
    refs = {ref: sha for sha, ref in (line.split() for line in git(
        "ls-remote", "--refs", "origin", "refs/heads/main", BRANCH, "refs/tags/catalogue"
    ).decode("ascii").splitlines())}
    if not SHA.fullmatch(main) or refs.get("refs/heads/main") != main:
        raise ValueError("main moved. Start a fresh run with the current code and policy.")
    if "refs/tags/catalogue" in refs:
        raise ValueError("A catalogue tag would make the public URL ambiguous.")
    return refs.get(BRANCH, "")


def fetch(base, *, history=False):
    # History is needed only for a restore. Fetch its commits without downloading every old JSON.
    git("fetch", "--quiet", "--no-tags", "--filter=blob:none" if history else "--depth=1", "origin", BRANCH)
    if git("rev-parse", "FETCH_HEAD").decode().strip() != base:
        raise ValueError("The catalogue changed during fetch. Start a fresh run.")


def snapshot_bytes(revision):
    if not SHA.fullmatch(revision):
        raise ValueError("Use a full catalogue commit SHA.")
    tree = git("ls-tree", "-z", revision)
    if not re.fullmatch(rb"100644 blob [0-9a-f]{40}\tcatalogue\.json\0", tree):
        raise ValueError("Expected only a regular catalogue.json at the root of catalogue.")
    if int(git("cat-file", "-s", f"{revision}:{FILE}")) > MAX_BYTES:
        raise Oversize("The stored catalogue exceeds Waypoint's 10 MiB limit.")
    return git("cat-file", "blob", f"{revision}:{FILE}")


def snapshot(revision):
    return snapshot_bytes(revision).decode("utf-8")


def publish(folder, digest, main, base, restore=""):
    """Transfer only the exact bytes revalidated by the read-only job. Never stage a directory."""
    path = folder / FILE
    if path.is_symlink() or not path.is_file() or list(folder.iterdir()) != [path]:
        raise ValueError("The public artifact must contain only catalogue.json.")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if not 0 < len(data) <= MAX_BYTES or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Missing, corrupt or oversized publication candidate.")
    if restore and (not base or not SHA.fullmatch(restore)):
        raise ValueError("Invalid restore source.")
    if head(main) != base:
        raise ValueError("Stale publication. Start a fresh discovery or restore preview.")
    if base:
        fetch(base)
    blob = git("hash-object", "-w", "--stdin", data=data).strip()
    tree = git("mktree", data=b"100644 blob " + blob + b"\tcatalogue.json\n").decode().strip()
    subject = "restore " + restore[:12] if restore else "publish community snapshot"
    parents = ["-p", base] if base else []  # No parent for the initial data-only branch.
    commit = git("-c", "user.name=github-actions[bot]",
                 "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                 "commit-tree", tree, *parents, "-m", "chore(catalogue): " + subject).decode().strip()
    if head(main) != base:
        raise ValueError("The catalogue moved before push. Start a fresh run.")
    # Only a direct child (or an orphan on creation) is possible. The explicit lease also
    # rejects a deletion or rewind between the final ref check and Git's negotiation.
    git("-c", "credential.helper=", "-c", "credential.https://github.com.helper=!gh auth git-credential",
        "push", "--quiet", "--no-follow-tags", f"--force-with-lease={BRANCH}:{base}", "origin", f"{commit}:{BRANCH}")
    return commit


if __name__ == "__main__":
    env = os.environ
    try:
        revision = publish(Path(sys.argv[1]), env["SNAPSHOT_SHA256"], env["GITHUB_SHA"],
                           env["BASE"], env.get("RESTORE", ""))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Publication failed. Check the catalogue ref before starting a fresh run. {error}")
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print(f"Published `{revision}`. Verify the raw URL after CDN refresh.", file=summary)
