"""HTTP checks for retrieval-stage diagnostics; no ranking changes or schema work."""
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from services.MemoryService import MemoryApplication, ThreadingHTTPServer, Handler

ACCOUNT = "a" * 64
SUBJECT = "b" * 64
CHAT = "wechat:private:99234101"


class RecallDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        parent = ROOT / "runtime" / "test-data"
        parent.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=parent)
        root = Path(self.temp.name)
        (root / "config").mkdir()
        (root / "state" / "weflow").mkdir(parents=True)
        config = {
            "memory": {
                "enabled": True,
                "retrieval": {"enabled": True, "candidateLimit": 12,
                              "implicitLimit": 2, "explicitLimit": 5,
                              "contextLimit": 5, "evidenceLimit": 0,
                              "evidenceChars": 0, "minRerankScore": 0.05,
                              "explicitMinRerankScore": 0.005},
                "embedding": {"backend": "lexical", "modelDir": "", "vendorDir": ""},
                "reranker": {"enabled": False},
                "organization": {"enabled": False},
                "journal": {"enabled": False},
                "emotion": {"enabled": False},
                "wormhole": {"enabled": False, "limit": 2},
            },
            "wechat": {"whitelist": {"private": [99234101], "groups": []}},
        }
        (root / "config" / "wechatagent.json").write_text(
            json.dumps(config), encoding="utf-8")
        (root / "state" / "weflow" / "active-account.json").write_text(
            json.dumps({"id": ACCOUNT}), encoding="utf-8")
        self.app = MemoryApplication(root)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.app = self.app
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)
        self.app.close()
        self.temp.cleanup()

    def request(self, route, body):
        payload = {"accountScope": ACCOUNT, "chatKey": CHAT, **body}
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.server.server_port}{route}",
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            {"Authorization": "Bearer " + self.app.token,
             "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def remember(self, text):
        source = "c" * 64
        observed = int(time.time() * 1000)
        generation = self.app.store.stats({"accountScope": ACCOUNT, "chatKey": CHAT})["generation"]
        status, saved = self.request("/remember", {
            "requestId": "diagnostics-seed",
            "expectedGeneration": generation,
            "items": [{"subjectId": SUBJECT, "subject": "测试用户", "kind": "fact",
                       "slot": "study_language", "content": text,
                       "importance": .7, "confidence": .95, "sourceIds": [source],
                       "claimText": text, "observedAt": observed}],
            "sourceRecords": [{"subjectId": SUBJECT, "sourceId": source,
                               "text": text, "observedAt": observed}],
        })
        self.assertEqual(status, 200, saved)
        self.assertEqual(saved["stored"], 1)
        return saved["memoryIds"][0]

    def test_recall_diagnostics_are_bounded_overlap_counts_and_returned_candidate_ids(self):
        self.remember("我正在学习 Rust 编程。")
        status, response = self.request("/recall", {
            "subjectIds": [SUBJECT], "query": "Rust 编程学到了什么？", "limit": 8})
        self.assertEqual(status, 200, response)
        self.assertTrue(response["items"])
        diagnostics = response["diagnostics"]
        self.assertEqual(diagnostics["stage"], "retrieval")
        self.assertEqual(diagnostics["countMode"], "overlapping_signals")
        self.assertEqual(diagnostics["returnedIds"], [item["id"] for item in response["items"]])
        self.assertEqual(set(diagnostics["counts"]),
                         {"dense", "fts", "rerank", "emotion", "association", "temporal", "unknown"})
        self.assertTrue(all(type(value) is int and value >= 0
                            for value in diagnostics["counts"].values()))
        # Python is upstream of final Node prompt rendering; it must not pretend
        # to know which candidates were finally injected or the final prompt size.
        self.assertNotIn("injectedIds", diagnostics)
        self.assertNotIn("contextChars", diagnostics)
        self.assertNotIn("text", response)
        self.assertNotIn("diagnostics", json.dumps(response.get("plan", {}), ensure_ascii=False))

    def test_skip_plan_reports_zero_candidates_without_inventing_a_source(self):
        status, response = self.request("/recall", {"query": "你好", "limit": 8})
        self.assertEqual(status, 200, response)
        self.assertEqual(response["items"], [])
        self.assertEqual(response["diagnostics"]["returnedIds"], [])
        self.assertTrue(all(value == 0 for value in response["diagnostics"]["counts"].values()))
        self.assertEqual(response["diagnostics"]["countMode"], "overlapping_signals")


if __name__ == "__main__":
    unittest.main(verbosity=2)
