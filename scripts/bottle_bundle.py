"""Verify bottle artifacts as data. Never check out or execute PR code."""

import hashlib
import json
import os
import re
import stat
import subprocess
import zipfile
from dataclasses import dataclass
from pathlib import Path

REPO = "graelo/homebrew-tap"
REMOTE = f"https://github.com/{REPO}"
WORKFLOW = ".github/workflows/tests.yml"
MAC = "macos-latest"
LINUX = {"ubuntu-latest": "x86_64_linux", "ubuntu-26.04-arm": "arm64_linux"}
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
FORMULA = re.compile(r"Formula/([a-z0-9][a-z0-9+.@_-]*)\.rb")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]*")
ASSET = re.compile(r"[A-Za-z0-9+.@_-]+\.tar\.gz")
BOTTLE = re.compile(rb"^  bottle do\n.*?^  end\n", re.MULTILINE | re.DOTALL)
SHA_LINE = re.compile(rb'    sha256 (?:cellar: (?::[a-z_]+|"[A-Za-z0-9._/-]+"), +)?([a-z0-9_]+): +"([0-9a-f]{64})"')
MAX_METADATA = 1024 * 1024
MAX_BUNDLE = 8 * 1024**3
MAX_RELEASE_ASSET = 2 * 1024**3  # GitHub requires each release asset to be smaller than 2 GiB.

# Indentation alone cannot distinguish a bottle stanza from text in a heredoc.
# Parse (never evaluate) both files and remove only the real class-level DSL node
# at the location of the byte range being replaced. Compare all remaining code.
BOTTLE_AST = r"""
def without_positions(node)
  return node unless node.is_a?(Array)
  return node.take(2) if node.first.is_a?(Symbol) && node.first.to_s.start_with?("@")

  node.map { |child| without_positions(child) }
end

views = JSON.parse(STDIN.read).map do |source, line|
  tree = Ripper.sexp(source)
  case tree
  in [:program, [[:class, _, [:var_ref, [:@const, "Formula", _]], [:bodystmt, Array => statements, nil, nil, nil]]]]
    if line
      index = statements.index do |node|
        node in [:method_add_block, [:method_add_arg, [:fcall, [:@ident, "bottle", [^line, 2]]], []], [:do_block, nil, _]]
      end
      abort unless index
      statements.delete_at(index)
    end
  else
    abort
  end
  without_positions(tree)
end
exit(views[0] == views[1])
"""


@dataclass(frozen=True)
class BottlePatch:
    tag: str
    path: str
    contents: bytes
    tree: str
    runners: set[str]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(stream):
    return hashlib.file_digest(stream, "sha256").hexdigest()


def read_only_env():
    return {key: value for key, value in os.environ.items()
            if not key.startswith("GIT_") and key not in ("GH_TOKEN", "GITHUB_TOKEN", "APP_TOKEN", "RUBYOPT", "RUBYLIB")}


def pr_scope(pr):
    base, head = pr["base"], pr["head"]
    require(pr["state"] == "open" and not pr["draft"] and base["ref"] == "main" and head["ref"] != "main",
            "Expected an open non-draft formula PR targeting main")
    require(all((ref["repo"] or {}).get("full_name") == REPO for ref in (base, head)),
            "The app cannot update a fork. Review the change on a same-repo PR and build that PR first.")
    require(all(COMMIT.fullmatch(ref["sha"]) for ref in (base, head)), "PR has invalid Git identifiers")
    return base, head


def matches_build_source(run, pr, workflow_id, source):
    base, head = pr["base"], pr["head"]
    wanted = (workflow_id, WORKFLOW, "pull_request", head["ref"], source)
    keys = ("workflow_id", "path", "event", "head_branch", "head_sha")
    return (tuple(run[key] for key in keys) == wanted
            and (run["repository"] or {}).get("id") == base["repo"]["id"]
            and (run["head_repository"] or {}).get("id") == head["repo"]["id"])


def build_matches(run, artifact, pr, workflow_id, run_id, attempt, *, source, run_level, source_links=()):
    base, head = pr_scope(pr)
    require(run["id"] == run_level["id"] == run_id and run["run_attempt"] == attempt
            and matches_build_source(run, pr, workflow_id, source)
            and matches_build_source(run_level, pr, workflow_id, source)
            and (run["status"], run["conclusion"]) == ("completed", "success"),
            "Expected a successful attempt of this tap's PR build workflow")
    # Both Actions endpoints can omit associations. Fall back to the GitHub
    # API's PRs for the exact source commit, never to the artifact's own claim.
    links = run["pull_requests"] or run_level["pull_requests"] or source_links
    matches = [link for link in links if link["number"] == pr["number"] and all(
        link[key]["ref"] == ref["ref"] and (link[key]["repo"] or {}).get("id") == ref["repo"]["id"]
        for key, ref in (("base", base), ("head", head))
    )]
    require(len(matches) == 1, "The build attempt does not identify this PR")
    build = artifact["workflow_run"]
    require(not artifact["expired"] and artifact["name"] == f"bottle-stage-{attempt}"
            and build["id"] == run_id and build["head_sha"] == source
            and build["repository_id"] == build["head_repository_id"] == base["repo"]["id"],
            "The artifact expired or does not belong to the selected build and attempt")
    require(0 < artifact["size_in_bytes"] <= MAX_BUNDLE and re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["digest"]),
            "The artifact has an invalid size or no SHA-256 digest")


def verify_zip(path, artifact):
    require(path.stat().st_size == artifact["size_in_bytes"], "Downloaded stage archive has the wrong size")
    with path.open("rb") as stream:
        require(f"sha256:{sha256(stream)}" == artifact["digest"], "Downloaded stage archive has the wrong digest")
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        require(3 <= len(members) <= 5 and len({info.filename for info in members}) == len(members),
                "Unexpected archive members (prepare one formula at a time)")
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
            require(ASSET.fullmatch(filename), "Unsafe bottle filename")
            member = f"assets/{filename}"
            require(member not in expected, "Duplicate release asset")
            expected.add(member)
            require(0 < archive.getinfo(member).file_size < MAX_RELEASE_ASSET,
                    f"Empty bottle or larger than GitHub's per-asset limit: {filename}")
            with archive.open(member) as stream:
                require(sha256(stream) == entry["sha256"], f"Bottle checksum mismatch: {filename}")
        require(set(archive.namelist()) == expected, "Archive contains files not listed in the manifest")
    return manifest, patch


def build_snapshot(manifest, pr, run):
    require((manifest["schema"], manifest["repository"], manifest["workflow"], manifest["run_id"],
             manifest["run_attempt"], manifest["pull_request"]) ==
            (1, REPO, WORKFLOW, run["id"], run["run_attempt"], pr["number"]),
            "Manifest does not describe the selected repository, workflow, run, attempt and PR")
    snapshot = manifest["snapshot"]
    require(set(snapshot) == {"base", "head", "merge", "tree"} and all(COMMIT.fullmatch(v) for v in snapshot.values()),
            "The tested snapshot has invalid Git identifiers")
    require(snapshot["head"] == run["head_sha"], "Manifest names a different head than the build")
    require(snapshot["base"] == pr["base"]["sha"], "Main moved since the build; update the PR and build again")
    return snapshot


def split_block(source):
    blocks = list(BOTTLE.finditer(source))
    require(len(blocks) <= 1, "Multiple bottle blocks")
    if not blocks:
        return source, [], None
    block = blocks[0]
    before, after = source[:block.start()], source[block.end():]
    line = before.count(b"\n") + 1
    if before.endswith(b"\n\n") and after.startswith(b"\n"):
        before = before[:-1]  # Stanza separator inserted by Homebrew.
    return before + after, block.group().splitlines()[1:-1], line


def validate_formula(manifest, path, macos_only, before, after):
    name = FORMULA.fullmatch(path).group(1)
    spec = manifest["formulae"][path]
    version, rebuild = spec["version"], spec["rebuild"]
    require(VERSION.fullmatch(version) and type(rebuild) is int and rebuild >= 0, "Invalid package version or rebuild")
    tag = f"{name}-{version}"
    root = f"{REMOTE}/releases/download/{tag}"
    require(spec["formula"] == f"graelo/tap/{name}" and spec["release_tag"] == tag and spec["root_url"] == root,
            "Unexpected formula, release tag or bottle URL")
    runners = {MAC} if macos_only else {MAC, *LINUX}
    seen, hashes = set(), []
    for asset in manifest["assets"]:
        runner, platform, checksum = asset["runner"], asset["platform"], asset["sha256"]
        require(runner in runners - seen and asset["formula_path"] == path, "Unexpected or duplicate bottle runner")
        seen.add(runner)
        require((bool(re.fullmatch(r"arm64_[a-z][a-z0-9_]*", platform)) and platform != "arm64_linux")
                if runner == MAC else LINUX[runner] == platform, "Unexpected bottle platform for its runner")
        suffix = f".{rebuild}" if rebuild else ""
        require(DIGEST.fullmatch(checksum) and asset["filename"] == f"{tag}.{platform}.bottle{suffix}.tar.gz",
                "Unexpected Homebrew bottle filename or digest")
        hashes.append((platform.encode(), checksum.encode()))
    require(seen == runners, "Manifest is missing an expected platform")
    original, _, before_line = split_block(before)
    current, lines, after_line = split_block(after)
    require(original == current, "The staged patch edits source outside the bottle block")
    prefix = [f'    root_url "{root}"'.encode()]
    if rebuild:
        prefix.append(f"    rebuild {rebuild}".encode())
    require(lines[:len(prefix)] == prefix, "Unexpected bottle root URL or rebuild in the patch")
    matches = [SHA_LINE.fullmatch(line) for line in lines[len(prefix):]]
    require(all(matches) and sorted(m.groups() for m in matches) == sorted(hashes),
            "The bottle block does not match the verified asset hashes")
    parsed = subprocess.run(["ruby", "-rripper", "-rjson", "-e", BOTTLE_AST], env=read_only_env(),
                            input=json.dumps([[before.decode(), before_line], [after.decode(), after_line]]).encode(),
                            capture_output=True, check=False)
    require(parsed.returncode == 0, "The patch does not change just a class-level Ruby bottle block")
    return tag, runners


def replay_patch(directory, snapshot, manifest, patch, remote=REMOTE):
    # Use a private bare repo and index. No worktree, hooks, external config,
    # submodules, or commands from the PR. The detector is from trusted main.
    env = read_only_env()
    env.update(GIT_INDEX_FILE=str(directory / "index"), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")

    def git(*args, data=None):
        return subprocess.check_output(["git", "-C", directory, *args], input=data, env=env)

    def changes(before, after):
        return set(git("diff", "--no-ext-diff", "--name-only", "--no-renames", "-z", before, after).split(b"\0")) - {b""}

    base, head, merge, tree = (snapshot[key] for key in ("base", "head", "merge", "tree"))
    git("init", "-q", "--bare")
    git("fetch", "-q", "--no-tags", "--no-recurse-submodules", remote, merge)
    detector = Path(__file__).with_name("detect-runner-os.rb").resolve()
    plan = json.loads(subprocess.check_output(["ruby", detector, head, "--json", merge], cwd=directory, env=env))
    require(all(plan[key] == snapshot[key] for key in snapshot), "The tested tree or its parents differ from the manifest")
    status = subprocess.run(["git", "-C", directory, "merge-base", "--is-ancestor", base, head],
                            env=env, check=False).returncode
    require(status == 0 and git("rev-parse", f"{head}^{{tree}}").decode().strip() == tree,
            "The source head did not contain exactly the tested tree; update the PR and build again")
    require(len(plan["formulae"]) == 1 and plan["formulae"].keys() == manifest["formulae"].keys(),
            "Prepare one formula at a time, using the matching stage artifact")
    path, macos_only = next(iter(plan["formulae"].items()))
    require(FORMULA.fullmatch(path) and changes(base, merge) == {path.encode()},
            "Preparation requires a single formula-only PR; other changes must land separately")
    require(git("ls-tree", tree, "--", path).startswith(b"100644 blob "), "The recipe is not a regular Git blob")

    git("read-tree", tree)
    git("apply", "--cached", "--whitespace=nowarn", "-", data=patch)
    staged_tree = git("write-tree").decode().strip()
    require(changes(tree, staged_tree) == {path.encode()} and not git("diff", "--summary", tree, staged_tree),
            "Patch does not solely edit the expected formula content")
    before, after = (git("show", f"{revision}:{path}") for revision in (tree, staged_tree))
    require(0 < len(after) <= 64 * 1024, "Staged formula size is out of bounds")
    tag, runners = validate_formula(manifest, path, macos_only, before, after)
    return BottlePatch(tag, path, after, staged_tree, runners)
