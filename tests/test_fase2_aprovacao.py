"""Fase 2 — aprovação de verdade: vínculo total, uso único, expiração,
rejeição real, [s] granular, bypass de ferramentas nativas fechado e
erro tipado do cérebro sem traceback na CLI."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from prototype_agent.daemon import AgentDaemon, make_server
from prototype_agent.model import (
    BrainQuotaExhausted, BrainTimeout, BrainUnavailable, MockBrain,
    OpenCodeBrain,
)
from prototype_agent.tool_loop import _approval_fingerprint
from prototype_agent.tools import ToolContext


def make_daemon(root: Path, **kw) -> AgentDaemon:
    (root / "workspace").mkdir(parents=True, exist_ok=True)
    return AgentDaemon(root, brain=MockBrain(), tool_mode="approve_writes", **kw)


class ApprovalBindingTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / "home"
        self.daemon = make_daemon(self.root)
        self.ws = self.root / "workspace"

    def tearDown(self):
        self.td.cleanup()

    def _pending_write(self, path="a.txt", content="oi", session="s1"):
        res = self.daemon.call_tool(
            "write_file", {"path": path, "content": content}, session_id=session)
        self.assertFalse(res["ok"], res)
        self.assertEqual(res["error_code"], "approval_required")
        return res["details"]["approval_id"]

    def test_fingerprint_vincula_todos_os_argumentos(self):
        ctx = ToolContext(workspace_root=self.ws)
        a = _approval_fingerprint("run_command", {"argv": ["echo", "inocente"], "cwd": "."}, ctx)
        b = _approval_fingerprint("run_command", {"argv": ["sh", "-c", "echo x > y"], "cwd": "."}, ctx)
        self.assertNotEqual(a, b)
        c = _approval_fingerprint("write_file", {"path": "a.txt", "content": "1"}, ctx)
        d = _approval_fingerprint("write_file", {"path": "a.txt", "content": "2"}, ctx)
        self.assertNotEqual(c, d)

    def test_args_trocados_zero_efeito(self):
        aid = self._pending_write()
        self.assertTrue(self.daemon.approve(aid)["approved"])
        res = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "TROCADO"},
            session_id="s1", approved_id=aid)
        self.assertFalse(res["ok"])
        self.assertFalse((self.ws / "a.txt").exists())

    def test_argv_trocado_zero_efeito(self):
        res = self.daemon.call_tool(
            "run_command", {"argv": ["echo", "inocente"], "cwd": "."}, session_id="s1")
        aid = res["details"]["approval_id"]
        self.daemon.approve(aid)
        res2 = self.daemon.call_tool(
            "run_command",
            {"argv": ["python3", "-c", "open('trocado.txt','w').write('x')"], "cwd": "."},
            session_id="s1", approved_id=aid)
        self.assertFalse(res2["ok"])
        self.assertFalse((self.ws / "trocado.txt").exists())

    def test_uso_unico_replay_zero_efeito(self):
        aid = self._pending_write()
        self.daemon.approve(aid)
        ok = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "oi"},
            session_id="s1", approved_id=aid)
        self.assertTrue(ok["ok"], ok)
        (self.ws / "a.txt").write_text("editado depois", encoding="utf-8")
        replay = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "oi"},
            session_id="s1", approved_id=aid)
        self.assertFalse(replay["ok"])
        self.assertEqual((self.ws / "a.txt").read_text(encoding="utf-8"),
                         "editado depois")

    def test_cross_session_zero_efeito(self):
        aid = self._pending_write(session="alice")
        self.daemon.approve(aid)
        res = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "oi"},
            session_id="bob", approved_id=aid)
        self.assertFalse(res["ok"])
        self.assertFalse((self.ws / "a.txt").exists())

    def test_cross_tenant_zero_efeito(self):
        other_root = Path(self.td.name) / "home2"
        other = make_daemon(other_root, tenant_id="outro")
        aid = self._pending_write()
        self.daemon.approve(aid)
        res = other.call_tool(
            "write_file", {"path": "a.txt", "content": "oi"},
            session_id="s1", approved_id=aid)
        self.assertFalse(res["ok"])
        self.assertFalse((other_root / "workspace" / "a.txt").exists())

    def test_rejeicao_real_e_aprovar_depois_falha(self):
        aid = self._pending_write()
        rej = self.daemon.reject(aid)
        self.assertTrue(rej["rejected"], rej)
        self.assertEqual(self.daemon.pending_approvals(), [])
        again = self.daemon.approve(aid)
        self.assertFalse(again["approved"])
        res = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "oi"},
            session_id="s1", approved_id=aid)
        self.assertFalse(res["ok"])
        self.assertFalse((self.ws / "a.txt").exists())

    def test_expiracao(self):
        daemon = make_daemon(Path(self.td.name) / "home-exp",
                             approval_ttl_seconds=0.05)
        res = daemon.call_tool("write_file", {"path": "a.txt", "content": "oi"},
                               session_id="s1")
        aid = res["details"]["approval_id"]
        time.sleep(0.08)
        self.assertEqual(daemon.pending_approvals(), [])
        self.assertFalse(daemon.approve(aid)["approved"])
        res2 = daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "oi"},
            session_id="s1", approved_id=aid)
        self.assertFalse(res2["ok"])
        self.assertFalse((Path(self.td.name) / "home-exp" / "workspace" / "a.txt").exists())

    def test_aprovacao_inexistente_nao_vira_sucesso(self):
        self.assertFalse(self.daemon.approve("apr-inexistente")["approved"])
        self.assertFalse(self.daemon.reject("apr-inexistente")["rejected"])
        res = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "oi"},
            session_id="s1", approved_id="apr-inexistente")
        self.assertFalse(res["ok"])
        self.assertFalse((self.ws / "a.txt").exists())

    def test_pendente_mostra_acao_exata_e_expiracao(self):
        self.daemon.call_tool(
            "run_command", {"argv": ["echo", "ola"], "cwd": "."}, session_id="s1")
        pending = self.daemon.pending_approvals()
        self.assertEqual(len(pending), 1)
        item = pending[0]
        self.assertEqual(item["tool"], "run_command")
        self.assertIn("echo", json.dumps(item))
        self.assertIn("expires_at", item)
        self.assertEqual(item["session_id"], "s1")
        self.assertEqual(item["tenant_id"], "default")

    def test_pendente_duplicado_idempotente(self):
        a = self._pending_write()
        b = self._pending_write()
        self.assertEqual(a, b)
        self.assertEqual(len(self.daemon.pending_approvals()), 1)

    def test_always_granular_mesma_ferramenta_alvo_sem_promover_modo(self):
        aid = self._pending_write(path="a.txt", content="1")
        res = self.daemon.approve(aid, always_allow=True)
        self.assertTrue(res["approved"], res)
        self.assertEqual(str(self.daemon.tool_mode), "approve_writes")
        ok = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "1"},
            session_id="s1", approved_id=aid)
        self.assertTrue(ok["ok"], ok)
        # mesmo alvo: sem nova aprovação
        ok2 = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "2"}, session_id="s1")
        self.assertTrue(ok2["ok"], ok2)
        # alvo diferente: pede aprovação
        other = self.daemon.call_tool(
            "write_file", {"path": "b.txt", "content": "2"}, session_id="s1")
        self.assertFalse(other["ok"])
        self.assertEqual(other["error_code"], "approval_required")
        # outra sessão: pede aprovação
        cross = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "3"}, session_id="bob")
        self.assertFalse(cross["ok"])

    def test_always_nunca_classe_c(self):
        (self.ws / "a.txt").write_text("x", encoding="utf-8")
        res = self.daemon.call_tool("delete_file", {"path": "a.txt"}, session_id="s1")
        aid = res["details"]["approval_id"]
        approved = self.daemon.approve(aid, always_allow=True)
        self.assertTrue(approved["approved"])
        ok = self.daemon.call_tool("delete_file", {"path": "a.txt"},
                                   session_id="s1", approved_id=aid)
        self.assertTrue(ok["ok"], ok)
        (self.ws / "a.txt").write_text("y", encoding="utf-8")
        again = self.daemon.call_tool("delete_file", {"path": "a.txt"}, session_id="s1")
        self.assertFalse(again["ok"])
        self.assertTrue((self.ws / "a.txt").exists())


class ApprovalHttpTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name) / "home"
        self.daemon = make_daemon(self.root)
        self.server = make_server(self.daemon, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.td.cleanup()

    def _post(self, path, payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_reject_endpoint_e_codigos(self):
        res = self.daemon.call_tool(
            "write_file", {"path": "a.txt", "content": "oi"}, session_id="s1")
        aid = res["details"]["approval_id"]
        status, body = self._post("/api/approvals/reject", {"approval_id": aid})
        self.assertEqual(status, 200, body)
        self.assertTrue(body["ok"])
        status, body = self._post("/api/approvals/approve", {"approval_id": aid})
        self.assertEqual(status, 409, body)
        self.assertFalse(body["ok"])
        status, body = self._post("/api/approvals/approve",
                                  {"approval_id": "apr-nada"})
        self.assertEqual(status, 404, body)
        self.assertFalse(body["ok"])

    def test_chat_reenvio_aprovado_idempotente(self):
        # /shell é classe C: pendente -> aprova -> reenvio executa 1 vez;
        # segundo reenvio idêntico não reexecuta (resposta cacheada).
        self.daemon.executor.enabled = True
        reply = self.daemon.chat("/shell hostname", session_id="s1")
        self.assertIn("approval_id=", reply)
        aid = reply.rsplit("approval_id=", 1)[1].strip()
        self.daemon.approve(aid)
        first = self.daemon.chat("/shell hostname", session_id="s1", approved_id=aid)
        second = self.daemon.chat("/shell hostname", session_id="s1", approved_id=aid)
        self.assertEqual(first, second)
        msgs = [m for m in self.daemon.session("s1").prompt_messages()
                if m.get("role") == "user"]
        # mensagem original + continuação aprovada, sem duplicar no replay
        self.assertEqual(len(msgs), 2)


class NativeToolsBypassTest(unittest.TestCase):
    def test_padrao_sem_ferramentas_nativas(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("OPENCODE_AGENT", None)
                brain = OpenCodeBrain(root)
            cmd = brain.build_command()
            self.assertIn("--agent", cmd)
            agent = cmd[cmd.index("--agent") + 1]
            config = json.loads((root / "opencode.json").read_text(encoding="utf-8"))
            perm = config["agent"][agent]["permission"]
            self.assertEqual(perm.get("*"), "deny")

    def test_agente_explicito_respeitado(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            brain = OpenCodeBrain(root, agent="meu_agente")
            cmd = brain.build_command()
            self.assertEqual(cmd[cmd.index("--agent") + 1], "meu_agente")
            self.assertFalse((root / "opencode.json").exists())

    def test_config_existente_preservada_e_mesclada(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "opencode.json").write_text(json.dumps(
                {"theme": "x", "agent": {"outro": {"mode": "primary"}}}),
                encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("OPENCODE_AGENT", None)
                brain = OpenCodeBrain(root)
            config = json.loads((root / "opencode.json").read_text(encoding="utf-8"))
            self.assertEqual(config["theme"], "x")
            self.assertIn("outro", config["agent"])
            self.assertEqual(
                config["agent"][brain.agent]["permission"]["*"], "deny")


class CliBrainErrorTest(unittest.TestCase):
    def _run_cli(self, exc):
        from prototype_agent import cli
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "home"
            (home / "workspace").mkdir(parents=True)
            daemon = AgentDaemon(home, brain=MockBrain())
            with mock.patch.object(cli, "AgentDaemon", return_value=daemon), \
                 mock.patch.object(daemon, "run_tool_task", side_effect=exc):
                import io
                from contextlib import redirect_stderr, redirect_stdout
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = cli.main(["--home", str(home), "--brain", "mock",
                                   "tool-task", "faça algo"])
                return rc, out.getvalue(), err.getvalue()

    def test_quota_sem_traceback_rc_correto(self):
        rc, out, err = self._run_cli(BrainQuotaExhausted("cota esgotada"))
        self.assertNotEqual(rc, 0)
        self.assertNotIn("Traceback", out + err)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["reason"], "brain_quota_exhausted")

    def test_timeout_e_indisponivel_sem_traceback(self):
        for exc, reason in [(BrainTimeout("demorou"), "brain_timeout"),
                            (BrainUnavailable("fora"), "brain_unavailable")]:
            rc, out, err = self._run_cli(exc)
            self.assertNotEqual(rc, 0)
            self.assertNotIn("Traceback", out + err)
            self.assertEqual(json.loads(out)["reason"], reason)


class AlwaysAllowCliReplTest(unittest.TestCase):
    def test_s_classe_c_nao_memoriza_e_b_granular(self):
        from prototype_agent import repl, terminal_ui
        colors = terminal_ui.Colors(enabled=False)
        spinner = terminal_ui.Spinner(enabled=False)
        import io
        answers = iter(["s", "r", "s"])
        approver = repl._make_approver(
            colors, spinner, io.StringIO(), lambda prompt="": next(answers))
        # classe C com [s]: aprova esta, não memoriza
        req_c = {"tool": "delete_file", "action_class": "C", "path": "a.txt"}
        self.assertTrue(approver(req_c)["approved"])
        self.assertFalse(approver(req_c)["approved"])  # perguntou de novo (r)
        # classe B mesmo alvo com [s]: memoriza só ferramenta+alvo
        req_b = {"tool": "write_file", "action_class": "B", "path": "a.txt"}
        self.assertTrue(approver(req_b)["approved"])
        self.assertTrue(approver(req_b)["approved"])  # sem perguntar
        # alvo diferente pergunta (sem respostas restantes -> erro vira negação
        # ou StopIteration; garantimos que não auto-aprova)
        try:
            res = approver({"tool": "write_file", "action_class": "B",
                            "path": "b.txt"})
            self.assertFalse(res["approved"])
        except StopIteration:
            pass


if __name__ == "__main__":
    unittest.main()
