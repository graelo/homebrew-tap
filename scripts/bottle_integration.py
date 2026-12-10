"""Compose and check a bottle integration tree without executing formula code."""

import hashlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import verify_bottle_publish as verify
from verify_bottle_publish import COMMIT, FORMULA, REMOTE, require

URL = re.compile(rb'^  url "https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9][A-Za-z0-9._-]*/'
                 rb'(?P<route>archive/refs/tags|releases/download)/v?'
                 rb'(?P<version>[0-9]{1,9}(?:\.[0-9]{1,9}){1,5})(?P<suffix>\.tar\.gz|/[A-Za-z0-9+._-]+)"$',
                 re.MULTILINE)
CHECKSUM = re.compile(rb'^  sha256 "[a-f0-9]{64}"$', re.MULTILINE)
MAX_FORMULA = 256 * 1024
# Audited leaf formulae: only `rust` from core on all runners, no tap helpers,
# resources, dynamic dependency selection or implicit references to each other.
# Fingerprints bind everything except the source version/hash and bottle block.
# A recipe edit outside those fields opts out until the profile is reviewed again.
AUDITED_RECIPES = {
    "Formula/dvoratt.rb": "098de601203bea53cbec1f43b648099eae7d371f64427c066d577c8545b073b5",
    "Formula/gh-board.rb": "ef765464d14270a49104ca5abeb4ac9673702a6499aab292f2400b6cf64d524e",
    "Formula/podfeed.rb": "c2e0cf6d178581406841e5bbdabde9f8f454d930746f42927abe691112de187e",
}


class RebuildRequired(ValueError):
    """The version bump is valid, but the original bottles cannot be reused."""


@dataclass(frozen=True)
class Integration:
    base: str
    tree: str


def recipe_parts(contents):
    require(contents is not None and 0 < len(contents) <= MAX_FORMULA, "Expected one small existing regular formula")
    urls, checksums = list(URL.finditer(contents)), list(CHECKSUM.finditer(contents))
    require(len(urls) == len(checksums) == 1,
            "Automatic bumps require one supported GitHub numeric release URL and one source checksum")
    url, digest = urls[0], checksums[0]
    require((url["route"] == b"archive/refs/tags" and url["suffix"] == b".tar.gz")
            or (url["route"] == b"releases/download" and url["suffix"].startswith(b"/")), "Unsupported release URL shape")
    first, last = url.span("version")
    normalized = CHECKSUM.sub(b'  sha256 "<digest>"', contents[:first] + b"<version>" + contents[last:])
    return url["version"].decode(), digest[0], normalized


def numeric_version(version):
    parts = tuple(map(int, version.split(".")))
    return parts + (0,) * (6 - len(parts))


def live_base():
    sha = verify.api("git", "ref", "heads/main")["object"]["sha"]
    require(isinstance(sha, str) and COMMIT.fullmatch(sha), "GitHub did not return a full main SHA")
    return sha


class Snapshot:
    """Fetch exact commits into a private bare repo with a private index."""

    def __init__(self, directory, *revisions, remote=REMOTE):
        require(all(COMMIT.fullmatch(sha) for sha in revisions), "Expected full commit SHAs")
        self.directory = directory
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(GIT_INDEX_FILE=str(directory / "index"), GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
        self.git("init", "-q", "--bare")
        self.git("fetch", "-q", "--no-tags", "--no-recurse-submodules", remote, *dict.fromkeys(revisions))

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.directory, *args], env=self.env)

    def changed_paths(self, base, tip):
        changed = self.git("diff", "--no-renames", "--name-only", "-z", base, tip, "--").split(b"\0")
        return {os.fsdecode(path) for path in changed if path}

    def tree(self, rev):
        return self.git("rev-parse", f"{rev}^{{tree}}").decode().strip()

    def entry(self, rev, path):
        require(FORMULA.fullmatch(path), "Unsupported formula path")
        output = self.git("ls-tree", "-z", rev, "--", path)
        if not output:
            return None
        meta, name = output.removesuffix(b"\0").split(b"\t", 1)
        mode, kind, oid = meta.decode().split()
        require(name == path.encode(), "Unexpected Git tree entry")
        return mode, kind, oid

    def regular_formula(self, rev, path):
        entry = self.entry(rev, path)
        require(entry is not None and entry[:2] == ("100644", "blob"), f"Not a regular formula at {rev}: {path}")
        require(int(self.git("cat-file", "-s", entry[2])) <= MAX_FORMULA, f"Formula {path} is too large")
        return self.git("cat-file", "blob", entry[2])

    def require_descendant(self, base, latest):
        try:
            self.git("merge-base", "--is-ancestor", base, latest)
        except subprocess.CalledProcessError as error:
            if error.returncode != 1:
                raise
            raise ValueError(f"Main no longer descends from the build base {base}; inspect before retrying") from error

    def transplant(self, base, path, head):
        mode, kind, oid = self.entry(head, path)
        require((mode, kind) == ("100644", "blob"), f"Unexpected staged file mode for {path}")
        self.git("read-tree", base)
        self.git("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
        return self.git("write-tree").decode().strip()


def audited_recipe(path, contents):
    recipe, lines = verify.split_block(contents)
    version, digest, normalized = recipe_parts(recipe)
    require(hashlib.sha256(normalized).hexdigest() == AUDITED_RECIPES.get(path),
            f"{path} does not match an audited dependency profile")
    return version, digest, lines


def release_bottle(path, versions, lines):
    name = FORMULA.fullmatch(path).group(1)
    roots = {f'    root_url "{REMOTE}/releases/download/{name}-{version}"'.encode() for version in versions}
    require(lines and lines[0] in roots, f"Unexpected bottle URL for {path}")
    checksums = lines[2:] if len(lines) > 1 and re.fullmatch(rb"    rebuild [1-9][0-9]*", lines[1]) else lines[1:]
    require(checksums and all(verify.SHA_LINE.fullmatch(line) for line in checksums), f"Unexpected bottle block for {path}")


def require_compatible(repo, build_base, latest, path):
    if build_base == latest:
        return
    repo.require_descendant(build_base, latest)
    if repo.entry(build_base, path) != repo.entry(latest, path):
        raise ValueError(f"Main changed {path} since the build; resolve that change before retrying")
    try:
        # The reviewed profiles require an ordinary tap with no local `rust`
        # or aliases that could change name resolution on the original base.
        paths = repo.git("ls-tree", "-r", "--name-only", "-z", build_base).lower().split(b"\0")
        require(not any(p.split(b"/", 1)[0] in {b"aliases", b"homebrewformula"}
                        or p.rsplit(b"/", 1)[-1] == b"rust.rb" for p in paths),
                "The build base can shadow the audited core dependency")
        for changed in sorted(repo.changed_paths(build_base, latest)):
            require(changed in AUDITED_RECIPES, f"{changed} is outside the audited sibling formulae")
            old, old_sha, old_bottle = audited_recipe(changed, repo.regular_formula(build_base, changed))
            new, new_sha, new_bottle = audited_recipe(changed, repo.regular_formula(latest, changed))
            require(numeric_version(new) > numeric_version(old) and new_sha != old_sha,
                    f"{changed} is not a version/checksum bump")
            release_bottle(changed, (old,), old_bottle)
            release_bottle(changed, (new,), new_bottle)
    except ValueError as error:
        raise RebuildRequired(f"Cannot reuse bottles against {latest}: {error}") from error


def candidate(checked, head, latest, *, remote=REMOTE):
    if checked.base_sha == latest:
        return Integration(latest, checked.tree)
    require(checked.path and FORMULA.fullmatch(checked.path) and checked.source_head,
            "Cannot integrate without the verified formula path and build head")
    with tempfile.TemporaryDirectory(prefix="tap-integration-") as temp:
        repo = Snapshot(Path(temp), checked.base_sha, latest, checked.source_head, head, remote=remote)
        require(repo.tree(head) == checked.tree, "PR head does not have the verified staged tree")
        require_compatible(repo, checked.base_sha, latest, checked.path)
        try:
            path = checked.path
            old, _, old_bottle = audited_recipe(path, repo.regular_formula(checked.base_sha, path))
            new, _, source_bottle = audited_recipe(path, repo.regular_formula(checked.source_head, path))
            staged, _, staged_bottle = audited_recipe(path, repo.regular_formula(head, path))
            require(new == staged, "Staged version does not match the reviewed build head")
            release_bottle(path, (old,), old_bottle)
            if source_bottle:
                release_bottle(path, (old, new), source_bottle)
            release_bottle(path, (new,), staged_bottle)
        except ValueError as error:
            raise RebuildRequired(f"Cannot reuse bottles against {latest}: {error}") from error
        require(repo.changed_paths(checked.base_sha, head) == {checked.path}, "Not a formula-only staged head")
        tree = repo.transplant(latest, checked.path, head)
        require(repo.changed_paths(latest, tree) == {checked.path}, "Not a formula-only integration tree")
    return Integration(latest, tree)
