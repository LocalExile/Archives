"""Optional Actions cache. The public branch is always the list of repositories to recheck."""
import hashlib
import io
import json
import subprocess
import zipfile
import zlib

import discover
from validate import unique_object

REPO = "LocalExile/Archives"
LIMIT = 32 << 20


def api(path):
    return subprocess.run(["gh", "api", f"repos/{REPO}/actions/{path}"],
                          check=True, stdout=subprocess.PIPE, timeout=60).stdout


def latest(main):
    """Only the newest successful scan of this workflow at this trusted main revision."""
    # Look past recent previews, without walking months of expired artifacts or failed runs.
    runs = json.loads(api("workflows/discover.yml/runs?branch=main&status=success"
                          f"&head_sha={main}&per_page=10"))["workflow_runs"]
    for run in sorted(runs, key=lambda r: r["run_number"], reverse=True)[:10]:
        if (run["path"] == ".github/workflows/discover.yml" and run["conclusion"] == "success"
                and run["event"] in ("schedule", "workflow_dispatch") and run["head_branch"] == "main"
                and run["head_sha"] == main and (run["head_repository"] or {}).get("full_name") == REPO
                and run["run_attempt"] == 1):
            items = json.loads(api(f"runs/{run['id']}/artifacts?name=catalogue-state"))["artifacts"]
            if items:
                item, = items
                if item["name"] == "catalogue-state" and not item["expired"]:
                    return item
                return None
    return None


def load(main, live_text):
    """On cache loss, revalidate from the public bytes. Never try a stale private snapshot."""
    try:
        item = latest(main)
        if not item:
            return None
        if not 0 < item["size_in_bytes"] <= LIMIT:
            raise ValueError("state archive size")
        data = api(f"artifacts/{item['id']}/zip")
        if item["digest"] != "sha256:" + hashlib.sha256(data).hexdigest():
            raise ValueError("state archive digest")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if archive.namelist() != ["state.json"] or archive.getinfo("state.json").file_size > LIMIT:
                raise ValueError("state archive contents")
            state = json.loads(archive.read("state.json").decode("utf-8"), object_pairs_hook=unique_object)
        return discover.usable_state(state, live_text)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError,
            EOFError, RuntimeError, zipfile.BadZipFile, zlib.error):
        return None


def for_live(state, candidate, live, live_text, report):
    """Keep progress across partial scans without pairing new verdicts with older public rows."""
    def stable(row):
        return {k: v for k, v in row.items() if k not in discover.OPTIONAL}

    current = {(r["repositoryId"], r["id"]): stable(r) for r in (live or {"mods": []})["mods"]}
    proposed = {(r["repositoryId"], r["id"]): stable(r) for r in candidate["mods"]}
    accepted = {(e["repositoryId"], e["mod"]) for e in report["entries"] if e["status"] == "accepted"}
    for repo, memory in state["repos"].items():
        for mod, key in list(memory.get("keys", {}).items()):
            identity = int(repo), mod
            if identity in current and current[identity] == proposed.get(identity):
                continue
            del memory["keys"][mod]
            if identity in accepted:
                memory.setdefault("staged", {})[mod] = [key, proposed[identity]]
    state["catalogueSha256"] = hashlib.sha256(live_text.encode()).hexdigest()
    return state
