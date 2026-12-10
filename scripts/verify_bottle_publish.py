"""Read-only preflight for publishing a single tap formula from an exact Actions bundle."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

REPO = "graelo/homebrew-tap"
REMOTE = f"https://github.com/{REPO}"
WORKFLOW = ".github/workflows/tests.yml"
SHADOW_BASE = "ci/bottle-shadow-base"
MAC = "macos-latest"
LINUX = {"ubuntu-latest": "x86_64_linux", "ubuntu-26.04-arm": "arm64_linux"}
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
FORMULA = re.compile(r"Formula/([a-z0-9][a-z0-9+.@_-]*)\.rb")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]*")
CHECK_LINK = re.compile(rf"{re.escape(REMOTE)}/actions/runs/(\d+)/job/\d+")
BOTTLE = re.compile(rb"^  bottle do\n.*?^  end\n", re.MULTILINE | re.DOTALL)
SHA_LINE = re.compile(rb'    sha256 (?:cellar: (?::[a-z_]+|"[A-Za-z0-9._/-]+"), +)?([a-z0-9_]+): +"([0-9a-f]{64})"')
MAX_METADATA = 1024 * 1024
MAX_BUNDLE = 8 * 1024**3


@dataclass(frozen=True)
class Verified:
    tag: str
    base_sha: str
    tree: str
    bundle: Path
    bundle_digest: str
    assets: dict[str, str]
    runners: set[str]
    path: str | None = None
    source_head: str | None = None
    build_merge: str | None = None
    build_tree: str | None = None


@dataclass(frozen=True)
class ReplayedPatch:
    tag: str
    runners: set[str]
    tree: str
    path: str
    base_source: bytes | None
    source: bytes
    staged: bytes
    source_head: str
    source_parents: tuple[str, ...]


class SourceBehindBuild(ValueError):
    """The tested synthetic merge included a newer base than the source head."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_text(value):
    text = str(value)
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        secret = os.environ.get(key)
        if secret:
            text = text.replace(secret, "[redacted]")
    text = re.sub(r"(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)", "[redacted]", text)
    return " ".join("".join(char if char.isprintable() else " " for char in text).split())[:800]


def github_failure(method, endpoint, code, stderr, stdout):
    error = stderr.decode("utf-8", errors="replace")
    http = re.search(r"\(HTTP (\d{3})\)", error)
    try:
        body = json.loads(stdout or b"")
    except (UnicodeError, ValueError):
        body = {}
    if not isinstance(body, dict):
        body = {}
    status = http[1] if http else str(body.get("status", ""))
    detail = [body.get("message") or error]
    if body.get("errors"):
        detail.append(f"validation: {json.dumps(body['errors'], ensure_ascii=True)}")
    if body.get("documentation_url"):
        detail.append(f"docs: {body['documentation_url']}")
    result = f"HTTP {status}" if re.fullmatch(r"[1-5]\d{2}", status) else f"gh exit {code} (no HTTP status reported)"
    return f"GitHub {method} {endpoint}: {result}: {safe_text(' — '.join(map(str, detail))) or 'no error details'}"


def github_call(method, endpoint, *, payload=None, output=None, extra=()):
    command = ["gh", "api", "--hostname", "github.com", "--method", method, endpoint, *extra]
    if payload is not None:
        command.extend(["--input", "-"])
    try:
        result = subprocess.run(command, input=None if payload is None else json.dumps(payload).encode(),
                                stdout=output if output is not None else subprocess.PIPE,
                                stderr=subprocess.PIPE, check=False)
    except OSError as error:
        raise ValueError(f"GitHub {method} {endpoint}: could not run gh: {safe_text(error)}") from error
    if result.returncode:
        raise ValueError(github_failure(method, endpoint, result.returncode, result.stderr, result.stdout))
    return result.stdout


def github_json(method, endpoint, **kwargs):
    raw = github_call(method, endpoint, **kwargs)
    try:
        return json.loads(raw)
    except (UnicodeError, ValueError) as error:
        raise ValueError(f"GitHub {method} {endpoint}: response was not valid JSON") from error


def api(*path):
    return github_json("GET", f"repos/{REPO}/" + "/".join(path))


def checkout_scope(pr, args, recovering=False):
    base, head = pr["base"], pr["head"]
    expected_base = SHADOW_BASE if args.scratch else "main"
    if recovering:
        require(not args.scratch and pr["state"] == "closed" and pr.get("merged") and not pr["draft"]
                and base["ref"] == "main", "Recovery requires an already merged production PR")
    else:
        require(pr["state"] == "open" and pr["draft"] == args.scratch and base["ref"] == expected_base,
                f"Expected an open {'draft ' if args.scratch else 'non-draft '}PR targeting {expected_base}")
    require(base["repo"]["full_name"] == head["repo"]["full_name"] == REPO, "Only same-repository PRs are supported")
    require(all(label["name"] != "pr-pull" for label in pr["labels"]) and (not args.scratch or not pr["labels"]),
            "PR labels are not safe for preflight")
    require(head["sha"] == args.head_sha,
            f"The PR is no longer at the requested final head: expected {args.head_sha}, got {head['sha']}")
    return base, head


def run_matches(run, workflow, pr, head_sha, recovering=False):
    base, head = pr["base"], pr["head"]
    # The association can report today's PR head, even for an old run. Use the
    # run's own head_sha for its immutable candidate, and the association for scope.
    associations = [item for item in run["pull_requests"] if item["number"] == pr["number"]]
    # GitHub can omit the association after branch deletion. Recovery also
    # requires the exact durable receipt created while the PR was still open.
    if associations or not recovering:
        require(len(associations) == 1, "The run is not associated with this PR")
        association = associations[0]
        require(association["base"]["ref"] == base["ref"] and association["head"]["ref"] == head["ref"]
                and association["base"]["repo"]["id"] == base["repo"]["id"]
                and association["head"]["repo"]["id"] == head["repo"]["id"], "The run targets another branch or repository")
    keys = ("path", "workflow_id", "event", "head_sha", "status", "conclusion")
    wanted = dict(zip(keys, (WORKFLOW, workflow["id"], "pull_request", head_sha, "completed", "success"), strict=True))
    actual = {key: run.get(key) for key in keys}
    require(actual == wanted, f"Expected a successful run of the canonical PR tests: expected {wanted}; got {actual}")


def artifact_matches(artifact, run, repo_id, attempt):
    owner = artifact["workflow_run"]
    require(not artifact["expired"] and artifact["name"] == f"bottle-stage-{attempt}" and owner["id"] == run["id"]
            and owner["repository_id"] == owner["head_repository_id"] == repo_id and owner["head_sha"] == run["head_sha"],
            f"The stage artifact expired or does not belong to the selected run and attempt: "
            f"expected bottle-stage-{attempt} from run {run['id']} at {run['head_sha']} in repo {repo_id}; "
            f"got name={artifact['name']}, expired={artifact['expired']}, run={owner['id']}, head={owner['head_sha']}, "
            f"repo={owner['repository_id']}, head repo={owner['head_repository_id']}")
    require(0 < artifact["size_in_bytes"] <= MAX_BUNDLE and re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["digest"]),
            "The artifact has an invalid size or no SHA-256 digest")


def verify_zip(path, artifact):
    size = path.stat().st_size
    require(size == artifact["size_in_bytes"],
            f"Downloaded stage archive has the wrong size: expected {artifact['size_in_bytes']}, got {size}")
    with path.open("rb") as stream:
        digest = f"sha256:{sha256(stream)}"
    require(digest == artifact["digest"], f"Downloaded stage archive has the wrong digest: expected {artifact['digest']}, got {digest}")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        require(len(members) <= 5 and len({info.filename for info in members}) == len(members), "Unexpected archive members")
        require(all(stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG) for info in members)
                and sum(info.file_size for info in members) <= MAX_BUNDLE, "Unsafe stage archive files")
        for name in ("manifest.json", "bottles.patch"):
            require(0 < archive.getinfo(name).file_size <= MAX_METADATA, f"Unexpected size for {name}")
        manifest = json.loads(archive.read("manifest.json"))
        patch = archive.read("bottles.patch")
        require(hashlib.sha256(patch).hexdigest() == manifest["patch_sha256"], "The patch does not match the manifest")
        expected = {"manifest.json", "bottles.patch"}
        for entry in manifest["assets"]:
            filename = entry["filename"]
            require(re.fullmatch(r"[A-Za-z0-9+.@_-]+\.tar\.gz", filename), "Unsafe bottle filename")
            member = f"assets/{filename}"
            require(member not in expected, "Duplicate release asset")
            expected.add(member)
            with archive.open(member) as stream:
                require(sha256(stream) == entry["sha256"], f"Bottle checksum mismatch: {filename}")
        require(set(archive.namelist()) == expected, "Archive contains files not listed in the manifest")
    return manifest, patch


def manifest_matches(manifest, args, candidate, base):
    require((manifest["schema"], manifest["repository"], manifest["workflow"]) == (1, REPO, WORKFLOW)
            and (manifest["run_id"], manifest["run_attempt"], manifest["pull_request"]) == (args.run, args.attempt, args.pr),
            "Manifest does not describe the selected repository, workflow, run, attempt and PR")
    snapshot = manifest["snapshot"]
    require(set(snapshot) == {"base", "head", "merge", "tree"} and all(COMMIT.fullmatch(v) for v in snapshot.values()),
            "The tested snapshot has invalid Git identifiers")
    require((base is None or snapshot["base"] == base) and snapshot["head"] == candidate,
            "Selected bottles were built on a different base or head")
    return snapshot


def split_block(source):
    blocks = list(BOTTLE.finditer(source))
    require(len(blocks) <= 1, "Multiple bottle blocks")
    if not blocks:
        return source, []
    block = blocks[0]
    before, after = source[:block.start()], source[block.end():]
    if before.endswith(b"\n\n") and after.startswith(b"\n"):
        before = before[:-1]  # Stanza separator inserted by Homebrew.
    return before + after, block.group().splitlines()[1:-1]


def validate_formula(manifest, path, macos_only, before, after):
    name = FORMULA.fullmatch(path).group(1)
    spec = manifest["formulae"][path]
    version, rebuild = spec["version"], spec["rebuild"]
    require(VERSION.fullmatch(version) and type(rebuild) is int and rebuild >= 0, "Invalid package version or rebuild")
    tag = f"{name}-{version}"
    root = f"{REMOTE}/releases/download/{tag}"
    require(spec["formula"] == f"graelo/tap/{name}" and spec["release_tag"] == tag and spec["root_url"] == root,
            "Unexpected formula, release tag or bottle URL")
    expected_runners = {MAC} if macos_only else {MAC, *LINUX}
    seen = set()
    hashes = []
    for asset in manifest["assets"]:
        runner, platform, checksum = asset["runner"], asset["platform"], asset["sha256"]
        require(runner in expected_runners - seen and asset["formula_path"] == path, "Unexpected or duplicate bottle runner")
        seen.add(runner)
        require((bool(re.fullmatch(r"arm64_[a-z][a-z0-9_]*", platform)) and platform != "arm64_linux")
                if runner == MAC else LINUX[runner] == platform, "Unexpected bottle platform for its runner")
        suffix = f".{rebuild}" if rebuild else ""
        require(DIGEST.fullmatch(checksum) and asset["filename"] == f"{tag}.{platform}.bottle{suffix}.tar.gz",
                "Unexpected Homebrew bottle filename or digest")
        hashes.append((platform.encode(), checksum.encode()))
    require(seen == expected_runners, "Manifest is missing an expected platform")
    original, _ = split_block(before)
    current, lines = split_block(after)
    require(original == current, "The staged patch edits source outside the bottle block")
    prefix = [f'    root_url "{root}"'.encode()]
    if rebuild:
        prefix.append(f"    rebuild {rebuild}".encode())
    require(lines[:len(prefix)] == prefix, "Unexpected bottle root URL or rebuild in the patch")
    matches = [SHA_LINE.fullmatch(line) for line in lines[len(prefix):]]
    require(all(matches) and sorted(m.groups() for m in matches) == sorted(hashes),
            "The bottle block does not match the verified asset hashes")
    return tag, expected_runners


def replay_patch(directory, snapshot, final_head, manifest, patch, scratch, remote=REMOTE):
    # Use a private bare repo and index. No PR files are checked out or run.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_INDEX_FILE=str(directory / "index"), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0")

    def git(*args, data=None):
        return subprocess.check_output(["git", "-C", directory, *args], input=data, env=env)

    def changes(before, after):
        return set(git("diff", "--no-ext-diff", "--name-only", "--no-renames", "-z", before, after).decode().split("\0")) - {""}

    base, head, merge, tree = (snapshot[key] for key in ("base", "head", "merge", "tree"))
    git("init", "-q", "--bare")
    revisions = (merge, final_head) if final_head is not None else (merge,)
    git("fetch", "-q", "--no-tags", "--no-recurse-submodules", remote, *revisions)
    detector = Path(__file__).with_name("detect-runner-os.rb").resolve()
    plan = json.loads(subprocess.check_output(["ruby", detector, head, "--json", merge], cwd=directory, env=env))
    require(all(plan[key] == snapshot[key] for key in snapshot), "The tested tree or its parents differ from the stated snapshot")
    try:
        git("merge-base", "--is-ancestor", base, head)
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        raise SourceBehindBuild("The source head did not contain the tested base") from error
    require(git("rev-parse", f"{head}^{{tree}}").decode().strip() == tree,
            "The tested tree differs from the original source head")
    if final_head is not None:
        git("merge-base", "--is-ancestor", head, final_head)
    require(len(plan["formulae"]) == 1 and plan["formulae"].keys() == manifest["formulae"].keys(),
            "Preflight requires exactly one changed formula and its matching manifest entry")
    path, macos_only = next(iter(plan["formulae"].items()))
    require(FORMULA.fullmatch(path), "Unsupported formula path")
    if not scratch:
        require(changes(base, merge) == {path}, "Publishing requires a formula-only PR; other changes must land separately")
    entry = git("ls-tree", tree, "--", path)
    require(entry.startswith((b"100644 blob ", b"100755 blob ")), "The recipe is not a regular Git blob")
    base_entry = git("ls-tree", base, "--", path)
    base_source = git("show", f"{base}:{path}") if base_entry.startswith(b"100644 blob ") and entry.startswith(b"100644 blob ") else None
    source_parents = tuple(git("rev-list", "--parents", "-1", head).decode().split()[1:])

    git("read-tree", tree)
    git("apply", "--cached", "--whitespace=nowarn", "-", data=patch)
    staged_tree = git("write-tree").decode().strip()
    require(changes(tree, staged_tree) == {path} and not git("diff", "--summary", tree, staged_tree),
            "Patch does not solely edit the expected formula content")
    before, after = (git("show", f"{revision}:{path}") for revision in (tree, staged_tree))
    tag, runners = validate_formula(manifest, path, macos_only, before, after)
    if final_head is not None:
        require(git("rev-parse", f"{final_head}^{{tree}}").decode().strip() == staged_tree,
                "The final PR tree does not equal the original tested tree plus its bottle patch")
    return ReplayedPatch(tag, runners, staged_tree, path, base_source, before, after, head, source_parents)


def verify_git(directory, snapshot, final_head, manifest, patch, scratch, remote=REMOTE):
    replay = replay_patch(directory, snapshot, final_head, manifest, patch, scratch, remote)
    return replay.tag, replay.runners, replay.tree


def verify_final_check(pr, workflow, head):
    checks = api("commits", head, "check-runs?check_name=Bottle%20CI&filter=latest")["check_runs"]
    matches = [check for check in checks if check["app"]["slug"] == "github-actions" and check["name"] == "Bottle CI"]
    require(len(matches) == 1, f"Expected one GitHub Actions Bottle CI check on final head {head}, got {len(matches)}")
    check = matches[0]
    link = CHECK_LINK.fullmatch(check["details_url"])
    require(link and check["head_sha"] == head and check["status"] == "completed" and check["conclusion"] == "success",
            f"Bottle CI has not passed on final head {head}: status={check['status']}, "
            f"conclusion={check['conclusion']}, observed head={check['head_sha']}, URL={check['details_url']}")
    run = api("actions", "runs", link[1])
    run_matches(run, workflow, pr, head)
    return run


def releases_for(tag):
    pages = github_json("GET", f"repos/{REPO}/releases?per_page=100", extra=("--paginate", "--slurp"))
    return [release for page in pages for release in page if release["tag_name"] == tag]


def tag_commit(tag, remote=REMOTE):
    ref = f"refs/tags/{tag}"
    result = subprocess.run(["git", "ls-remote", "--exit-code", remote, ref, f"{ref}^{{}}"],
                            capture_output=True, text=True, check=False)
    if result.returncode == 2:
        return None
    require(result.returncode == 0,
            f"git ls-remote failed for {ref} (exit {result.returncode}): {safe_text(result.stderr)}")
    refs = {name: sha for sha, name in (line.split() for line in result.stdout.splitlines())}
    target = refs.get(f"{ref}^{{}}") or refs.get(ref, "")
    require(COMMIT.fullmatch(target), f"Could not resolve tag {tag}")
    return target


def require_unused_release(tag):
    require(tag_commit(tag) is None, f"Tag {tag} already exists")
    require(not releases_for(tag), f"A release or draft already uses {tag}")


def verify_open_pr(args, verified):
    base, _ = checkout_scope(api("pulls", str(args.pr)), args)
    live_base = api("git", "ref", "heads", quote(base["ref"], safe=""))["object"]["sha"]
    require(live_base == base["sha"] == verified.base_sha,
            f"Target {base['ref']} moved: expected {verified.base_sha}; ref is {live_base}, PR base is {base['sha']}")


def inspect_patch(args, directory, pr, *, recovering=False, source_only=False):
    require(not source_only or (not recovering and not args.scratch), "Staging requires an open production PR")
    attempt_path = ("actions", "runs", str(args.run), "attempts", str(args.attempt))
    base, _ = checkout_scope(pr, args, recovering)
    workflow = api("actions", "workflows", "tests.yml")
    run = api(*attempt_path)
    require((run["id"], run["run_attempt"]) == (args.run, args.attempt), "GitHub returned a different run or attempt")
    run_matches(run, workflow, pr, run["head_sha"], recovering)
    jobs = api(*attempt_path, "jobs?per_page=100")["jobs"]
    artifact_path = ("actions", "artifacts", str(args.artifact))
    artifact = api(*artifact_path)
    artifact_matches(artifact, run, base["repo"]["id"], args.attempt)
    bundle = directory / "bundle.zip"
    with bundle.open("wb") as stream:
        github_call("GET", f"repos/{REPO}/" + "/".join((*artifact_path, "zip")), output=stream)
    manifest, patch = verify_zip(bundle, artifact)
    # The bundle is replayed against its immutable build snapshot. The current
    # production base is checked separately, when constructing the integration tree.
    snapshot = manifest_matches(manifest, args, run["head_sha"], base["sha"] if args.scratch else None)
    if source_only:
        require(args.head_sha == snapshot["head"], "Staging requires CI on the current source head")
    replay = replay_patch(directory, snapshot, None if source_only else args.head_sha, manifest, patch, args.scratch)
    expected_jobs = {"stage-bottles", "Bottle CI", *(f"test-bot ({runner})" for runner in replay.runners)}
    require(expected_jobs <= {job["name"] for job in jobs if job["conclusion"] == "success"},
            "The selected attempt is missing a successful stage, gate or required runner job")
    if not recovering:
        final_run = verify_final_check(pr, workflow, args.head_sha)
        if source_only:
            require((final_run["id"], final_run["run_attempt"]) == (args.run, args.attempt),
                    "The original bundle must come from the canonical green run and attempt on the source head")
    assets = {asset["filename"]: asset["sha256"] for asset in manifest["assets"]}
    verified = Verified(replay.tag, snapshot["base"], replay.tree, bundle, artifact["digest"], assets,
                        replay.runners, replay.path, replay.source_head, snapshot["merge"], snapshot["tree"])
    return verified, replay


def inspect_candidate(args, directory, pr, *, recovering=False):
    return inspect_patch(args, directory, pr, recovering=recovering)[0]


def preflight(args, directory):
    verified = inspect_candidate(args, directory, api("pulls", str(args.pr)))
    require_unused_release(verified.tag)
    if args.scratch:
        verify_open_pr(args, verified)
    else:
        from bottle_integration import candidate, live_base

        checkout_scope(api("pulls", str(args.pr)), args)
        landing = candidate(verified, args.head_sha, live_base())
        print(f"Integration candidate: base {landing.base}, tree {landing.tree}")
    return verified


def arguments(description, *, allow_scratch=False, argv=None):
    parser = argparse.ArgumentParser(description=description)
    for arg in ("pr", "run", "attempt", "artifact"):
        parser.add_argument(f"--{arg}", type=int, required=True)
    parser.add_argument("--head-sha", required=True, help="exact final PR head containing the bottle block")
    parser.set_defaults(scratch=False)
    if allow_scratch:
        parser.add_argument("--scratch", action="store_true", help="rehearse on an unlabeled draft targeting the scratch base")
    args = parser.parse_args(argv)
    if min(args.pr, args.run, args.attempt, args.artifact) <= 0 or not COMMIT.fullmatch(args.head_sha):
        parser.error("Expected positive PR, run, attempt and artifact IDs and a full final head SHA")
    return parser, args


def main():
    parser, args = arguments(__doc__, allow_scratch=True)
    try:
        with tempfile.TemporaryDirectory(prefix="tap-preflight-") as temp:
            verified = preflight(args, Path(temp))
        scope = "Scratch" if args.scratch else "Production"
        print(f"{scope} preflight passed for PR #{args.pr}, {verified.tag} ({', '.join(sorted(verified.runners))}). No writes to GitHub.")
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Preflight failed for PR #{args.pr}, run {args.run} attempt {args.attempt}, "
                       f"artifact {args.artifact}: {safe_text(error)}\n")


if __name__ == "__main__":
    main()
