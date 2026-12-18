import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import MockBrain
from prototype_agent.quotas import QuotaConfigError, QuotaExceeded, QuotaLimits
from prototype_agent.tenants import TenantConfigError, TenantManager
from tests.mt_helpers import ServerHarness, make_manager

ENV = {"KEY_A": "chave-cota-alpha-000", "KEY_B": "chave-cota-beta-111"}
TENANTS = {
    "alpha": {
        "api_key_env": "KEY_A",
        "brain": {"type": "mock"},
        "quotas": {"tool_calls_total": 1, "chat_requests_per_day": 1},
    },
    "beta": {"api_key_env": "KEY_B", "brain": {"type": "mock"}},
}


def make_home(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n\nRegra um.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n\n- fato\n", encoding="utf-8")
    return root


class QuotaConfigTests(unittest.TestCase):
    def test_from_dict_validates_keys_types_and_values(self):
        limits = QuotaLimits.from_dict({"tool_calls_per_day": 5, "tokens_total": 0})
        self.assertEqual(limits.tool_calls_per_day, 5)
        self.assertEqual(limits.tokens_total, 0)
        self.assertEqual(limits.to_dict(), {"tokens_total": 0, "tool_calls_per_day": 5})
        for bad in ({"desconhecida": 1}, {"tool_calls_total": -1},
                    {"tool_calls_total": True}, {"chat_requests_per_day": "10"},
                    {"tokens_total": 1.5}):
            with self.assertRaises(QuotaConfigError, msg=str(bad)):
                QuotaLimits.from_dict(bad, tenant_id="alpha")

    def test_tenant_config_rejects_invalid_quotas(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = base / "tenants.json"
            cfg.write_text(json.dumps({"tenants": {
                "alpha": {"api_key_env": "KEY_A", "brain": {"type": "mock"},
                          "quotas": {"tool_calls_per_day": -5}}},
            }), encoding="utf-8")
            with self.assertRaises(TenantConfigError):
                TenantManager.from_file(base, cfg, environ=ENV)

    def test_quota_exceeded_payload_is_typed_and_clear(self):
        exc = QuotaExceeded("alpha", "tool_calls_per_day", 10, 10, "day",
                            reset_at="2026-12-19T00:00:00+00:00")
        payload = exc.to_dict()
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error_code"], "quota_exceeded")
        self.assertIn("Quota 'tool_calls_per_day' esgotada", payload["message"])
        self.assertIn("alpha", payload["message"])
        self.assertIn("usado 10 de 10", payload["message"])
        self.assertIn("nenhuma ação foi executada", payload["message"])
        self.assertEqual(payload["details"]["reset_at"], "2026-12-19T00:00:00+00:00")
        rebuilt = QuotaExceeded.from_dict(payload)
        self.assertEqual(rebuilt.quota, "tool_calls_per_day")
        self.assertEqual(rebuilt.to_dict()["details"], payload["details"])


class QuotaDaemonTests(unittest.TestCase):
    def test_tool_quota_blocks_typed_with_zero_side_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp) / "home")
            daemon = AgentDaemon(home, brain=MockBrain(), quotas=QuotaLimits(tool_calls_total=1))
            first = daemon.call_tool("list_files", {"path": "."}, session_id="s1")
            self.assertTrue(first["ok"])
            usage_before = daemon.usage.events()
            events_before = (home / "state" / "events.jsonl").read_bytes()
            pending_before = daemon.pending_approvals()

            blocked = daemon.call_tool("write_file", {"path": "bloqueado.txt", "content": "x"},
                                       session_id="s1")
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error_code"], "quota_exceeded")
            self.assertEqual(blocked["details"]["tenant"], "default")
            self.assertEqual(blocked["details"]["quota"], "tool_calls_total")
            self.assertEqual(blocked["details"]["limit"], 1)
            self.assertEqual(blocked["details"]["used"], 1)
            self.assertIn("esgotada", blocked["message"])
            self.assertIn("nenhuma ação foi executada", blocked["message"].lower())
            # zero efeito colateral: sem uso novo, sem evento, sem workspace, sem aprovação
            self.assertEqual(daemon.usage.events(), usage_before)
            self.assertEqual((home / "state" / "events.jsonl").read_bytes(), events_before)
            self.assertFalse((home / "workspace" / "bloqueado.txt").exists())
            self.assertEqual(daemon.pending_approvals(), pending_before)

    def test_daily_tool_quota_reports_window_and_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp) / "home"), brain=MockBrain(),
                                 quotas=QuotaLimits(tool_calls_per_day=0))
            blocked = daemon.call_tool("list_files", {"path": "."})
            self.assertEqual(blocked["error_code"], "quota_exceeded")
            self.assertEqual(blocked["details"]["window"], "day")
            self.assertIn("reset_at", blocked["details"])
            self.assertIn("renova em", blocked["message"].lower())

    def test_tokens_quota_blocks_and_does_not_record_new_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp) / "home")
            daemon = AgentDaemon(home, brain=MockBrain(), quotas=QuotaLimits(tokens_total=5))
            daemon.usage.record("tokens", tokens_input=3, tokens_output=2, tokens_total=5,
                                session_id="s1")
            before = len(daemon.usage.events())
            blocked = daemon.call_tool("list_files", {"path": "."})
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error_code"], "quota_exceeded")
            self.assertEqual(blocked["details"]["quota"], "tokens_total")
            self.assertEqual(len(daemon.usage.events()), before)

    def test_chat_quota_blocks_before_session_or_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp) / "home")
            daemon = AgentDaemon(home, brain=MockBrain(), quotas=QuotaLimits(chat_requests_per_day=1))
            reply = daemon.chat("/status", session_id="s1")
            self.assertIn('"brain"', reply)
            usage_before = daemon.usage.events()
            events_before = (home / "state" / "events.jsonl").read_bytes()
            with self.assertRaises(QuotaExceeded) as cm:
                daemon.chat("/status", session_id="sessao-bloqueada")
            self.assertEqual(cm.exception.error_code, "quota_exceeded")
            self.assertIn("esgotada", str(cm.exception))
            self.assertFalse((home / "agents" / "agent-sessao-bloqueada").exists())
            self.assertEqual(daemon.usage.events(), usage_before)
            self.assertEqual((home / "state" / "events.jsonl").read_bytes(), events_before)

    def test_tool_quota_inside_tool_loop_stops_before_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp) / "home")
            daemon = AgentDaemon(home, brain=MockBrain(), tool_mode="full_access",
                                 quotas=QuotaLimits(tool_calls_total=1))
            with self.assertRaises(QuotaExceeded):
                daemon.chat("WRITE_FILE path=nao-criar.txt content=nao",
                            session_id="s-loop")
            self.assertFalse((home / "workspace" / "nao-criar.txt").exists())
            report = daemon.usage.report()
            # apenas a primeira chamada (list_files, permitida) foi executada/registrada
            self.assertEqual(report["totals"]["tool_calls"], 1)
            self.assertEqual(report["totals"]["chat_requests"], 0)

    def test_run_tool_task_blocked_typed_without_side_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp) / "home")
            daemon = AgentDaemon(home, brain=MockBrain(), tool_mode="full_access",
                                 quotas=QuotaLimits(chat_requests_per_day=0))
            events_path = home / "state" / "events.jsonl"
            events_before = events_path.read_bytes() if events_path.exists() else b""
            result = daemon.run_tool_task("WRITE_FILE path=x.txt content=nao",
                                          mode="full_access")
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(result["reason"], "quota_exceeded")
            self.assertEqual(result["owner"], "quota")
            self.assertEqual(result["output"]["error_code"], "quota_exceeded")
            self.assertIn("quota_exceeded", result["summary"])
            self.assertFalse((home / "workspace" / "x.txt").exists())
            self.assertEqual(daemon.usage.events(), [])
            events_after = events_path.read_bytes() if events_path.exists() else b""
            self.assertEqual(events_after, events_before)


class QuotaApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.manager = make_manager(self.base, TENANTS, env=ENV)
        self.harness = ServerHarness(self.manager)
        self.addCleanup(self.harness.close)
        self.alpha = ENV["KEY_A"]
        self.beta = ENV["KEY_B"]

    def test_http_quota_returns_429_typed_and_isolated_per_tenant(self):
        status, body, _ = self.harness.json_request(
            "POST", "/api/tools/call", key=self.alpha,
            body={"name": "list_files", "args": {"path": "."}, "session_id": "s1"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        usage_after_first = self.manager.get_daemon("alpha").usage.events()
        status, body, headers = self.harness.json_request(
            "POST", "/api/tools/call", key=self.alpha,
            body={"name": "write_file", "args": {"path": "pwn.txt", "content": "x"},
                  "session_id": "s1"})
        self.assertEqual(status, 429)
        self.assertEqual(body["error_code"], "quota_exceeded")
        self.assertEqual(body["details"]["tenant"], "alpha")
        self.assertEqual(body["details"]["quota"], "tool_calls_total")
        self.assertIn("nenhuma ação foi executada", body["message"].lower())
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        alpha_root = self.manager.tenant_root("alpha")
        self.assertFalse((alpha_root / "workspace" / "pwn.txt").exists())
        self.assertEqual(self.manager.get_daemon("alpha").usage.events(), usage_after_first)

        status, body, _ = self.harness.json_request(
            "POST", "/api/chat", key=self.alpha,
            body={"message": "/status", "session_id": "alpha-chat"})
        self.assertEqual(status, 200)
        usage_after_chat = self.manager.get_daemon("alpha").usage.events()
        status, body, _ = self.harness.json_request(
            "POST", "/api/chat", key=self.alpha,
            body={"message": "/status", "session_id": "alpha-chat-2"})
        self.assertEqual(status, 429)
        self.assertEqual(body["error_code"], "quota_exceeded")
        self.assertEqual(body["details"]["quota"], "chat_requests_per_day")
        self.assertIn("renova em", body["message"].lower())
        self.assertFalse((alpha_root / "agents" / "agent-alpha-chat-2").exists())
        self.assertEqual(self.manager.get_daemon("alpha").usage.events(), usage_after_chat)

        # beta não é afetado pelas cotas de alpha
        status, body, _ = self.harness.json_request(
            "POST", "/api/chat", key=self.beta, body={"message": "/status"})
        self.assertEqual(status, 200)
        for _ in range(2):
            status, body, _ = self.harness.json_request(
                "POST", "/api/tools/call", key=self.beta,
                body={"name": "list_files", "args": {"path": "."}})
            self.assertEqual(status, 200)
            self.assertTrue(body["ok"])

        # sem auth continua 401 (não 429) e não revela cota
        status, body, _ = self.harness.json_request("POST", "/api/chat",
                                                    body={"message": "/status"})
        self.assertEqual(status, 401)
        self.assertEqual(body["error_code"], "unauthorized")

    def test_quota_mid_tool_loop_returns_429_via_http_chat(self):
        self.manager.tenants["alpha"].quotas = QuotaLimits(tool_calls_total=1)
        self.manager.get_daemon("alpha").quotas = QuotaLimits(tool_calls_total=1)
        self.manager.get_daemon("alpha").tool_mode = "full_access"
        status, body, _ = self.harness.json_request(
            "POST", "/api/chat", key=self.alpha,
            body={"message": "WRITE_FILE path=via-api.txt content=nao",
                  "session_id": "s-loop"})
        self.assertEqual(status, 429)
        self.assertEqual(body["error_code"], "quota_exceeded")
        alpha_root = self.manager.tenant_root("alpha")
        self.assertFalse((alpha_root / "workspace" / "via-api.txt").exists())


if __name__ == "__main__":
    unittest.main()
