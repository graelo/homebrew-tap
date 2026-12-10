import base64
import runpy
import sys
import unittest
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "auto_bottle_publish.py"
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    AUTO = SimpleNamespace(**runpy.run_path(SCRIPT))

BASE, SOURCE, FINAL, TREE = (letter * 40 for letter in "abcd")
PATH = "Formula/example.rb"
BRANCH = "bump-example-0.2.10"
DIGEST = "sha256:" + "a" * 64
RECEIPT = AUTO.Receipt(302, BASE, SOURCE, 123, 2, 456, DIGEST, TREE)


def recipe(version=b"0.2.9", digest=b"1" * 64, *, download=False):
    suffix = (b"releases/download/v" + version + b"/source.tar.gz") if download else (
        b"archive/refs/tags/v" + version + b".tar.gz")
    return (b'class Example < Formula\n  url "https://github.com/graelo/example/' + suffix + b'"\n'
            b'  sha256 "' + digest + b'"\n\n  depends_on :macos\nend\n')


def replay(*, before=None, after=None, download=False):
    return SimpleNamespace(path=PATH, base_source=before if before is not None else recipe(download=download),
                           source=after if after is not None else recipe(b"0.2.10", b"2" * 64, download=download),
                           source_parents=(BASE,), tag="example-0.2.10")


def pr(**updates):
    repo = {"full_name": AUTO.REPO}
    app = dict(zip(("id", "login", "type"), AUTO.APP, strict=True))
    return {"number": 302, "state": "open", "draft": False, "user": app, "changed_files": 1, "labels": [],
            "base": {"ref": "main", "sha": BASE, "repo": repo},
            "head": {"ref": BRANCH, "sha": FINAL, "repo": repo}} | updates


def commit(**updates):
    return {"sha": FINAL, "tree": {"sha": TREE}, "parents": [{"sha": SOURCE}],
            "message": AUTO.stage_message(RECEIPT) + "\n"} | updates


class SourceEligibilityTest(unittest.TestCase):
    def test_numeric_version_bump_keeps_the_release_source(self):
        AUTO.validate_recipe(replay(), base=BASE, branch=BRANCH)
        AUTO.validate_recipe(replay(download=True), base=BASE, branch="livecheck/example-0.2.10")

    def test_other_recipe_changes_and_non_increasing_versions_are_rejected(self):
        good = recipe(b"0.2.10", b"2" * 64)
        for new in (
            recipe(b"0.2.8", b"2" * 64),
            recipe(b"0.2.9.0", b"2" * 64),
            recipe(b"0.2.10"),
            recipe(b"0.2.10-rc1", b"2" * 64),
            good.replace(b"github.com/graelo", b"github.com/other"),
            good.replace(b"v0.2.10.tar", b"0.2.10.tar"),
            good.replace(b"depends_on :macos", b"depends_on :linux"),
            good.replace(b"end\n", b"  bottle do\n  end\nend\n"),
            recipe(b"0.2.10", b"2" * 64, download=True),
        ):
            with self.subTest(new=new), self.assertRaises(ValueError):
                AUTO.validate_recipe(replay(after=new), base=BASE, branch=BRANCH)

    def test_source_has_one_current_base_and_tag_and_branch_agree(self):
        good = replay()
        for changes in ({"source_parents": (TREE,)}, {"source_parents": (BASE, TREE)},
                        {"tag": "unrelated-0.2.10"}, {"base_source": None}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                AUTO.validate_recipe(SimpleNamespace(**(vars(good) | changes)), base=BASE, branch=BRANCH)
        with self.assertRaises(ValueError):
            AUTO.validate_recipe(good, base=BASE, branch="bump-example-0.2.11")

    def test_stale_foreign_or_unapproved_prs_cant_be_written(self):
        self.assertEqual(AUTO.require_pr(pr(), 302, BRANCH, FINAL, base=BASE), BASE)
        for changes in ({"state": "closed"}, {"draft": True}, {"changed_files": 2}, {"user": pr()["user"] | {"id": 9}},
                        {"head": pr()["head"] | {"sha": SOURCE}}, {"head": pr()["head"] | {"repo": {"full_name": "other/tap"}}},
                        {"base": pr()["base"] | {"sha": TREE}}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                AUTO.require_pr(pr(**changes), 302, BRANCH, FINAL, base=BASE)


class BumpIdentityTest(unittest.TestCase):
    def test_verified_maintainer_can_update_an_app_bump_or_open_their_own(self):
        maintainer = {"id": AUTO.MAINTAINER_ID, "type": "User", "login": "renamed-account"}
        self.assertEqual(AUTO.require_pr(pr(user=maintainer), 302, BRANCH, FINAL), BASE)
        AUTO.require_run_actor({"actor": maintainer, "triggering_actor": {"id": 9}})
        AUTO.require_run_actor({"actor": pr()["user"]})

    def test_login_and_rerun_actor_do_not_authorize_an_underlying_run(self):
        untrusted = {"id": 9, "type": "User", "login": "graelo"}
        maintainer = untrusted | {"id": AUTO.MAINTAINER_ID}
        with self.assertRaisesRegex(ValueError, "not initiated"):
            AUTO.require_run_actor({"actor": untrusted, "triggering_actor": maintainer})
        self.assertFalse(AUTO.authorized(maintainer | {"type": "Bot"}))


class ReceiptTest(unittest.TestCase):
    def test_staging_receipt_pins_original_run_attempt_artifact_and_final_head(self):
        receipt = AUTO.commit_receipt(commit(), pr(), FINAL)
        self.assertEqual(receipt, RECEIPT)
        self.assertEqual(vars(receipt.args(FINAL)), {"pr": 302, "head_sha": FINAL, "run": 123,
                                                     "attempt": 2, "artifact": 456, "scratch": False})
        self.assertIsNone(AUTO.commit_receipt(commit(message="Original App bump\n"), pr(), FINAL))

    def test_stage_receipt_rejects_wrong_parent_tree_or_pr_context(self):
        for changes in ({"parents": [{"sha": BASE}]}, {"tree": {"sha": BASE}}, {"sha": SOURCE},
                        {"message": AUTO.SUBJECT}, {"message": AUTO.stage_message(RECEIPT) + "\nextra"},
                        {"message": AUTO.stage_message(RECEIPT).replace('"pr": 302', '"pr": 302, "pr": 302')}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                AUTO.commit_receipt(commit(**changes), pr(), FINAL)
        with self.assertRaises(ValueError):
            AUTO.commit_receipt(commit(), pr(number=99), FINAL)

    def test_receipt_still_binds_original_build_when_main_moves(self):
        self.assertEqual(AUTO.commit_receipt(commit(), pr(base=pr()["base"] | {"sha": TREE}), FINAL), RECEIPT)

    def test_receipt_rejects_noncanonical_values(self):
        for changes in ({"artifact": 0}, {"attempt": True}, {"run": "123"}, {"tree": "main"}, {"digest": "sha256:wrong"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                AUTO.parse_receipt(asdict(RECEIPT) | changes)

    def test_artifact_selection_is_attempt_specific_and_noop_is_safe(self):
        pages = [{"artifacts": [{"name": "bottle-stage-1", "id": 7}, {"name": "bottles-2-macos-latest", "id": 8}]},
                 {"artifacts": [{"name": "bottle-stage-2", "id": 456}]}]
        self.assertEqual(AUTO.stage_artifact(pages, 123, 2), 456)
        self.assertIsNone(AUTO.stage_artifact(pages, 123, 3))
        with self.assertRaises(ValueError):
            AUTO.stage_artifact(pages + pages[1:], 123, 2)

    def test_graphql_commit_changes_one_recipe_with_source_head_constraint(self):
        contents = base64.b64encode(recipe()).decode()
        request = AUTO.mutation_payload(BRANCH, PATH, contents, RECEIPT)["variables"]["input"]
        self.assertEqual(request["branch"], {"repositoryNameWithOwner": AUTO.REPO, "branchName": BRANCH})
        self.assertEqual(request["expectedHeadOid"], SOURCE)
        self.assertEqual(request["fileChanges"], {"additions": [{"path": PATH, "contents": contents}]})
        message = request["message"]["headline"] + "\n\n" + request["message"]["body"]
        self.assertEqual(AUTO.commit_receipt(commit(message=message), pr(), FINAL), RECEIPT)
        for branch, path in (("main", PATH), ("livecheck/casks-1-2", PATH), (BRANCH, ".github/workflows/tests.yml")):
            with self.subTest(branch=branch, path=path), self.assertRaises(ValueError):
                AUTO.mutation_payload(branch, path, contents, RECEIPT)


if __name__ == "__main__":
    unittest.main()
