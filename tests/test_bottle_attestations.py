import copy
import hashlib
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
with patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
    import bottle_attestations as attest
    from verify_bottle_publish import Verified

ARGS = SimpleNamespace(pr=307, run=14, attempt=3, artifact=15, head_sha="a" * 40)
TAG = "example-1.0"
PAYLOAD = {
    f"{TAG}.arm64_tahoe.bottle.tar.gz": b"macos tarball",
    f"{TAG}.arm64_linux.bottle.1.tar.gz": b"arm linux tarball",
    f"{TAG}.x86_64_linux.bottle.tar.gz": b"x64 linux tarball",
}
ASSETS = {name: hashlib.sha256(data).hexdigest() for name, data in PAYLOAD.items()}


class AttestationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        bundle = self.directory / "bundle.zip"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("manifest.json", "not an attestation subject")
            for name, data in PAYLOAD.items():
                archive.writestr(f"assets/{name}", data)
        self.checked = Verified(TAG, "b" * 40, "c" * 40, bundle, "sha256:" + "6" * 64, ASSETS, set(),
                                "Formula/example.rb", "d" * 40, "e" * 40, "f" * 40)
        self.subjects = attest.subjects_for(self.checked)
        self.definition = attest.build_definition(ARGS, self.checked)

    def verified_result(self):
        return copy.deepcopy({"verificationResult": {"statement": {
            "predicateType": attest.PREDICATE_TYPE,
            "subject": self.subjects,
            "predicate": {"buildDefinition": self.definition, "runDetails": {
                "builder": {"id": attest.BUILDER_ID},
                "metadata": {"invocationId": f"{attest.REMOTE}/actions/runs/99/attempts/2"},
            }},
        }}})

    def test_prepares_exact_release_names_and_separates_signing_from_build(self):
        target = self.directory / "attest"
        attest.prepare(ARGS, self.checked, target, run_id="99", attempt="2")
        self.assertEqual((target / "subjects.sha256").read_text().splitlines(),
                         [f"{digest}  {name}" for name, digest in sorted(ASSETS.items())])
        predicate = json.loads((target / "predicate.json").read_bytes())
        self.assertEqual(predicate["runDetails"]["metadata"]["invocationId"],
                         f"{attest.REMOTE}/actions/runs/99/attempts/2")
        build = predicate["buildDefinition"]
        self.assertEqual(build, self.definition)
        self.assertNotIn("buildType", build)
        self.assertEqual(build["externalParameters"]["buildRun"], f"{attest.REMOTE}/actions/runs/14/attempts/3")
        self.assertEqual(build["externalParameters"]["artifactId"], 15)
        self.assertEqual(build["internalParameters"], {"buildBase": "b" * 40, "buildHead": "d" * 40,
                                                      "buildTree": "f" * 40, "stagedTree": "c" * 40})
        self.assertEqual(build["resolvedDependencies"][0]["digest"], {"gitCommit": "e" * 40})
        self.assertEqual(build["resolvedDependencies"][1]["digest"], {"sha256": "6" * 64})

    def test_rejects_missing_extra_and_renamed_subjects_even_when_digest_matches(self):
        for change in (lambda subjects: subjects.pop(), lambda subjects: subjects.append(subjects[0]),
                       lambda subjects: subjects[0].update(name="other-name.bottle.tar.gz"),
                       lambda subjects: subjects[0]["digest"].update(sha256="0" * 64)):
            result = self.verified_result()
            change(result["verificationResult"]["statement"]["subject"])
            self.assertFalse(attest.matches_statement(result, self.subjects, self.definition))

    def test_rejects_a_different_predicate_or_original_build(self):
        result = self.verified_result()
        self.assertTrue(attest.matches_statement(result, self.subjects, self.definition))
        for key, value in (("buildRun", "https://github.com/graelo/homebrew-tap/actions/runs/14/attempts/1"),
                           ("artifactId", 97), ("stagedHead", "e" * 40)):
            result = self.verified_result()
            result["verificationResult"]["statement"]["predicate"]["buildDefinition"]["externalParameters"][key] = value
            self.assertFalse(attest.matches_statement(result, self.subjects, self.definition))
        for wrong_type in ("https://slsa.dev/provenance/v1", "https://example.invalid/attestation"):
            with self.subTest(wrong_type=wrong_type):
                result = self.verified_result()
                result["verificationResult"]["statement"]["predicateType"] = wrong_type
                self.assertFalse(attest.matches_statement(result, self.subjects, self.definition))

    def test_public_predicate_uri_is_fragment_free_and_matches_verification_docs(self):
        docs = SCRIPTS.parent / "docs"
        self.assertEqual(attest.PREDICATE_TYPE, f"{attest.REMOTE}/blob/main/docs/bottle-provenance-v1.md")
        self.assertIn(f"--predicate-type '{attest.PREDICATE_TYPE}'", (docs / "bottle-attestations.md").read_text())
        self.assertTrue((docs / "bottle-provenance-v1.md").is_file())

    def test_asset_verification_requires_exact_github_signer_and_ref(self):
        name = next(iter(ASSETS))
        path = self.directory / name
        valid = SimpleNamespace(returncode=0, stdout=json.dumps([self.verified_result()]).encode(), stderr=b"")
        with patch.object(attest.subprocess, "run", return_value=valid) as run:
            attest.verify_asset(path, self.subjects, self.definition)
        args = run.call_args.args[0]
        self.assertEqual(args[:4], ["gh", "attestation", "verify", str(path)])
        for flag, value in (("--repo", attest.REPO), ("--signer-workflow", attest.SIGNER_WORKFLOW),
                            ("--source-ref", "refs/heads/main"), ("--predicate-type", attest.PREDICATE_TYPE)):
            self.assertEqual(args[args.index(flag) + 1], value)
        self.assertIn("--deny-self-hosted-runners", args)

    def test_cannot_use_unverified_statement_from_a_failed_cli_call(self):
        name = next(iter(ASSETS))
        failure = SimpleNamespace(returncode=1, stdout=json.dumps([self.verified_result()]).encode(),
                                  stderr=b"certificate identity mismatch")
        with (patch.object(attest.subprocess, "run", return_value=failure), patch.object(attest.time, "sleep"),
              self.assertRaisesRegex(ValueError, "certificate identity mismatch")):
            attest.verify_asset(self.directory / name, self.subjects, self.definition)

    def test_requires_an_attestation_for_each_bottle_and_never_uses_the_zip_as_a_subject(self):
        def inspect(path, subjects, definition):
            self.assertEqual(path.read_bytes(), PAYLOAD[path.name])
            self.assertEqual(subjects, self.subjects)
            self.assertEqual(definition, self.definition)
        with patch.object(attest, "verify_asset", side_effect=inspect) as verify:
            attest.require_all(ARGS, self.checked)
        self.assertEqual([call.args[0].name for call in verify.call_args_list], sorted(ASSETS))

    def test_changed_bundle_bytes_cannot_be_verified(self):
        name = min(ASSETS)
        with zipfile.ZipFile(self.checked.bundle, "w") as archive:
            archive.writestr(f"assets/{name}", b"changed")
        with (patch.object(attest, "verify_asset") as verify,
              self.assertRaisesRegex(ValueError, "bundle changed before attestation check")):
            attest.require_all(ARGS, self.checked)
        verify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
