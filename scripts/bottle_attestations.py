"""Sign and verify provenance for the exact release assets of a checked bundle."""

import json
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from verify_bottle_publish import COMMIT, DIGEST, FORMULA, REMOTE, REPO, WORKFLOW, require, safe_text, sha256

# GitHub reserves the SLSA predicate for supported build types. The tap signs
# verification of an existing PR build with its own predicate type instead.
# GitHub's attestation lookup rejects predicate URIs with fragments.
PREDICATE_TYPE = f"{REMOTE}/blob/main/docs/bottle-provenance-v1.md"
SIGNER_WORKFLOW = f"{REPO}/.github/workflows/land-bottles.yml"
BUILDER_ID = f"https://github.com/{SIGNER_WORKFLOW}@refs/heads/main"
INVOCATION = re.compile(rf"{re.escape(REMOTE)}/actions/runs/[1-9][0-9]*/attempts/[1-9][0-9]*")
BOTTLE_NAME = re.compile(r"[A-Za-z0-9+.@_-]+\.bottle(?:\.[0-9]+)?\.tar\.gz")


def subjects_for(checked):
    require(0 < len(checked.assets) <= 3, "Expected one verified bottle per selected runner")
    subjects = []
    for name, digest in sorted(checked.assets.items()):
        require(BOTTLE_NAME.fullmatch(name) and name.startswith(f"{checked.tag}.") and DIGEST.fullmatch(digest),
                "Invalid attestation subject in the verified bottle inventory")
        subjects.append({"name": name, "digest": {"sha256": digest}})
    return subjects


def build_definition(args, checked):
    require(all(type(value) is int and value > 0 for value in (args.pr, args.run, args.attempt, args.artifact)),
            "Invalid build identity for attestation")
    require(all(isinstance(sha, str) and COMMIT.fullmatch(sha) for sha in (
        checked.base_sha, checked.source_head, checked.build_merge, checked.build_tree, checked.tree, args.head_sha
    )), "Invalid build snapshot for attestation")
    require(checked.path and FORMULA.fullmatch(checked.path) and re.fullmatch(r"sha256:[a-f0-9]{64}", checked.bundle_digest),
            "Invalid artifact or formula for attestation")
    # The signer verifies release assets from a PR build; it does not compile
    # them. Keep that build's identity separate from the signing invocation.
    return {
        "externalParameters": {
            "pullRequest": f"{REMOTE}/pull/{args.pr}",
            "buildWorkflow": WORKFLOW,
            "buildRun": f"{REMOTE}/actions/runs/{args.run}/attempts/{args.attempt}",
            "artifactId": args.artifact,
            "formula": checked.path,
            "releaseTag": checked.tag,
            "stagedHead": args.head_sha,
        },
        "internalParameters": {
            "buildBase": checked.base_sha,
            "buildHead": checked.source_head,
            "buildTree": checked.build_tree,
            "stagedTree": checked.tree,
        },
        "resolvedDependencies": [
            {"uri": f"git+{REMOTE}.git@{checked.build_merge}", "digest": {"gitCommit": checked.build_merge}},
            {"uri": f"{REMOTE}/actions/runs/{args.run}/artifacts/{args.artifact}",
             "digest": {"sha256": checked.bundle_digest.removeprefix("sha256:")}},
        ],
    }


def prepare(args, checked, directory, *, run_id, attempt):
    invocation = f"{REMOTE}/actions/runs/{run_id}/attempts/{attempt}"
    require(INVOCATION.fullmatch(invocation), "Invalid attestation workflow invocation")
    subjects = subjects_for(checked)
    predicate = {"buildDefinition": build_definition(args, checked),
                 "runDetails": {"builder": {"id": BUILDER_ID}, "metadata": {"invocationId": invocation}}}
    directory.mkdir()
    # This file is generated from verified bytes, not a path or glob supplied
    # by the PR. The action signs exactly these public release filenames.
    (directory / "subjects.sha256").write_text(
        "".join(f"{subject['digest']['sha256']}  {subject['name']}\n" for subject in subjects), encoding="utf-8"
    )
    (directory / "predicate.json").write_text(json.dumps(predicate, sort_keys=True) + "\n", encoding="utf-8")


def matches_statement(result, expected_subjects, definition):
    # Only inspect statements that `gh` has already cryptographically verified.
    try:
        statement = result["verificationResult"]["statement"]
        subjects = statement["subject"]
        predicate = statement["predicate"]
        details = predicate["runDetails"]
        return (statement["predicateType"] == PREDICATE_TYPE
                and isinstance(subjects, list) and len(subjects) == len(expected_subjects)
                and all(subject in subjects for subject in expected_subjects)
                and predicate["buildDefinition"] == definition
                and details["builder"]["id"] == BUILDER_ID
                and INVOCATION.fullmatch(details["metadata"]["invocationId"]) is not None)
    except (KeyError, TypeError):
        return False


def verify_asset(path, expected_subjects, definition):
    cmd = ["gh", "attestation", "verify", str(path), "--hostname", "github.com", "--repo", REPO,
           "--signer-workflow", SIGNER_WORKFLOW, "--source-ref", "refs/heads/main", "--deny-self-hosted-runners",
           "--predicate-type", PREDICATE_TYPE, "--format", "json"]
    # The signing job has just uploaded to GitHub. Permit a short indexing delay,
    # but never proceed if the verified statement doesn't match this build.
    for delay in (0, 2, 5):
        if delay:
            time.sleep(delay)
        try:
            result = subprocess.run(cmd, check=False, capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            problem = "GitHub attestation verification timed out"
            continue
        if result.returncode:
            problem = safe_text(result.stderr.decode("utf-8", errors="replace"))
        else:
            entries = json.loads(result.stdout)
            if isinstance(entries, list) and any(matches_statement(entry, expected_subjects, definition) for entry in entries):
                return
            problem = "No verified statement matches the original run, artifact and complete bottle inventory"
    raise ValueError(f"Attestation verification failed for {path.name}: {problem}")


def require_all(args, checked):
    definition = build_definition(args, checked)
    subjects = subjects_for(checked)
    with tempfile.TemporaryDirectory(prefix="tap-verify-attestations-") as temp, zipfile.ZipFile(checked.bundle) as archive:
        for subject in subjects:
            path = Path(temp) / subject["name"]
            with archive.open(f"assets/{path.name}") as source, path.open("xb") as target:
                shutil.copyfileobj(source, target)
            with path.open("rb") as stream:
                require(sha256(stream) == subject["digest"]["sha256"], f"Verified bundle changed before attestation check: {path.name}")
            verify_asset(path, subjects, definition)
            path.unlink()
