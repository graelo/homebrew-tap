import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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
