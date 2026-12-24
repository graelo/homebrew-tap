import importlib.util
import subprocess
import sys
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from bottle_bundle import REPO
from bottle_handoff import APP_IDENTITY, commit_body

spec = importlib.util.spec_from_file_location("check_bottle_head", SCRIPTS / "check-bottle-head.py")
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)

FORMULA = "Formula/example.rb"


class CheckBottleHeadTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        origin = Path(temp.name) / "origin"
        origin.mkdir()
        self.repo = origin
        self.git("init", "-qb", "main")
        self.git("config", "user.name", "CI Test")
        self.git("config", "user.email", "ci@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.git("commit", "--allow-empty", "-qm", "base")
        base = self.git("rev-parse", "HEAD")
        self.git("switch", "-qc", "formula")
        path = origin / FORMULA
        path.parent.mkdir()
        path.write_text("class Example < Formula\nend\n")
        self.git("add", FORMULA)
        self.git("commit", "-qm", "reviewed source")
        source = self.git("rev-parse", "HEAD")
        path.write_text("class Example < Formula\n  bottle do\n  end\nend\n")
        self.git("commit", "-qam", "prepare bottles")
        head = self.git("rev-parse", "HEAD")
        tree = self.git("rev-parse", "HEAD^{tree}")
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "synthetic merge", "formula")
        self.merge = self.git("rev-parse", "HEAD")
        shallow = Path(temp.name) / "shallow"
        self.git("clone", "-q", "--depth", "2", origin.as_uri(), str(shallow))
        self.repo = shallow

        repo = {"full_name": REPO, "id": 88}
        self.event = {"repository": repo, "number": 42, "pull_request": {
            "number": 42, "state": "open", "draft": False,
            "base": {"ref": "main", "sha": base, "repo": dict(repo)},
            "head": {"ref": "formula", "sha": head, "repo": dict(repo)},
        }}
        self.record = {"pr": 42, "base": base, "source": source, "tree": tree, "path": FORMULA, "tag": "example-1",
                       "assets": {"example-1.arm64_tahoe.bottle.tar.gz": "a" * 64},
                       "run": 10, "attempt": 2, "artifact": 99}
        self.commit = {"sha": head, "author": {"id": APP_IDENTITY}, "parents": [{"sha": source}], "commit": {
            "tree": {"sha": tree}, "verification": {"verified": True, "reason": "valid"},
        }}
        self.fetch = Mock(return_value=self.commit)
        evidence = patch.object(checker, "verify_preparation_evidence", return_value=True)
        self.evidence = evidence.start()
        self.addCleanup(evidence.stop)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def verify(self, message=None):
        self.commit["commit"]["message"] = message if message is not None else (
            f"Add bottle metadata\n\n{commit_body(self.record, 55)}"
        )
        with chdir(self.repo):
            return checker.prepared_head(self.event, self.merge, fetch_commit=self.fetch)

    def test_signed_handoff_matches_exact_synthetic_merge_in_shallow_checkout(self):
        self.assertTrue(self.verify())
        self.fetch.assert_called_once_with(self.event["pull_request"]["head"]["sha"])
        self.evidence.assert_called_once_with(self.record, 55)

    def test_signed_head_without_trusted_preparation_evidence_cannot_skip_native_ci(self):
        self.evidence.side_effect = ValueError("No matching evidence")
        with self.assertRaisesRegex(ValueError, "No matching evidence"):
            self.verify()

    def test_app_source_edit_without_handoff_uses_normal_builds(self):
        self.assertFalse(self.verify("Update the formula dependencies"))

    def test_fork_uses_normal_builds_without_fetching_commit(self):
        self.event["pull_request"]["head"]["repo"] = {"full_name": "other/homebrew-tap", "id": 89}
        self.assertFalse(self.verify())
        self.fetch.assert_not_called()

    def test_handoff_copied_into_user_commit_uses_normal_builds(self):
        self.commit["author"]["id"] = 123
        self.commit["commit"]["author"] = {"id": APP_IDENTITY}
        self.assertFalse(self.verify())

    def test_unverified_or_nonvalid_app_commit_uses_normal_builds(self):
        for verified, reason in ((False, "valid"), (True, "unsigned"), (1, "valid")):
            with self.subTest(verified=verified, reason=reason):
                self.commit["commit"]["verification"] = {"verified": verified, "reason": reason}
                self.assertFalse(self.verify())

    def test_invalid_signed_handoff_does_not_fall_back_to_normal_builds(self):
        with self.assertRaises(ValueError):
            self.verify("Add bottle metadata\n\nHomebrew bottle metadata v1\n\n{}")

    def test_commit_api_must_return_requested_head(self):
        self.commit["sha"] = "1" * 40
        with self.assertRaisesRegex(ValueError, "did not return the event head"):
            self.verify()

    def test_stale_base_is_rejected(self):
        self.event["pull_request"]["base"]["sha"] = "1" * 40
        with self.assertRaisesRegex(ValueError, "tested base changed"):
            self.verify()

    def test_prepared_head_for_a_different_pr_is_rejected(self):
        self.record["pr"] += 1
        with self.assertRaisesRegex(ValueError, "different PR"):
            self.verify()

    def test_prepared_head_must_have_one_parent_matching_source(self):
        self.commit["parents"].append({"sha": "1" * 40})
        with self.assertRaisesRegex(ValueError, "signed source parent"):
            self.verify()

    def test_prepared_head_tree_must_match_signed_tree(self):
        self.commit["commit"]["tree"]["sha"] = "1" * 40
        with self.assertRaisesRegex(ValueError, "signed source parent and tree"):
            self.verify()

    def test_merge_tree_must_match_even_when_app_commit_matches_record(self):
        self.record["tree"] = self.commit["commit"]["tree"]["sha"] = "1" * 40
        with self.assertRaisesRegex(ValueError, "tested merge does not match"):
            self.verify()

    def test_merge_first_parent_must_match_even_when_event_base_matches_record(self):
        self.record["base"] = self.event["pull_request"]["base"]["sha"] = "1" * 40
        with self.assertRaisesRegex(ValueError, "tested merge does not match"):
            self.verify()

    def test_tested_snapshot_must_change_the_signed_formula(self):
        self.record.update(path="Formula/other.rb", tag="other-1",
                           assets={"other-1.arm64_tahoe.bottle.tar.gz": "a" * 64})
        with self.assertRaisesRegex(ValueError, "exactly the signed formula"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
