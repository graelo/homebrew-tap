"""Recognize a prepared PR head without rebuilding its already-tested formula."""

import json
import os
import subprocess
import sys
from pathlib import Path

from bottle_bundle import COMMIT, REPO, read_only_env, require
from bottle_handoff import signed_handoff, verify_preparation_evidence


def get_commit(head):
    return json.loads(subprocess.check_output([
        "gh", "api", "--hostname", "github.com", "--method", "GET", f"repos/{REPO}/commits/{head}",
    ]))


def git(*args):
    return subprocess.check_output(["git", *args], env=dict(read_only_env(), GIT_NO_REPLACE_OBJECTS="1"))


def prepared_head(event, merge, *, fetch_commit=get_commit):
    repo, pr = event["repository"], event["pull_request"]
    base, head = pr["base"], pr["head"]
    # Forks and other repositories always use ordinary CI; this App prepares
    # only same-repository PRs of the tap.
    if any((ref or {}).get("full_name") != REPO for ref in (repo, base["repo"], head["repo"])):
        return False

    sha = head["sha"]
    require(COMMIT.fullmatch(sha), "Invalid event head SHA")
    commit = fetch_commit(sha)
    require(commit["sha"] == sha, "Commit API did not return the event head")
    signed = signed_handoff(commit)
    if signed is None:
        return False

    # Trusted preparation signs only after verifying the exact successful
    # attempt, required native checks, stage artifact and sole bottle-block edit.
    record, draft_id = signed
    require(pr["state"] == "open" and pr["draft"] is False and base["ref"] == "main" and head["ref"] != "main"
            and pr["number"] == event["number"] == record["pr"]
            and base["repo"]["id"] == head["repo"]["id"] == repo["id"],
            "Prepared head belongs to a different PR or repository scope")
    require(base["sha"] == record["base"], "Prepared head is stale: the tested base changed")
    require([parent["sha"] for parent in commit["parents"]] == [record["source"]]
            and commit["commit"]["tree"]["sha"] == record["tree"],
            "Prepared head does not match the signed source parent and tree")
    require(COMMIT.fullmatch(merge) and git("rev-parse", "HEAD").decode().strip() == merge
            and git("rev-list", "--parents", "-n", "1", merge, "--").decode().split() == [merge, record["base"], sha]
            and git("rev-parse", f"{merge}^{{tree}}").decode().strip() == record["tree"],
            "The tested merge does not match the signed base, head and tree")
    changes = git("diff", "--no-ext-diff", "--no-renames", "--name-status", "-z", record["base"], merge, "--")
    require(changes in (b"A\0" + record["path"].encode() + b"\0", b"M\0" + record["path"].encode() + b"\0"),
            "Prepared snapshot must change exactly the signed formula")
    return verify_preparation_evidence(record, draft_id)


def main():
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
        prepared = prepared_head(event, os.environ["GITHUB_SHA"])
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Cannot verify prepared bottle head: {error}. "
                 "If the prepared head is stale, rebuild and prepare again.")
    print(f"prepared={str(prepared).lower()}")


if __name__ == "__main__":
    main()
