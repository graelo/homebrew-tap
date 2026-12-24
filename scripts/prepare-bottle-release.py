"""Prepare a private bottle draft and commit its metadata. Never merge or publish."""

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote

from bottle_bundle import (COMMIT, REMOTE, REPO, build_matches, build_snapshot, pr_scope,
                           replay_patch, require, sha256, verify_zip)

ARTIFACT_URL = re.compile(rf"{re.escape(REMOTE)}/actions/runs/([1-9][0-9]*)/artifacts/([1-9][0-9]*)")
WORKFLOW_REF = f"{REPO}/.github/workflows/prepare-bottle-release.yml@refs/heads/main"
COMMIT_MUTATION = """
mutation ($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid } }
}
"""


def require_context(env):
    wanted = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": REPO,
              "GITHUB_REF": "refs/heads/main", "GITHUB_WORKFLOW_REF": WORKFLOW_REF}
    require(all(env.get(key) == value for key, value in wanted.items()) and env.get("GH_TOKEN") and env.get("APP_TOKEN"),
            "Preparation requires a manual dispatch of this tap's trusted main workflow")


def safe_text(value):
    text = str(value)
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "APP_TOKEN"):
        if secret := os.environ.get(key):
            text = text.replace(secret, "[redacted]")
    text = re.sub(r"(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)", "[redacted]", text)
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:800]


def github(method, endpoint, *, payload=None, output=None, extra=(), app=False):
    env = dict(os.environ)
    app_token = env.pop("APP_TOKEN", None)
    if app:
        require(app_token, "The branch commit requires the tap App token")
        env["GH_TOKEN"] = app_token
    command = ["gh", "api", "--hostname", "github.com", "--method", method, endpoint, *extra]
    if payload is not None:
        command.extend(("--input", "-"))
    result = subprocess.run(command, env=env, input=None if payload is None else json.dumps(payload).encode(),
                            stdout=output if output is not None else subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        error = safe_text(result.stderr.decode(errors="replace"))
        raise ValueError(f"GitHub {method} {endpoint} failed: {error}")
    if output is None:
        return json.loads(result.stdout)


def get(path, **kwargs):
    return github("GET", f"repos/{REPO}/{path}", **kwargs)


def post(path, payload):
    return github("POST", f"repos/{REPO}/{path}", payload=payload)


def require_no_tag(tag):
    ref = f"refs/tags/{tag}"
    result = subprocess.run(["git", "ls-remote", "--exit-code", "--refs", REMOTE, ref], capture_output=True)
    require(result.returncode == 2, f"Tag {tag} already exists or could not be checked; refusing to prepare it")


def draft_notes(number, artifact_url, snapshot, patch):
    return (f"Homebrew bottles for {REMOTE}/pull/{number}.\n\n"
            f"Original build artifact: {artifact_url}\n"
            f"Reviewed source: `{snapshot['head']}`\n"
            f"Expected squash parent: `{snapshot['base']}`\n"
            f"Expected squash tree: `{patch.tree}`\n\n"
            "Wait for Bottle CI on the prepared PR head, squash the PR normally, and verify its squash parent and tree. "
            "Set the release target to that exact squash commit before publishing. See the tap README.")


def check_draft(release, tag, body, assets):
    require(release["draft"] is True and release["tag_name"] == tag and release["body"] == body,
            f"A release or an unrelated draft already uses {tag}; inspect it before proceeding")
    missing = set(assets)
    for asset in release["assets"]:
        name = asset["name"]
        if name in missing and asset["state"] == "starter" and asset.get("size") == 0:
            raise ValueError(f"Incomplete upload {name} (asset {safe_text(asset.get('id'))}). "
                             "Remove only that empty asset from the matching private draft, then retry.")
        require(name in missing and asset["state"] == "uploaded" and asset["digest"] == f"sha256:{assets[name]}",
                f"The draft has an unexpected or mismatched asset: {safe_text(name)}")
        missing.remove(name)
    return missing


def prepare_draft(patch, body, assets, bundle, *, already_staged):
    require_no_tag(patch.tag)
    pages = get("releases?per_page=100", extra=("--paginate", "--slurp"))
    releases = [release for page in pages for release in page if release["tag_name"] == patch.tag]
    require(len(releases) <= 1, f"Multiple releases already use {patch.tag}; inspect them first")
    if not releases:
        require(not already_staged, "The PR already has the bottle metadata but its matching draft is missing")
        releases = [post("releases", {"tag_name": patch.tag, "name": patch.tag, "body": body, "draft": True})]
    release_id = releases[0]["id"]
    require(type(release_id) is int and release_id > 0, "Invalid release ID")
    path = f"releases/{release_id}"
    missing = check_draft(get(path), patch.tag, body, assets)
    require(not already_staged or not missing, "The PR already has the metadata but the draft is missing bottles")
    # Resume only this exact draft, and only upload missing assets. Never clobber
    # an asset, follow archive paths, unpack a bottle, or publish a release.
    with zipfile.ZipFile(bundle) as archive, tempfile.TemporaryDirectory(prefix="tap-bottle-upload-") as temp:
        local = Path(temp) / "bottle.tar.gz"
        for name in sorted(missing):
            with archive.open(f"assets/{name}") as source, local.open("wb") as destination:
                shutil.copyfileobj(source, destination)
            with local.open("rb") as stream:
                require(sha256(stream) == assets[name], "Bottle changed before uploading")
            url = f"https://uploads.github.com/repos/{REPO}/{path}/assets?name={quote(name, safe='')}"
            if name in check_draft(get(path), patch.tag, body, assets):
                github("POST", url, extra=("--header", "Content-Type: application/gzip", "--input", str(local)))
    draft = get(path)
    require(not check_draft(draft, patch.tag, body, assets), "The draft is missing verified bottles")
    return draft


def exact_prepared_commit(sha, patch, source):
    commit = get(f"git/commits/{sha}")
    return (commit["sha"] == sha and commit["tree"]["sha"] == patch.tree
            and [parent["sha"] for parent in commit["parents"]] == [source])


def current_head(number, branch, snapshot, patch):
    base, head = pr_scope(get(f"pulls/{number}"))
    require(head["ref"] == branch, "PR branch changed during preparation")
    require(base["sha"] == snapshot["base"] == get("git/ref/heads/main")["object"]["sha"],
            "Main moved since the build; update the PR and rebuild before preparing a draft")
    sha = head["sha"]
    require(sha == snapshot["head"] or exact_prepared_commit(sha, patch, snapshot["head"]),
            "PR head moved since the selected build; review and select a fresh artifact")
    return sha


def write_bottle_commit(branch, source, patch):
    result = github("POST", "graphql", app=True, payload={"query": COMMIT_MUTATION, "variables": {"input": {
        "branch": {"repositoryNameWithOwner": REPO, "branchName": branch}, "expectedHeadOid": source,
        "message": {"headline": f"{patch.tag}: add bottle metadata"},
        "fileChanges": {"additions": [{"path": patch.path, "contents": base64.b64encode(patch.contents).decode()}]},
    }}})
    require(not result.get("errors"), f"Bottle metadata commit was rejected: {safe_text(result.get('errors'))}")
    sha = result["data"]["createCommitOnBranch"]["commit"]["oid"]
    require(COMMIT.fullmatch(sha) and exact_prepared_commit(sha, patch, source),
            "The new head did not match the reviewed tree; inspect the PR and the private draft")
    return sha


def prepare(artifact_url, release_tag, temp):
    artifact_url = artifact_url.strip()
    match = ARTIFACT_URL.fullmatch(artifact_url)
    require(match, "Paste the stage artifact link shown by Bottle CI for this repository")
    run_id, artifact_id = map(int, match.groups())
    artifact = get(f"actions/artifacts/{artifact_id}")
    attempt_match = re.fullmatch(r"bottle-stage-([1-9][0-9]*)", artifact["name"])
    require(artifact["id"] == artifact_id and attempt_match, "Select a bottle-stage artifact, not a raw runner artifact")
    attempt = int(attempt_match[1])
    attempt_path = f"actions/runs/{run_id}/attempts/{attempt}"
    run = get(attempt_path)
    links = run["pull_requests"]
    require(len(links) == 1 and type(links[0]["number"]) is int and links[0]["number"] > 0,
            "The selected build must identify exactly one PR")
    number = links[0]["number"]
    pr = get(f"pulls/{number}")
    build_matches(run, artifact, pr, get("actions/workflows/tests.yml")["id"], run_id, attempt)
    bundle = temp / "bundle.zip"
    with bundle.open("wb") as stream:
        get(f"actions/artifacts/{artifact_id}/zip", output=stream)
    manifest, diff = verify_zip(bundle, artifact)
    snapshot = build_snapshot(manifest, pr, run)
    repo = temp / "git"
    repo.mkdir()
    patch = replay_patch(repo, snapshot, manifest, diff)
    require(patch.tag == release_tag.strip(), f"The selected bundle is for {patch.tag}, not the requested release tag")
    required = {"stage-bottles", "Bottle CI", *(f"test-bot ({runner})" for runner in patch.runners)}
    jobs = get(f"{attempt_path}/jobs?per_page=100")["jobs"]
    require(required <= {job["name"] for job in jobs if job["conclusion"] == "success"},
            "The selected attempt is missing a successful stage, gate or required native build. Rerun all build jobs.")
    assets = {asset["filename"]: asset["sha256"] for asset in manifest["assets"]}
    branch = pr["head"]["ref"]
    body = draft_notes(number, artifact_url, snapshot, patch)
    head = current_head(number, branch, snapshot, patch)
    print(f"Verified PR #{number} at {snapshot['head']}; preparing the private draft for {patch.tag}.", flush=True)
    draft = prepare_draft(patch, body, assets, bundle, already_staged=head != snapshot["head"])
    # Re-check after the upload, then use an atomic expected-head commit. A
    # concurrent push cannot get the approved patch applied to a different head.
    require_no_tag(patch.tag)
    head = current_head(number, branch, snapshot, patch)
    if head == snapshot["head"]:
        head = write_bottle_commit(branch, head, patch)
    summary = (f"Prepared [PR #{number}]({REMOTE}/pull/{number}) at `{head}` and "
               f"[private draft {patch.tag}]({draft['html_url']}).\n\n"
               "Wait for **Bottle CI** on this head, squash normally, and verify the squash against the base/tree "
               "in the draft notes before setting the release target and publishing. No merge or publication was performed.")
    print(summary)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        print(summary, file=stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-url", required=True, help="exact bottle-stage artifact link from Bottle CI")
    parser.add_argument("--release-tag", required=True, help="intended formula-version release tag")
    args = parser.parse_args()
    try:
        require_context(os.environ)
        with tempfile.TemporaryDirectory(prefix="tap-prepare-bottles-") as temp:
            prepare(args.artifact_url, args.release_tag, Path(temp))
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Bottle preparation stopped: {safe_text(error)}\n"
                    "This workflow never publishes a draft. Inspect the PR and any existing draft before retrying.\n")


if __name__ == "__main__":
    main()
