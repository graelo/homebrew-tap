"""Squash only canonical, green livecheck cask version bumps; never publish a release."""

import argparse
import os
import re
import subprocess
import tempfile

from verify_bottle_publish import (
    COMMIT,
    REMOTE,
    REPO,
    api,
    github_json,
    require,
    run_matches,
    safe_text,
    verify_final_check,
)

WORKFLOW_REF = f"{REPO}/.github/workflows/merge-cask-bumps.yml@refs/heads/main"
APP_ID = 274240725
APP_LOGIN = "graelo-ci-bot[bot]"
BRANCH = re.compile(r"livecheck/casks-[1-9][0-9]*-[1-9][0-9]*")
CASK_PATH = re.compile(rb"Casks/([a-z0-9][a-z0-9+._@-]*)\.rb")
VERSION = re.compile(rb'^  version "([0-9]{1,9}(?:\.[0-9]{1,9}){0,5})"$', re.MULTILINE)
DIGEST = rb'"[a-f0-9]{64}"'
CHECKSUM = re.compile(rb"^  sha256 (?:" + DIGEST + rb"|arm: +" + DIGEST + rb",\n +intel: +" + DIGEST + rb")$", re.MULTILINE)
MAX_CASKS = 20
MAX_CASK_BYTES = 64 * 1024
EXPECTED_JOBS = {
    "workflow-syntax": "success",
    "detect-runner-os": "success",
    "test-bot (macos-latest)": "success",
    "stage-bottles": "skipped",
    "Bottle CI": "success",
}


def app_user(user):
    return (user.get("id"), user.get("login"), user.get("type")) == (APP_ID, APP_LOGIN, "Bot")


def require_context(env):
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_run", "GITHUB_REPOSITORY": REPO,
                "GITHUB_REF": "refs/heads/main", "GITHUB_WORKFLOW_REF": WORKFLOW_REF}
    require(all(env.get(key) == value for key, value in expected.items()) and env.get("GH_TOKEN"),
            "Merge requires the dedicated default-branch workflow and its job token")


def require_run_source(run, *, run_id, attempt):
    require((run["id"], run["run_attempt"]) == (run_id, attempt),
            f"Expected triggering run {run_id} attempt {attempt}; got {run['id']} attempt {run['run_attempt']}")
    require(run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO
            and BRANCH.fullmatch(run["head_branch"]) and app_user(run["actor"]),
            "Expected CI initiated by the livecheck App for a same-repo livecheck cask branch")
    links = run["pull_requests"]
    require(len(links) == 1 and type(links[0]["number"]) is int and links[0]["number"] > 0,
            "Expected the triggering CI run to identify exactly one PR")
    return links[0]["number"]


def require_pr(pr, number, branch, head, *, base=None):
    require(pr["number"] == number and pr["state"] == "open" and pr["draft"] is False
            and app_user(pr["user"]) and pr["base"]["ref"] == "main"
            and pr["base"]["repo"]["full_name"] == pr["head"]["repo"]["full_name"] == REPO
            and pr["head"]["ref"] == branch and pr["head"]["sha"] == head,
            "Expected an open non-draft same-repo App PR from the tested branch and head to main")
    require(pr["mergeable_state"] == "clean", f"PR #{number} is not clean: {pr['mergeable_state']}")
    observed = pr["base"]["sha"]
    require(COMMIT.fullmatch(observed) and (base is None or observed == base),
            f"PR #{number} base moved: expected {base}; got {observed}")
    return observed


def validate_jobs(response):
    jobs = response["jobs"]
    actual = {job["name"]: job["conclusion"] for job in jobs}
    require(response["total_count"] == len(jobs) == len(EXPECTED_JOBS) and actual == EXPECTED_JOBS,
            f"Expected macOS-only cask CI with skipped staging: expected {EXPECTED_JOBS}; got {actual}")


def changed_casks(raw):
    parts = raw.split(b"\0")
    require(parts.pop() == b"" and len(parts) % 2 == 0 and 1 <= len(parts) // 2 <= MAX_CASKS,
            f"Expected changes to between 1 and {MAX_CASKS} cask files")
    paths = {}
    for meta, path in zip(parts[::2], parts[1::2], strict=True):
        match = CASK_PATH.fullmatch(path)
        regular_edit = re.fullmatch(rb":100644 100644 [0-9a-f]{40} [0-9a-f]{40} M", meta)
        require(match and regular_edit and path.decode() not in paths,
                f"Expected only modifications to existing regular cask files; got {path!r} ({meta!r})")
        paths[path.decode()] = match[1].decode()
    return paths


def cask_parts(source, name):
    require(len(source) <= MAX_CASK_BYTES and source.startswith(f'cask "{name}" do\n'.encode()),
            f"{name}: expected the existing cask declaration and a small source file")
    versions, checksums = list(VERSION.finditer(source)), list(CHECKSUM.finditer(source))
    require(len(versions) == len(checksums) == 1, f"{name}: expected one numeric version and one supported SHA-256 stanza")
    parts = tuple(map(int, versions[0][1].split(b".")))
    version = parts + (0,) * (6 - len(parts))
    skeleton = VERSION.sub(b'  version "<version>"', source)
    skeleton = CHECKSUM.sub(lambda match: re.sub(DIGEST, b'"<digest>"', match[0]), skeleton)
    return version, checksums[0][0], skeleton


def validate_bump(path, name, before, after):
    old_version, old_checksum, old_skeleton = cask_parts(before, name)
    new_version, new_checksum, new_skeleton = cask_parts(after, name)
    require(old_skeleton == new_skeleton, f"{path}: changes outside the version and checksum values")
    require(new_version > old_version and old_checksum != new_checksum,
            f"{path}: expected an upward version bump with updated checksums")


def inspect_casks(directory, number, base, head, count):
    # Fetch data only. Do not populate a worktree or run code from the PR.
    def git(*args):
        return subprocess.check_output(["git", "-C", directory, *args], stderr=subprocess.PIPE)

    git("init", "-q", "--bare")
    git("fetch", "-q", "--no-tags", "--no-recurse-submodules", "--depth=2", REMOTE,
        "refs/heads/main:refs/cask/base", f"refs/pull/{number}/head:refs/cask/head")
    observed = git("rev-parse", "refs/cask/base", "refs/cask/head").decode().splitlines()
    require(observed == [base, head], f"Fetched main or PR head moved: expected {[base, head]}; got {observed}")
    parents = git("rev-list", "--parents", "-1", head).decode().split()
    require(parents == [head, base], f"Expected a single livecheck commit directly on current main {base}; got {parents}")
    paths = changed_casks(git("diff", "--raw", "--no-abbrev", "-z", "--no-renames", "--no-ext-diff", base, head, "--"))
    require(len(paths) == count, f"PR changed-file count {count} disagrees with Git ({len(paths)})")
    for path, name in paths.items():
        require(all(int(git("cat-file", "-s", f"{rev}:{path}")) <= MAX_CASK_BYTES for rev in (base, head)),
                f"{path}: expected a small cask blob")
        validate_bump(path, name, git("show", f"{base}:{path}"), git("show", f"{head}:{path}"))
    return git("rev-parse", f"{head}^{{tree}}").decode().strip()


def verify_merge(pr, head, sha, commit, *, base, tree):
    require(pr.get("merged") is True and pr["head"]["sha"] == head and pr["merge_commit_sha"] == sha,
            f"GitHub did not record the expected squash {sha} for PR #{pr['number']} at {head}")
    parents = [parent["sha"] for parent in commit["parents"]]
    actual_tree = commit["tree"]["sha"]
    require(commit["sha"] == sha and parents == [base] and actual_tree == tree,
            f"Squash {sha}: expected parent {base} and tree {tree}; got parents {parents} and tree {actual_tree}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument("--attempt", type=int, required=True)
    args = parser.parse_args()
    if min(args.run, args.attempt) < 1:
        parser.error("Expected positive run and attempt IDs")
    last_write = "No write request was attempted."
    try:
        require_context(os.environ)
        run = api("actions", "runs", str(args.run))
        branch = run["head_branch"]
        number = require_run_source(run, run_id=args.run, attempt=args.attempt)
        head = run["head_sha"]
        require(COMMIT.fullmatch(head), f"Run {args.run} has no full PR head SHA")
        pr = api("pulls", str(number))
        if pr.get("merged") is True:
            print(f"PR #{number} was already merged; no write attempted.")
            return
        workflow = api("actions", "workflows", "tests.yml")
        run_matches(run, workflow, pr, head)
        base = require_pr(pr, number, branch, head)
        validate_jobs(api("actions", "runs", str(args.run), "attempts", str(args.attempt), "jobs?per_page=100"))
        require(api("actions", "runs", str(args.run), "artifacts?per_page=1")["total_count"] == 0,
                f"Run {args.run} uploaded artifacts; cask-only CI should not produce any")
        with tempfile.TemporaryDirectory(prefix="tap-cask-squash-") as temp:
            tree = inspect_casks(temp, number, base, head, pr["changed_files"])
        checked = verify_final_check(pr, workflow, head)
        require((checked["id"], checked["run_attempt"]) == (args.run, args.attempt),
                f"Bottle CI points to run {checked['id']} attempt {checked['run_attempt']}, not the triggering run and attempt")
        require_pr(api("pulls", str(number)), number, branch, head, base=base)
        observed_base = api("git", "ref", "heads/main")["object"]["sha"]
        require(observed_base == base, f"Live main moved: expected {base}; got {observed_base}")
        endpoint = f"repos/{REPO}/pulls/{number}/merge"
        print(f"Squashing eligible cask PR #{number} at {head} into {base}; no publication.", flush=True)
        last_write = f"Last write attempted: PUT {endpoint}. Inspect PR #{number} before retrying."
        result = github_json("PUT", endpoint, payload={"sha": head, "merge_method": "squash"})
        sha = result.get("sha", "")
        require(result.get("merged") is True and isinstance(sha, str) and COMMIT.fullmatch(sha),
                f"GitHub PUT {endpoint} did not confirm a squash: {result.get('message')}")
        verify_merge(api("pulls", str(number)), head, sha, api("git", "commits", sha), base=base, tree=tree)
        require(api("compare", f"{sha}...main?per_page=1")["status"] in {"identical", "ahead"},
                f"GitHub main does not contain reported squash {sha}")
        print(f"Verified PR #{number} squash {sha}. No release was created.")
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        detail = error
        if isinstance(error, subprocess.CalledProcessError):
            operation = " ".join(error.cmd[3:])  # omit the disposable directory
            detail = f"git {operation} failed (exit {error.returncode}): {error.stderr.decode(errors='replace')}"
        parser.exit(1, f"Cask auto-merge stopped for run {args.run} attempt {args.attempt}: {safe_text(detail)}\n{last_write}\n")


if __name__ == "__main__":
    main()
