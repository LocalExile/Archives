"""Read-only workflow entry point. Only a complete, revalidated candidate gets a delivery digest."""
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import continuity
import discover
import feed
import github
from validate import listings, SCHEMA, read_catalogue


def public_fields(value):
    fields = SCHEMA["$defs"]["mod"]["properties"]
    return (value.keys() <= SCHEMA["properties"].keys()
            and all(row.keys() <= fields.keys() for row in listings(value)))


def public(text):
    """Readers tolerate extensions. The publisher emits only the reviewed v1 fields."""
    value = read_catalogue(text)
    if not public_fields(value):
        raise ValueError("Unexpected field in the public catalogue.")
    return value


def validate_candidate(path, state, report, live, policy, restore, allow_drop):
    data = path.read_bytes()
    candidate = public(data.decode("utf-8"))
    digest = hashlib.sha256(data).hexdigest()
    rows = listings(candidate)
    if (digest != state["catalogueSha256"] or report["listed"] != len(rows)
            or report["generatedUtc"] != candidate["generatedUtc"] or data != discover.dump(candidate).encode()
            or (live and candidate["generatedUtc"] <= live["generatedUtc"])):
        raise ValueError("Stale or inconsistent candidate, state or report.")
    if any(discover.excluded(policy, row) for row in rows):
        raise ValueError("Candidate contains an excluded listing.")
    if restore:
        if report["status"] != "offline":
            raise ValueError("Expected a historical restore.")
    elif (report["status"] != "ok" or not report["search"]["complete"] or report["stopped"]
          or report["counts"]["accepted"] != len(rows)):
        return ""  # Keep queue and first-miss progress only.
    discover.guard_loss(policy, live, rows, report, allow_drop=allow_drop, protect_last=True)
    return digest


def check_publishers(gh, rows, policy):
    """A historical JSON file cannot prove continued opt-in, publisher or fork approval."""
    checked = set()
    for row in rows:
        repo = row["repositoryId"]
        if repo in checked:
            continue
        checked.add(repo)
        try:
            meta = gh.json(f"/repositories/{repo}")
            discover.gate(meta, policy)
            if discover.identity(meta) != (row["repository"], repo, row["ownerId"]):
                raise ValueError(f"Publisher or repository changed for #{repo}. Run discovery instead.")
        except (discover.Skip, github.NotFound, github.TooLarge, github.Unavailable) as error:
            raise ValueError(f"Cannot confirm repository #{repo} for restore. Check policy or retry.") from error


def without_counts(rows):
    return [{k: v for k, v in row.items() if k != "downloadCount"} for row in rows]


def review_code(main, base, restore, allow_drop, rows):
    # A preview is never promoted. A later download or clock tick cannot change the decision.
    reviewed = [main, base, restore, allow_drop, without_counts(rows)]
    return hashlib.sha256(discover.dump(reviewed).encode()).hexdigest()


def changed(live, candidate, manual):
    if not live or manual or live["generatedUtc"][:10] != candidate["generatedUtc"][:10]:
        return not live or listings(live) != listings(candidate)
    # Batch count-only churn until the first change on the next UTC day.
    return without_counts(listings(live)) != without_counts(listings(candidate))


def baseline(base, restore, log):
    if not base:
        return None, "", False
    feed.fetch(base, history=bool(restore))
    if restore and restore.encode() not in feed.git("rev-list", "--first-parent", base).splitlines():
        raise ValueError("Restore commit is outside catalogue history.")
    try:
        if not restore:
            text = feed.snapshot(base)
            return public(text), text, False
        # For loss accounting only, include listings Waypoint's HTTP decoder can still
        # read after a manual edit. The restore source and output are always strict.
        raw = feed.snapshot_bytes(base)
        text = raw.decode("utf-8-sig", errors="replace")
        current = read_catalogue(text)
        return current, text, raw != text.encode() or not public_fields(current)
    except (json.JSONDecodeError, UnicodeDecodeError, feed.Oversize) as error:
        # Never guess past a merge or skip commits to find a convenient comparison point.
        parents = feed.git("rev-list", "--parents", "-n", "1", base).decode().split()
        if not restore or parents != [base, restore]:
            raise ValueError("Damaged public JSON. Investigate and preview a restore of its sole parent.") from error
        log(f"Repairing damaged tip {base}. Comparing against its verified parent {restore}.")
        return public(feed.snapshot(restore)), "", True


def prepare(env, out, now, log):
    manual = env["GITHUB_EVENT_NAME"] == "workflow_dispatch"
    scheduled = env.get("DISCOVERY_ENABLED") == "true"
    if (env["GITHUB_REPOSITORY"] != continuity.REPO or env["GITHUB_REF"] != "refs/heads/main"
            or env["GITHUB_RUN_ATTEMPT"] != "1"
            or not (manual or (env["GITHUB_EVENT_NAME"] == "schedule" and scheduled))):
        raise ValueError("Start a new run of Community discovery on LocalExile/Archives main.")
    dry = manual and env.get("DRY_RUN") != "false"
    enabled = env.get("PUBLICATION_ENABLED") == "true"
    bootstrap = manual and env.get("BOOTSTRAP") == "true"
    allow_drop = manual and env.get("ALLOW_DROP") == "true"
    restore = env.get("RESTORE", "") if manual else ""
    if manual and not dry and not enabled and (restore or allow_drop or env.get("REVIEWED")):
        raise ValueError("Publication is disabled. Select Dry run for a preview.")
    if restore and (not feed.SHA.fullmatch(restore) or bootstrap or (scheduled and not dry)):
        raise ValueError("Restore needs a full catalogue SHA, bootstrap off and schedules paused before publishing.")

    policy = discover.load_policy(discover.ROOT / "policy.json")
    main = env["GITHUB_SHA"]
    base = feed.head(main)
    if restore and not base:
        raise ValueError("Restore requires an existing catalogue branch.")
    if bootstrap == bool(base):
        raise ValueError("Bootstrap is required exactly once, when the catalogue branch does not exist.")
    live, live_text, repair = baseline(base, restore, log)
    log(f"Public baseline: {base or 'unpublished'} ({len(listings(live))} listings)")
    gh = github.GitHub(env["GITHUB_TOKEN"])
    if restore:
        log(f"Restore source: {restore}. Review old releases and digests before confirming.")
        source = public(feed.snapshot(restore))
        candidate, state, report = discover.scan(None, policy, source, None, now, offline=True)
        report["changes"] = discover.changes_since(live, listings(candidate))
        report["previousGeneratedUtc"] = live["generatedUtc"]
        check_publishers(gh, listings(candidate), policy)
    else:
        cache = continuity.load(main, live_text)
        if live and not cache:
            log("No matching trusted state. Rechecking the public snapshot without cached verdicts.")
        if cache and cache["lastFullSuccessUtc"]:
            last = datetime.strptime(cache["lastFullSuccessUtc"], discover.STAMP).replace(tzinfo=timezone.utc)
            if now - last > timedelta(hours=2):
                log("Warning: more than two hours since the last complete scan.")
        candidate, state, report = discover.scan(gh, policy, live, cache, now, bootstrap=bootstrap)

    rows = listings(candidate)
    discover.write(out, [("report.json", discover.dump(report)), ("report.md", discover.markdown(report)),
                         (feed.FILE, discover.dump(candidate))])
    digest = validate_candidate(out / feed.FILE, state, report, live, policy, restore, allow_drop)
    code = review_code(main, base, restore, allow_drop, rows)
    if not digest:
        log("Incomplete scan. No publication or review code. Inspect the report before retrying.")
        print("::warning::Incomplete discovery. The public catalogue is unchanged.")
    elif dry:
        log(f"Dry run only. Review code: {code}")
    elif not enabled:
        log("Discovery only. Publication is disabled.")
    elif manual and (bootstrap or restore or allow_drop or env.get("REVIEWED")) and env.get("REVIEWED") != code:
        raise ValueError("Run a dry preview with these options, inspect catalogue.json and supply its review code.")
    elif not repair and not changed(live, candidate, manual):
        log("Unchanged or only download counts changed today. No publication needed.")
    else:
        log(f"Ready for the publish job. SHA-256: {digest}")
        discover.write(out, [("state.json", discover.dump(state))])
        return {"base": base, "digest": digest}

    if not dry and not restore:
        cache = continuity.for_live(state, candidate, live, live_text, report)
        discover.write(out, [("state.json", discover.dump(cache))])
    return {}


def main():
    out = Path("output")
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_path:
        sys.exit("Stopped before publication. Missing GITHUB_STEP_SUMMARY.")
    with open(summary_path, "a", encoding="utf-8") as summary:
        def log(line):
            print(line, end="\n\n", file=summary)

        try:
            out.mkdir()  # Never mix a candidate with pre-existing checkout files.
            outputs = prepare(os.environ, out, datetime.now(timezone.utc).replace(microsecond=0), log)
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                for key, value in outputs.items():
                    print(f"{key}={value}", file=output)
        except (OSError, KeyError, ValueError, discover.RunFailed, github.Fatal, subprocess.SubprocessError) as error:
            if isinstance(error, discover.RunFailed) and error.report:
                discover.write(out, [("report.json", discover.dump(error.report)),
                                     ("report.md", discover.markdown(error.report))])
            log("Stopped before publication. " + discover.cell(error))
            sys.exit("Stopped before publication. " + discover.cell(error))


if __name__ == "__main__":
    main()
