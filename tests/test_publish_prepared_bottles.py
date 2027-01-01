import hashlib
import importlib.util
import io
import json
import sys
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bottle_bundle import REPO
import bottle_handoff
from bottle_handoff import APP_IDENTITY, commit_body, draft_body, draft_tag, parse_commit, signed_handoff

spec = importlib.util.spec_from_file_location("publish_prepared_bottles", Path(sys.path[0]) / "publish-prepared-bottles.py")
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)

BASE, SOURCE, TREE, HEAD, LANDED, NEW_TIP = (char * 40 for char in "abcdef")
TAG = "example-1.0"
RECORD = {"pr": 42, "base": BASE, "source": SOURCE, "tree": TREE, "tag": TAG, "path": "Formula/example.rb",
          "assets": {f"{TAG}.arm64_tahoe.bottle.tar.gz": "1" * 64}, "run": 51, "attempt": 2, "artifact": 82}


class PublicationTest(unittest.TestCase):
    def setUp(self):
        repo = {"full_name": REPO}
        self.pr = {"number": 42, "merged_at": "2026-01-01", "merged": True, "merge_commit_sha": LANDED,
                   "base": {"ref": "main", "repo": repo}, "head": {"ref": "update/example", "repo": repo, "sha": HEAD}}
        self.head = {"sha": HEAD, "author": {"id": APP_IDENTITY}, "parents": [{"sha": SOURCE}], "commit": {
            "tree": {"sha": TREE}, "message": f"Add bottles\n\n{commit_body(RECORD, 9)}\n",
            "verification": {"verified": True, "reason": "valid"}}}
        self.squash = {"sha": LANDED, "tree": {"sha": TREE}, "parents": [{"sha": BASE}]}
        self.release = {"id": 9, "draft": True, "tag_name": draft_tag(RECORD), "body": draft_body(RECORD), "assets": [
            {"name": name, "digest": f"sha256:{digest}", "state": "uploaded"}
            for name, digest in RECORD["assets"].items()]}
        self.runs = [{"status": "completed", "conclusion": "success", "head_sha": HEAD, "event": "pull_request"}]
        self.target = None
        self.writes = []
        self.interrupt = False
        self.addCleanup(patch.stopall)
        patch.object(publisher, "api", side_effect=self.api).start()

    def api(self, method, path, payload=None):
        if method != "GET":
            self.writes.append((method, path, payload))
        if (method, path) == ("POST", "git/refs"):
            self.assertIsNone(self.target)
            self.assertEqual(payload, {"ref": f"refs/tags/{TAG}", "sha": LANDED})
            self.target = LANDED
            return {}
        if (method, path) == ("PATCH", "releases/9"):
            self.assertEqual(self.target, LANDED)
            if self.interrupt:
                raise ValueError("simulated interruption")
            self.release.update(payload)
            return self.release
        self.assertEqual(method, "GET")
        if path.startswith("actions/workflows/tests.yml/runs?"):
            self.assertIn(f"head_sha={HEAD}", path)
            return {"workflow_runs": self.runs}
        if path == f"git/matching-refs/tags/{TAG}":
            return [{"ref": f"refs/tags/{TAG}", "object": {"type": "commit", "sha": self.target}}] if self.target else []
        return {"git/ref/heads/main": {"object": {"sha": NEW_TIP}},
                f"compare/{LANDED}...{NEW_TIP}": {"status": "ahead"},
                f"commits/{LANDED}/pulls?per_page=100": [self.pr], "pulls/42": self.pr,
                f"commits/{HEAD}": self.head, f"git/commits/{LANDED}": self.squash, "releases/9": self.release}[path]

    def test_publishes_and_tags_exact_squash_after_main_advanced(self):
        publisher.publish(LANDED)
        self.assertEqual([write[:2] for write in self.writes], [("POST", "git/refs"), ("PATCH", "releases/9")])
        self.assertFalse(self.release["draft"])
        self.assertEqual(self.release["tag_name"], TAG)
        self.assertEqual(self.release["target_commitish"], LANDED)
        self.assertEqual(self.release["make_latest"], "true")
        self.writes.clear()
        publisher.publish(LANDED, retry=True)
        self.assertEqual(self.writes, [])

    def test_same_target_retry_after_tag_creation(self):
        self.interrupt = True
        with self.assertRaisesRegex(ValueError, "interruption"):
            publisher.publish(LANDED)
        self.assertTrue(self.release["draft"])
        self.assertEqual(self.target, LANDED)
        self.interrupt = False
        self.writes.clear()
        publisher.publish(LANDED, retry=True)
        self.assertEqual([write[:2] for write in self.writes], [("PATCH", "releases/9")])

    def test_conflicting_tag_stops_before_writing(self):
        self.target = NEW_TIP
        with self.assertRaisesRegex(ValueError, "points to another commit"):
            publisher.publish(LANDED)
        self.assertEqual(self.writes, [])

    def test_changed_tree_or_base_stops_before_tag_creation(self):
        for tree, parent in ((SOURCE, BASE), (TREE, SOURCE)):
            with self.subTest(tree=tree, parent=parent):
                self.squash.update(tree={"sha": tree}, parents=[{"sha": parent}])
                with self.assertRaisesRegex(ValueError, "parent or tree"):
                    publisher.publish(LANDED)
                self.assertEqual(self.writes, [])

    def test_missing_final_ci_or_tampered_asset_stops_before_writing(self):
        self.runs[0]["conclusion"] = "failure"
        with self.assertRaisesRegex(ValueError, "final PR CI"):
            publisher.publish(LANDED)
        self.runs[0]["conclusion"] = "success"
        self.release["assets"][0]["digest"] = "sha256:" + "2" * 64
        with self.assertRaisesRegex(ValueError, "assets"):
            publisher.publish(LANDED)
        self.assertEqual(self.writes, [])

    def test_ordinary_or_unsigned_pr_does_not_publish(self):
        self.assertEqual(parse_commit(self.head["commit"]["message"]), (RECORD, 9))
        self.head["commit"]["verification"]["verified"] = False
        self.assertIsNone(signed_handoff(self.head))
        publisher.publish(LANDED)
        self.assertEqual(self.writes, [])

    def test_wrong_signer_and_malformed_record_cannot_authorize_release(self):
        self.head["author"]["id"] = 1
        self.assertIsNone(signed_handoff(self.head))
        self.head["author"]["id"] = APP_IDENTITY
        self.head["commit"]["message"] = "Title\n\n" + commit_body(RECORD | {"tag": "../other"}, 9)
        with self.assertRaisesRegex(ValueError, "formula or tag"):
            signed_handoff(self.head)


class PreparationEvidenceTest(unittest.TestCase):
    def evidence(self, *, event="workflow_dispatch", run_path=".github/workflows/prepare-bottle-release.yml", draft_id=9):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("handoff.json", commit_body(RECORD, draft_id))
        data = stream.getvalue()
        artifact = {"id": 71, "name": "bottle-handoff-9", "expired": False, "size_in_bytes": len(data),
                    "digest": f"sha256:{hashlib.sha256(data).hexdigest()}", "workflow_run": {"id": 56, "head_sha": BASE}}
        run = {"id": 56, "head_sha": BASE, "head_branch": "main", "event": event, "path": run_path,
               "repository": {"full_name": REPO}, "head_repository": {"full_name": REPO}}
        return {"actions/artifacts?name=bottle-handoff-9&per_page=100": json.dumps({"artifacts": [artifact]}).encode(),
                "actions/runs/56": json.dumps(run).encode(), "actions/artifacts/71/zip": data}

    def test_exact_record_from_trusted_main_dispatch(self):
        with patch.object(bottle_handoff, "read_api", side_effect=self.evidence().__getitem__):
            self.assertTrue(bottle_handoff.verify_preparation_evidence(RECORD, 9))

    def test_pr_workflow_artifact_is_not_evidence_even_if_payload_matches(self):
        with patch.object(bottle_handoff, "read_api", side_effect=self.evidence(event="pull_request").__getitem__) as api:
            with self.assertRaisesRegex(ValueError, "No matching evidence"):
                bottle_handoff.verify_preparation_evidence(RECORD, 9)
            self.assertEqual(api.call_count, 2)

    def test_different_draft_id_is_not_evidence(self):
        with patch.object(bottle_handoff, "read_api", side_effect=self.evidence(draft_id=8).__getitem__):
            with self.assertRaisesRegex(ValueError, "No matching evidence"):
                bottle_handoff.verify_preparation_evidence(RECORD, 9)


if __name__ == "__main__":
    unittest.main()
