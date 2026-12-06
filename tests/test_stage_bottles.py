import hashlib
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stage-bottles.py"
STAGE = SimpleNamespace(**runpy.run_path(SCRIPT))
ARM = "ubuntu-26.04-arm"
MERGE = "a" * 40
FORMULA = "Formula/example.rb"
SOURCE = 'class Example < Formula\n  url "https://example.invalid/src-1.0.tar.gz"\n\n  depends_on :macos\nend\n'


class StageBottlesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tap = Path(temp.name) / "tap"
        formula = self.tap / FORMULA
        formula.parent.mkdir(parents=True)
        formula.write_text(SOURCE, encoding="utf-8")
        self.artifacts = Path(temp.name) / "input"
        self.plan = {"merge": MERGE, "formulae": {FORMULA: True}}

    def upload(self, runner=STAGE.MACOS, platform="arm64_tahoe", *, name="example", version="1.0",
               rebuild=0, merge=MERGE, attempt=1):
        directory = self.artifacts / f"bottles-{attempt}-{runner}"
        directory.mkdir(parents=True, exist_ok=True)
        release = f"{name}-{version}"
        local_stem = f"{name}--{version}.{platform}.bottle"
        suffix = (f".{rebuild}" if rebuild else "") + ".tar.gz"
        tarball = directory / (local_stem + suffix)
        tarball.write_bytes(b"mock archived bottle " + platform.encode())
        checksum = hashlib.sha256(tarball.read_bytes()).hexdigest()
        remote = f"https://github.com/{STAGE.REPO}"
        formula_path = f"Formula/{name}.rb"
        metadata = {f"{STAGE.TAP}/{name}": {
            "formula": {"name": name, "pkg_version": version, "tap_git_revision": merge,
                        "tap_git_path": formula_path, "path": f"Library/Taps/{STAGE.REPO}/{formula_path}",
                        "tap_git_remote": remote},
            "bottle": {"root_url": f"{remote}/releases/download/{release}", "rebuild": rebuild,
                       "tags": {platform: {"local_filename": tarball.name, "sha256": checksum,
                                           "filename": quote(f"{release}.{platform}.bottle{suffix}", safe="")}}},
        }}
        path = directory / (local_stem + ".json")
        path.write_text(json.dumps(metadata), encoding="utf-8")
        return tarball, path

    def collect(self, attempt=1):
        return STAGE.collect_bottles(self.tap, self.artifacts, self.plan, ARM, attempt)

    def test_scopes_bottles_to_the_changed_formulae(self):
        self.upload(name="dependency")
        _, expected_json = self.upload()
        specs, assets, inputs = self.collect()
        self.assertEqual(inputs, [expected_json])
        self.assertEqual(set(specs), {FORMULA})
        self.assertEqual(set(assets), {"example-1.0.arm64_tahoe.bottle.tar.gz"})

    def test_rebuild_marker_only_appears_in_tarball_name(self):
        self.upload(version="1.0_2", rebuild=3)
        specs, assets, inputs = self.collect()
        self.assertEqual(specs[FORMULA]["release_tag"], "example-1.0_2")
        self.assertEqual(inputs[0].name, "example--1.0_2.arm64_tahoe.bottle.json")
        self.assertEqual(set(assets), {"example-1.0_2.arm64_tahoe.bottle.3.tar.gz"})

    def test_mixed_formulae_need_their_own_platform_sets(self):
        path = "Formula/portable.rb"
        self.plan["formulae"][path] = False
        (self.tap / path).write_text(SOURCE, encoding="utf-8")
        self.upload()
        self.upload(name="portable")
        self.upload(ARM, "arm64_linux", name="portable")
        self.upload(STAGE.LINUX, "x86_64_linux", name="portable")
        _, assets, _ = self.collect()
        self.assertEqual(len(assets), 4)

    def test_no_formula_changes_need_no_archives(self):
        self.plan["formulae"] = {}
        self.assertEqual(self.collect(), ({}, {}, []))

    def test_stale_merge_is_rejected(self):
        self.upload(merge="b" * 40)
        with self.assertRaisesRegex(ValueError, "not for .* tested merge"):
            self.collect()

    def test_missing_platform_is_rejected_even_when_archive_exists(self):
        self.plan["formulae"][FORMULA] = False
        self.upload()
        self.upload(STAGE.LINUX, "x86_64_linux")
        self.upload(ARM, "arm64_linux", name="dependency")
        with self.assertRaisesRegex(ValueError, f"Missing bottles: graelo/tap/example/{ARM}"):
            self.collect()

    def test_wrong_platform_is_rejected(self):
        self.plan["formulae"][FORMULA] = False
        self.upload()
        self.upload(STAGE.LINUX, "x86_64_linux")
        self.upload(ARM, "x86_64_linux")
        with self.assertRaisesRegex(ValueError, f"Unexpected platform x86_64_linux from {ARM}"):
            self.collect()

    def test_previous_attempt_is_not_a_fallback(self):
        self.upload()
        with self.assertRaisesRegex(ValueError, "Missing artifact: bottles-2-macos-latest"):
            self.collect(attempt=2)
        self.upload(attempt=2)
        self.assertEqual(len(self.collect(attempt=2)[1]), 1)

    def test_tampered_tarball_is_rejected(self):
        tarball, _ = self.upload()
        tarball.write_bytes(b"not the recorded bytes")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.collect()

    def test_invalid_filename_is_rejected(self):
        _, path = self.upload()
        payload = json.loads(path.read_bytes())
        payload[f"{STAGE.TAP}/example"]["bottle"]["tags"]["arm64_tahoe"]["filename"] = "elsewhere.tar.gz"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unexpected Homebrew filenames"):
            self.collect()

    def change_formula(self, *, change_source=False, wrong_hash=False, change_mode=False,
                       already_staged=False, missing_block=False, unrelated_edit=False):
        self.upload()
        specs, assets, _ = self.collect()
        STAGE.git(self.tap, "init", "-q")
        STAGE.git(self.tap, "config", "core.fileMode", "true")
        checksum = next(iter(assets.values()))[1]["sha256"]
        if wrong_hash:
            checksum = "1" * 64
        root_url = specs[FORMULA]["root_url"]
        block = (f'  bottle do\n    root_url "{root_url}"\n'
                 f'    sha256 cellar: :any_skip_relocation, arm64_tahoe: "{checksum}"\n  end\n\n')
        new = SOURCE if missing_block else SOURCE.replace("  depends_on", block + "  depends_on")
        path = self.tap / FORMULA
        path.write_text(new if already_staged else SOURCE, encoding="utf-8")
        notes = self.tap / "notes.txt"
        notes.write_text("original\n", encoding="utf-8")
        STAGE.git(self.tap, "add", ".")
        STAGE.git(self.tap, "-c", "user.name=CI Test", "-c", "user.email=ci@example.invalid",
                  "-c", "commit.gpgsign=false", "commit", "-qm", "base")
        if change_source:
            new = new.replace("example.invalid", "different.invalid")
        path.write_text(new, encoding="utf-8")
        if change_mode:
            path.chmod(0o755)
        if unrelated_edit:
            notes.write_text("unrelated edit\n", encoding="utf-8")
        return STAGE.verify_patch(self.tap, specs, assets)

    def test_inserting_a_bottle_block_is_allowed(self):
        self.assertEqual(self.change_formula(), {FORMULA})

    def test_unchanged_bottle_block_is_allowed_when_asset_matches(self):
        self.assertEqual(self.change_formula(already_staged=True), set())

    def test_unchanged_bottle_block_with_wrong_hash_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Bottle block checksums don't match"):
            self.change_formula(already_staged=True, wrong_hash=True)

    def test_unchanged_formula_without_a_bottle_block_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Change outside bottle block"):
            self.change_formula(already_staged=True, missing_block=True)

    def test_unrelated_edit_is_rejected_even_with_matching_bottle_block(self):
        with self.assertRaisesRegex(ValueError, "files outside .*: notes.txt"):
            self.change_formula(already_staged=True, unrelated_edit=True)

    def test_change_outside_the_bottle_block_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Change outside bottle block"):
            self.change_formula(change_source=True)

    def test_bottle_block_must_match_tarball_hash(self):
        with self.assertRaisesRegex(ValueError, "Bottle block checksums don't match"):
            self.change_formula(wrong_hash=True)

    def test_file_mode_change_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unexpected formula file mode"):
            self.change_formula(change_mode=True)


if __name__ == "__main__":
    unittest.main()
