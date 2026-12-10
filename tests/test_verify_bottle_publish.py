import hashlib
import json
import runpy
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_bottle_publish.py"
VERIFY = SimpleNamespace(**runpy.run_path(SCRIPT))
FORMULA = "Formula/example.rb"
SOURCE = b'class Example < Formula\n  url "https://example.invalid/src-1.0.tar.gz"\n\n  depends_on :macos\nend\n'
BOTTLE = b"fixture tarball"
HEX = hashlib.sha256(BOTTLE).hexdigest()
TAG = "example-1.0"
FILENAME = f"{TAG}.arm64_tahoe.bottle.tar.gz"
ROOT_URL = f"{VERIFY.REMOTE}/releases/download/{TAG}"
STAGED = SOURCE.replace(b"  depends_on", (f'  bottle do\n    root_url "{ROOT_URL}"\n'
                                           f'    sha256 cellar: :any, arm64_tahoe: "{HEX}"\n'
                                           "  end\n\n  depends_on").encode())


def manifest():
    return {"formulae": {FORMULA: {"formula": "graelo/tap/example", "version": "1.0", "rebuild": 0,
                                   "release_tag": TAG, "root_url": ROOT_URL}},
            "assets": [{"formula_path": FORMULA, "runner": VERIFY.MAC, "platform": "arm64_tahoe",
                        "sha256": HEX, "filename": FILENAME}]}


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.archive = Path(temp.name) / "bundle.zip"

    def write(self, *, payload=BOTTLE, extra=None, patch_bytes=b"fixture patch"):
        data = dict(manifest(), patch_sha256=hashlib.sha256(patch_bytes).hexdigest())
        with zipfile.ZipFile(self.archive, "w") as archive:
            archive.writestr("manifest.json", json.dumps(data))
            archive.writestr("bottles.patch", patch_bytes)
            archive.writestr(f"assets/{FILENAME}", payload)
            if extra:
                archive.writestr(extra, b"ignored?")
        return {"digest": f"sha256:{hashlib.sha256(self.archive.read_bytes()).hexdigest()}",
                "size_in_bytes": self.archive.stat().st_size}

    def test_exact_archive(self):
        current, patch_bytes = VERIFY.verify_zip(self.archive, self.write())
        self.assertEqual(patch_bytes, b"fixture patch")
        self.assertEqual(current["assets"], manifest()["assets"])

    def test_noop_bundle_is_not_a_publication_candidate(self):
        artifact = self.write(patch_bytes=b"")
        with self.assertRaisesRegex(ValueError, "Unexpected size for bottles.patch"):
            VERIFY.verify_zip(self.archive, artifact)

    def test_corrupt_zip_rejected_before_unpacking(self):
        artifact = self.write()
        self.archive.write_bytes(self.archive.read_bytes()[::-1])
        with self.assertRaisesRegex(ValueError, "archive has the wrong digest"):
            VERIFY.verify_zip(self.archive, artifact)

    def test_tampered_asset_rejected_even_when_zip_digest_matches(self):
        with self.assertRaisesRegex(ValueError, "Bottle checksum mismatch"):
            VERIFY.verify_zip(self.archive, self.write(payload=b"tampered"))

    def test_unlisted_file_rejected_without_extracting_anything(self):
        with self.assertRaisesRegex(ValueError, "not listed in the manifest"):
            VERIFY.verify_zip(self.archive, self.write(extra="../outside"))
        self.assertFalse((self.archive.parent.parent / "outside").exists())


class ScopeTest(unittest.TestCase):
    def setUp(self):
        self.args = SimpleNamespace(scratch=True, head_sha="b" * 40, pr=293, run=5, attempt=1)
        self.pr = {"number": 293, "state": "open", "draft": True, "labels": [],
                   "base": {"ref": VERIFY.SHADOW_BASE, "sha": "c" * 40,
                            "repo": {"full_name": VERIFY.REPO, "id": 7}},
                   "head": {"ref": "fixture", "sha": self.args.head_sha,
                            "repo": {"full_name": VERIFY.REPO, "id": 7}}}
        self.workflow = {"id": 10}
        self.candidate = "a" * 40
        self.run = {"id": 5, "event": "pull_request", "status": "completed", "conclusion": "success",
                    "workflow_id": 10, "head_sha": self.candidate, "path": VERIFY.WORKFLOW,
                    "pull_requests": [self.pr]}

    def test_run_link_is_current_but_source_head_is_immutable(self):
        VERIFY.checkout_scope(self.pr, self.args)
        VERIFY.run_matches(self.run, self.workflow, self.pr, self.candidate)

    def test_stale_reviewed_head_is_rejected(self):
        self.args.head_sha = self.candidate
        with self.assertRaisesRegex(ValueError, "no longer at the requested final head"):
            VERIFY.checkout_scope(self.pr, self.args)

    def test_scratch_draft_is_not_a_production_candidate(self):
        self.args.scratch = False
        with self.assertRaisesRegex(ValueError, "non-draft PR targeting main"):
            VERIFY.checkout_scope(self.pr, self.args)

    def test_old_label_is_rejected(self):
        self.pr["labels"] = [{"name": "pr-pull"}]
        with self.assertRaisesRegex(ValueError, "PR labels are not safe"):
            VERIFY.checkout_scope(self.pr, self.args)

    def test_wrong_workflow_rejected_even_if_run_passed(self):
        self.run["workflow_id"] = 11
        with self.assertRaisesRegex(ValueError, "canonical PR tests"):
            VERIFY.run_matches(self.run, self.workflow, self.pr, self.candidate)

    def test_ambiguous_pr_link_fails_closed(self):
        self.run["pull_requests"] = []
        with self.assertRaisesRegex(ValueError, "not associated"):
            VERIFY.run_matches(self.run, self.workflow, self.pr, self.candidate)

    def test_absence_of_platform_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "missing an expected platform"):
            VERIFY.validate_formula(manifest(), FORMULA, False, SOURCE, STAGED)

    def test_artifact_from_another_attempt_or_expired_is_rejected(self):
        valid = {"name": "bottle-stage-1", "expired": False, "size_in_bytes": 3, "digest": f"sha256:{HEX}",
                 "workflow_run": {"id": 5, "repository_id": 7, "head_repository_id": 7, "head_sha": self.candidate}}
        VERIFY.artifact_matches(valid, self.run, 7, 1)
        for entry in (dict(valid, expired=True), dict(valid, name="bottle-stage-2")):
            with self.assertRaisesRegex(ValueError, "expired or does not belong"):
                VERIFY.artifact_matches(entry, self.run, 7, 1)


class GitPreflightTest(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.source, *args]).strip()

    def fixture(self, *, workflow_change=False, extra_source=False, existing=False):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / "source"
        self.source.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "CI Test")
        self.git("config", "user.email", "ci@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        path = self.source / FORMULA
        path.parent.mkdir()
        if existing:
            path.write_bytes(SOURCE.replace(b"src-1.0", b"src-0.9"))
            self.git("add", FORMULA)
        self.git("commit", "-qm", "base", "--allow-empty")
        base = self.git("rev-parse", "HEAD").decode()
        path.write_bytes(SOURCE)
        if workflow_change:
            (self.source / "entrypoint.txt").write_text("Fixture change", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "source")
        head = self.git("rev-parse", "HEAD").decode()
        tree = self.git("rev-parse", "HEAD^{tree}").decode()
        merge = self.git("commit-tree", tree, "-p", base, "-p", head, "-m", "PR merge snapshot").decode()
        self.git("branch", "tested-snapshot", merge)
        path.write_bytes(STAGED)
        staged_patch = subprocess.check_output(["git", "-C", self.source, "diff", "--binary", "HEAD"])
        if extra_source:
            path.write_bytes(STAGED.replace(b"example.invalid", b"new.invalid"))
        self.git("commit", "-qam", "final PR head")
        final = self.git("rev-parse", "HEAD").decode()
        work = root / "verification"
        work.mkdir()
        return work, {"base": base, "head": head, "tree": tree, "merge": merge}, final, manifest(), staged_patch

    def test_real_git_tag_lookup_peels_annotated_tag_and_detects_absence(self):
        self.fixture()
        remote = self.source.as_uri()
        self.assertIsNone(VERIFY.tag_commit(TAG, remote=remote))
        self.git("tag", "--annotate", TAG, "-m", "test tag")
        self.assertEqual(VERIFY.tag_commit(TAG, remote=remote), self.git("rev-parse", "HEAD").decode())

    def test_exact_patch_reconstructed_in_bare_git(self):
        args = self.fixture()
        tag, runners, tree = VERIFY.verify_git(*args, scratch=False, remote=self.source.as_uri())
        self.assertEqual((tag, runners), (TAG, {VERIFY.MAC}))
        self.assertEqual(tree, self.git("rev-parse", "HEAD^{tree}").decode())

    def test_source_only_replay_prepares_same_tree_required_at_final_ci(self):
        directory, snapshot, final, manifest, patch = self.fixture(existing=True)
        replay = VERIFY.replay_patch(directory, snapshot, None, manifest, patch, False, self.source.as_uri())
        self.assertEqual((replay.source_head, replay.source_parents), (snapshot["head"], (snapshot["base"],)))
        self.assertEqual((replay.path, replay.base_source, replay.source, replay.staged),
                         (FORMULA, SOURCE.replace(b"src-1.0", b"src-0.9"), SOURCE, STAGED))
        self.assertEqual(replay.tree, self.git("rev-parse", f"{final}^{{tree}}").decode())

    def test_source_on_an_older_base_needs_a_refresh_not_a_patch(self):
        work, snapshot, _, metadata, patch = self.fixture(existing=True)
        self.git("checkout", "-qb", "newer-main", snapshot["base"])
        (self.source / "unrelated.txt").write_text("unrelated change", encoding="utf-8")
        self.git("add", "unrelated.txt")
        self.git("commit", "-qm", "newer main")
        latest = self.git("rev-parse", "HEAD").decode()
        self.git("merge", "--no-edit", "--no-ff", snapshot["head"])
        snapshot.update(base=latest, merge=self.git("rev-parse", "HEAD").decode(),
                        tree=self.git("rev-parse", "HEAD^{tree}").decode())
        with self.assertRaisesRegex(VERIFY.SourceBehindBuild, "did not contain the tested base"):
            VERIFY.replay_patch(work, snapshot, None, metadata, patch, False, self.source.as_uri())

    def test_final_source_change_rejected(self):
        args = self.fixture(extra_source=True)
        with self.assertRaisesRegex(ValueError, "final PR tree does not equal"):
            VERIFY.verify_git(*args, scratch=False, remote=self.source.as_uri())

    def test_production_source_run_cannot_change_adjacent_files(self):
        args = self.fixture(workflow_change=True)
        with self.assertRaisesRegex(ValueError, "requires a formula-only PR"):
            VERIFY.verify_git(*args, scratch=False, remote=self.source.as_uri())
        result = VERIFY.verify_git(*args, scratch=True, remote=self.source.as_uri())
        self.assertEqual(result[:2], (TAG, {VERIFY.MAC}))


if __name__ == "__main__":
    unittest.main()
