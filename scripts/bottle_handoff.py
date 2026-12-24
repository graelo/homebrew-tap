"""The versioned handoff recorded in a private draft and signed App commit."""

import hashlib
import io
import json
import subprocess
import zipfile
from urllib.parse import quote

from bottle_bundle import ASSET, COMMIT, DIGEST, FORMULA, REMOTE, REPO, VERSION, require

APP_IDENTITY = 274240725  # graelo-ci-bot[bot], not a configurable PR author.
DRAFT_PREFIX = "Homebrew bottle handoff v1\n\n"
COMMIT_PREFIX = "Homebrew bottle metadata v1\n\n"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def make_record(number, snapshot, patch, assets, run_id, attempt, artifact_id):
    return validate({"pr": number, "base": snapshot["base"], "source": snapshot["head"], "tree": patch.tree,
                     "tag": patch.tag, "path": patch.path, "assets": assets,
                     "run": run_id, "attempt": attempt, "artifact": artifact_id})


def validate(record):
    require(isinstance(record, dict) and set(record) == {
        "pr", "base", "source", "tree", "tag", "path", "assets", "run", "attempt", "artifact",
    }, "Invalid bottle handoff fields")
    require(all(type(record[key]) is int and record[key] > 0 for key in ("pr", "run", "attempt", "artifact")),
            "Invalid bottle handoff identifiers")
    require(all(isinstance(record[key], str) and COMMIT.fullmatch(record[key]) for key in ("base", "source", "tree")),
            "Invalid bottle handoff Git identifiers")
    path, tag, assets = (record[key] for key in ("path", "tag", "assets"))
    formula = FORMULA.fullmatch(path) if isinstance(path, str) else None
    require(formula and isinstance(tag, str) and len(tag) <= 200 and tag.startswith(f"{formula[1]}-")
            and VERSION.fullmatch(tag) and ".." not in tag and not tag.endswith((".", ".lock")),
            "Invalid bottle handoff formula or tag")
    require(isinstance(assets, dict) and len(assets) in (1, 3) and all(
        ASSET.fullmatch(name) and name.startswith(f"{tag}.") and isinstance(digest, str) and DIGEST.fullmatch(digest)
        for name, digest in assets.items()), "Invalid bottle handoff assets")
    return record


def draft_tag(record):
    # GitHub requires a tag name for a draft; this internal name is never pushed.
    return f"tap-staging-pr-{record['pr']}-{hashlib.sha256(canonical(record).encode()).hexdigest()}"


def draft_body(record):
    return (DRAFT_PREFIX + canonical(record) + "\n\n"
            f"Formula PR: {REMOTE}/pull/{record['pr']}\n"
            f"Tested build: {REMOTE}/actions/runs/{record['run']}/attempts/{record['attempt']}\n"
            f"Stage artifact: {REMOTE}/actions/runs/{record['run']}/artifacts/{record['artifact']}\n"
            "This draft is for the verified squash commit. Do not edit or publish it by hand.\n")


def parse_draft(body):
    if isinstance(body, str) and body.startswith(DRAFT_PREFIX):
        record = validate(json.loads(body[len(DRAFT_PREFIX):].split("\n", 1)[0]))
        require(body.rstrip("\n") == draft_body(record).rstrip("\n"), "Unexpected draft notes")
        return record
    return None


def commit_body(record, draft_id):
    return COMMIT_PREFIX + canonical({"record": record, "draft": draft_id})


def parse_commit(message):
    # The GitHub API supplies the signed commit's headline and body together.
    _, sep, body = message.partition("\n\n")
    if sep and body.startswith(COMMIT_PREFIX):
        value = json.loads(body[len(COMMIT_PREFIX):])
        require(isinstance(value, dict) and set(value) == {"record", "draft"}
                and type(value["draft"]) is int and value["draft"] > 0, "Invalid prepared commit record")
        return validate(value["record"]), value["draft"]
    return None


def signed_handoff(commit):
    verification = commit.get("commit", {}).get("verification", {})
    if ((commit.get("author") or {}).get("id") == APP_IDENTITY
            and verification.get("verified") is True and verification.get("reason") == "valid"):
        return parse_commit(commit["commit"]["message"])
    return None


def read_api(path):
    result = subprocess.run(["gh", "api", "--hostname", "github.com", f"repos/{REPO}/{path}"],
                            capture_output=True, check=False)
    require(not result.returncode, "Cannot read trusted bottle preparation evidence")
    return result.stdout


def verify_preparation_evidence(record, draft_id):
    # The preparation workflow uploads this before committing to the PR. A
    # signed commit alone is not proof: its author need not be its signer.
    name = f"bottle-handoff-{draft_id}"
    artifact_list = json.loads(read_api(f"actions/artifacts?name={name}&per_page=100"))
    expected = commit_body(record, draft_id).encode()
    for artifact in artifact_list["artifacts"]:
        build = artifact.get("workflow_run") or {}
        run_id = build.get("id")
        if (artifact["name"] != name or artifact["expired"] or not 0 < artifact["size_in_bytes"] <= 65536
                or type(run_id) is not int or run_id < 1):
            continue
        run = json.loads(read_api(f"actions/runs/{run_id}"))
        if (run["id"] != run_id or run["path"] != ".github/workflows/prepare-bottle-release.yml"
                or run["event"] != "workflow_dispatch" or run["head_branch"] != "main"
                or run["head_sha"] != build["head_sha"]
                or any((run.get(key) or {}).get("full_name") != REPO for key in ("head_repository", "repository"))):
            continue
        artifact_id = artifact["id"]
        require(type(artifact_id) is int and artifact_id > 0, "Invalid preparation evidence ID")
        data = read_api(f"actions/artifacts/{artifact_id}/zip")
        require(len(data) == artifact["size_in_bytes"] and artifact["digest"] == f"sha256:{hashlib.sha256(data).hexdigest()}",
                "Preparation evidence failed its archive digest check")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            require(archive.namelist() == ["handoff.json"] and archive.getinfo("handoff.json").file_size <= 8192,
                    "Unexpected preparation evidence archive")
            if archive.read("handoff.json").rstrip(b"\n") == expected:
                return True
    raise ValueError("No matching evidence from the trusted main preparation workflow; prepare bottles again")


def tag_ref(tag):
    return f"tags/{quote(tag, safe='')}"
