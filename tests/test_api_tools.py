import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.daemon import AgentDaemon, make_server
from prototype_agent.model import MockBrain


class ApiToolsTests(unittest.TestCase):
    def _start(self, mode="approve_writes"):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        (root / "workspace").mkdir()
        (root / "workspace" / "a.txt").write_text("hello\n", encoding="utf-8")
        daemon = AgentDaemon(root, brain=MockBrain(), tool_mode=mode)
        server = make_server(daemon, host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.handle_request)
        # use serve_forever in bg for multiple requests
        server.timeout = 0.2
        self._server = server
        self._daemon = daemon
        self._thread = threading.Thread(target=server.serve_forever, daemon=True)
        self._thread.start()
        time.sleep(0.05)
        self.base = f"http://127.0.0.1:{port}"
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return daemon

    def _post(self, path, payload):
        req = Request(self.base + path, data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())

    def _get(self, path):
        with urlopen(self.base + path, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())

    def test_status_announces_tools(self):
        self._start()
        status, body = self._get("/api/status")
        self.assertEqual(status, 200)
        self.assertIn("list_files", body["tools"])
        self.assertEqual(body["tool_mode"], "approve_writes")

    def test_tools_list_endpoint(self):
        self._start()
        status, body = self._get("/api/tools")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        names = [t["name"] for t in body["data"]["tools"]]
        self.assertIn("read_file", names)
        self.assertIn("run_command", names)

    def test_call_read_only_tool(self):
        self._start()
        status, body = self._post("/api/tools/call", {"name": "list_files", "args": {"path": "."}})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        names = [e["path"] for e in body["data"]["entries"]]
        self.assertIn("a.txt", names)

    def test_call_write_requires_approval_and_audits(self):
        daemon = self._start()
        status, body = self._post("/api/tools/call", {"name": "write_file", "args": {"path": "b.txt", "content": "x"}})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error_code"], "approval_required")
        approval_id = body["details"]["approval_id"]
        # no side effect
        self.assertFalse((Path(daemon.home.root) / "workspace" / "b.txt").exists())
        # pending visible
        _, pending = self._get("/api/approvals")
        ids = [p["approval_id"] for p in pending["data"]["pending"]]
        self.assertIn(approval_id, ids)
        # approve then execute
        status, appr = self._post("/api/approvals/approve", {"approval_id": approval_id})
        self.assertTrue(appr["ok"])
        status, body2 = self._post("/api/tools/call", {"name": "write_file", "args": {"path": "b.txt", "content": "x"}, "approved_id": approval_id})
        self.assertTrue(body2["ok"])
        self.assertEqual((Path(daemon.home.root) / "workspace" / "b.txt").read_text(), "x")
        # audit has entries
        events = (Path(daemon.home.root) / "state" / "events.jsonl").read_text()
        self.assertIn("approval_required", events)
        self.assertIn('"tool": "write_file"', events)

    def test_unknown_tool_contract(self):
        self._start()
        status, body = self._post("/api/tools/call", {"name": "nope", "args": {}})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error_code"], "unknown_tool")

    def test_invalid_args_contract(self):
        self._start()
        status, body = self._post("/api/tools/call", {"name": "read_file", "args": {"path": 123}})
        self.assertEqual(status, 200)
        self.assertFalse(body["ok"])
        self.assertEqual(body["error_code"], "invalid_args")

    def test_policy_denied_read_only(self):
        self._start(mode="read_only")
        status, body = self._post("/api/tools/call", {"name": "write_file", "args": {"path": "b.txt", "content": "x"}})
        self.assertFalse(body["ok"])
        self.assertEqual(body["error_code"], "policy_denied")


if __name__ == "__main__":
    unittest.main()
