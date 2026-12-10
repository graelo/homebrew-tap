import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import auto_bottle_publish as auto
    import bottle_integration as integration

TARGET = "Formula/dvoratt.rb"
SIBLING = "Formula/podfeed.rb"
THIRD = "Formula/gh-board.rb"
BRANCH = "bump-dvoratt-1.1"


def recipe(path, version="1.0", sha="a", *, bottle_version=None, dependency="rust"):
    name = Path(path).stem
    url = f"https://github.com/graelo/{name}/archive/refs/tags/v{version}.tar.gz"
    root = f"{integration.REMOTE}/releases/download/{name}-{bottle_version or version}"
    return (f'class Fixture < Formula\n  url "{url}"\n  sha256 "{sha * 64}"\n\n'
            f'  bottle do\n    root_url "{root}"\n    sha256 cellar: :any, arm64_tahoe: "{"e" * 64}"\n  end\n\n'
            f'  depends_on "{dependency}" => :build\nend\n').encode()


class IntegrationTest(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, *args]).decode().strip()

    def write(self, name, contents):
        destination = self.repo / name
        destination.parent.mkdir(exist_ok=True, parents=True)
        destination.write_bytes(contents)
        self.git("add", name)

    def commit(self, message):
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "fixture"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "CI Test")
        self.git("config", "user.email", "ci@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        profiles = {}
        for path in (TARGET, SIBLING, THIRD):
            previous = recipe(path)
            self.write(path, previous)
            normalized = integration.recipe_parts(integration.verify.split_block(previous)[0])[2]
            profiles[path] = hashlib.sha256(normalized).hexdigest()
        self.enterContext(patch.object(integration, "AUDITED_RECIPES", profiles))
        self.base = self.commit("initial main")
        self.git("checkout", "-qb", BRANCH)
        self.write(TARGET, recipe(TARGET, "1.1", "b", bottle_version="1.0"))
        self.source = self.commit("dvoratt 1.1")
        self.write(TARGET, recipe(TARGET, "1.1", "b"))
        self.head = self.commit("ci: stage bottle")
        self.checked = SimpleNamespace(base_sha=self.base, path=TARGET, source_head=self.source,
                                       tree=self.git("rev-parse", "HEAD^{tree}"))
        self.git("checkout", "-q", "main")

    def landing(self, latest, *, head=None, checked=None):
        return integration.candidate(checked or self.checked, head or self.head, latest, remote=self.repo.as_uri())

    def test_exact_base_does_not_require_a_reuse_policy(self):
        with patch.object(integration, "AUDITED_RECIPES", {}):
            self.assertEqual(self.landing(self.base), integration.Integration(self.base, self.checked.tree))

    def test_two_audited_simultaneous_bumps_keep_original_target_and_latest_siblings(self):
        self.write(SIBLING, recipe(SIBLING, "1.1", "b"))
        self.commit("publish podfeed")
        self.write(THIRD, recipe(THIRD, "1.1", "c"))
        latest = self.commit("publish gh-board")
        landing = self.landing(latest)
        self.assertEqual(landing.base, latest)
        self.assertNotEqual(landing.tree, self.checked.tree)
        # Independently build the expected tree in a normal working checkout.
        self.write(TARGET, recipe(TARGET, "1.1", "b"))
        self.assertEqual(self.git("write-tree"), landing.tree)

    def test_dependency_changes_require_a_new_bundle_not_a_different_formula_allowlist(self):
        self.write(SIBLING, recipe(SIBLING, "1.1", "b", dependency="other-tap/tool"))
        with self.assertRaisesRegex(integration.RebuildRequired, "dependency profile"):
            self.landing(self.commit("change shared inputs"))

    def test_shared_or_unrecognized_paths_require_a_rebuild(self):
        for path in (".github/workflows/tests.yml", "Aliases/rust", "Formula/rust.rb"):
            with self.subTest(path=path):
                self.write(path, b"unexpected input change")
                with self.assertRaisesRegex(integration.RebuildRequired, "outside the audited"):
                    self.landing(self.commit("unknown input"))
                self.git("reset", "--hard", self.base)

    def test_existing_tap_alias_prevents_reuse_even_without_an_alias_change(self):
        self.write("Aliases/rust", b"./podfeed.rb")
        base_with_alias = self.commit("shadow the documented input")
        with tempfile.TemporaryDirectory() as temp:
            repo = integration.Snapshot(Path(temp), base_with_alias, remote=self.repo.as_uri())
            with self.assertRaisesRegex(integration.RebuildRequired, "shadow the audited"):
                # Use a descendant to exercise the real compatible-drift path.
                self.write(SIBLING, recipe(SIBLING, "1.1", "b"))
                latest = self.commit("publish unrelated bump")
                repo.git("fetch", "-q", self.repo.as_uri(), latest)
                integration.require_compatible(repo, base_with_alias, latest, TARGET)

    def test_executable_content_in_old_source_bottle_block_prevents_reuse(self):
        self.write(SIBLING, recipe(SIBLING, "1.1", "b"))
        latest = self.commit("publish podfeed")
        self.git("checkout", "-qb", "different-source", self.source)
        contents = recipe(TARGET, "1.1", "b", bottle_version="1.0")
        self.write(TARGET, contents.replace(b"    sha256 cellar:", b'    instance_eval("unexpected Ruby")\n    sha256 cellar:'))
        original = self.commit("changed the build source bottle block")
        checked = SimpleNamespace(**(vars(self.checked) | {"source_head": original}))
        with self.assertRaisesRegex(integration.RebuildRequired, "Unexpected bottle block"):
            self.landing(latest, checked=checked)

    def test_bottle_only_rewrites_and_unrecognized_bottle_urls_require_a_rebuild(self):
        self.write(SIBLING, recipe(SIBLING, "1.1", "b").replace(b"https://github.com/graelo/homebrew-tap", b"https://other.invalid"))
        with self.assertRaisesRegex(integration.RebuildRequired, "Unexpected bottle URL"):
            self.landing(self.commit("unknown bottle URL"))
        self.git("reset", "--hard", self.base)
        self.write(SIBLING, recipe(SIBLING).replace(b"e" * 64, b"f" * 64))
        with self.assertRaisesRegex(integration.RebuildRequired, "not a version"):
            self.landing(self.commit("changed bottle hashes only"))

    def test_target_overlap_is_never_an_automatic_refresh(self):
        self.write(TARGET, recipe(TARGET, "1.2", "c"))
        with self.assertRaisesRegex(ValueError, "resolve that change") as caught:
            self.landing(self.commit("overlapping target change"))
        self.assertNotIsInstance(caught.exception, integration.RebuildRequired)

    def test_rewritten_main_is_not_a_compatible_base(self):
        self.git("checkout", "-q", "--orphan", "rewritten")
        latest = self.commit("new unrelated root")
        with self.assertRaisesRegex(ValueError, "no longer descends") as caught:
            self.landing(latest)
        self.assertNotIsInstance(caught.exception, integration.RebuildRequired)

    def test_staged_pr_cannot_override_the_dependency_profile_or_add_another_path(self):
        self.write(SIBLING, recipe(SIBLING, "1.1", "b"))
        latest = self.commit("publish podfeed")
        self.git("checkout", "-q", BRANCH)
        self.write(TARGET, recipe(TARGET, "1.1", "b", dependency="openssl@3"))
        changed_head = self.commit("changed the staged dependency")
        checked = SimpleNamespace(**(vars(self.checked) | {"tree": self.git("rev-parse", "HEAD^{tree}")}))
        with self.assertRaisesRegex(integration.RebuildRequired, "dependency profile"):
            self.landing(latest, head=changed_head, checked=checked)
        self.git("reset", "--hard", self.head)
        self.write("helper.sh", b"not an authorized formula")
        changed_head = self.commit("changed another path")
        checked.tree = self.git("rev-parse", "HEAD^{tree}")
        with self.assertRaisesRegex(ValueError, "Not a formula-only staged head"):
            self.landing(latest, head=changed_head, checked=checked)

    def test_refresh_with_one_lease_recreates_only_the_source_bump(self):
        self.write("shared.txt", b"changed input")
        latest = self.commit("new main")
        app = dict(zip(("id", "login", "type"), auto.APP, strict=True))
        repo = {"full_name": auto.REPO}
        pr = {"number": 307, "state": "open", "draft": False, "user": app, "changed_files": 1, "labels": [],
              "base": {"ref": "main", "sha": latest, "repo": repo},
              "head": {"ref": BRANCH, "sha": self.source, "repo": repo}}
        self.git("update-ref", f"refs/heads/{BRANCH}", self.source)
        url = self.repo.as_uri()
        snapshot = integration.Snapshot
        with (patch.object(auto, "api", return_value=pr), patch.object(auto.verify, "REMOTE", url),
              patch.object(auto.verify, "tag_commit", return_value=None),
              patch.object(integration, "live_base", return_value=latest),
              patch.object(integration, "Snapshot", side_effect=lambda *args: snapshot(*args, remote=url))):
            auto.refresh_source(307, BRANCH, self.source, self.source, "test-token", latest=latest)
            refreshed = self.git("rev-parse", BRANCH)
            self.assertEqual(self.git("rev-parse", f"{BRANCH}^"), latest)
            self.assertEqual(self.git("diff", "--name-only", latest, refreshed), TARGET)
            self.assertEqual(self.git("show", f"{refreshed}:{TARGET}").encode(), recipe(TARGET, "1.1", "b", bottle_version="1.0").strip())
            self.git("checkout", "-q", BRANCH)
            self.git("commit", "-qm", "maintainer pushed again", "--allow-empty")
            moved = self.git("rev-parse", "HEAD")
            self.git("checkout", "-q", "main")
            # Keep the mock API response stale: the real Git lease must reject it.
            with self.assertRaises(subprocess.CalledProcessError):
                auto.refresh_source(307, BRANCH, self.source, self.source, "test-token", latest=latest)
            self.assertEqual(self.git("rev-parse", BRANCH), moved)


if __name__ == "__main__":
    unittest.main()
