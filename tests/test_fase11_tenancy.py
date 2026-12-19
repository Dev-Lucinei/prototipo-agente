import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.tenants import TenantConfigError, TenantManager, sha256_text
from tests.mt_helpers import ServerHarness, make_manager, seed_template

ENV = {"KEY_ALPHA": "chave-alpha-muito-secreta-123", "KEY_BETA": "chave-beta-muito-secreta-456"}
TENANTS = {
    "alpha": {"api_key_env": "KEY_ALPHA", "brain": {"type": "mock"}},
    "beta": {"api_key_env": "KEY_BETA", "brain": {"type": "mock"}},
}


class TenantConfigTests(unittest.TestCase):
    def test_rejects_plaintext_api_key_and_missing_env_and_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = base / "tenants.json"
            cfg.write_text(json.dumps({"tenants": {"a": {
                "api_key": "texto-claro", "brain": {"type": "mock"}}}}), encoding="utf-8")
            with self.assertRaises(TenantConfigError) as cm:
                TenantManager.from_file(base, cfg, environ={})
            self.assertIn("api_key", str(cm.exception))

            cfg.write_text(json.dumps({"tenants": {"a": {
                "api_key_env": "NAO_EXISTE", "brain": {"type": "mock"}}}}), encoding="utf-8")
            with self.assertRaises(TenantConfigError):
                TenantManager.from_file(base, cfg, environ={})

            same = sha256_text("mesma-chave")
            cfg.write_text(json.dumps({"tenants": {
                "a": {"api_key_sha256": same, "brain": {"type": "mock"}},
                "b": {"api_key_sha256": same, "brain": {"type": "mock"}},
            }}), encoding="utf-8")
            with self.assertRaises(TenantConfigError):
                TenantManager.from_file(base, cfg, environ={})

            cfg.write_text(json.dumps({"tenants": {
                "a": {"api_key_sha256": "abc", "brain": {"type": "mock"}}}}), encoding="utf-8")
            with self.assertRaises(TenantConfigError):
                TenantManager.from_file(base, cfg, environ={})

    def test_rejects_tenant_id_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg = base / "tenants.json"
            for bad in ("../evil", "a/b", "A", ""):
                cfg.write_text(json.dumps({"tenants": {bad: {
                    "api_key_env": "KEY_ALPHA", "brain": {"type": "mock"}}}}), encoding="utf-8")
                with self.assertRaises(TenantConfigError):
                    TenantManager.from_file(base, cfg, environ=ENV)

    def test_hash_key_cli_reads_stdin(self):
        import subprocess
        proc = subprocess.run(
            [sys.executable, str(ROOT / "run.py"), "hash-key"],
            input="minha-chave-teste\n", text=True, capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), sha256_text("minha-chave-teste"))

    def test_authenticate_uses_hash_and_is_case_sensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            tm = make_manager(Path(tmp), {
                "alpha": {"api_key_env": "KEY_ALPHA", "brain": {"type": "mock"}},
                "beta": {"api_key_sha256": sha256_text("hash-beta-key"), "brain": {"type": "mock"}},
            }, env=ENV)
            self.assertEqual(tm.authenticate(ENV["KEY_ALPHA"]), "alpha")
            self.assertIsNone(tm.authenticate(ENV["KEY_ALPHA"].upper()))
            self.assertIsNone(tm.authenticate(""))
            self.assertIsNone(tm.authenticate(None))
            self.assertEqual(tm.authenticate("hash-beta-key"), "beta")
            self.assertTrue(str(tm.tenant_root("alpha")).startswith(str(tm.tenants_dir)))
            self.assertNotEqual(tm.tenant_root("alpha"), tm.tenant_root("beta"))
            for item in tm.describe_tenants():
                self.assertNotIn("chave-alpha", json.dumps(item))
                self.assertNotIn("key_hashes", item)


class AuthAndIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.manager = make_manager(self.base, TENANTS, env=ENV)
        self.harness = ServerHarness(self.manager)
        self.addCleanup(self.harness.close)
        self.alpha = ENV["KEY_ALPHA"]
        self.beta = ENV["KEY_BETA"]

    def test_auth_required_and_whoami_per_tenant(self):
        status, body, headers = self.harness.json_request("GET", "/api/status")
        self.assertEqual(status, 401)
        self.assertEqual(body["error_code"], "unauthorized")
        self.assertIn("Bearer", headers.get("WWW-Authenticate", ""))

        for bad in ("chave-errada", "", "   "):
            status, body, _ = self.harness.json_request("GET", "/api/status", key=bad)
            self.assertEqual(status, 401)
            self.assertEqual(body["error_code"], "unauthorized")

        status, body, _ = self.harness.json_request(
            "GET", "/api/status", headers={"X-API-Key": self.alpha})
        self.assertEqual(status, 200)
        self.assertEqual(body["tenant"], "alpha")

        status, body, _ = self.harness.json_request("GET", "/api/whoami", key=self.alpha)
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["tenant"], "alpha")
        status, body, _ = self.harness.json_request("GET", "/api/whoami", key=self.beta)
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["tenant"], "beta")

        # malformed Authorization não cai para X-API-Key (fail closed)
        status, _, _ = self.harness.json_request(
            "GET", "/api/whoami", headers={"Authorization": "Basic x", "X-API-Key": self.alpha})
        self.assertEqual(status, 401)

    def test_workspaces_are_isolated_and_cross_paths_blocked(self):
        # alpha cria arquivo via aprovação explícita
        status, body, _ = self.harness.json_request(
            "POST", "/api/tools/call", key=self.alpha,
            body={"name": "write_file", "args": {"path": "alpha.txt", "content": "segredo-alpha"},
                  "session_id": "alpha-sess"})
        self.assertEqual(status, 200)
        self.assertEqual(body["error_code"], "approval_required")
        aid = body["details"]["approval_id"]

        # beta não pode aprovar aprovação de alpha
        status, body, _ = self.harness.json_request(
            "POST", "/api/approvals/approve", key=self.beta, body={"approval_id": aid})
        self.assertEqual(status, 404)
        self.assertFalse(body["ok"])
        self.assertEqual(body["details"]["reason"], "not_found")

        # alpha aprova e escreve
        status, body, _ = self.harness.json_request(
            "POST", "/api/approvals/approve", key=self.alpha, body={"approval_id": aid})
        self.assertTrue(body["ok"])
        status, body, _ = self.harness.json_request(
            "POST", "/api/tools/call", key=self.alpha,
            body={"name": "write_file", "args": {"path": "alpha.txt", "content": "segredo-alpha"},
                  "session_id": "alpha-sess", "approved_id": aid})
        self.assertTrue(body["ok"])
        alpha_root = self.manager.tenant_root("alpha")
        beta_root = self.manager.tenant_root("beta")
        self.assertEqual((alpha_root / "workspace" / "alpha.txt").read_text(encoding="utf-8"),
                         "segredo-alpha")
        self.assertFalse((beta_root / "workspace" / "alpha.txt").exists())

        # beta não lista workspace de alpha
        status, body, _ = self.harness.json_request(
            "POST", "/api/tools/call", key=self.beta,
            body={"name": "list_files", "args": {"path": "."}})
        self.assertTrue(body["ok"])
        names = [e["path"] for e in body["data"]["entries"]]
        self.assertNotIn("alpha.txt", names)

        # travessia relativa e absoluta bloqueada
        for path in ("../alpha/workspace/alpha.txt",
                     "../../alpha/workspace/alpha.txt",
                     str(alpha_root / "workspace" / "alpha.txt")):
            status, body, _ = self.harness.json_request(
                "POST", "/api/tools/call", key=self.beta,
                body={"name": "read_file", "args": {"path": path}})
            self.assertEqual(status, 200)
            self.assertFalse(body["ok"], path)
            self.assertIn(body["error_code"], {"path_escape", "invalid_path"})

        # escrita cruzada tentada por beta (com aprovação) não altera alpha
        status, body, _ = self.harness.json_request(
            "POST", "/api/tools/call", key=self.beta,
            body={"name": "write_file",
                  "args": {"path": "../../alpha/workspace/pwn.txt", "content": "pwn"}})
        aid2 = body["details"]["approval_id"]
        self.harness.json_request("POST", "/api/approvals/approve", key=self.beta,
                                  body={"approval_id": aid2})
        status, body, _ = self.harness.json_request(
            "POST", "/api/tools/call", key=self.beta,
            body={"name": "write_file",
                  "args": {"path": "../../alpha/workspace/pwn.txt", "content": "pwn"},
                  "approved_id": aid2})
        self.assertFalse(body["ok"])
        self.assertFalse((alpha_root / "workspace" / "pwn.txt").exists())
        self.assertEqual((alpha_root / "workspace" / "alpha.txt").read_text(encoding="utf-8"),
                         "segredo-alpha")

    def test_sessions_and_memory_are_isolated(self):
        status, body, _ = self.harness.json_request(
            "POST", "/api/chat", key=self.alpha,
            body={"message": "/lembrar segredo-memoria-alpha", "session_id": "alpha-sess"})
        self.assertEqual(status, 200)
        self.assertIn("Guardei", body["reply"])
        status, body, _ = self.harness.json_request(
            "POST", "/api/chat", key=self.beta,
            body={"message": "/memoria segredo-memoria-alpha", "session_id": "beta-sess"})
        self.assertIn("Nada encontrado", body["reply"])
        status, body, _ = self.harness.json_request(
            "POST", "/api/chat", key=self.alpha,
            body={"message": "/memoria segredo-memoria-alpha", "session_id": "alpha-sess"})
        self.assertIn("segredo-memoria-alpha", body["reply"])
        alpha_root = self.manager.tenant_root("alpha")
        beta_root = self.manager.tenant_root("beta")
        self.assertTrue(any((alpha_root / "memory").rglob("*.md")))
        self.assertFalse(any("segredo-memoria-alpha" in p.read_text(encoding="utf-8")
                             for p in (beta_root / "memory").rglob("*.md")))

    def test_api_key_never_appears_in_state_or_logs(self):
        self.harness.json_request("POST", "/api/chat", key=self.alpha,
                                  body={"message": "/status", "session_id": "alpha-sess"})
        self.harness.json_request("POST", "/api/tools/call", key=self.alpha,
                                  body={"name": "list_files", "args": {"path": "."}})
        self.harness.json_request("GET", "/api/whoami", key=self.beta)
        for path in self.base.rglob("*"):
            if path.is_file() and path.name != "tenants.json":
                text = path.read_text(encoding="utf-8", errors="ignore")
                self.assertNotIn(self.alpha, text, str(path))
                self.assertNotIn(self.beta, text, str(path))
        for item in self.manager.describe_tenants():
            self.assertNotIn("chave-", json.dumps(item))
        self.assertNotIn("chave-alpha", json.dumps(self.harness.manager.tenants["alpha"].__dict__, default=str))


if __name__ == "__main__":
    unittest.main()
