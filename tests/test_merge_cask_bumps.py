import runpy
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "merge-cask-bumps.py"
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    MERGE = SimpleNamespace(**runpy.run_path(SCRIPT))

BASE, HEAD, SQUASH, TREE = (letter * 40 for letter in "abcd")
BRANCH = "livecheck/casks-47774005725-1"
BOT = {"id": MERGE.APP_ID, "login": MERGE.APP_LOGIN, "type": "Bot"}
OLD, NEW = b"1" * 64, b"2" * 64
RAW_EDIT = b":100644 100644 " + b"a" * 40 + b" " + b"b" * 40 + b" M\0"


def recipe(version=b"1.2.1", digest=OLD, *, multi=False):
    checksum = b'  sha256 "' + digest + b'"\n'
    if multi:
        checksum = b'  sha256 arm:   "' + digest + b'",\n         intel: "' + OLD + b'"\n'
    return b'cask "example" do\n  version "' + version + b'"\n' + checksum + b'  url "https://example.com/#{version}"\nend\n'


def pr(**updates):
    repo = {"full_name": MERGE.REPO}
    return {"number": 300, "state": "open", "draft": False, "user": BOT, "mergeable_state": "clean",
            "base": {"ref": "main", "sha": BASE, "repo": repo},
            "head": {"ref": BRANCH, "sha": HEAD, "repo": repo}} | updates


class CaskDiffTest(unittest.TestCase):
    def test_numeric_version_bumps_support_current_checksum_forms(self):
        for multi in (False, True):
            with self.subTest(multi=multi):
                MERGE.validate_bump("Casks/example.rb", "example", recipe(b"1.2.9", multi=multi),
                                    recipe(b"1.2.10", NEW, multi=multi))

    def test_only_safe_upward_version_and_checksum_edits(self):
        for change in (
            recipe(b"1.2.0", NEW),
            recipe(b"1.2.1.0", NEW),
            recipe(b"1.2.2"),
            recipe(b"1.3.0-beta", NEW),
            recipe(b"1.3.0", NEW).replace(b"https:", b"http:"),
            recipe(b"1.3.0", NEW).replace(b"end\n", b"  system_command 'something'\nend\n"),
            recipe(b"1.3.0", NEW, multi=True),
            recipe(b"1.3.0", NEW).replace(b'cask "example"', b'cask "other"'),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                MERGE.validate_bump("Casks/example.rb", "example", recipe(), change)

    def test_raw_git_diff_allows_a_cask_batch(self):
        raw = RAW_EDIT + b"Casks/example.rb\0" + RAW_EDIT + b"Casks/another.rb\0"
        self.assertEqual(MERGE.changed_casks(raw), {"Casks/example.rb": "example", "Casks/another.rb": "another"})

    def test_rejects_mixed_paths_symlinks_modes_adds_and_deletes(self):
        good = RAW_EDIT + b"Casks/example.rb\0"
        for raw in (
            good + RAW_EDIT + b"Formula/other.rb\0",
            good + RAW_EDIT + b".github/workflows/tests.yml\0",
            good + RAW_EDIT + b"Casks/sub/example.rb\0",
            good + good,
            good.replace(b"100644 100644", b"100644 120000"),
            good.replace(b"100644 100644", b"100644 100755"),
            good.replace(b" M\0", b" A\0"),
            good.replace(b" M\0", b" D\0"),
            b"",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                MERGE.changed_casks(raw)


class MergeGateTest(unittest.TestCase):
    def test_only_the_default_branch_workflow_can_write(self):
        env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_run", "GITHUB_REPOSITORY": MERGE.REPO,
               "GITHUB_REF": "refs/heads/main", "GITHUB_WORKFLOW_REF": MERGE.WORKFLOW_REF, "GH_TOKEN": "unused-token"}
        MERGE.require_context(env)
        for key in env:
            with self.subTest(key=key), self.assertRaises(ValueError):
                MERGE.require_context(env | {key: ""})

    def test_requires_pr_association_and_bot_trigger_on_a_cask_branch(self):
        repo = {"full_name": MERGE.REPO}
        run = {"id": 71, "run_attempt": 3, "repository": repo, "head_repository": repo, "head_branch": BRANCH,
               "actor": BOT, "pull_requests": [{"number": 300}]}
        self.assertEqual(MERGE.require_run_source(run, run_id=71, attempt=3), 300)
        for changes in ({"pull_requests": []}, {"pull_requests": [{"number": 300}, {"number": 301}]},
                        {"actor": BOT | {"id": 9}}, {"head_branch": "livecheck/formula-1.0"},
                        {"head_repository": {"full_name": "other/homebrew-tap"}}, {"run_attempt": 4}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                MERGE.require_run_source(run | changes, run_id=71, attempt=3)

    def test_refuses_stale_or_ineligible_pr(self):
        MERGE.require_pr(pr(), 300, BRANCH, HEAD, base=BASE)
        for changes in ({"draft": True}, {"state": "closed"}, {"user": BOT | {"type": "User"}},
                        {"mergeable_state": "blocked"}, {"base": pr()["base"] | {"sha": SQUASH}},
                        {"head": pr()["head"] | {"sha": SQUASH}}, {"head": pr()["head"] | {"ref": "main"}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                MERGE.require_pr(pr(**changes), 300, BRANCH, HEAD, base=BASE)

    def test_only_mac_cask_ci_can_pass(self):
        jobs = [
            {"name": "test-bot (macos-latest)", "conclusion": "success"},
            {"name": "workflow-syntax", "conclusion": "success"},
            {"name": "detect-runner-os", "conclusion": "success"},
            {"name": "Bottle CI", "conclusion": "success"},
            {"name": "stage-bottles", "conclusion": "skipped"},
        ]
        MERGE.validate_jobs({"jobs": jobs, "total_count": len(jobs)})
        for altered in (
            jobs + [{"name": "test-bot (ubuntu-latest)", "conclusion": "success"}],
            [job for job in jobs if job["name"] != "workflow-syntax"],
            [job | {"conclusion": "failure"} if job["name"] == "workflow-syntax" else job for job in jobs],
            [job | {"conclusion": "success"} if job["name"] == "stage-bottles" else job for job in jobs],
            [job | {"conclusion": "failure"} if job["name"] == "Bottle CI" else job for job in jobs],
        ):
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                MERGE.validate_jobs({"jobs": altered, "total_count": len(altered)})

    def test_checks_reported_squash_has_exact_parent_and_tree(self):
        merged = pr(merged=True, merge_commit_sha=SQUASH)
        commit = {"sha": SQUASH, "parents": [{"sha": BASE}], "tree": {"sha": TREE}}
        MERGE.verify_merge(merged, HEAD, SQUASH, commit, base=BASE, tree=TREE)
        for changes in ({"sha": HEAD}, {"parents": [{"sha": HEAD}]}, {"tree": {"sha": HEAD}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                MERGE.verify_merge(merged, HEAD, SQUASH, commit | changes, base=BASE, tree=TREE)


if __name__ == "__main__":
    unittest.main()
