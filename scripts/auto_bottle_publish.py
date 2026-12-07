"""Select an App-authored formula bump and bind its two CI runs with a staging commit."""

import argparse
import base64
import json
import os
import re
import subprocess
import tempfile
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace

import verify_bottle_publish as verify
from verify_bottle_publish import COMMIT, FORMULA, REPO, api, require, safe_text

WORKFLOW_REF = f"{REPO}/.github/workflows/publish-bottles.yml@refs/heads/main"
APP = (274240725, "graelo-ci-bot[bot]", "Bot")
BRANCH = re.compile(r"(?:bump-|livecheck/)[A-Za-z0-9+._@-]+")
SUBJECT = "ci: stage verified Homebrew bottles"
MARKER = f"{SUBJECT}\n\ntap-bottle-stage-v1: "
MAX_FORMULA = 256 * 1024
KEYS = {"pr", "base", "source", "run", "attempt", "artifact", "digest", "tree"}
URL = re.compile(rb'^  url "https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9][A-Za-z0-9._-]*/'
                 rb'(?P<route>archive/refs/tags|releases/download)/v?'
                 rb'(?P<version>[0-9]{1,9}(?:\.[0-9]{1,9}){1,5})(?P<suffix>\.tar\.gz|/[A-Za-z0-9+._-]+)"$',
                 re.MULTILINE)
CHECKSUM = re.compile(rb'^  sha256 "[a-f0-9]{64}"$', re.MULTILINE)
COMMIT_MUTATION = """
mutation StageBottles($input: CreateCommitOnBranchInput!) {
  createCommitOnBranch(input: $input) { commit { oid } }
}
"""


@dataclass(frozen=True)
class Receipt:
    pr: int
    base: str
    source: str
    run: int
    attempt: int
    artifact: int
    digest: str
    tree: str

    def args(self, head):
        return SimpleNamespace(pr=self.pr, head_sha=head, run=self.run, attempt=self.attempt,
                               artifact=self.artifact, scratch=False)


@dataclass(frozen=True)
class Candidate:
    pr: dict
    run_id: int
    attempt: int
    branch: str
    head: str
    workflow: dict
    receipt: Receipt | None

    @property
    def phase(self):
        return "publish" if self.receipt else "stage"


def require_context(env):
    wanted = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_run", "GITHUB_REPOSITORY": REPO,
              "GITHUB_REF": "refs/heads/main", "GITHUB_WORKFLOW_REF": WORKFLOW_REF}
    require(all(env.get(key) == value for key, value in wanted.items()) and env.get("GH_TOKEN"),
            "Automatic bottle work requires the dedicated default-branch workflow and its job token")


def is_app(user):
    return (user.get("id"), user.get("login"), user.get("type")) == APP


def eligible_branch(branch):
    return isinstance(branch, str) and BRANCH.fullmatch(branch) and not branch.startswith("livecheck/casks-")


def parse_receipt(data):
    require(isinstance(data, dict) and data.keys() == KEYS, "Unexpected staging receipt fields")
    require(all(type(data[key]) is int and data[key] > 0 for key in ("pr", "run", "attempt", "artifact")),
            "Staging receipt needs positive PR, run, attempt and artifact IDs")
    require(all(isinstance(data[key], str) and COMMIT.fullmatch(data[key]) for key in ("base", "source", "tree"))
            and isinstance(data["digest"], str) and re.fullmatch(r"sha256:[a-f0-9]{64}", data["digest"]),
            "Staging receipt needs full Git SHAs and an artifact digest")
    return Receipt(**data)


def stage_message(receipt):
    return MARKER + json.dumps(asdict(receipt), sort_keys=True)


def commit_receipt(commit, pr, head):
    require(commit["sha"] == head, "GitHub returned a different PR commit")
    require(isinstance(commit["message"], str), "GitHub returned no commit message")
    message = commit["message"].rstrip("\n")
    if not message.startswith(SUBJECT):
        return None
    require(message.startswith(MARKER) and len(message) < 2048, "Missing or malformed staging receipt")
    receipt = parse_receipt(json.loads(message[len(MARKER):]))
    require(message == stage_message(receipt), "Staging receipt is not in canonical form")
    require(receipt.pr == pr["number"] and receipt.base == pr["base"]["sha"]
            and receipt.tree == commit["tree"]["sha"] and [p["sha"] for p in commit["parents"]] == [receipt.source],
            "Staging receipt does not match the live PR, base, staged tree and sole source parent")
    return receipt


def require_pr(pr, number, branch, head, *, base=None):
    current_base, current_head = verify.checkout_scope(pr, SimpleNamespace(scratch=False, head_sha=head))
    require(pr["number"] == number and is_app(pr["user"]) and eligible_branch(branch) and current_head["ref"] == branch
            and pr["changed_files"] == 1, "Automatic publishing requires a same-repo App bump with exactly one changed file")
    sha = current_base["sha"]
    require(COMMIT.fullmatch(sha) and (base is None or base == sha), f"PR base moved: expected {base}; got {sha}")
    return sha


def candidate(run_id, attempt):
    run = api("actions", "runs", str(run_id))
    branch, head = run["head_branch"], run["head_sha"]
    require((run["id"], run["run_attempt"]) == (run_id, attempt),
            f"Expected triggering run {run_id} attempt {attempt}; got {run['id']} attempt {run['run_attempt']}")
    require(run["repository"]["full_name"] == run["head_repository"]["full_name"] == REPO
            and is_app(run["actor"]) and eligible_branch(branch) and COMMIT.fullmatch(head),
            "Expected CI initiated by the App for a same-repo formula bump branch")
    links = run["pull_requests"]
    require(len(links) == 1 and type(links[0]["number"]) is int and links[0]["number"] > 0,
            "The triggering CI run must identify exactly one PR")
    number = links[0]["number"]
    pr = api("pulls", str(number))
    if pr["state"] != "open" or pr["head"]["sha"] != head:
        print(f"Skipping inactive run {run_id}: PR #{number} closed or moved off {head}.")
        return None
    if pr["draft"] or pr["changed_files"] != 1:
        print(f"Skipping PR #{number}: drafts and multi-file PRs are not automatic bumps.")
        return None
    require_pr(pr, number, branch, head)
    workflow = api("actions", "workflows", "tests.yml")
    verify.run_matches(run, workflow, pr, head)
    receipt = commit_receipt(api("git", "commits", head), pr, head)
    return Candidate(pr, run_id, attempt, branch, head, workflow, receipt)


def recipe_parts(contents):
    require(contents is not None and 0 < len(contents) <= MAX_FORMULA, "Expected one small existing regular formula")
    urls, checksums = list(URL.finditer(contents)), list(CHECKSUM.finditer(contents))
    require(len(urls) == len(checksums) == 1,
            "Automatic bumps require one supported GitHub numeric release URL and one source checksum")
    url, digest = urls[0], checksums[0]
    require((url["route"] == b"archive/refs/tags" and url["suffix"] == b".tar.gz")
            or (url["route"] == b"releases/download" and url["suffix"].startswith(b"/")), "Unsupported release URL shape")
    first, last = url.span("version")
    # Mask only the version digits and checksum, retaining every other byte of the recipe.
    normalized = CHECKSUM.sub(b'  sha256 "<digest>"', contents[:first] + b"<version>" + contents[last:])
    return url["version"].decode(), digest[0], normalized


def numeric_version(version):
    parts = tuple(map(int, version.split(".")))
    return parts + (0,) * (6 - len(parts))


def validate_recipe(replay, *, base, branch):
    require(replay.source_parents == (base,), "Expected one App bump commit directly on the tested main")
    name = FORMULA.fullmatch(replay.path).group(1)
    old, old_sha, previous = recipe_parts(replay.base_source)
    new, new_sha, current = recipe_parts(replay.source)
    require(previous == current and numeric_version(new) > numeric_version(old) and new_sha != old_sha,
            "Only an upward release URL version and source checksum bump is eligible; use manual publication otherwise")
    require(replay.tag == f"{name}-{new}" and branch in {f"bump-{name}-{new}", f"livecheck/{name}-{new}"},
            f"Bump branch, source version and expected bottle tag disagree for {name} {new}")


def stage_artifact(pages, run_id, attempt):
    selected = [a for page in pages for a in page["artifacts"] if a["name"] == f"bottle-stage-{attempt}"]
    require(len(selected) <= 1, f"Multiple bottle-stage-{attempt} artifacts in run {run_id}")
    if not selected:
        return None
    artifact = selected[0]["id"]
    require(type(artifact) is int and artifact > 0, f"Run {run_id} has no valid stage artifact ID")
    return artifact


def prepare(source, plan_path):
    require(source.receipt is None, "Refusing to stage a second bottle commit")
    number = source.pr["number"]
    endpoint = f"repos/{REPO}/actions/runs/{source.run_id}/artifacts?per_page=100"
    pages = verify.github_json("GET", endpoint, extra=("--paginate", "--slurp"))
    artifact = stage_artifact(pages, source.run_id, source.attempt)
    if artifact is None:
        print(f"Run {source.run_id} has no original bottle-stage-{source.attempt}; no patch or publication.")
        return False
    args = SimpleNamespace(pr=number, head_sha=source.head, run=source.run_id, attempt=source.attempt,
                           artifact=artifact, scratch=False)
    with tempfile.TemporaryDirectory(prefix="tap-auto-stage-") as temp:
        checked, replay = verify.inspect_patch(args, Path(temp), source.pr, source_only=True)
    validate_recipe(replay, base=checked.base_sha, branch=source.branch)
    require(verify.tag_commit(checked.tag) is None, f"Tag {checked.tag} already exists")
    verify.verify_open_pr(args, checked)
    receipt = Receipt(number, checked.base_sha, source.head, source.run_id, source.attempt, artifact,
                      checked.bundle_digest, checked.tree)
    require(len(replay.staged) <= MAX_FORMULA, "Staged recipe exceeds the automatic commit size limit")
    contents = base64.b64encode(replay.staged).decode()
    with plan_path.open("x", encoding="utf-8") as stream:
        json.dump({"receipt": asdict(receipt), "branch": source.branch, "path": replay.path, "contents": contents}, stream)
    print(f"Prepared PR #{number} at {source.head} from run {source.run_id} attempt {source.attempt}, artifact {artifact}.")
    return True


def mutation_payload(branch, path, contents, receipt):
    require(eligible_branch(branch) and FORMULA.fullmatch(path), "Refusing to write outside one formula bump branch and recipe")
    require(0 < len(base64.b64decode(contents, validate=True)) <= MAX_FORMULA, "Invalid staged formula blob size")
    return {"query": COMMIT_MUTATION, "variables": {"input": {
        "branch": {"repositoryNameWithOwner": REPO, "branchName": branch}, "expectedHeadOid": receipt.source,
        "message": {"headline": SUBJECT, "body": stage_message(receipt).split("\n\n", 1)[1]},
        "fileChanges": {"additions": [{"path": path, "contents": contents}]},
    }}}


def write_stage(plan_path):
    require(plan_path.stat().st_size <= 2 * MAX_FORMULA, "Invalid stage plan size")
    plan = json.loads(plan_path.read_bytes())
    require(isinstance(plan, dict) and plan.keys() == {"receipt", "branch", "path", "contents"}, "Invalid stage plan fields")
    receipt, branch = parse_receipt(plan["receipt"]), plan["branch"]
    payload = mutation_payload(branch, plan["path"], plan["contents"], receipt)
    pr = api("pulls", str(receipt.pr))
    require_pr(pr, receipt.pr, branch, receipt.source, base=receipt.base)
    observed = api("git", "ref", "heads/main")["object"]["sha"]
    require(observed == receipt.base, f"Live main moved: expected {receipt.base}; got {observed}")
    print(f"Writing one bottle commit to {branch} at exact PR #{receipt.pr} head {receipt.source}.", flush=True)
    try:
        result = verify.github_json("POST", "graphql", payload=payload)
        require(isinstance(result, dict), "GitHub POST graphql createCommitOnBranch: expected a JSON object")
        require(not result.get("errors"), f"GitHub POST graphql createCommitOnBranch: {result.get('errors')}")
        sha = result["data"]["createCommitOnBranch"]["commit"]["oid"]
        require(COMMIT.fullmatch(sha), "GitHub POST graphql createCommitOnBranch returned no full commit SHA")
        require(commit_receipt(api("git", "commits", sha), pr, sha) == receipt,
                "GitHub created a staged commit that does not match the verified receipt")
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f"{safe_text(error)}. Last write attempted: POST graphql createCommitOnBranch. "
                         f"Inspect PR #{receipt.pr} before retrying.") from error
    print(f"Verified PR #{receipt.pr} staging commit {sha}; waiting for a new App-triggered CI run.")


def verify_publication(final, args, directory):
    receipt = final.receipt
    require(receipt is not None and receipt.run != final.run_id,
            "Automatic publication requires a distinct CI run on the staging commit")
    state = final.pr.get("mergeable_state")
    require(state == "clean", f"The final PR is not clean under the normal branch rules: {state}")
    origin = api("actions", "runs", str(receipt.run), "attempts", str(receipt.attempt))
    require(is_app(origin["actor"]), "The recorded original bottle run was not initiated by the App")
    checked, replay = verify.inspect_patch(args, directory, final.pr)
    require((checked.base_sha, replay.source_head, checked.tree, checked.bundle_digest)
            == (receipt.base, receipt.source, receipt.tree, receipt.digest),
            "Staging receipt does not match the verified original bundle, source, base and final tree")
    validate_recipe(replay, base=checked.base_sha, branch=final.branch)
    ci = verify.verify_final_check(final.pr, final.workflow, final.head)
    require((ci["id"], ci["run_attempt"]) == (final.run_id, final.attempt),
            "The canonical green check does not belong to the triggering final run and attempt")
    return checked


def event_arguments(parser):
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument("--attempt", type=int, required=True)


def positive_event(parser, args):
    if min(args.run, args.attempt) < 1:
        parser.error("Expected positive run and attempt IDs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    route = commands.add_parser("route")
    stage = commands.add_parser("prepare")
    commit = commands.add_parser("commit")
    for sub in (route, stage):
        event_arguments(sub)
    for sub in (stage, commit):
        sub.add_argument("--plan", type=Path, required=True)
    args = parser.parse_args()
    try:
        require_context(os.environ)
        if args.command == "commit":
            write_stage(args.plan)
            return
        positive_event(parser, args)
        current = candidate(args.run, args.attempt)
        if args.command == "prepare":
            require(current is not None, "The source head went stale before staging")
            ready = prepare(current, args.plan)
            output = f"ready={str(ready).lower()}"
        else:
            phase = current.phase if current else "skip"
            print(f"Run {args.run} attempt {args.attempt}: {phase}")
            output = f"phase={phase}"
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
            print(output, file=stream)
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Automatic formula {args.command} stopped: {safe_text(error)}\n")


if __name__ == "__main__":
    main()
