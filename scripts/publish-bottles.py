"""Publish one verified formula by staging a draft, squashing, and pinning the tag."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote

import auto_bottle_publish as auto
import bottle_attestations as attestations
import bottle_integration as integration
import verify_bottle_publish as preflight
from verify_bottle_publish import COMMIT, REPO, require


class GitHub:
    pr = staticmethod(lambda number: preflight.api("pulls", str(number)))
    release = staticmethod(lambda release_id: preflight.api("releases", str(release_id)))
    releases_for = staticmethod(preflight.releases_for)
    tag_commit = staticmethod(preflight.tag_commit)
    live_base = staticmethod(integration.live_base)
    verify_attestations = staticmethod(attestations.require_all)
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

    def record_integration(self, release_id, body):
        return self.write("PATCH", f"releases/{release_id}", {"body": body})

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


def receipt(args, checked, candidate=None):
    data = {"schema": 1, "repository": REPO, "pr": args.pr, "head_sha": args.head_sha,
            "base_sha": checked.base_sha, "tree": checked.tree, "tag": checked.tag,
            "run": args.run, "attempt": args.attempt, "artifact": args.artifact,
            "bundle_digest": checked.bundle_digest, "assets": checked.assets}
    if candidate is not None:
        data.update(schema=2, integration=asdict(candidate))
    return f"Homebrew bottles for tap PR #{args.pr}.\n\n<!-- tap-publication-receipt\n{json.dumps(data, sort_keys=True)}\n-->"


def recorded_integration(args, checked, body):
    require(isinstance(body, str) and len(body) < 32768, "Invalid release receipt")
    if body == receipt(args, checked):  # preserve recovery of existing v1 drafts
        return integration.Integration(checked.base_sha, checked.tree)
    lines = body.splitlines()
    require(len(lines) == 5, "Invalid release receipt")
    data = json.loads(lines[-2])
    require(isinstance(data, dict) and isinstance(data.get("integration"), dict), "Missing integration receipt")
    candidate = parse_integration(**data["integration"])
    require(body == receipt(args, checked, candidate), "Release receipt does not match the reviewed build inputs")
    return candidate


def parse_integration(base, tree):
    require(all(isinstance(sha, str) and COMMIT.fullmatch(sha) for sha in (base, tree)), "Invalid integration SHAs")
    return integration.Integration(base, tree)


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


def verify_merge(gh, args, candidate, expected=None):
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
    require(commit["sha"] == sha and actual_tree == candidate.tree and parents == [candidate.base],
            f"GET git/commits/{sha}: expected tree {candidate.tree} and sole parent {candidate.base}; "
            f"got tree {actual_tree} and parents {parents}. Do not publish; inspect and repair forward.")
    comparison = gh.compare_main(sha)
    require(comparison in {"identical", "ahead"}, f"GET compare/{sha}...main: expected main to contain the squash, got {comparison}")
    return sha


def require_landing_base(gh, args, candidate):
    # The squash API CASes the head, not the base. Always verify the result too.
    preflight.checkout_scope(gh.pr(args.pr), args)
    base = gh.live_base()
    require(base == candidate.base, f"Main moved after integration: expected {candidate.base}; got {base}. "
            "Re-run all publisher jobs to compute a fresh candidate.")


def recover_release(gh, args, checked, matches):
    require(len(matches) == 1, f"PR #{args.pr} is merged; expected exactly one release or draft for {checked.tag}")
    release_id = int(matches[0]["id"])
    body = matches[0]["body"]
    recorded = recorded_integration(args, checked, body)
    require(integration.candidate(checked, args.head_sha, recorded.base) == recorded,
            "Recorded integration is not the verified build plus accepted main changes")
    release, _ = verified_release(gh, release_id, checked, body, complete=True)
    return release_id, release, body, verify_merge(gh, args, recorded)


def verify_bottle_attestations(gh, args, checked):
    checkpoint(f"Verifying GitHub attestations for every {checked.tag} bottle")
    gh.verify_attestations(args, checked)


def complete_publication(gh, args, checked, *, recovering, candidate=None):
    checkpoint(f"Preflight passed for {checked.tag}; checking its release receipt and tag")
    matches = gh.releases_for(checked.tag)
    require(len(matches) <= 1, f"GET releases: multiple releases use {checked.tag}; resolve them manually")
    if recovering:
        release_id, _, body, sha = recover_release(gh, args, checked, matches)
        checkpoint(f"Recovering release {release_id} for already merged PR #{args.pr}; no merge will be attempted")
    else:
        require(candidate is not None, "Missing checked integration candidate")
        verify_bottle_attestations(gh, args, checked)
        body = receipt(args, checked, candidate)
        target = gh.tag_commit(checked.tag)
        require(target is None, f"Refusing to merge: tag {checked.tag} already points to {target}")
        require_landing_base(gh, args, candidate)
        if matches:
            release_id = int(matches[0]["id"])
            previous_body = matches[0]["body"]
            recorded_integration(args, checked, previous_body)
            release, _ = verified_release(gh, release_id, checked, previous_body, complete=False)
            require(release["draft"], f"GET releases/{release_id}: refusing to change a public release")
            if body != previous_body:
                gh.record_integration(release_id, body)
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
        require_landing_base(gh, args, candidate)
        checkpoint(f"PUT pulls/{args.pr}/merge: squashing exact head {args.head_sha} into base {candidate.base}")
        merged = gh.squash(args.pr, args.head_sha)
        require(isinstance(merged, dict), f"PUT pulls/{args.pr}/merge: expected a JSON merge result")
        merge_sha = merged.get("sha")
        require(merged.get("merged") is True and isinstance(merge_sha, str) and COMMIT.fullmatch(merge_sha),
                f"PUT pulls/{args.pr}/merge: expected merged=true and a full SHA; got merged={merged.get('merged')}, "
                f"sha={merge_sha}, message={merged.get('message')}")
        checkpoint(f"GitHub reported squash SHA {merge_sha}; checking the PR record, tree, parent and main ancestry")
        sha = verify_merge(gh, args, candidate, expected=merge_sha)

    release, _ = verified_release(gh, release_id, checked, body, complete=True)
    if release["draft"]:
        if recovering:
            verify_bottle_attestations(gh, args, checked)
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


def outputs(**values):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        for key, value in values.items():
            print(f"{key}={value}", file=stream)


def approved_integration():
    return parse_integration(os.environ.get("TAP_INTEGRATION_BASE"), os.environ.get("TAP_INTEGRATION_TREE"))


def verify_approved_integration(gh, args, checked):
    candidate = approved_integration()
    require(integration.candidate(checked, args.head_sha, gh.live_base()) == candidate,
            "Main moved after integration; re-run all publisher jobs for a fresh candidate")
    return candidate


def prepare_attestations(gh, args, checked, *, recovering):
    if recovering:
        _, release, _, _ = recover_release(gh, args, checked, gh.releases_for(checked.tag))
        if not release["draft"]:
            # Idempotent inspection of a public release is not a new publication.
            outputs(prepared="false")
            return
    else:
        verify_approved_integration(gh, args, checked)
        require(gh.tag_commit(checked.tag) is None, f"Refusing to attest a new bundle for existing tag {checked.tag}")
    attestations.prepare(args, checked, Path(os.environ["RUNNER_TEMP"]) / "tap-bottle-attestation",
                         run_id=os.environ["GITHUB_RUN_ID"], attempt=os.environ["GITHUB_RUN_ATTEMPT"])
    checkpoint(f"Prepared {len(checked.assets)} attestation subjects from original artifact {args.artifact}")
    outputs(prepared="true", predicate_type=attestations.PREDICATE_TYPE)


def prepare_smoke(args, checked, candidate, directory):
    require(candidate.base != checked.base_sha, "Integration smoke only accepts base drift")
    require(integration.candidate(checked, args.head_sha, candidate.base) == candidate,
            "Integration tree differs from the planned tree")
    formula, = preflight.FORMULA.fullmatch(checked.path).groups()
    runner = os.environ["TAP_BOTTLE_RUNNER"]
    manifest, _ = preflight.verify_zip(checked.bundle, {"digest": checked.bundle_digest,
                                                        "size_in_bytes": checked.bundle.stat().st_size})
    matching = [asset for asset in manifest["assets"] if asset["runner"] == runner]
    require(len(matching) == 1, "Expected one verified bottle for the integration runner")
    asset = matching[0]
    tap = Path(os.environ["TAP_HOMEBREW_REPO"])
    require(tap == Path(subprocess.check_output(["brew", "--repo", "graelo/tap"], text=True).strip()),
            "Unexpected tap checkout for integration smoke")
    # The runner is disposable. Only the trusted main snapshot and the verified
    # formula blob are materialized. Do not fetch a PR ref into the checkout.
    subprocess.run(["git", "-C", tap, "fetch", "--no-tags", preflight.REMOTE, candidate.base], check=True)
    subprocess.run(["git", "-C", tap, "reset", "--hard", candidate.base], check=True)
    require(not subprocess.check_output(["git", "-C", tap, "status", "--porcelain", "--untracked-files=all"]),
            "Integration checkout is not clean")
    with tempfile.TemporaryDirectory(prefix="tap-smoke-tree-") as temp:
        repo = integration.Snapshot(Path(temp), args.head_sha)
        path = tap / checked.path
        require(path.is_file() and not path.is_symlink(), "Integration target must be a regular formula")
        path.write_bytes(repo.regular_formula(args.head_sha, checked.path))
    subprocess.run(["git", "-C", tap, "add", "--", checked.path], check=True)
    tree = subprocess.check_output(["git", "-C", tap, "write-tree"], text=True).strip()
    require(tree == candidate.tree, "Smoke checkout does not have the verified integration tree")

    with zipfile.ZipFile(checked.bundle) as archive:
        filename = asset["filename"]
        # Homebrew's local bottle convention uses `name--version`, unlike release assets.
        prefix = f"{formula}-"
        require(filename.startswith(prefix), "Bottle filename does not match the formula")
        bottle = directory / (prefix + "-" + filename[len(prefix):])
        with archive.open(f"assets/{filename}") as source, bottle.open("xb") as target:
            shutil.copyfileobj(source, target)
        with bottle.open("rb") as stream:
            require(preflight.sha256(stream) == checked.assets[filename], "Local bottle has the wrong digest")
    outputs(formula=f"graelo/tap/{formula}", bottle=bottle)


def refresh_bump(final, args, checked, latest):
    require(final is not None and latest != checked.base_sha, "Refresh requires a stale automatic bump")
    try:
        integration.candidate(checked, args.head_sha, latest)
    except integration.RebuildRequired:
        pass
    else:
        raise ValueError("The existing bundle is compatible; no branch rewrite needed")
    auto.refresh_source(args.pr, final.branch, args.head_sha, final.receipt.source,
                        os.environ["TAP_REFRESH_TOKEN"], latest=latest)


def main():
    automatic = os.environ.get("GITHUB_EVENT_NAME") == "workflow_run"
    mode = os.environ.get("TAP_PUBLISH_MODE", "publish")
    if automatic:
        parser = argparse.ArgumentParser(description=__doc__)
        auto.event_arguments(parser)
        event = parser.parse_args(sys.argv[1:] or ["--run", os.environ.get("TAP_FINAL_RUN", ""),
                                                   "--attempt", os.environ.get("TAP_FINAL_ATTEMPT", "")])
        auto.positive_event(parser, event)
        label = f"triggering run {event.run} attempt {event.attempt}"
    else:
        manual = [item for name, flag in (("PR_NUMBER", "pr"), ("HEAD_SHA", "head-sha"), ("BUILD_RUN", "run"),
                                           ("BUILD_ATTEMPT", "attempt"), ("STAGE_ARTIFACT", "artifact"))
                  for item in (f"--{flag}", os.environ.get(name, ""))]
        parser, args = preflight.arguments(__doc__, argv=sys.argv[1:] or manual)
        label = f"PR #{args.pr}, run {args.run} attempt {args.attempt}, artifact {args.artifact}"
    gh = None
    try:
        require_write_context(os.environ, Path(__file__).resolve().parents[1])
        require(mode in {"plan", "smoke", "attest", "publish", "refresh"}, "Unexpected publishing mode")
        gh = GitHub()
        final = None
        if automatic:
            final = auto.candidate(event.run, event.attempt)
            if final is None:
                if mode == "plan":
                    outputs(phase="skip")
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
            if mode == "plan":
                if recovering:
                    outputs(phase="recover")
                    return
                latest = gh.live_base()
                try:
                    candidate = integration.candidate(checked, args.head_sha, latest)
                except integration.RebuildRequired as error:
                    if not automatic:
                        raise
                    checkpoint(str(error))
                    outputs(phase="refresh", base=latest)
                    return
                phase = "publish" if latest == checked.base_sha else "smoke"
                outputs(phase=phase, base=candidate.base, tree=candidate.tree,
                        runners=json.dumps(sorted(checked.runners)))
                return
            if mode == "refresh":
                checkpoint("Checking whether a fresh build can safely be queued")
                refresh_bump(final, args, checked, gh.live_base())
                return
            if mode == "smoke":
                prepare_smoke(args, checked, approved_integration(), Path(os.environ["RUNNER_TEMP"]))
                return
            if mode == "attest":
                prepare_attestations(gh, args, checked, recovering=recovering)
                return
            candidate = None if recovering else verify_approved_integration(gh, args, checked)
            release_id, sha = complete_publication(gh, args, checked, recovering=recovering, candidate=candidate)
        print(f"Verified PR #{args.pr} squash {sha} and release {release_id} ({checked.tag}).")
    except (OSError, KeyError, TypeError, ValueError, zipfile.BadZipFile, subprocess.CalledProcessError) as error:
        recovery = "No write request was attempted."
        if gh is not None and gh.last_write:
            recovery = (f"Last write attempted: {preflight.safe_text(gh.last_write)}. "
                        "Inspect the PR, draft and tag before retrying the same inputs.")
        parser.exit(1, f"Publish stopped for {label}: {preflight.safe_text(error)}\n{recovery}\n")


if __name__ == "__main__":
    main()
