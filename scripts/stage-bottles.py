"""Prepare a reviewable bottle patch from test-bot artifacts. Never publish or push."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

REPO = "graelo/homebrew-tap"
TAP = "graelo/tap"
MACOS = "macos-latest"
LINUX = "ubuntu-latest"
NAME = re.compile(r"[a-z0-9][a-z0-9+.@_-]*")
VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9+._-]*")
SHA256 = re.compile(r"[0-9a-f]{64}")
BOTTLE_BLOCK = re.compile(rb"^  bottle do\n.*?^  end\n", re.MULTILINE | re.DOTALL)
BOTTLE_CHECKSUM = re.compile(
    rb'    sha256 (?:cellar: (?::[a-z_]+|"[^"]+"), +)?([a-z0-9_]+): +"([0-9a-f]{64})"'
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def regular(path):
    return path.is_file() and not path.is_symlink()


def git(tap, *args):
    return subprocess.check_output(["git", "-C", tap, *args])


def metadata_path(tap, path):
    formula = Path(path)
    require(formula.parts[0] == "Formula" and NAME.fullmatch(formula.stem)
            and regular(tap / formula), f"Unsupported formula path: {path}")
    return f"{TAP}/{formula.stem}"


def collect_bottles(tap, artifacts, plan, arm_runner, attempt):
    formulae = {metadata_path(tap, path): path for path in plan["formulae"]}
    require(len(formulae) == len(plan["formulae"]), "Duplicate formula name in PR")
    specs = {}
    assets = {}
    json_files = []
    expected = {(formula, runner) for formula, path in formulae.items()
                for runner in ([MACOS] if plan["formulae"][path] else [MACOS, LINUX, arm_runner])}
    seen = set()
    for runner in sorted({runner for _, runner in expected}):
        directory = artifacts / f"bottles-{attempt}-{runner}"
        require(directory.is_dir() and not directory.is_symlink(), f"Missing artifact: {directory.name}")
        for path in sorted(directory.glob("*.bottle.json")):
            require(regular(path), f"Not a regular bottle JSON: {path.name}")
            info = json.loads(path.read_bytes())
            require(isinstance(info, dict), f"Invalid bottle JSON: {path.name}")
            selected = info.keys() & formulae.keys()
            if not selected:
                continue  # test-bot can also bottle unmodified dependencies.
            require(len(info) == 1, f"Expected one formula in {path.name}")
            name = selected.pop()
            formula_path = formulae[name]
            key = (name, runner)
            require(key in expected and key not in seen, f"Unexpected or duplicate entry: {name} on {runner}")
            seen.add(key)

            formula = info[name]["formula"]
            bottle = info[name]["bottle"]
            require(formula["tap_git_revision"] == plan["merge"] and formula["tap_git_path"] == formula_path
                    and formula["path"] == f"Library/Taps/{REPO}/{formula_path}"
                    and formula["tap_git_remote"].removesuffix(".git") == f"https://github.com/{REPO}"
                    and formula["name"] == Path(formula_path).stem,
                    f"Bottle metadata is not for {formula_path} at the tested merge")
            version = formula["pkg_version"]
            rebuild = bottle["rebuild"]
            require(VERSION.fullmatch(version) and type(rebuild) is int and rebuild >= 0,
                    f"Unsupported package version or rebuild: {name}")
            release_tag = f"{formula['name']}-{version}"
            root_url = f"https://github.com/{REPO}/releases/download/{release_tag}"
            require(bottle["root_url"] == root_url, f"Unexpected bottle root URL for {name}")
            spec = {"formula": name, "version": version, "rebuild": rebuild,
                    "release_tag": release_tag, "root_url": root_url}
            require(specs.setdefault(formula_path, spec) == spec, f"Inconsistent bottle metadata for {name}")

            tags = bottle["tags"]
            require(len(tags) == 1, f"Expected a single platform in {path.name}")
            platform, data = next(iter(tags.items()))
            valid_platform = (bool(re.fullmatch(r"arm64_[a-z][a-z0-9_]*", platform)) and platform != "arm64_linux"
                              if runner == MACOS else platform == ("x86_64_linux" if runner == LINUX else "arm64_linux"))
            require(valid_platform, f"Unexpected platform {platform} from {runner}")
            ext = f".{platform}.bottle"
            tar_suffix = (f".{rebuild}" if rebuild else "") + ".tar.gz"
            filename = release_tag + ext + tar_suffix
            local_stem = f"{formula['name']}--{version}{ext}"
            local_name = local_stem + tar_suffix
            require(path.name == local_stem + ".json" and data["local_filename"] == local_name
                    and data["filename"] == quote(filename, safe=""), f"Unexpected Homebrew filenames in {path.name}")
            tarball = directory / local_name
            checksum = data["sha256"]
            require(regular(tarball) and SHA256.fullmatch(checksum) and digest(tarball) == checksum,
                    f"Missing bottle or checksum mismatch: {local_name}")
            require(filename not in assets, f"Duplicate release asset: {filename}")
            assets[filename] = (tarball, {"filename": filename, "formula_path": formula_path, "runner": runner,
                                          "platform": platform, "sha256": checksum})
            json_files.append(path)
    require(seen == expected, f"Missing bottles: {', '.join('/'.join(key) for key in sorted(expected - seen))}")
    return specs, assets, json_files


def without_bottle(source):
    blocks = list(BOTTLE_BLOCK.finditer(source))
    require(len(blocks) <= 1, "Multiple bottle blocks")
    if not blocks:
        return source, None
    block = blocks[0]
    before, after = source[:block.start()], source[block.end():]
    # Homebrew inserts a blank line between stanzas when adding a block.
    if before.endswith(b"\n\n") and after.startswith(b"\n"):
        before = before[:-1]
    return before + after, block.group(0)


def verify_patch(tap, specs, assets):
    changed = set(git(tap, "diff", "--no-renames", "--name-only", "-z", "HEAD").decode().split("\0")) - {""}
    unexpected = changed - specs.keys()
    require(not unexpected, f"brew changed files outside the formulae being staged: {', '.join(sorted(unexpected))}")
    require(not git(tap, "diff", "--summary", "HEAD"), "Unexpected formula file mode or type change")
    for path, spec in specs.items():
        before, _ = without_bottle(git(tap, "show", f"HEAD:{path}"))
        after, block = without_bottle((tap / path).read_bytes())
        require(before == after and block is not None, f"Change outside bottle block: {path}")
        lines = block.splitlines()[1:-1]
        expected = [f'    root_url "{spec["root_url"]}"'.encode()]
        if spec["rebuild"]:
            expected.append(f'    rebuild {spec["rebuild"]}'.encode())
        require(lines[:len(expected)] == expected, f"Unexpected root URL or rebuild in {path}")
        checksums = [BOTTLE_CHECKSUM.fullmatch(line) for line in lines[len(expected):]]
        require(all(checksums), f"Unexpected bottle DSL in {path}")
        actual = [match.groups() for match in checksums]
        desired = [(entry["platform"].encode(), entry["sha256"].encode()) for _, entry in assets.values()
                   if entry["formula_path"] == path]
        require(sorted(actual) == sorted(desired), f"Bottle block checksums don't match the staged assets for {path}")
    return changed


def stage(args):
    tap, artifacts, output = (path.resolve() for path in (args.tap, args.artifacts, args.output))
    require(not output.exists() and not output.is_relative_to(tap), "Output must be new and outside the tap")
    require(not git(tap, "status", "--porcelain"), "Staging requires a clean, disposable tap checkout")
    env = dict(os.environ, HOMEBREW_NO_AUTO_UPDATE="1", HOMEBREW_NO_ANALYTICS="1", HOMEBREW_DEVELOPER="1")
    repo = subprocess.check_output([args.brew, "--repo", TAP], env=env, text=True).strip()
    require(Path(repo).resolve() == tap, "Homebrew is not pointed at the requested tap checkout")
    detector = Path(__file__).with_name("detect-runner-os.rb").resolve()
    plan = json.loads(subprocess.check_output(
        [args.brew, "ruby", "--", detector, args.head_sha, "--json"], cwd=tap, env=env
    ))
    if not plan["formulae"]:
        print("No added or modified formulae; nothing to stage.")
        return
    specs, assets, json_files = collect_bottles(tap, artifacts, plan, args.arm_runner, args.run_attempt)

    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage_dir = Path(temp) / "stage"
        # Disabling all-bottle collapsing keeps the exact verified tarballs and names.
        subprocess.run([args.brew, "bottle", "--merge", "--write", "--no-commit", "--no-all-checks", *json_files],
                       cwd=temp, env=env, check=True)
        if not verify_patch(tap, specs, assets):
            print("Rebuilt bottles match the existing bottle blocks; no new patch or stage bundle. "
                  "Keep the original stage bundle for publication.")
            return
        patch = git(tap, "diff", "--no-ext-diff", "--binary", "HEAD")
        require(patch, "Verified formula changes disappeared before the patch was written")
        (stage_dir / "assets").mkdir(parents=True)
        (stage_dir / "bottles.patch").write_bytes(patch)
        for filename, (tarball, entry) in assets.items():
            destination = stage_dir / "assets" / filename
            shutil.copyfile(tarball, destination)
            require(digest(destination) == entry["sha256"], f"Bottle changed while staging: {filename}")
        manifest = {"schema": 1, "repository": REPO, "workflow": ".github/workflows/tests.yml",
                    "run_id": args.run_id, "run_attempt": args.run_attempt, "pull_request": args.pr,
                    "snapshot": {key: value for key, value in plan.items() if key != "formulae"},
                    "formulae": specs, "patch_sha256": digest(stage_dir / "bottles.patch"),
                    "assets": [assets[filename][1] for filename in sorted(assets)]}
        (stage_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        stage_dir.rename(output)
    print(f"Staged {len(assets)} confirmed bottles: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tap", type=Path, required=True, help="disposable tap checked out at the tested PR merge")
    parser.add_argument("--artifacts", type=Path, required=True, help="directory of extracted bottle archives")
    parser.add_argument("--output", type=Path, required=True, help="new directory for the patch, manifest and assets")
    parser.add_argument("--head-sha", required=True, help="head SHA of the tested PR")
    parser.add_argument("--pr", type=int, required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--run-attempt", type=int, required=True)
    parser.add_argument("--arm-runner", choices=("ubuntu-26.04-arm", "ubuntu-24.04-arm"), default="ubuntu-26.04-arm")
    parser.add_argument("--brew", default="brew", help="brew executable for the disposable tap checkout")
    args = parser.parse_args()
    try:
        require(min(args.pr, args.run_id, args.run_attempt) > 0, "PR, run ID and attempt must be positive")
        stage(args)
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Cannot stage bottles: {error}\n")


if __name__ == "__main__":
    main()
