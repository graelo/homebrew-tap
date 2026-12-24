import json
import subprocess
import tempfile
import unittest
from pathlib import Path

DETECTOR = Path(__file__).resolve().parents[1] / "scripts" / "detect-runner-os.rb"
MACOS = "class Example < Formula\n  depends_on :macos\nend\n"
PORTABLE = "class Example < Formula\n  depends_on \"rust\" => :build\nend\n"


class DetectRunnerOSTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git("init", "--quiet", "-b", "main")
        self.git("config", "user.name", "CI Test")
        self.git("config", "user.email", "ci@example.invalid")
        self.git("config", "commit.gpgsign", "false")
        self.file("Formula/macos.rb", MACOS)
        self.file("Formula/portable.rb", PORTABLE)
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("switch", "-qc", "topic")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, text=True).strip()

    def file(self, path, source):
        dest = self.repo / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(source, encoding="utf-8")

    def snapshot(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "PR head")
        head = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "synthetic merge", "topic")
        return head

    def detect(self, head, *flags):
        return subprocess.run(
            ["ruby", str(DETECTOR), head, *flags], check=False, cwd=self.repo, capture_output=True, text=True
        )

    def assert_macos_only(self, expected, head):
        result = self.detect(head)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"macos-only={str(expected).lower()}")

    def outputs(self, head):
        result = self.detect(head, "--github-output")
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split("=", 1) for line in result.stdout.splitlines())

    def assert_runners(self, head, *, formulae=(), casks=False, syntax=()):
        outputs = self.outputs(head)
        self.assertEqual(outputs["has-formulae"], "true" if formulae else "false")
        self.assertEqual(outputs["macos-only"], "false" if "ubuntu-latest" in formulae else "true")
        selected = set(formulae) | set(syntax) | ({"macos-latest"} if casks else set())
        self.assertCountEqual(json.loads(outputs["runners"]), [
            {"os": os, "formulae": os in formulae, "casks": casks and os == "macos-latest"} for os in selected
        ])

    def test_macos_only_formula_with_parentheses(self):
        self.file("Formula/macos.rb", MACOS.replace(" :macos", "(:macos)"))
        self.assert_runners(self.snapshot(), formulae=("macos-latest",))

    def test_mixed_formulae_and_cask(self):
        self.file("Formula/macos.rb", MACOS + "\n# change\n")
        self.file("Formula/portable.rb", PORTABLE + "\n# change\n")
        self.file("Casks/example.rb", 'cask "example" do\nend\n')
        self.assert_runners(self.snapshot(), formulae=("macos-latest", "ubuntu-latest", "ubuntu-26.04-arm"), casks=True)

    def test_cask_only(self):
        self.file("Casks/example.rb", 'cask "example" do\nend\n')
        self.assert_runners(self.snapshot(), casks=True)

    def test_no_package_changes(self):
        self.file("README.md", "A tap\n")
        self.file("scripts/helper.rb", "# unrelated Ruby\n")
        self.assert_runners(self.snapshot())

    def test_cask_deletion_only_checks_macos_syntax(self):
        self.git("switch", "-q", "main")
        self.file("Casks/example.rb", 'cask "example" do\nend\n')
        self.git("add", ".")
        self.git("commit", "-qm", "existing cask")
        self.git("switch", "-qC", "topic")
        self.git("rm", "Casks/example.rb")
        self.assert_runners(self.snapshot(), syntax=("macos-latest",))

    def test_macos_formula_deletion_only_checks_macos_syntax(self):
        self.git("rm", "Formula/macos.rb")
        self.assert_runners(self.snapshot(), syntax=("macos-latest",))

    def test_portable_formula_deletion_only_checks_native_syntax(self):
        self.git("rm", "Formula/portable.rb")
        self.assert_runners(self.snapshot(), syntax=("macos-latest", "ubuntu-latest", "ubuntu-26.04-arm"))

    def test_portable_formula_deletion_does_not_add_linux_bottles(self):
        self.git("rm", "Formula/portable.rb")
        self.file("Formula/macos.rb", MACOS + "\n# change\n")
        head = self.snapshot()
        self.assert_runners(head, formulae=("macos-latest",), syntax=("ubuntu-latest", "ubuntu-26.04-arm"))
        result = self.detect(head, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(set(plan), {"merge", "base", "head", "tree", "formulae"})
        self.assertEqual(plan["formulae"], {"Formula/macos.rb": True})

    def test_formula_rename_uses_destination(self):
        self.git("mv", "Formula/portable.rb", "Formula/renamed.rb")
        self.assert_macos_only(False, self.snapshot())

    def test_added_formula_in_subdirectory_with_unusual_path(self):
        self.file("Formula/p/portable formula\n.rb", PORTABLE)
        self.assert_macos_only(False, self.snapshot())

    def test_ambiguous_macos_mentions_fall_back_to_linux(self):
        base = self.git("rev-parse", "HEAD")
        for statement in (
            "# depends_on :macos",
            'desc "depends_on :macos"',
            "depends_on :macos if OS.mac?",
            "on_macos do\n    depends_on :macos\n  end",
            "def install\n    depends_on :macos\n  end",
            "depends_on :macos => :build",
        ):
            with self.subTest(statement=statement):
                self.git("switch", "-qC", "topic", base)
                self.git("branch", "-f", "main", base)
                self.file("Formula/ambiguous.rb", f"class Example < Formula\n  {statement}\nend\n")
                self.assert_macos_only(False, self.snapshot())

    def test_symlink_is_not_read_as_formula_source(self):
        (self.repo / "Formula/macos.rb").unlink()
        (self.repo / "Formula/macos.rb").symlink_to(MACOS)
        self.assert_macos_only(False, self.snapshot())

    def test_fixed_merge_parents_ignore_moving_base_ref(self):
        self.file("Formula/macos.rb", MACOS + "\n# change\n")
        head = self.snapshot()
        merge = self.git("rev-parse", "HEAD")
        self.file("Formula/portable.rb", PORTABLE + "\n# subsequent change on main\n")
        self.git("commit", "-qam", "main moved")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.git("switch", "--detach", "-q", merge)
        self.assert_macos_only(True, head)

    def test_shallow_checkout_contains_both_merge_parents(self):
        self.file("Formula/macos.rb", MACOS + "\n# change\n")
        head = self.snapshot()
        shallow = self.repo / "shallow"
        self.git("clone", "-q", "--depth", "2", "-b", "main", self.repo.as_uri(), str(shallow))
        self.repo = shallow
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository"), "true")
        self.assert_macos_only(True, head)

    def test_wrong_event_head_fails_without_emitting_a_plan(self):
        self.file("Formula/macos.rb", MACOS + "\n# change\n")
        self.snapshot()
        result = self.detect(self.git("rev-parse", "HEAD^1"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("Expected a PR merge snapshot", result.stderr)

    def test_checkout_without_merge_parents_fails(self):
        result = self.detect(self.git("rev-parse", "HEAD"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
