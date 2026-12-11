import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "publish-bottles.py"
with patch.object(sys, "path", [str(SCRIPT.parent), *sys.path]):
    PUBLISH = SimpleNamespace(**runpy.run_path(SCRIPT))

BASE = "a" * 40
HEAD = "b" * 40
TREE = "c" * 40
ARGS = SimpleNamespace(pr=13, run=14, attempt=1, artifact=15, head_sha=HEAD)
ASSETS = {"example-1.0.arm64_tahoe.bottle.tar.gz": "1" * 64}
CHECKED = PUBLISH.preflight.Verified("example-1.0", BASE, TREE, Path("unused.zip"), f"sha256:{'5' * 64}", ASSETS, set())


class DiagnosticTest(unittest.TestCase):
    def test_http_status_and_endpoint_survive_the_error_path(self):
        # Captured from a real read-only `gh api` request for a nonexistent tag.
        stderr = b"gh: Not Found (HTTP 404)\n"
        body = b'{"message":"Not Found","documentation_url":"https://docs.github.com/rest/git/refs#get-a-reference","status":"404"}'
        result = PUBLISH.preflight.github_failure("GET", "repos/graelo/homebrew-tap/git/ref/tags/missing", 1, stderr, body)
        self.assertIn("GET repos/graelo/homebrew-tap/git/ref/tags/missing: HTTP 404: Not Found", result)
        self.assertIn("https://docs.github.com/rest/git/refs#get-a-reference", result)

    def test_validation_details_are_not_discarded(self):
        body = json.dumps({"message": "Validation Failed", "status": "422", "errors": [{"field": "target_commitish"}]}).encode()
        result = PUBLISH.preflight.github_failure("PATCH", "repos/example/releases/17", 1, b"", body)
        self.assertIn("PATCH repos/example/releases/17: HTTP 422", result)
        self.assertIn("target_commitish", result)

    def test_transport_failure_does_not_invent_http_status_or_log_the_token(self):
        token = "ghs_example_token"
        stderr = f"read tcp: connection reset\n::error::{token}\x00\n".encode()
        with patch.dict("os.environ", {"GH_TOKEN": token}):
            result = PUBLISH.preflight.github_failure("PUT", "repos/example/pulls/13/merge", 1, stderr, None)
        self.assertIn("gh exit 1 (no HTTP status reported)", result)
        self.assertIn("connection reset", result)
        self.assertIn("[redacted]", result)
        self.assertNotIn(token, result)
        self.assertNotIn("\n", result)
        self.assertNotIn("\x00", result)


class PublicationInvariantTest(unittest.TestCase):
    def test_receipt_binds_the_exact_inputs(self):
        receipt = PUBLISH.receipt(ARGS, CHECKED)
        cached = json.loads(receipt.splitlines()[-2])
        self.assertEqual(cached["assets"], ASSETS)
        self.assertEqual(cached["head_sha"], HEAD)
        self.assertEqual(cached["tree"], TREE)
        self.assertEqual(cached["bundle_digest"], CHECKED.bundle_digest)
        next_inputs = SimpleNamespace(**(vars(ARGS) | {"artifact": ARGS.artifact + 1}))
        self.assertNotEqual(PUBLISH.receipt(next_inputs, CHECKED), receipt)

    def test_build_and_integration_are_recorded_separately_and_v1_can_recover(self):
        landing = PUBLISH.integration.Integration("d" * 40, "e" * 40)
        body = PUBLISH.receipt(ARGS, CHECKED, landing)
        data = json.loads(body.splitlines()[-2])
        self.assertEqual((data["base_sha"], data["tree"]), (BASE, TREE))
        self.assertEqual(data["integration"], {"base": landing.base, "tree": landing.tree})
        self.assertEqual(PUBLISH.recorded_integration(ARGS, CHECKED, body), landing)
        self.assertEqual(PUBLISH.recorded_integration(ARGS, CHECKED, PUBLISH.receipt(ARGS, CHECKED)),
                         PUBLISH.integration.Integration(BASE, TREE))
        with self.assertRaisesRegex(ValueError, "does not match"):
            PUBLISH.recorded_integration(ARGS, CHECKED, body.replace('"artifact": 15', '"artifact": 16'))

    def landing_fixture(self):
        landing = PUBLISH.integration.Integration("d" * 40, "e" * 40)
        sha = "f" * 40
        repo = {"full_name": PUBLISH.REPO}
        pr = {"state": "open", "draft": False, "labels": [],
              "base": {"ref": "main", "sha": BASE, "repo": repo}, "head": {"sha": HEAD, "repo": repo}}
        args = SimpleNamespace(**(vars(ARGS) | {"scratch": False}))
        gh = Mock()
        gh.live_base.return_value = landing.base
        gh.releases_for.return_value = []
        gh.tag_commit.return_value = None
        gh.pr.side_effect = [pr, pr, pr | {"state": "closed", "merged": True, "merge_commit_sha": sha}]
        gh.draft.return_value = {"id": 17, "draft": True}
        gh.squash.return_value = {"sha": sha, "merged": True}
        gh.commit.return_value = {"sha": sha, "parents": [{"sha": landing.base}], "tree": {"sha": landing.tree}}
        gh.compare_main.return_value = "ahead"
        asset, checksum = next(iter(ASSETS.items()))
        release = self.release() | {"body": PUBLISH.receipt(args, CHECKED, landing)}
        complete = release | {"assets": [{"name": asset, "digest": f"sha256:{checksum}", "state": "uploaded"}]}
        gh.release.side_effect = [release, complete, complete, complete | {"draft": False}]
        return gh, args, landing, sha

    def test_unrelated_pr_base_metadata_cannot_override_the_landing_tree(self):
        gh, args, landing, sha = self.landing_fixture()
        gh.tag_commit.side_effect = [None, None, None, sha]
        self.assertEqual(PUBLISH.complete_publication(gh, args, CHECKED, recovering=False, candidate=landing), (17, sha))
        gh.squash.assert_called_once_with(ARGS.pr, HEAD)
        gh.publish.assert_called_once_with(17, sha)
        self.assertLess(gh.mock_calls.index(call.verify_attestations(args, CHECKED)),
                        gh.mock_calls.index(call.draft(CHECKED.tag, PUBLISH.receipt(args, CHECKED, landing))))

    def test_missing_attestation_stops_before_creating_a_draft_or_squashing(self):
        gh, args, landing, _ = self.landing_fixture()
        gh.verify_attestations.side_effect = ValueError("Missing attestation")
        with self.assertRaisesRegex(ValueError, "Missing attestation"):
            PUBLISH.complete_publication(gh, args, CHECKED, recovering=False, candidate=landing)
        gh.draft.assert_not_called()
        gh.upload.assert_not_called()
        gh.squash.assert_not_called()
        gh.publish.assert_not_called()

    def recovery_fixture(self, *, draft):
        gh, args, landing, sha = self.landing_fixture()
        gh.pr.return_value = list(gh.pr.side_effect)[-1]
        gh.pr.side_effect = None
        asset, checksum = next(iter(ASSETS.items()))
        gh.release.return_value = self.release() | {"draft": draft, "body": PUBLISH.receipt(args, CHECKED, landing),
                                                     "assets": [{"name": asset, "digest": f"sha256:{checksum}",
                                                                 "state": "uploaded"}]}
        gh.release.side_effect = None
        gh.releases_for.return_value = [gh.release.return_value]
        gh.tag_commit.return_value = None if draft else sha
        return gh, args, landing, sha

    def test_draft_recovery_requires_attestations_before_making_it_public(self):
        gh, args, landing, _ = self.recovery_fixture(draft=True)
        gh.verify_attestations.side_effect = ValueError("Missing recovery attestation")
        with (patch.object(PUBLISH.integration, "candidate", return_value=landing),
              self.assertRaisesRegex(ValueError, "Missing recovery attestation")):
            PUBLISH.complete_publication(gh, args, CHECKED, recovering=True)
        gh.squash.assert_not_called()
        gh.publish.assert_not_called()

    def test_prepared_job_passes_the_same_predicate_type_to_signing_and_verification(self):
        gh, args, candidate, _ = self.landing_fixture()
        with tempfile.TemporaryDirectory() as temp:
            outputs = Path(temp) / "outputs"
            env = {"RUNNER_TEMP": temp, "GITHUB_OUTPUT": str(outputs), "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1",
                   "TAP_INTEGRATION_BASE": candidate.base, "TAP_INTEGRATION_TREE": candidate.tree}
            with (patch.dict("os.environ", env), patch.object(PUBLISH.integration, "candidate", return_value=candidate),
                  patch.object(PUBLISH.attestations, "prepare") as prepare):
                PUBLISH.prepare_attestations(gh, args, CHECKED, recovering=False)
            prepare.assert_called_once_with(args, CHECKED, Path(temp) / "tap-bottle-attestation", run_id="42", attempt="1")
            self.assertEqual(outputs.read_text().splitlines(), ["prepared=true", f"predicate_type={PUBLISH.attestations.PREDICATE_TYPE}"])

    def test_recovering_an_existing_public_release_does_not_backfill_attestations(self):
        gh, args, landing, sha = self.recovery_fixture(draft=False)
        with (patch.object(PUBLISH.integration, "candidate", return_value=landing),
              patch.object(PUBLISH.attestations, "prepare") as prepare,
              tempfile.TemporaryDirectory() as temp):
            outputs = Path(temp) / "outputs"
            with patch.dict("os.environ", {"GITHUB_OUTPUT": str(outputs)}):
                PUBLISH.prepare_attestations(gh, args, CHECKED, recovering=True)
            self.assertEqual(outputs.read_text(), "prepared=false\n")
            self.assertEqual(PUBLISH.complete_publication(gh, args, CHECKED, recovering=True), (17, sha))
        prepare.assert_not_called()
        gh.verify_attestations.assert_not_called()
        gh.publish.assert_not_called()

    def test_base_race_after_the_premerge_check_keeps_the_release_private(self):
        gh, args, landing, sha = self.landing_fixture()
        gh.commit.return_value["parents"] = [{"sha": "0" * 40}]
        with self.assertRaisesRegex(ValueError, "Do not publish"):
            PUBLISH.complete_publication(gh, args, CHECKED, recovering=False, candidate=landing)
        gh.squash.assert_called_once()
        gh.publish.assert_not_called()

    def test_base_moves_during_upload_do_not_squash(self):
        gh, args, landing, _ = self.landing_fixture()
        gh.live_base.side_effect = [landing.base, "0" * 40]
        with self.assertRaisesRegex(ValueError, "Main moved after integration"):
            PUBLISH.complete_publication(gh, args, CHECKED, recovering=False, candidate=landing)
        gh.squash.assert_not_called()
        gh.publish.assert_not_called()

    def release(self):
        return {"id": 17, "tag_name": CHECKED.tag, "draft": True, "body": PUBLISH.receipt(ARGS, CHECKED), "assets": []}

    def test_missing_asset_digest_names_the_api_and_expected_value(self):
        release = self.release()
        filename = next(iter(ASSETS))
        release["assets"] = [{"name": filename, "state": "uploaded"}]
        with self.assertRaisesRegex(ValueError, r"GET releases/17: asset .*expected .*digest=sha256:.*got .*digest=None"):
            PUBLISH.check_release(release, 17, CHECKED, release["body"], complete=True)

    def test_draft_flag_must_be_boolean(self):
        release = self.release()
        release["draft"] = "false"
        with self.assertRaisesRegex(ValueError, "GET releases/17: expected .*boolean draft"):
            PUBLISH.check_release(release, 17, CHECKED, release["body"], complete=False)

    def test_writer_is_blocked_locally_and_while_legacy_publisher_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, "dedicated main-branch publish workflow"):
                PUBLISH.require_write_context({}, root)
            env = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": PUBLISH.REPO,
                   "GITHUB_REF": "refs/heads/main", "GH_TOKEN": "unused-token",
                   "GITHUB_WORKFLOW_REF": f"{PUBLISH.REPO}/.github/workflows/publish-bottles.yml@refs/heads/main"}
            (root / ".github/workflows").mkdir(parents=True)
            (root / ".github/workflows/publish.yml").touch()
            with self.assertRaisesRegex(ValueError, "Retire the legacy publishers"):
                PUBLISH.require_write_context(env, root)


if __name__ == "__main__":
    unittest.main()
