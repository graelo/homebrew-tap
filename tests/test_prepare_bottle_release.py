import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import bottle_bundle as verify
from bottle_handoff import (
    commit_body,
    draft_body,
    draft_tag,
    make_record,
    parse_commit,
    parse_draft,
)

spec = importlib.util.spec_from_file_location("prepare_bottle_release", SCRIPTS / "prepare-bottle-release.py")
prepare = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prepare)

FORMULA = "Formula/example.rb"
SOURCE = (b'class Example < Formula\n  url "https://example.invalid/src-1.0.tar.gz"\n\n'
          b'  depends_on :macos\n\n  resource "extra" do\n    url "https://example.invalid/extra-2.tar.gz"\n  end\nend\n')
BOTTLE = b"fixture tarball"
HEX = hashlib.sha256(BOTTLE).hexdigest()
TAG = "example-1.0"
FILENAME = f"{TAG}.arm64_tahoe.bottle.tar.gz"
ROOT_URL = f"{verify.REMOTE}/releases/download/{TAG}"
STAGED = SOURCE.replace(b"  depends_on", (f'  bottle do\n    root_url "{ROOT_URL}"\n'
                                          f'    sha256 cellar: :any, arm64_tahoe: "{HEX}"\n'
                                          "  end\n\n  depends_on").encode())
BRANCH = "any/formula-branch"


def manifest():
    return {"schema": 1, "repository": verify.REPO, "workflow": verify.WORKFLOW,
            "run_id": 50, "run_attempt": 3, "pull_request": 42,
            "formulae": {FORMULA: {"formula": "graelo/tap/example", "version": "1.0", "rebuild": 0,
                                   "release_tag": TAG, "root_url": ROOT_URL}},
            "assets": [{"formula_path": FORMULA, "runner": verify.MAC, "platform": "arm64_tahoe",
                        "sha256": HEX, "filename": FILENAME}]}


def bundle(path, metadata, diff, *, bottle=BOTTLE, extra=None):
    data = dict(metadata, patch_sha256=hashlib.sha256(diff).hexdigest())
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(data))
        archive.writestr("bottles.patch", diff)
        archive.writestr(f"assets/{FILENAME}", bottle)
        if extra:
            archive.writestr(extra, b"ignored?")
    return {"digest": f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}", "size_in_bytes": path.stat().st_size}


class BundleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "bundle.zip"

    def test_exact_archive(self):
        metadata, diff = verify.verify_zip(self.path, bundle(self.path, manifest(), b"fixture patch"))
        self.assertEqual(diff, b"fixture patch")
        self.assertEqual(metadata["assets"], manifest()["assets"])

    def test_tampered_asset_rejected_even_when_zip_digest_matches(self):
        artifact = bundle(self.path, manifest(), b"fixture patch", bottle=b"tampered")
        with self.assertRaisesRegex(ValueError, "Bottle checksum mismatch"):
            verify.verify_zip(self.path, artifact)

    def test_unlisted_path_rejected(self):
        artifact = bundle(self.path, manifest(), b"fixture patch", extra="../outside")
        with self.assertRaisesRegex(ValueError, "not listed in the manifest"):
            verify.verify_zip(self.path, artifact)

    def test_corrupt_zip_rejected_before_opening(self):
        artifact = bundle(self.path, manifest(), b"fixture patch")
        self.path.write_bytes(self.path.read_bytes()[::-1])
        with self.assertRaisesRegex(ValueError, "archive has the wrong digest"):
            verify.verify_zip(self.path, artifact)

    def test_wrong_git_context_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "manual dispatch"):
            prepare.require_context({"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_run"})

    def test_release_asset_size_checked_before_creating_draft(self):
        artifact = bundle(self.path, manifest(), b"fixture patch")
        with patch.object(verify, "MAX_RELEASE_ASSET", len(BOTTLE)), self.assertRaisesRegex(ValueError, "per-asset limit"):
            verify.verify_zip(self.path, artifact)

    def test_bottle_looking_text_is_not_a_ruby_bottle_stanza(self):
        before = b'class Example < Formula\n  desc <<~TEXT\n\n  Example description\n  TEXT\nend\n'
        stanza = verify.BOTTLE.search(STAGED).group()
        after = before.replace(b"  Example description", stanza + b"\n  Example description")
        with self.assertRaisesRegex(ValueError, "class-level Ruby bottle block"):
            verify.validate_formula(manifest(), FORMULA, True, before, after)

    def test_reports_partial_starter_asset_without_treating_it_as_uploaded(self):
        draft = {"draft": True, "tag_name": TAG, "body": "notes", "assets": [
            {"id": 88, "name": FILENAME, "state": "starter", "size": 0},
        ]}
        with self.assertRaisesRegex(ValueError, "asset 88.*empty asset"):
            prepare.check_draft(draft, TAG, "notes", {FILENAME: HEX})


class PreparationTest(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.source, *args]).strip()

    def fixture(self, *, extra_pr_file=False, extra_patch_change=False, macos_only=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.source = self.temp / "source"
        self.source.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "CI Test")
        self.git("config", "user.email", "ci@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        file = self.source / FORMULA
        file.parent.mkdir()
        old = SOURCE.replace(b"src-1.0", b"src-0.9").replace(b"extra-2", b"extra-1")
        file.write_bytes(old)
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        base = self.git("rev-parse", "HEAD").decode()
        file.write_bytes(old.replace(b"src-0.9", b"src-1.0"))
        self.git("commit", "-qam", "bump source")
        body = SOURCE if macos_only else SOURCE.replace(b"  depends_on :macos\n", b"")
        file.write_bytes(body)
        if extra_pr_file:
            (self.source / "unrelated.txt").write_text("Fixture change", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "update resource pin")
        head = self.git("rev-parse", "HEAD").decode()
        tree = self.git("rev-parse", "HEAD^{tree}").decode()
        merge = self.git("commit-tree", tree, "-p", base, "-p", head, "-m", "PR merge snapshot").decode()
        self.git("branch", "tested-snapshot", merge)
        staged = STAGED if macos_only else STAGED.replace(b"  depends_on :macos\n\n", b"")
        file.write_bytes(staged.replace(b"extra-2", b"extra-3") if extra_patch_change else staged)
        diff = subprocess.check_output(["git", "-C", self.source, "diff", "--binary", "HEAD"])
        self.git("commit", "-qam", "prepared head")
        self.prepared = self.git("rev-parse", "HEAD").decode()
        self.tree = self.git("rev-parse", "HEAD^{tree}").decode()
        self.snapshot = {"base": base, "head": head, "merge": merge, "tree": tree}
        repo = {"full_name": verify.REPO, "id": 7}
        self.pr = {"number": 42, "state": "open", "draft": False, "base": {"ref": "main", "sha": base, "repo": repo},
                   "head": {"ref": BRANCH, "sha": head, "repo": repo}}
        self.run = {"id": 50, "run_number": 20, "run_attempt": 3, "workflow_id": 10, "path": verify.WORKFLOW,
                    "head_branch": BRANCH, "event": "pull_request", "status": "completed", "conclusion": "success",
                    "head_sha": head, "repository": repo, "head_repository": repo, "pull_requests": [deepcopy(self.pr)]}
        self.attempt = deepcopy(self.run)
        self.extra_runs = []
        self.draft = None
        self.other_releases = []
        self.jobs = [{"name": name, "run_id": 50, "run_attempt": 3, "conclusion": "success"}
                     for name in ("Bottle CI", f"test-bot ({verify.MAC})")]
        self.requests = []
        self.writes = []
        self.prepared_message = "prepared head"
        self.archive = self.temp / "fixture.zip"
        self.artifact = bundle(self.archive, dict(manifest(), snapshot=self.snapshot), diff) | {
            "id": 60, "name": "bottle-stage-3", "expired": False,
            "workflow_run": {"id": 50, "head_sha": head, "repository_id": 7, "head_repository_id": 7},
        }
        self.run_artifacts = [self.artifact]
        self.source_links = []
        self.live_base = base
        self.summary = self.temp / "summary"
        self.dir = self.temp / "work"
        self.dir.mkdir()

    def record(self, *, run=50, attempt=3, artifact=60):
        candidate = verify.BottlePatch(TAG, FORMULA, STAGED, self.tree, {verify.MAC})
        return make_record(42, self.snapshot, candidate, {FILENAME: HEX}, run, attempt, artifact)

    def github(self, method, endpoint, *, payload=None, output=None, extra=(), app=False):
        self.requests.append(endpoint)
        if method != "GET":
            self.writes.append(endpoint)
        prefix = f"repos/{verify.REPO}/"
        if endpoint == "graphql":
            self.assertTrue(app)
            request = payload["variables"]["input"]
            self.assertEqual(request["branch"], {"branchName": BRANCH, "repositoryNameWithOwner": verify.REPO})
            self.assertEqual(request["expectedHeadOid"], self.snapshot["head"])
            self.assertEqual(request["fileChanges"]["additions"], [
                {"path": FORMULA, "contents": base64.b64encode(STAGED).decode()}])
            self.assertTrue(self.draft["draft"] and self.draft["assets"])
            self.prepared_message = request["message"]["headline"] + "\n\n" + request["message"]["body"]
            self.assertEqual(parse_commit(self.prepared_message), (self.record(), self.draft["id"]))
            self.pr["head"]["sha"] = self.prepared
            return {"data": {"createCommitOnBranch": {"commit": {"oid": self.prepared}}}}
        self.assertFalse(app)
        if endpoint.startswith("https://uploads.github.com/"):
            self.assertEqual(endpoint, f"https://uploads.github.com/{prefix}releases/20/assets?name={FILENAME}")
            self.assertEqual(Path(extra[-1]).read_bytes(), BOTTLE)
            self.assertTrue(self.draft["draft"])
            self.draft["assets"].append({"name": FILENAME, "digest": f"sha256:{HEX}", "state": "uploaded"})
            return {}
        path = endpoint.removeprefix(prefix)
        if method == "POST":
            self.assertEqual(path, "releases")
            self.assertTrue(payload["draft"])
            self.draft = payload | {"assets": [], "id": 20, "html_url": f"{verify.REMOTE}/releases/tag/draft"}
            return self.draft
        self.assertEqual(method, "GET")
        if path == "actions/artifacts/60/zip":
            output.write(self.archive.read_bytes())
            return None
        listing = f"actions/workflows/tests.yml/runs?event=pull_request&head_sha={self.snapshot['head']}&per_page=100"
        if path == listing:
            self.assertEqual(extra, ("--paginate", "--slurp"))
            return [{"workflow_runs": [self.run]}, {"workflow_runs": self.extra_runs}]
        if path == f"commits/{self.snapshot['head']}/pulls?per_page=100":
            self.assertEqual(extra, ("--paginate", "--slurp"))
            return [self.source_links]
        for run in self.extra_runs:
            if path == f"actions/runs/{run['id']}":
                return deepcopy(run)
        return deepcopy({"actions/artifacts/60": self.artifact, "actions/runs/50": self.run,
                         "actions/runs/50/attempts/3": self.attempt,
                         "actions/runs/50/artifacts?name=bottle-stage-3&per_page=100": [{"artifacts": self.run_artifacts}],
                         "actions/workflows/tests.yml": {"id": 10}, "pulls/42": self.pr,
                         "actions/runs/50/attempts/3/jobs?per_page=100": [{"jobs": self.jobs}],
                         "git/ref/heads/main": {"object": {"sha": self.live_base}},
                         f"git/commits/{self.snapshot['head']}": {"sha": self.snapshot["head"], "message": "source"},
                         f"git/commits/{self.prepared}": {"sha": self.prepared, "tree": {"sha": self.tree},
                                                          "parents": [{"sha": self.snapshot["head"]}],
                                                          "message": self.prepared_message},
                         "releases?per_page=100": [self.other_releases + ([self.draft] if self.draft else [])],
                         "releases/20": self.draft}[path])

    def run_prepare(self, api=None, *, before_commit=None):
        replay = verify.replay_patch
        with (patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(self.summary)),
              patch.object(prepare, "github", side_effect=api or self.github), patch.object(prepare, "require_no_tag") as tag,
              patch.object(prepare, "replay_patch", side_effect=lambda *args: replay(*args, remote=self.source.as_uri()))):
            plan_dir = self.dir / "plan"
            draft_id = prepare.prepare(42, self.dir, plan_dir)
            self.assertNotIn("graphql", self.writes)
            if draft_id is not None:
                self.assertEqual((plan_dir / "handoff.json").read_text(), commit_body(self.record(), draft_id))
                if before_commit:
                    before_commit()
                prepare.commit_preparation(plan_dir)
            self.assertTrue(tag.called)
            self.assertTrue(all(call.args == (TAG,) for call in tag.call_args_list))

    def test_prepare_private_draft_and_commit_multi_commit_formula_pr(self):
        self.fixture()
        self.run_prepare()
        self.assertEqual(len(self.writes), 3)
        self.assertEqual(self.writes[0], f"repos/{verify.REPO}/releases")
        self.assertEqual(self.writes[-1], "graphql")
        self.assertIn(self.prepared, self.summary.read_text())
        self.assertEqual(parse_draft(self.draft["body"]), self.record())
        self.assertEqual(self.draft["tag_name"], draft_tag(self.record()))
        self.assertNotEqual(self.draft["tag_name"], TAG)

    def test_empty_attempt_association_uses_real_run_association(self):
        self.fixture()
        self.attempt["pull_requests"] = []
        self.run_prepare()
        self.assertEqual(self.writes[-1], "graphql")

    def test_attempt_points_to_another_pr_despite_matching_run_association(self):
        self.fixture()
        self.attempt["pull_requests"][0]["number"] = 43
        with self.assertRaisesRegex(ValueError, "does not identify this PR"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_empty_actions_associations_use_pr_for_exact_source_commit(self):
        self.fixture()
        self.attempt["pull_requests"] = self.run["pull_requests"] = []
        self.source_links = [deepcopy(self.pr)]
        self.run_prepare()
        self.assertEqual(self.writes[-1], "graphql")

    def test_empty_attempt_and_run_associations_fail_closed(self):
        self.fixture()
        self.attempt["pull_requests"] = self.run["pull_requests"] = []
        with self.assertRaisesRegex(ValueError, "does not identify this PR"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_newest_matching_run_on_later_page_blocks_older_success(self):
        for status, conclusion in (("queued", None), ("completed", "failure")):
            with self.subTest(status=status, conclusion=conclusion):
                self.fixture()
                self.extra_runs = [self.run | {"id": 51, "run_number": 21, "status": status, "conclusion": conclusion}]
                with self.assertRaisesRegex(ValueError, "newest build.*not successful and complete"):
                    self.run_prepare()
                self.assertEqual(self.writes, [])

    def test_run_associated_only_with_another_pr_is_not_a_match(self):
        self.fixture()
        self.extra_runs = [self.run | {"id": 51, "run_number": 21, "conclusion": "failure",
                                       "pull_requests": [self.pr | {"number": 43}]}]
        self.run_prepare()
        self.assertEqual(self.writes[-1], "graphql")

    def test_latest_attempt_must_have_its_own_stage_artifact(self):
        self.fixture()
        self.run["run_attempt"] = 4

        def github(method, endpoint, **kwargs):
            if endpoint.endswith("actions/runs/50/artifacts?name=bottle-stage-4&per_page=100"):
                return [{"artifacts": [self.artifact]}]
            return self.github(method, endpoint, **kwargs)

        with self.assertRaisesRegex(ValueError, "exactly one staged bundle"):
            self.run_prepare(github)
        self.assertEqual(self.writes, [])

    def test_prepared_head_retry_rechecks_original_artifact_and_writes_nothing(self):
        self.fixture()
        self.run_prepare()
        self.writes.clear()
        self.requests.clear()
        self.run.update(run_attempt=4, status="in_progress", conclusion=None)
        self.dir = self.temp / "retry"
        self.dir.mkdir()
        self.run_prepare()
        self.assertEqual(self.writes, [])
        self.assertFalse(any("workflows/tests.yml/runs?" in request for request in self.requests))
        self.assertIn(f"repos/{verify.REPO}/actions/artifacts/60/zip", self.requests)
        self.assertIn("Verified already-prepared", self.summary.read_text())

    def test_prepared_head_retry_refuses_different_draft_id(self):
        self.fixture()
        self.run_prepare()
        self.writes.clear()
        self.draft["id"] = 21
        self.dir = self.temp / "retry"
        self.dir.mkdir()
        with self.assertRaisesRegex(ValueError, "draft ID differs"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_resume_exact_partial_draft_without_overwriting(self):
        self.fixture()
        self.draft = {"id": 20, "tag_name": draft_tag(self.record()), "draft": True, "body": draft_body(self.record()),
                      "assets": [], "html_url": f"{verify.REMOTE}/releases/tag/draft"}
        self.run_prepare()
        self.assertEqual(len(self.writes), 2)
        self.assertEqual(self.writes[-1], "graphql")

    def test_superseded_internal_draft_does_not_block_preparation(self):
        self.fixture()
        older = self.record(run=49, attempt=1, artifact=59)
        self.other_releases = [{"id": 18, "tag_name": draft_tag(older), "draft": True, "body": draft_body(older)},
                               {"id": 19, "tag_name": "other-version", "draft": True, "body": "manual release draft"}]
        existing = deepcopy(self.other_releases)
        self.run_prepare()
        self.assertEqual(self.other_releases, existing)
        self.assertEqual(self.draft["tag_name"], draft_tag(self.record()))

    def test_stale_base_refuses_before_writing(self):
        self.fixture()
        self.live_base = "e" * 40
        with self.assertRaisesRegex(ValueError, "Main moved"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_pr_from_fork_before_writing(self):
        self.fixture()
        self.pr["head"]["repo"] = {"full_name": "fork/homebrew-tap", "id": 8}
        with self.assertRaisesRegex(ValueError, "cannot update a fork"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_artifact_from_other_run(self):
        self.fixture()
        self.artifact["workflow_run"]["id"] = 51
        with self.assertRaisesRegex(ValueError, "does not belong"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_missing_runner_or_gate_before_writing(self):
        self.fixture()
        self.jobs.pop()
        with self.assertRaisesRegex(ValueError, "missing a successful"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_runner_success_from_an_older_attempt(self):
        self.fixture()
        self.jobs[-1]["run_attempt"] = 2
        with self.assertRaisesRegex(ValueError, "missing a successful"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_other_pr_files_before_writing(self):
        self.fixture(extra_pr_file=True)
        with self.assertRaisesRegex(ValueError, "single formula-only PR"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_patch_with_source_edit_before_writing(self):
        self.fixture(extra_patch_change=True)
        with self.assertRaisesRegex(ValueError, "outside the bottle block"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_missing_linux_bottles_for_cross_platform_recipe(self):
        self.fixture(macos_only=False)
        with self.assertRaisesRegex(ValueError, "missing an expected platform"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_published_release_for_real_tag_without_overwriting(self):
        self.fixture()
        self.other_releases = [{"id": 19, "tag_name": TAG, "draft": False, "body": "some notes", "assets": []}]
        with self.assertRaisesRegex(ValueError, "published release already uses"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_existing_draft_reserving_public_tag_stops_early(self):
        self.fixture()
        self.other_releases = [{"id": 19, "tag_name": TAG, "draft": True, "body": "legacy draft"}]
        with self.assertRaisesRegex(ValueError, "draft already reserves"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_rejects_unrelated_draft_for_private_tag_without_overwriting(self):
        self.fixture()
        self.draft = {"id": 20, "tag_name": draft_tag(self.record()), "draft": True, "body": "unrelated", "assets": []}
        with self.assertRaisesRegex(ValueError, "unrelated draft"):
            self.run_prepare()
        self.assertEqual(self.writes, [])

    def test_base_race_after_upload_leaves_draft_private_without_committing(self):
        self.fixture()

        def github(method, endpoint, **kwargs):
            result = self.github(method, endpoint, **kwargs)
            if endpoint.startswith("https://uploads.github.com/"):
                self.live_base = "e" * 40
            return result

        with self.assertRaisesRegex(ValueError, "Main moved"):
            self.run_prepare(github)
        self.assertTrue(self.draft["draft"])
        self.assertNotIn("graphql", self.writes)

    def test_changed_draft_between_stage_and_commit_blocks_branch_write(self):
        self.fixture()

        def before_commit():
            self.draft["assets"][0]["digest"] = "sha256:" + "a" * 64

        with self.assertRaisesRegex(ValueError, "mismatched asset"):
            self.run_prepare(before_commit=before_commit)
        self.assertNotIn("graphql", self.writes)

    def test_new_attempt_after_upload_leaves_draft_private_without_committing(self):
        self.fixture()

        def github(method, endpoint, **kwargs):
            result = self.github(method, endpoint, **kwargs)
            if endpoint.startswith("https://uploads.github.com/"):
                self.run["run_attempt"] = 4
            return result

        with self.assertRaisesRegex(ValueError, "superseded the verified artifact"):
            self.run_prepare(github)
        self.assertTrue(self.draft["draft"])
        self.assertNotIn("graphql", self.writes)


if __name__ == "__main__":
    unittest.main()
