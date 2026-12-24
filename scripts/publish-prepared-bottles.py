"""Publish an approved draft only after its exact prepared tree lands on main."""

import argparse
import json
import os
import subprocess
from urllib.parse import quote

from bottle_bundle import COMMIT, REPO, require
from bottle_handoff import draft_tag, parse_draft, signed_handoff, tag_ref

WORKFLOW_REF = f"{REPO}/.github/workflows/publish-prepared-bottles.yml@refs/heads/main"


def require_context(env):
    require(env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_REPOSITORY") == REPO
            and env.get("GITHUB_REF") == "refs/heads/main" and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW_REF
            and env.get("GITHUB_EVENT_NAME") in {"push", "workflow_dispatch"} and env.get("GH_TOKEN"),
            "Publication requires this tap's trusted main workflow")


def api(method, path, payload=None):
    command = ["gh", "api", "--hostname", "github.com", "--method", method, f"repos/{REPO}/{path}"]
    if payload is not None:
        command.extend(("--input", "-"))
    result = subprocess.run(command, input=None if payload is None else json.dumps(payload).encode(),
                            capture_output=True, check=False)
    require(not result.returncode, f"GitHub {method} {path} failed (exit {result.returncode})")
    return json.loads(result.stdout)


def get(path):
    return api("GET", path)


def ref_target(tag):
    refs = get(f"git/matching-refs/{tag_ref(tag)}")
    exact = [ref["object"] for ref in refs if ref["ref"] == f"refs/tags/{tag}"]
    require(len(exact) <= 1, "Ambiguous Git tag")
    if exact:
        require(exact[0]["type"] == "commit", f"{tag} already exists and is not the expected lightweight tag")
        return exact[0]["sha"]
    return None


def check_release(release, record, landed):
    require(parse_draft(release["body"]) == record, "Release is not the draft for this handoff")
    if release["draft"]:
        require(release["tag_name"] == draft_tag(record), "The private draft has been retargeted")
    else:
        require(release["tag_name"] == record["tag"] and release["target_commitish"] == landed,
                "The draft was published with a different tag or target")
    actual = {asset["name"]: asset["digest"] for asset in release["assets"] if asset["state"] == "uploaded"}
    require(len(actual) == len(release["assets"]) and actual == {
        name: f"sha256:{digest}" for name, digest in record["assets"].items()
    }, "Release assets are missing or do not match the reviewed bottles")


def publish(landed, *, retry=False):
    require(COMMIT.fullmatch(landed), "Supply the full squash commit SHA")
    # The exact squash may no longer be the tip when a queued job or retry runs.
    current = get("git/ref/heads/main")["object"]["sha"]
    require(COMMIT.fullmatch(current) and (current == landed or
            get(f"compare/{landed}...{current}")["status"] == "ahead"), "Commit is not on main")
    matches = [pr for pr in get(f"commits/{landed}/pulls?per_page=100")
               if pr.get("merged_at") and pr.get("merge_commit_sha") == landed and pr["base"]["ref"] == "main"
               and pr["base"]["repo"]["full_name"] == REPO]
    require(len(matches) <= 1, "Multiple merged PRs claim this landing")
    if not matches:
        require(not retry, "No matching merged PR for the requested commit")
        print("No squash-merged PR to publish.")
        return
    pr = get(f"pulls/{matches[0]['number']}")
    require(pr["merged"] is True and pr["merge_commit_sha"] == landed, "PR no longer describes this landing")
    head = pr["head"]["sha"]
    require(COMMIT.fullmatch(head), "Invalid merged PR head")
    candidate = get(f"commits/{head}")
    handoff = signed_handoff(candidate)
    if not handoff:
        require(not retry, "This merged PR has no prepared bottle handoff")
        print("No prepared bottle handoff on the merged PR head.")
        return
    record, release_id = handoff
    require((pr["head"]["repo"] or {}).get("full_name") == REPO and pr["number"] == record["pr"]
            and candidate["sha"] == head and candidate["commit"]["tree"]["sha"] == record["tree"]
            and [parent["sha"] for parent in candidate["parents"]] == [record["source"]],
            "Prepared head does not match the merged PR")
    squash = get(f"git/commits/{landed}")
    require(squash["sha"] == landed and squash["tree"]["sha"] == record["tree"]
            and [parent["sha"] for parent in squash["parents"]] == [record["base"]],
            "Squash parent or tree does not match the verified preparation; leaving the draft private")
    branch = quote(pr["head"]["ref"], safe="")
    runs = get(f"actions/workflows/tests.yml/runs?event=pull_request&head_sha={head}&branch={branch}&per_page=1")
    require(any(run["head_sha"] == head and run["event"] == "pull_request" and run["status"] == "completed"
                and run["conclusion"] == "success" for run in runs["workflow_runs"]),
            "The prepared head has no successful final PR CI")
    path = f"releases/{release_id}"
    release = get(path)
    check_release(release, record, landed)
    tag = record["tag"]
    target = ref_target(tag)
    require(target in (None, landed), f"Tag {tag} already points to another commit; leaving the draft private")
    if not release["draft"]:
        require(target == landed, "Published release does not have the expected Git tag")
        print(f"{tag} is already published at {landed}.")
        return
    if target is None:
        # Never force-create or update a tag. A retry handles a successful ref creation
        # followed by an interrupted request, including an API timeout after the write.
        api("POST", "git/refs", {"ref": f"refs/tags/{tag}", "sha": landed})
    check_release(get(path), record, landed)
    require(ref_target(tag) == landed, "Expected Git tag is missing or moved before publication")
    result = api("PATCH", path, {"tag_name": tag, "target_commitish": landed, "draft": False, "make_latest": "false"})
    check_release(result, record, landed)
    require(result["draft"] is False and ref_target(tag) == landed, "Release and Git tag did not publish as expected")
    print(f"Published {tag} at {landed}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit")
    args = parser.parse_args()
    try:
        require_context(os.environ)
        retry = os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
        require(retry or args.commit == os.environ.get("GITHUB_SHA"), "Only publish the commit from this main push")
        publish(args.commit.strip(), retry=retry)
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"Bottle publication stopped: {error}\n")


if __name__ == "__main__":
    main()
