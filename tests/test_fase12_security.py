import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.daemon import SecurityError, enforce_bind_policy, make_server
from tests.mt_helpers import ServerHarness, make_manager

ENV = {"KEY_A": "chave-seguranca-alpha-000", "KEY_B": "chave-seguranca-beta-111"}
TENANTS = {
    "alpha": {"api_key_env": "KEY_A", "brain": {"type": "mock"}},
    "beta": {"api_key_env": "KEY_B", "brain": {"type": "mock"}},
}


class BindPolicyTests(unittest.TestCase):
    def test_loopback_allowed_by_default(self):
        for host in ("127.0.0.1", "localhost", "::1"):
            enforce_bind_policy(host)

    def test_non_loopback_requires_explicit_opt_in_and_auth(self):
        for host in ("0.0.0.0", "::", "192.168.1.10"):
            with self.assertRaises(SecurityError):
                enforce_bind_policy(host)
            with self.assertRaises(SecurityError):
                enforce_bind_policy(host, allow_non_loopback=True, auth_enabled=False)
            enforce_bind_policy(host, allow_non_loopback=True, auth_enabled=True)

    def test_make_server_refuses_non_loopback_without_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = make_manager(Path(tmp), TENANTS, env=ENV)
            with self.assertRaises(SecurityError):
                make_server(None, host="0.0.0.0", port=0, tenant_manager=manager)
            # opt-in sem auth (single-tenant) continua recusado
            from prototype_agent.daemon import AgentDaemon
            from prototype_agent.model import MockBrain
            daemon = AgentDaemon(Path(tmp) / "single", brain=MockBrain())
            with self.assertRaises(SecurityError):
                make_server(daemon, host="0.0.0.0", port=0,
                            allow_non_loopback=True)


class AttackScenarioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.manager = make_manager(self.base, TENANTS, env=ENV)
        self.harness = ServerHarness(self.manager, max_body_bytes=512)
        self.addCleanup(self.harness.close)
        self.alpha = ENV["KEY_A"]
        self.beta = ENV["KEY_B"]

    def test_all_private_endpoints_require_auth_and_have_no_side_effect(self):
        endpoints = [
            ("GET", "/api/status", None),
            ("GET", "/api/tools", None),
            ("GET", "/api/approvals", None),
            ("GET", "/api/audit/export", None),
            ("GET", "/api/audit/verify", None),
            ("GET", "/api/usage", None),
            ("GET", "/api/usage/report", None),
            ("GET", "/api/whoami", None),
            ("POST", "/api/chat", {"message": "/lembrar invasao"}),
            ("POST", "/api/tools/call", {"name": "write_file",
                                         "args": {"path": "pwn.txt", "content": "x"}}),
            ("POST", "/api/approvals/approve", {"approval_id": "apr-x"}),
        ]
        for method, path, body in endpoints:
            status, data, _ = self.harness.json_request(method, path, body=body)
            self.assertEqual(status, 401, (method, path))
            self.assertEqual(data["error_code"], "unauthorized")
        # nenhum tenant foi provisionado/alterado por requisições sem auth
        self.assertFalse((self.base / "tenants").exists() and any((self.base / "tenants").iterdir()))
        # health é público mas não expõe dados de tenant
        status, data, _ = self.harness.json_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(set(data), {"ok", "service"})

    def test_spoofed_proxy_headers_and_query_key_do_not_bypass_auth(self):
        headers = {
            "X-Forwarded-For": "127.0.0.1",
            "X-Real-IP": "127.0.0.1",
            "Forwarded": "for=127.0.0.1;proto=https;host=localhost",
            "X-Forwarded-User": "admin",
        }
        status, data, _ = self.harness.json_request("GET", "/api/status", headers=headers)
        self.assertEqual(status, 401)
        status, data, _ = self.harness.json_request("GET", "/api/status", headers=headers, key="errada")
        self.assertEqual(status, 401)
        status, _, _ = self.harness.json_request("GET", f"/api/status?api_key={self.alpha}")
        self.assertEqual(status, 401)
        # headers de proxy não impedem chave válida (auth é sempre pela chave)
        status, data, _ = self.harness.json_request("GET", "/api/status", headers=headers, key=self.alpha)
        self.assertEqual(status, 200)
        self.assertEqual(data["tenant"], "alpha")

    def test_error_responses_are_identical_for_unknown_tenant_vs_wrong_key(self):
        s1, b1, h1 = self.harness.json_request("GET", "/api/status", key="nao-existe-1")
        s2, b2, h2 = self.harness.json_request("GET", "/api/status", key="nao-existe-2")
        self.assertEqual((s1, b1, h1.get("WWW-Authenticate")), (s2, b2, h2.get("WWW-Authenticate")))
        self.assertNotIn("alpha", json.dumps(b1))

    def test_oversized_and_malformed_payloads_rejected_without_effect(self):
        big = {"message": "x" * 700, "session_id": "big-sess"}
        status, data, _ = self.harness.json_request("POST", "/api/chat", key=self.alpha, body=big)
        self.assertEqual(status, 413)
        self.assertEqual(data["error_code"], "payload_too_large")
        alpha_root = self.manager.tenant_root("alpha")
        self.assertFalse((alpha_root / "agents" / "agent-big-sess").exists())

        status, data, _ = self.harness.request("POST", "/api/chat", key=self.alpha,
                                               body=b"{nao-json", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(data)["error_code"], "invalid_json")

        status, data, _ = self.harness.json_request("POST", "/api/tools/call", key=self.alpha,
                                                    body=["nao", "objeto"])
        self.assertEqual(status, 400)
        self.assertEqual(data["error_code"], "invalid_json")

    def test_security_headers_and_no_key_echo(self):
        status, body, headers = self.harness.request("GET", "/api/whoami", key=self.alpha)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertNotIn(self.alpha.encode(), body)
        status, raw, _ = self.harness.json_request("POST", "/api/chat", key=self.alpha,
                                                   body={"message": "/status"})
        self.assertNotIn(self.alpha.encode(), json.dumps(raw).encode())

    def test_symlink_in_tenant_workspace_cannot_read_other_tenant(self):
        self.manager.provision("alpha")
        self.manager.provision("beta")
        status, body, _ = self.harness.json_request(
            "POST", "/api/tools/call", key=self.beta,
            body={"name": "write_file", "args": {"path": "beta.txt", "content": "segredo-beta"}})
        aid = body["details"]["approval_id"]
        self.harness.json_request("POST", "/api/approvals/approve", key=self.beta,
                                  body={"approval_id": aid})
        self.harness.json_request(
            "POST", "/api/tools/call", key=self.beta,
            body={"name": "write_file", "args": {"path": "beta.txt", "content": "segredo-beta"},
                  "approved_id": aid})
        alpha_root = self.manager.tenant_root("alpha")
        beta_root = self.manager.tenant_root("beta")
        link = alpha_root / "workspace" / "link_beta"
        os.symlink(beta_root / "workspace", link)
        status, body, _ = self.harness.json_request(
            "POST", "/api/tools/call", key=self.alpha,
            body={"name": "read_file", "args": {"path": "link_beta/beta.txt"}})
        self.assertFalse(body["ok"])
        self.assertIn(body["error_code"], {"symlink_target", "path_escape", "invalid_path"})


if __name__ == "__main__":
    unittest.main()
