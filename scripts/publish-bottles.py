"""Publish one verified formula by staging a draft, squashing, and pinning the tag."""

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import quote

import auto_bottle_publish as auto
import verify_bottle_publish as preflight
from verify_bottle_publish import COMMIT, REPO, require


class GitHub:
    pr = staticmethod(lambda number: preflight.api("pulls", str(number)))
    release = staticmethod(lambda release_id: preflight.api("releases", str(release_id)))
    releases_for = staticmethod(preflight.releases_for)
    tag_commit = staticmethod(preflight.tag_commit)
    verify_open = staticmethod(preflight.verify_open_pr)
    commit = staticmethod(lambda sha: preflight.api("git", "commits", sha))
    compare_main = staticmethod(lambda sha: preflight.api("compare", f"{sha}...main?per_page=1")["status"])

    def __init__(self):
        self.last_write = None

    def write(self, method, path, body):
        endpoint = f"repos/{REPO}/{path}"
        self.last_write = f"{method} {endpoint}"
        return preflight.github_json(method, endpoint, payload=body)

    def draft(self, tag, body):
        return self.write("POST", "releases", {"tag_name": tag, "name": tag, "draft": True, "body": body})

    def upload(self, release_id, filename, bundle, checksum):
        # Never unpack archive paths or follow a URL supplied by the bundle.
        with tempfile.TemporaryDirectory(prefix="tap-asset-") as temp, zipfile.ZipFile(bundle) as archive:
            local = Path(temp) / "asset.tar.gz"
            with archive.open(f"assets/{filename}") as source, local.open("wb") as destination:
                shutil.copyfileobj(source, destination)
            with local.open("rb") as stream:
                require(preflight.sha256(stream) == checksum, f"Bundle changed before uploading {filename}")
            url = f"https://uploads.github.com/repos/{REPO}/releases/{release_id}/assets?name={quote(filename, safe='')}"
            self.last_write = f"POST {url}"
            preflight.github_call("POST", url, extra=("--header", "Content-Type: application/gzip", "--input", str(local)))

    def squash(self, number, head):
        return self.write("PUT", f"pulls/{number}/merge", {"sha": head, "merge_method": "squash"})

    def publish(self, release_id, sha):
        self.write("PATCH", f"releases/{release_id}", {"draft": False, "target_commitish": sha, "make_latest": "false"})


def receipt(args, checked):
    data = {"schema": 1, "repository": REPO, "pr": args.pr, "head_sha": args.head_sha,
            "base_sha": checked.base_sha, "tree": checked.tree, "tag": checked.tag,
            "run": args.run, "attempt": args.attempt, "artifact": args.artifact,
            "bundle_digest": checked.bundle_digest, "assets": checked.assets}
    return f"Homebrew bottles for tap PR #{args.pr}.\n\n<!-- tap-publication-receipt\n{json.dumps(data, sort_keys=True)}\n-->"


def checkpoint(message):
    print(preflight.safe_text(message), flush=True)


def verified_release(gh, release_id, checked, body, *, complete):
    release = gh.release(release_id)
    return check_release(release, release_id, checked, body, complete=complete)


def check_release(release, release_id, checked, body, *, complete):
    source = f"GET releases/{release_id}"
    require(isinstance(release, dict) and type(release.get("draft")) is bool and isinstance(release.get("assets"), list),
            f"{source}: expected a release with a boolean draft state and an asset list")
    require(release.get("id") == release_id and release.get("tag_name") == checked.tag and release.get("body") == body,
            f"{source}: release tag or receipt does not match the reviewed inputs for {checked.tag}")
    seen = set()
    for asset in release["assets"]:
        name = asset["name"]
        require(name not in seen and name in checked.assets, f"{source}: unexpected or repeated asset {name}")
        expected = f"sha256:{checked.assets[name]}"
        require(asset.get("state") == "uploaded" and asset.get("digest") == expected,
                f"{source}: asset {name}: expected state=uploaded and digest={expected}; "
                f"got state={asset.get('state')} and digest={asset.get('digest')}")
        seen.add(name)
    missing = checked.assets.keys() - seen
    require(not complete or not missing, f"{source}: missing verified bottles: {', '.join(sorted(missing))}")
    return release, missing


def verify_merge(gh, args, checked, expected=None):
    pr = gh.pr(args.pr)
    if expected is not None:
        require(pr.get("merged") is True,
                f"PUT pulls/{args.pr}/merge reported {expected}, but GET pulls/{args.pr} does not report a merged PR")
    preflight.checkout_scope(pr, args, recovering=True)
    sha = pr.get("merge_commit_sha")
    require(isinstance(sha, str) and COMMIT.fullmatch(sha) and (expected is None or sha == expected),
            f"GET pulls/{args.pr}: expected squash SHA {expected or '(a full SHA)'}, got {sha}")
    commit = gh.commit(sha)
    parents = [parent["sha"] for parent in commit["parents"]]
    actual_tree = commit["tree"]["sha"]
    require(commit["sha"] == sha and actual_tree == checked.tree and parents == [checked.base_sha],
            f"GET git/commits/{sha}: expected tree {checked.tree} and sole parent {checked.base_sha}; "
            f"got tree {actual_tree} and parents {parents}. Do not publish; inspect and repair forward.")
    comparison = gh.compare_main(sha)
    require(comparison in {"identical", "ahead"}, f"GET compare/{sha}...main: expected main to contain the squash, got {comparison}")
    return sha


def complete_publication(gh, args, checked, *, recovering):
    body = receipt(args, checked)
    checkpoint(f"Preflight passed for {checked.tag}; checking its release receipt and tag")
    matches = gh.releases_for(checked.tag)
    require(len(matches) <= 1, f"GET releases: multiple releases use {checked.tag}; resolve them manually")
    if recovering:
        require(matches, f"PR #{args.pr} is merged, but no release or draft for {checked.tag} was found")
        release_id = int(matches[0]["id"])
        checkpoint(f"Recovering release {release_id} for already merged PR #{args.pr}; no merge will be attempted")
        verified_release(gh, release_id, checked, body, complete=True)
        sha = verify_merge(gh, args, checked)
    else:
        target = gh.tag_commit(checked.tag)
        require(target is None, f"Refusing to merge: tag {checked.tag} already points to {target}")
        gh.verify_open(args, checked)
        if matches:
            release_id = int(matches[0]["id"])
        else:
            checkpoint(f"POST releases: creating draft for {checked.tag}")
            draft = gh.draft(checked.tag, body)
            require(isinstance(draft, dict) and draft.get("draft") is True and type(draft.get("id")) is int,
                    "POST releases: expected a draft release with a numeric id; inspect existing releases before retrying")
            release_id = draft["id"]
        checkpoint(f"Verifying draft release {release_id} and its uploaded asset digests")
        release, missing = verified_release(gh, release_id, checked, body, complete=False)
        require(release["draft"], f"GET releases/{release_id}: refusing to upload to a public release")
        for name in sorted(missing):
            checkpoint(f"POST releases/{release_id}/assets: uploading {name}")
            gh.upload(release_id, name, checked.bundle, checked.assets[name])
        release, _ = verified_release(gh, release_id, checked, body, complete=True)
        target = gh.tag_commit(checked.tag)
        require(release["draft"] and target is None,
                f"Expected a private draft and no tag before merge; draft={release['draft']}, tag target={target}")
        gh.verify_open(args, checked)
        checkpoint(f"PUT pulls/{args.pr}/merge: squashing exact head {args.head_sha} into base {checked.base_sha}")
        merged = gh.squash(args.pr, args.head_sha)
        require(isinstance(merged, dict), f"PUT pulls/{args.pr}/merge: expected a JSON merge result")
        merge_sha = merged.get("sha")
        require(merged.get("merged") is True and isinstance(merge_sha, str) and COMMIT.fullmatch(merge_sha),
                f"PUT pulls/{args.pr}/merge: expected merged=true and a full SHA; got merged={merged.get('merged')}, "
                f"sha={merge_sha}, message={merged.get('message')}")
        checkpoint(f"GitHub reported squash SHA {merge_sha}; checking the PR record, tree, parent and main ancestry")
        sha = verify_merge(gh, args, checked, expected=merge_sha)

    release, _ = verified_release(gh, release_id, checked, body, complete=True)
    if release["draft"]:
        target = gh.tag_commit(checked.tag)
        require(target is None, f"Refusing to publish draft {release_id}: tag {checked.tag} already points to {target}")
        checkpoint(f"PATCH releases/{release_id}: publishing {checked.tag} with target_commitish={sha}")
        gh.publish(release_id, sha)
        release, _ = verified_release(gh, release_id, checked, body, complete=True)
    target = gh.tag_commit(checked.tag)
    require(not release["draft"] and target == sha,
            f"Expected public release {release_id} and tag {checked.tag} at {sha}; "
            f"got draft={release['draft']}, tag target={target}. Stop and inspect; do not move the tag.")
    return release_id, sha


def require_write_context(env, root):
    require(env.get("GITHUB_ACTIONS") == "true" and env.get("GITHUB_EVENT_NAME") in {"workflow_dispatch", "workflow_run"}
            and env.get("GITHUB_REPOSITORY") == REPO and env.get("GITHUB_REF") == "refs/heads/main"
            and env.get("GITHUB_WORKFLOW_REF") == auto.WORKFLOW_REF
            and env.get("GH_TOKEN"), "Writes require the dedicated main-branch publish workflow and its job token")
    legacy = ("publish.yml", "auto-label-pr-pull.yml")
    require(not any((root / ".github/workflows" / name).exists() for name in legacy),
            "Retire the legacy publishers before enabling bottle publication")


def main():
    automatic = os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"
    if automatic:
        parser = argparse.ArgumentParser(description=__doc__)
        auto.event_arguments(parser)
        event = parser.parse_args()
        auto.positive_event(parser, event)
        label = f"triggering run {event.run} attempt {event.attempt}"
    else:
        parser, args = preflight.arguments(__doc__)
        label = f"PR #{args.pr}, run {args.run} attempt {args.attempt}, artifact {args.artifact}"
    gh = None
    try:
        require_write_context(os.environ, Path(__file__).resolve().parents[1])
        gh = GitHub()
        final = None
        if automatic:
            final = auto.candidate(event.run, event.attempt)
            if final is None:
                return  # the triggering head went stale or the PR closed while waiting
            require(final.receipt is not None, "Refusing to publish an unstaged automatic PR")
            args = final.receipt.args(final.head)
            pr = final.pr
        else:
            pr = gh.pr(args.pr)
        label = f"PR #{args.pr}, run {args.run} attempt {args.attempt}, artifact {args.artifact}"
        checkpoint(f"Checking {label} at {args.head_sha}")
        recovering = not automatic and pr.get("merged", False)
        with tempfile.TemporaryDirectory(prefix="tap-publish-") as temp:
            if automatic:
                checked = auto.verify_publication(final, args, Path(temp))
            else:
                checked = preflight.inspect_candidate(args, Path(temp), pr, recovering=recovering)
            release_id, sha = complete_publication(gh, args, checked, recovering=recovering)
        print(f"Verified PR #{args.pr} squash {sha} and release {release_id} ({checked.tag}).")
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        recovery = "No write request was attempted."
        if gh is not None and gh.last_write:
            recovery = (f"Last write attempted: {preflight.safe_text(gh.last_write)}. "
                        "Inspect the PR, draft and tag before retrying the same inputs.")
        parser.exit(1, f"Publish stopped for {label}: {preflight.safe_text(error)}\n{recovery}\n")


if __name__ == "__main__":
    main()
