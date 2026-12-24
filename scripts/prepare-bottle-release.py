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

from bottle_bundle import (
    COMMIT,
    REMOTE,
    REPO,
    WORKFLOW,
    build_matches,
    build_snapshot,
    matches_build_source,
    pr_scope,
    replay_patch,
    require,
    sha256,
    verify_zip,
)
from bottle_handoff import commit_body, draft_body, draft_tag, make_record, parse_commit

BUILD_WORKFLOW = f"actions/workflows/{Path(WORKFLOW).name}"
WORKFLOW_REF = f"{REPO}/.github/workflows/prepare-bottle-release.yml@refs/heads/main"
COMMIT_MUTATION = """
mutation ($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid } }
}
"""


def require_context(env):
    wanted = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": REPO,
              "GITHUB_REF": "refs/heads/main", "GITHUB_WORKFLOW_REF": WORKFLOW_REF}
    require(all(env.get(key) == value for key, value in wanted.items()) and env.get("GH_TOKEN"),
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
    result = subprocess.run(command, check=False, env=env, input=None if payload is None else json.dumps(payload).encode(),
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


def paginated(path, key=None):
    for page in get(path, extra=("--paginate", "--slurp")):
        yield from page if key is None else page[key]


def require_no_tag(tag):
    ref = f"refs/tags/{tag}"
    result = subprocess.run(["git", "ls-remote", "--exit-code", "--refs", REMOTE, ref], check=False, capture_output=True)
    require(result.returncode == 2, f"Tag {tag} already exists or could not be checked; refusing to prepare it")


def available_releases(tag):
    require_no_tag(tag)
    releases = list(paginated("releases?per_page=100"))
    require(not any(release["tag_name"] == tag and not release["draft"] for release in releases),
            f"A published release already uses {tag}")
    require(not any(release["tag_name"] == tag and release["draft"] for release in releases),
            f"A separate draft already reserves {tag}; inspect it before proceeding")
    return releases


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


def prepare_draft(record, bundle, *, prepared_draft_id):
    tag, body, assets = draft_tag(record), draft_body(record), record["assets"]
    releases = [release for release in available_releases(record["tag"]) if release["tag_name"] == tag]
    require(len(releases) <= 1, f"Multiple releases already use {tag}; inspect them first")
    if not releases:
        require(prepared_draft_id is None, "The prepared head's matching private draft is missing")
        releases = [post("releases", {"tag_name": tag, "name": record["tag"], "body": body, "draft": True})]
    release_id = releases[0]["id"]
    require(type(release_id) is int and release_id > 0, "Invalid release ID")
    require(prepared_draft_id is None or release_id == prepared_draft_id,
            "The private draft ID differs from the prepared commit")
    path = f"releases/{release_id}"

    def read_draft():
        release = get(path)
        require(release["id"] == release_id, "The private draft ID changed")
        return release, check_draft(release, tag, body, assets)

    draft, missing = read_draft()
    if prepared_draft_id is not None:
        require(not missing, "The prepared head's private draft is missing bottles")
        return draft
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
            if name in read_draft()[1]:
                github("POST", url, extra=("--header", "Content-Type: application/gzip", "--input", str(local)))
    draft, missing = read_draft()
    require(not missing, "The draft is missing verified bottles")
    return draft


def exact_prepared_commit(commit, record):
    return (commit["tree"]["sha"] == record["tree"]
            and [parent["sha"] for parent in commit["parents"]] == [record["source"]])


def read_commit(sha):
    commit = get(f"git/commits/{sha}")
    require(commit["sha"] == sha, "GitHub did not return the requested commit")
    return commit


def require_current_pr(number, branch, sha, base_sha):
    current = get(f"pulls/{number}")
    base, head = pr_scope(current)
    require(current["number"] == number and (head["ref"], head["sha"]) == (branch, sha),
            "PR branch or head moved during preparation; review and prepare the current head")
    require(base["sha"] == base_sha == get("git/ref/heads/main")["object"]["sha"],
            "Main moved; update the PR and rebuild before preparing a draft")
    return current


def write_bottle_commit(branch, contents, record, draft_id):
    result = github("POST", "graphql", app=True, payload={"query": COMMIT_MUTATION, "variables": {"input": {
        "branch": {"repositoryNameWithOwner": REPO, "branchName": branch}, "expectedHeadOid": record["source"],
        "message": {"headline": f"{record['tag']}: add bottle metadata", "body": commit_body(record, draft_id)},
        "fileChanges": {"additions": [{"path": record["path"], "contents": contents}]},
    }}})
    require(not result.get("errors"), f"Bottle metadata commit was rejected: {safe_text(result.get('errors'))}")
    sha = result["data"]["createCommitOnBranch"]["commit"]["oid"]
    require(COMMIT.fullmatch(sha), "GitHub returned an invalid commit ID")
    commit = read_commit(sha)
    require(exact_prepared_commit(commit, record) and parse_commit(commit["message"]) == (record, draft_id),
            "The new head did not match the reviewed tree and draft; inspect the PR and the private draft")
    return sha


def newest_source_run(pr, workflow_id, source):
    candidates = paginated(f"{BUILD_WORKFLOW}/runs?event=pull_request&head_sha={source}&per_page=100", "workflow_runs")
    matching = (run for run in candidates if matches_build_source(run, pr, workflow_id, source))
    for candidate in sorted(matching, key=lambda run: run["run_number"], reverse=True):
        run = get(f"actions/runs/{candidate['id']}")
        require(run["id"] == candidate["id"] and matches_build_source(run, pr, workflow_id, source),
                "The build run changed during selection")
        if run["pull_requests"] and not any(link["number"] == pr["number"] for link in run["pull_requests"]):
            continue
        # Do not let the status filter select an older green run while the
        # newest matching one is failing, queued, or in a new attempt.
        require((run["status"], run["conclusion"]) == ("completed", "success"),
                "The newest build for this PR head is not successful and complete. Wait or rerun all build jobs.")
        require(type(run["run_attempt"]) is int and run["run_attempt"] > 0, "The build has no valid attempt number")
        return run
    raise ValueError("No Bottle CI build found for the current PR head")


def stage_artifact_id(run_id, attempt):
    name = f"bottle-stage-{attempt}"
    path = f"actions/runs/{run_id}/artifacts?name={name}&per_page=100"
    matches = [item for item in paginated(path, "artifacts") if item["name"] == name]
    require(len(matches) == 1, "The selected attempt does not have exactly one staged bundle. Rerun all build jobs.")
    artifact_id = matches[0]["id"]
    require(type(artifact_id) is int and artifact_id > 0, "Invalid staged artifact ID")
    return artifact_id


def prepare(number, temp, plan_dir):
    pr = get(f"pulls/{number}")
    base, head = pr_scope(pr)
    require(pr["number"] == number, "GitHub did not return the requested PR")
    commit = read_commit(head["sha"])
    handoff = parse_commit(commit["message"])
    prepared_draft_id = None
    workflow_id = get(BUILD_WORKFLOW)["id"]
    if handoff is not None:
        prepared_record, prepared_draft_id = handoff
        require(prepared_record["pr"] == number and exact_prepared_commit(commit, prepared_record),
                "The prepared head does not match its PR, source and tree")
        require(prepared_record["base"] == base["sha"], "Main moved since preparation; update the PR and rebuild")
        source = prepared_record["source"]
        run_id, attempt, artifact_id = (prepared_record[key] for key in ("run", "attempt", "artifact"))
        run_level = get(f"actions/runs/{run_id}")
    else:
        source = head["sha"]
        run_level = newest_source_run(pr, workflow_id, source)
        run_id, attempt = run_level["id"], run_level["run_attempt"]
        artifact_id = stage_artifact_id(run_id, attempt)
    attempt_path = f"actions/runs/{run_id}/attempts/{attempt}"
    run = get(attempt_path)
    artifact = get(f"actions/artifacts/{artifact_id}")
    require(artifact["id"] == artifact_id, "GitHub did not return the requested artifact")
    source_links = ()
    if not (run["pull_requests"] or run_level["pull_requests"]):
        source_links = paginated(f"commits/{source}/pulls?per_page=100")
    build_matches(run, artifact, pr, workflow_id, run_id, attempt, source=source, run_level=run_level,
                  source_links=source_links)
    bundle = temp / "bundle.zip"
    with bundle.open("wb") as stream:
        get(f"actions/artifacts/{artifact_id}/zip", output=stream)
    manifest, diff = verify_zip(bundle, artifact)
    snapshot = build_snapshot(manifest, pr, run)
    repo = temp / "git"
    repo.mkdir()
    patch = replay_patch(repo, snapshot, manifest, diff)
    required = {"Bottle CI", *(f"test-bot ({runner})" for runner in patch.runners)}
    jobs = paginated(f"{attempt_path}/jobs?per_page=100", "jobs")
    require(required <= {job["name"] for job in jobs
                         if (job["run_id"], job["run_attempt"], job["conclusion"]) == (run_id, attempt, "success")},
            "The selected attempt is missing a successful gate or required native build. Rerun all build jobs.")
    assets = {asset["filename"]: asset["sha256"] for asset in manifest["assets"]}
    record = make_record(number, snapshot, patch, assets, run_id, attempt, artifact_id)
    require(handoff is None or record == prepared_record, "The original bundle does not match the prepared head's record")
    require_current_pr(number, head["ref"], head["sha"], record["base"])
    print(f"Verified PR #{number} at {source} (run {run_id}, attempt {attempt}); checking the private draft for {patch.tag}.",
          flush=True)
    draft = prepare_draft(record, bundle, prepared_draft_id=prepared_draft_id)
    if handoff is not None:
        require_current_pr(number, head["ref"], head["sha"], record["base"])
        summarize("Verified already-prepared", record, head["sha"], draft)
        return None

    # The plan stays on this job's trusted runner; only the handoff is uploaded.
    plan_dir.mkdir(mode=0o700)
    plan = {"record": record, "draft": draft["id"], "branch": head["ref"],
            "contents": base64.b64encode(patch.contents).decode()}
    (plan_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (plan_dir / "handoff.json").write_text(commit_body(record, draft["id"]), encoding="utf-8")
    return draft["id"]


def commit_preparation(plan_dir):
    plan = json.loads((plan_dir / "plan.json").read_text(encoding="utf-8"))
    record, draft_id, branch = (plan[key] for key in ("record", "draft", "branch"))
    number, source, base_sha = (record[key] for key in ("pr", "source", "base"))
    run_id, attempt, artifact_id = (record[key] for key in ("run", "attempt", "artifact"))
    pr = require_current_pr(number, branch, source, base_sha)
    latest = newest_source_run(pr, get(BUILD_WORKFLOW)["id"], source)
    require((latest["id"], latest["run_attempt"]) == (run_id, attempt)
            and stage_artifact_id(run_id, attempt) == artifact_id,
            "A newer build or bundle superseded the verified artifact; retry preparation")
    available_releases(record["tag"])
    draft = get(f"releases/{draft_id}")
    require(draft["id"] == draft_id and not check_draft(draft, draft_tag(record), draft_body(record), record["assets"]),
            "The private draft changed or is missing verified bottles")
    require_current_pr(number, branch, source, base_sha)
    sha = write_bottle_commit(branch, plan["contents"], record, draft_id)
    summarize("Prepared", record, sha, draft)


def summarize(status, record, sha, draft):
    number = record["pr"]
    summary = (f"{status} [PR #{number}]({REMOTE}/pull/{number}) at `{sha}` and "
               f"[private draft {record['tag']}]({draft['html_url']}).\n\n"
               "Wait for **Bottle CI** on this head, then squash normally. Publication is handled after the squash. "
               "Preparation does not merge or publish.")
    print(summary)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        print(summary, file=stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pr", help="pull request number to verify and stage")
    mode.add_argument("--commit", action="store_true", help="commit a staged plan after uploading its handoff")
    parser.add_argument("--plan-dir", required=True, type=Path, help="plan directory on the trusted runner")
    args = parser.parse_args()
    try:
        require_context(os.environ)
        if args.commit:
            commit_preparation(args.plan_dir)
        else:
            require(re.fullmatch(r"[1-9][0-9]*", args.pr), "Provide a positive PR number")
            with tempfile.TemporaryDirectory(prefix="tap-prepare-bottles-") as temp:
                draft_id = prepare(int(args.pr), Path(temp), args.plan_dir)
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
                if draft_id is None:
                    print("status=already-prepared", file=stream)
                else:
                    print(f"status=staged\ndraft-id={draft_id}", file=stream)
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Bottle preparation stopped: {safe_text(error)}\n"
                    "This workflow never publishes a draft. Inspect the PR and any existing draft before retrying.\n")


if __name__ == "__main__":
    main()
