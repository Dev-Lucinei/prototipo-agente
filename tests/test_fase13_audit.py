import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.events import EventLog
from tests.mt_helpers import ServerHarness, make_manager

ENV = {"KEY_A": "chave-auditoria-alpha-000", "KEY_B": "chave-auditoria-beta-111"}
TENANTS = {
    "alpha": {"api_key_env": "KEY_A", "brain": {"type": "mock"}},
    "beta": {"api_key_env": "KEY_B", "brain": {"type": "mock"}},
}


class AuditChainUnitTests(unittest.TestCase):
    def test_hash_chain_detects_tamper_and_preserves_legacy_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            log = EventLog(path)
            log.append("a", {"v": 1}, event_id="e1")
            log.append("b", {"v": 2}, event_id="e2")
            self.assertTrue(log.verify_chain()["valid"])
            self.assertEqual(log.verify_chain()["hashed"], 2)
            # prefixo legado sem hash é aceito
            legacy = Path(tmp) / "legacy.jsonl"
            legacy.write_text('{"event_id":"old","event_type":"x"}\n', encoding="utf-8")
            llog = EventLog(legacy)
            llog.append("y", {"v": 1}, event_id="new")
            check = llog.verify_chain()
            self.assertTrue(check["valid"])
            self.assertEqual(check["hashed"], 1)
            # tamper em linha encadeada detectado
            lines = path.read_text(encoding="utf-8").splitlines()
            obj = json.loads(lines[0])
            obj["v"] = 999
            lines[0] = json.dumps(obj, ensure_ascii=False)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            result = log.verify_chain()
            self.assertFalse(result["valid"])
            self.assertEqual(result["error"], "hash_mismatch")

    def test_append_only_prefix_and_no_removal_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            log = EventLog(path)
            log.append("x", {"n": 1})
            before = path.read_bytes()
            log.append("x", {"n": 2})
            after = path.read_bytes()
            self.assertTrue(after.startswith(before))
            self.assertFalse(hasattr(log, "delete"))
            self.assertFalse(hasattr(log, "truncate"))


class TenantAuditApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.manager = make_manager(self.base, TENANTS, env=ENV)
        self.harness = ServerHarness(self.manager)
        self.addCleanup(self.harness.close)
        self.alpha = ENV["KEY_A"]
        self.beta = ENV["KEY_B"]

    def _exercise(self):
        self.harness.json_request("POST", "/api/chat", key=self.alpha,
                                  body={"message": "/status", "session_id": "alpha-sess"})
        self.harness.json_request("POST", "/api/tools/call", key=self.alpha,
                                  body={"name": "list_files", "args": {"path": "."},
                                        "session_id": "alpha-sess"})
        self.harness.json_request("POST", "/api/chat", key=self.beta,
                                  body={"message": "/status", "session_id": "beta-sess"})
        self.harness.json_request("POST", "/api/tools/call", key=self.beta,
                                  body={"name": "list_files", "args": {"path": "."},
                                        "session_id": "beta-sess"})

    def test_export_is_append_only_per_tenant_and_verified(self):
        self._exercise()
        status, raw, headers = self.harness.request("GET", "/api/audit/export", key=self.alpha)
        self.assertEqual(status, 200)
        self.assertIn("audit-alpha.jsonl", headers.get("Content-Disposition", ""))
        self.assertEqual(headers.get("Content-Type"), "application/x-ndjson; charset=utf-8")
        text = raw.decode("utf-8")
        events = [json.loads(line) for line in text.splitlines() if line.strip()]
        self.assertTrue(events)
        self.assertIn("alpha-sess", text)
        self.assertNotIn("beta-sess", text)
        self.assertTrue(all("hash" in e and "prev_hash" in e for e in events))

        # export JSON traz cadeia válida
        status, body, _ = self.harness.json_request("GET", "/api/audit/export?format=json",
                                                    key=self.alpha)
        self.assertEqual(status, 200)
        self.assertTrue(body["data"]["chain"]["valid"])
        self.assertEqual(body["data"]["tenant"], "alpha")
        self.assertNotIn("beta-sess", json.dumps(body))

        # verify endpoint
        status, body, _ = self.harness.json_request("GET", "/api/audit/verify", key=self.alpha)
        self.assertEqual(status, 200)
        self.assertTrue(body["data"]["valid"])

        # append-only: novo evento preserva o prefixo integral
        before = (self.manager.tenant_root("alpha") / "state" / "events.jsonl").read_bytes()
        self.harness.json_request("POST", "/api/chat", key=self.alpha,
                                  body={"message": "/status", "session_id": "alpha-sess"})
        after = (self.manager.tenant_root("alpha") / "state" / "events.jsonl").read_bytes()
        self.assertTrue(after.startswith(before))
        self.assertGreater(len(after), len(before))
        self.assertTrue(self.manager.tenant_root("alpha").joinpath("state", "events.jsonl").is_file())
        # beta tem log separado e sem eventos de alpha
        beta_text = (self.manager.tenant_root("beta") / "state" / "events.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("alpha-sess", beta_text)

    def test_tamper_is_detected_by_verify_endpoint(self):
        self._exercise()
        path = self.manager.tenant_root("alpha") / "state" / "events.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()
        obj = json.loads(lines[0])
        obj["event_type"] = "forjado"
        lines[0] = json.dumps(obj, ensure_ascii=False)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        status, body, _ = self.harness.json_request("GET", "/api/audit/verify", key=self.alpha)
        self.assertEqual(status, 200)
        self.assertFalse(body["data"]["valid"])
        self.assertEqual(body["data"]["error"], "hash_mismatch")

    def test_audit_scrubs_secrets_keys_and_shell_commands(self):
        self.harness.json_request(
            "POST", "/api/chat", key=self.alpha,
            body={"message": "/shell echo TOKEN=SEGREDO_SUPER_999", "session_id": "alpha-sess"})
        self.harness.json_request("POST", "/api/chat", key=self.alpha,
                                  body={"message": "/lembrar senha secreta 123", "session_id": "alpha-sess"})
        status, raw, _ = self.harness.request("GET", "/api/audit/export", key=self.alpha)
        text = raw.decode("utf-8")
        self.assertNotIn("SEGREDO_SUPER_999", text)
        self.assertNotIn("senha secreta 123", text)
        self.assertNotIn(self.alpha, text)
        self.assertNotIn(self.beta, text)


if __name__ == "__main__":
    unittest.main()
