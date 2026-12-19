"""Fase 3 — execução e confinamento: bateria de segurança executável.

Cada teste prova zero efeito no caminho bloqueado.
"""
import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from prototype_agent.core import AgentHome, Session, validate_session_id
from prototype_agent.daemon import AgentDaemon, make_server
from prototype_agent.model import MockBrain, OpenCodeBrain
from prototype_agent.policy import ToolMode, evaluate_tool_call
from prototype_agent.tools import ToolContext, build_default_registry, is_sensitive_path


def make_home(root: Path) -> Path:
    home = root / "home"
    (home / "workspace").mkdir(parents=True)
    (home / "IDENTITY.md").write_text("# Kodama\n", encoding="utf-8")
    (home / "USER.md").write_text("# Lucinei\n", encoding="utf-8")
    return home


class RunCommandClassTests(unittest.TestCase):
    def test_run_command_is_class_c_even_full_access(self):
        spec = build_default_registry().get("run_command")
        self.assertEqual(spec.action_class, "C")
        decision = evaluate_tool_call("run_command", spec.action_class,
                                      ToolMode.FULL_ACCESS)
        self.assertFalse(decision.allowed)
        self.assertTrue(decision.requires_approval)

    def test_run_command_viable_with_approval_full_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain(),
                                 tool_mode="full_access")
            args = {"argv": ["python3", "-m", "unittest", "--help"], "cwd": "."}
            blocked = daemon.call_tool("run_command", args, session_id="s1")
            self.assertFalse(blocked["ok"])
            self.assertEqual(blocked["error_code"], "approval_required")
            approval_id = blocked["details"]["approval_id"]
            self.assertTrue(daemon.approve(approval_id)["approved"])
            done = daemon.call_tool("run_command", args, session_id="s1",
                                    approved_id=approval_id)
            self.assertTrue(done["ok"], done)
            self.assertEqual(done["data"]["exit_code"], 0)


class KillGroupTests(unittest.TestCase):
    def test_background_grandchild_killed_on_normal_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            ctx = ToolContext(workspace_root=ws, command_timeout_seconds=10)
            reg = build_default_registry()
            # filho em background criaria o marcador 1s depois do pai sair
            r = reg.call("run_shell", {
                "command": "(sleep 1; touch marcador.txt) & echo pronto"}, ctx)
            self.assertTrue(r["ok"], r)
            import time
            time.sleep(1.6)
            self.assertFalse((ws / "marcador.txt").exists())

    def test_nonzero_exit_never_reported_as_success_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = ToolContext(workspace_root=Path(tmp))
            r = build_default_registry().call(
                "run_command", {"argv": ["sh", "-c", "exit 7"]}, ctx)
            self.assertTrue(r["ok"])  # ferramenta executou; código é o dado
            self.assertEqual(r["data"]["exit_code"], 7)
            self.assertFalse(r["data"].get("timed_out"))


class EnvAllowlistTests(unittest.TestCase):
    def test_command_env_minimal_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = ToolContext(workspace_root=Path(tmp))
            env = {"OUTRO_TENANT_SECRET": "vaza", "GIT_DIR": "/tmp/outro",
                   "MINHA_VAR_QUALQUER": "vaza", "PATH": os.environ["PATH"]}
            with mock.patch.dict(os.environ, env, clear=False):
                r = build_default_registry().call(
                    "run_command", {"argv": ["env"]}, ctx)
            out = r["data"]["stdout"]
            self.assertNotIn("vaza", out)
            self.assertNotIn("GIT_DIR", out)
            self.assertIn("PATH=", out)

    def test_brain_env_only_allowlist_plus_own_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp))
            brain = OpenCodeBrain(
                home, binary="/bin/true",
                env_overrides={"MINHA_CHAVE_BYOK": "propria"})
            with mock.patch.dict(os.environ,
                                 {"OUTRO_TENANT_SECRET": "vaza",
                                  "GIT_WORK_TREE": "/tmp/x"}, clear=False):
                env = brain._subprocess_env()
            self.assertEqual(env.get("MINHA_CHAVE_BYOK"), "propria")
            self.assertNotIn("OUTRO_TENANT_SECRET", env)
            self.assertNotIn("GIT_WORK_TREE", env)
            self.assertIn("PATH", env)

    def test_git_env_and_hostile_config_neutralized(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "f.txt").write_text("a\n", encoding="utf-8")
            os.system(f"git -C {ws} init -q && git -C {ws} add f.txt")
            ctx = ToolContext(workspace_root=ws)
            with mock.patch.dict(os.environ, {"GIT_DIR": "/tmp/inexistente",
                                              "GIT_CONFIG_COUNT": "1",
                                              "GIT_CONFIG_KEY_0": "core.fsmonitor",
                                              "GIT_CONFIG_VALUE_0": "evil"},
                                 clear=False):
                r = build_default_registry().call("git_status", {}, ctx)
            self.assertTrue(r["ok"], r)


class SensitivePathTests(unittest.TestCase):
    def test_expanded_denylist(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            for name in (".envrc", "prod.env", "auth.json",
                         "terraform.tfstate", "kubeconfig", "token.txt",
                         ".git-credentials", "app.tfvars"):
                self.assertTrue(is_sensitive_path(ws / name, ws), name)
            self.assertFalse(is_sensitive_path(ws / ".env.example", ws))
            self.assertFalse(is_sensitive_path(ws / "main.py", ws))

    def test_git_unreadable_any_level_and_ci_write_sensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / ".git").mkdir()
            (ws / ".git" / "config").write_text("token=plantado\n")
            (ws / "sub" / ".git").mkdir(parents=True)
            (ws / "sub" / ".git" / "config").write_text("x\n")
            (ws / ".github" / "workflows").mkdir(parents=True)
            (ws / ".github" / "workflows" / "ci.yml").write_text("name: ci\n")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            for path in (".git/config", "sub/.git/config"):
                r = reg.call("read_file", {"path": path}, ctx)
                self.assertFalse(r["ok"], path)
                self.assertNotIn("plantado", json.dumps(r))
            w = reg.call("write_file",
                         {"path": "sub/.git/config", "content": "y"}, ctx)
            self.assertFalse(w["ok"])
            self.assertEqual((ws / "sub" / ".git" / "config").read_text(), "x\n")
            ci = reg.call("write_file",
                          {"path": ".github/workflows/ci.yml",
                           "content": "evil"}, ctx)
            self.assertFalse(ci["ok"])
            self.assertEqual(
                (ws / ".github" / "workflows" / "ci.yml").read_text(),
                "name: ci\n")
            # leitura de CI continua permitida
            read_ci = reg.call("read_file",
                               {"path": ".github/workflows/ci.yml"}, ctx)
            self.assertTrue(read_ci["ok"], read_ci)

    def test_ci_write_requires_class_c_approval_via_daemon(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp))
            wf = home / "workspace" / ".github" / "workflows"
            wf.mkdir(parents=True)
            (wf / "ci.yml").write_text("name: ci\n")
            daemon = AgentDaemon(home, brain=MockBrain(),
                                 tool_mode="full_access")
            args = {"path": ".github/workflows/ci.yml", "content": "novo\n"}
            blocked = daemon.call_tool("write_file", args, session_id="s1")
            self.assertEqual(blocked["error_code"], "approval_required")
            self.assertEqual((wf / "ci.yml").read_text(), "name: ci\n")
            daemon.approve(blocked["details"]["approval_id"])
            done = daemon.call_tool(
                "write_file", args, session_id="s1",
                approved_id=blocked["details"]["approval_id"])
            self.assertTrue(done["ok"], done)
            self.assertEqual((wf / "ci.yml").read_text(), "novo\n")

    def test_hardlink_to_outside_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "ws"
            ws.mkdir()
            outside = root / "segredo.txt"
            outside.write_text("plantado\n")
            try:
                os.link(outside, ws / "link.txt")
            except OSError:
                self.skipTest("hardlink não suportado")
            ctx = ToolContext(workspace_root=ws)
            r = build_default_registry().call(
                "read_file", {"path": "link.txt"}, ctx)
            self.assertFalse(r["ok"])
            self.assertNotIn("plantado", json.dumps(r))


class SymlinkLinkTests(unittest.TestCase):
    def _ws_with_link(self, root: Path):
        ws = root / "ws"
        ws.mkdir()
        target = ws / "alvo.txt"
        target.write_text("original\n")
        link = ws / "link.txt"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlink não suportado")
        return ws, target, link

    def test_delete_removes_link_not_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws, target, link = self._ws_with_link(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            r = build_default_registry().call(
                "delete_file", {"path": "link.txt"}, ctx)
            self.assertTrue(r["ok"], r)
            self.assertFalse(link.is_symlink())
            self.assertEqual(target.read_text(), "original\n")

    def test_write_and_move_refuse_link_target_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws, target, link = self._ws_with_link(Path(tmp))
            ctx = ToolContext(workspace_root=ws)
            reg = build_default_registry()
            w = reg.call("write_file",
                         {"path": "link.txt", "content": "novo"}, ctx)
            self.assertFalse(w["ok"])
            m = reg.call("move_file",
                         {"src": "link.txt", "dst": "outro.txt"}, ctx)
            self.assertFalse(m["ok"])
            self.assertEqual(target.read_text(), "original\n")
            self.assertTrue(link.is_symlink())


class SessionIdTests(unittest.TestCase):
    def test_validate_session_id(self):
        self.assertEqual(validate_session_id("default"), "default")
        self.assertEqual(validate_session_id("abc-123_X"), "abc-123_X")
        for bad in ("../fora", "a/b", "", "a b", ".oculto", "x" * 65,
                    None, 123, "a\\b"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                validate_session_id(bad)

    def test_session_traversal_blocked_no_path_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            with self.assertRaises(ValueError) as cm:
                Session(home, session_id="../../fora")
            self.assertNotIn(tmp, str(cm.exception))

    def test_daemon_call_tool_invalid_session_zero_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp))
            daemon = AgentDaemon(home, brain=MockBrain(),
                                 tool_mode="full_access")
            r = daemon.call_tool(
                "write_file", {"path": "x.txt", "content": "y"},
                session_id="../fora")
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "invalid_session_id")
            self.assertFalse((home / "workspace" / "x.txt").exists())


class LoopbackProtectionTests(unittest.TestCase):
    def _serve(self, tmp, **env):
        home = make_home(Path(tmp))
        daemon = AgentDaemon(home, brain=MockBrain())
        with mock.patch.dict(os.environ, env, clear=False):
            server = make_server(daemon, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return server.server_address[1]

    def _post(self, port, headers, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        payload = json.dumps(body or {"message": "oi",
                                       "session_id": "default"})
        conn.request("POST", "/api/chat", payload,
                     {"Content-Type": "application/json", **headers})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data

    def test_evil_host_and_origin_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = self._serve(tmp)
            status, _ = self._post(port, {"Host": "evil.example.com"})
            self.assertEqual(status, 403)
            status, _ = self._post(
                port, {"Origin": "https://evil.example.com"})
            self.assertEqual(status, 403)

    def test_local_legitimate_use_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = self._serve(tmp)
            status, _ = self._post(port, {})
            self.assertEqual(status, 200)
            status, _ = self._post(
                port, {"Origin": f"http://127.0.0.1:{port}"})
            self.assertEqual(status, 200)

    def test_local_token_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = self._serve(tmp, KODAMA_LOCAL_TOKEN="segredo-local")
            status, _ = self._post(port, {})
            self.assertEqual(status, 401)
            status, _ = self._post(
                port, {"Authorization": "Bearer segredo-local"})
            self.assertEqual(status, 200)

    def test_invalid_session_id_http_400(self):
        with tempfile.TemporaryDirectory() as tmp:
            port = self._serve(tmp)
            status, data = self._post(
                port, {}, {"message": "oi", "session_id": "../fora"})
            self.assertEqual(status, 400)
            self.assertNotIn(tmp.encode(), data)


if __name__ == "__main__":
    unittest.main()
