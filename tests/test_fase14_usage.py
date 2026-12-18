import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import MockBrain, OpenCodeBrain
from prototype_agent.usage import UsageStore
from tests.mt_helpers import ServerHarness, make_manager

ENV = {"KEY_A": "chave-uso-alpha-000", "KEY_B": "chave-uso-beta-111"}
TENANTS = {
    "alpha": {"api_key_env": "KEY_A", "brain": {"type": "mock"}},
    "beta": {"api_key_env": "KEY_B", "brain": {"type": "mock"}},
}

FAKE_OPENCODE_USAGE = """#!/usr/bin/env python3
import json
print(json.dumps({"type": "step_start", "sessionID": "ses_usage"}))
print(json.dumps({"type": "text", "sessionID": "ses_usage",
                  "part": {"type": "text", "text": "resposta"},
                  "usage": {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}}))
"""


def make_home(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    return root


class UsageStoreUnitTests(unittest.TestCase):
    def test_aggregates_tools_sessions_tokens_time_and_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = UsageStore(Path(tmp) / "usage.jsonl")
            store.record("tool_call", tool="list_files", ok=True, duration_ms=10, session_id="s1")
            store.record("tool_call", tool="read_file", ok=False, duration_ms=5,
                         session_id="s1", error_code="path_escape")
            store.record("chat_request", duration_ms=20, session_id="s2", ok=True, endpoint="chat")
            store.record("tokens", tokens_input=100, tokens_output=20, tokens_total=120,
                         session_id="s2", model="m")
            store.record("tool_call", tool="list_files", ok=True, duration_ms=7, session_id="s3")
            rep = store.report(now=datetime.now(timezone.utc))
            self.assertEqual(rep["totals"]["tool_calls"], 3)
            self.assertEqual(rep["totals"]["tool_errors"], 1)
            self.assertEqual(rep["totals"]["chat_requests"], 1)
            self.assertEqual(rep["totals"]["sessions"], 3)
            self.assertEqual(rep["totals"]["duration_ms"], 42)
            self.assertEqual(rep["totals"]["tokens_input"], 100)
            self.assertEqual(rep["totals"]["tokens_output"], 20)
            self.assertEqual(rep["totals"]["tokens_total"], 120)
            self.assertTrue(rep["tokens_measured"])
            self.assertEqual(rep["by_tool"]["list_files"]["calls"], 2)
            self.assertEqual(rep["by_tool"]["list_files"]["duration_ms"], 17)
            self.assertEqual(rep["by_tool"]["read_file"]["errors"], 1)
            self.assertEqual(rep["today"]["tool_calls"], 3)
            self.assertIn("totals,tool_calls,3", store.export_csv())
            # eventos de outro dia não contam no "today"
            future = datetime(2030, 1, 1, tzinfo=timezone.utc)
            self.assertEqual(store.report(now=future)["today"]["tool_calls"], 0)
            self.assertEqual(store.report(now=future)["totals"]["tool_calls"], 3)

    def test_token_usage_parsing_only_when_reported(self):
        brain_stdout = "\n".join([
            json.dumps({"type": "error", "error": {"message": "sem uso"}}),
        ])
        from prototype_agent.model import parse_opencode_usage
        self.assertIsNone(parse_opencode_usage(brain_stdout))
        extracted = parse_opencode_usage(
            json.dumps({"type": "text", "part": {"type": "text", "text": "ok"},
                        "usage": {"input": 2, "output": 3, "total": 5}}) + "\n")
        self.assertEqual(extracted["tokens_total"], 5)


class UsageDaemonTests(unittest.TestCase):
    def test_tool_task_records_tool_calls_and_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain(), tool_mode="full_access")
            result = daemon.run_tool_task("WRITE_FILE path=a.txt content=ok",
                                          mode="full_access", max_iterations=8)
            self.assertEqual(result["status"], "done")
            rep = daemon.usage.report()
            self.assertGreaterEqual(rep["totals"]["tool_calls"], 4)
            self.assertEqual(rep["totals"]["chat_requests"], 1)
            self.assertIn("write_file", rep["by_tool"])
            self.assertEqual(rep["by_tool"]["write_file"]["calls"], 1)
            self.assertGreaterEqual(rep["totals"]["duration_ms"], 0)

    def test_opencode_tokens_recorded_when_available(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp) / "home")
            fake = Path(tmp) / "opencode"
            fake.write_text(FAKE_OPENCODE_USAGE, encoding="utf-8")
            fake.chmod(0o755)
            brain = OpenCodeBrain(home, binary=str(fake))
            daemon = AgentDaemon(home, brain=brain)
            reply = brain.complete("ctx", [{"role": "user", "content": "oi"}], "Tamakoshi")
            self.assertEqual(reply, "resposta")
            rep = daemon.usage.report()
            self.assertTrue(rep["tokens_measured"])
            self.assertEqual(rep["totals"]["tokens_input"], 120)
            self.assertEqual(rep["totals"]["tokens_output"], 30)
            self.assertEqual(rep["totals"]["tokens_total"], 150)

    def test_mock_brain_tokens_not_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
            daemon.chat("/status", session_id="s1")
            rep = daemon.usage.report()
            self.assertFalse(rep["tokens_measured"])
            self.assertEqual(rep["totals"]["tokens_total"], 0)


class UsageApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.manager = make_manager(self.base, TENANTS, env=ENV)
        self.harness = ServerHarness(self.manager)
        self.addCleanup(self.harness.close)
        self.alpha = ENV["KEY_A"]
        self.beta = ENV["KEY_B"]

    def test_usage_endpoint_report_csv_and_per_tenant_isolation(self):
        self.harness.json_request("POST", "/api/tools/call", key=self.alpha,
                                  body={"name": "list_files", "args": {"path": "."},
                                        "session_id": "s1"})
        self.harness.json_request("POST", "/api/tools/call", key=self.alpha,
                                  body={"name": "list_files", "args": {"path": "."},
                                        "session_id": "s1"})
        self.harness.json_request("POST", "/api/chat", key=self.alpha,
                                  body={"message": "/status", "session_id": "s1"})

        status, body, _ = self.harness.json_request("GET", "/api/usage", key=self.alpha)
        self.assertEqual(status, 200)
        data = body["data"]
        self.assertEqual(data["tenant"], "alpha")
        self.assertEqual(data["totals"]["tool_calls"], 2)
        self.assertEqual(data["totals"]["chat_requests"], 1)
        self.assertEqual(data["totals"]["sessions"], 1)
        self.assertEqual(data["by_tool"]["list_files"]["calls"], 2)
        self.assertIn("today", data)
        self.assertIn("tokens_measured", data)

        status, raw, headers = self.harness.request(
            "GET", "/api/usage/report?format=csv", key=self.alpha)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "text/csv; charset=utf-8")
        self.assertIn("usage-alpha.csv", headers.get("Content-Disposition", ""))
        csv_text = raw.decode("utf-8")
        self.assertIn("totals,tool_calls,2", csv_text)
        self.assertIn("tool:list_files,calls,2", csv_text)

        # beta tem uso próprio separado
        status, body, _ = self.harness.json_request("GET", "/api/usage", key=self.beta)
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["totals"]["tool_calls"], 0)
        self.assertEqual(body["data"]["totals"]["chat_requests"], 0)

    def test_usage_requires_auth(self):
        for path in ("/api/usage", "/api/usage/report"):
            status, body, _ = self.harness.json_request("GET", path)
            self.assertEqual(status, 401)
            self.assertEqual(body["error_code"], "unauthorized")


if __name__ == "__main__":
    unittest.main()
