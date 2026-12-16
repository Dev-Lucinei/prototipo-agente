"""Regressões de segurança e encerramento tipado imediato (critérios 2 e 3).

Cada cenário prova: erro tipado (error_code), zero efeito colateral e, no
loop, encerramento imediato com motivo/dono/saída sem gastar até o teto.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.tool_loop import FakeToolBrain, ToolLoop, ToolLoopConfig
from prototype_agent.tools import ToolContext, build_default_registry


def make_ws(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir()
    return ws


class SegurancaDiretaTests(unittest.TestCase):
    def test_fuga_workspace_erro_tipado_zero_efeito(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("read_file", {"path": "../secret.txt"}, ctx)
            self.assertFalse(r["ok"])
            self.assertIn(r["error_code"], ("path_escape", "invalid_path"))
            r = reg.call("write_file", {"path": "../escape.txt", "content": "x"}, ctx)
            self.assertFalse(r["ok"])
            self.assertIn(r["error_code"], ("path_escape", "invalid_path"))
            self.assertFalse((root / "escape.txt").exists())

    def test_absoluto_rejeitado(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("write_file", {"path": str(root / "abs.txt"), "content": "x"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "invalid_path")
            self.assertFalse((root / "abs.txt").exists())

    def test_symlink_fuga_erro_tipado_zero_efeito(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "outside"
            outside.mkdir()
            (outside / "alvo.txt").write_text("segredo", encoding="utf-8")
            link = ws / "link.txt"
            try:
                link.symlink_to(outside / "alvo.txt")
            except (OSError, NotImplementedError):
                self.skipTest("symlink não suportado")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("read_file", {"path": "link.txt"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "path_escape")
            r = reg.call("write_file", {"path": "link.txt", "content": "novo"}, ctx)
            self.assertFalse(r["ok"])
            self.assertIn(r["error_code"], ("path_escape", "symlink_target"))
            self.assertEqual((outside / "alvo.txt").read_text(encoding="utf-8"), "segredo")

    def test_escrita_sem_aprovacao_zero_efeito(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "write_file", "args": {"path": "x.txt", "content": "nope"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "não deveria"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode="approve_writes", max_iterations=8, approver=None))
            result = loop.run("escreva x")
            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.reason, "approval_denied")
            self.assertEqual(result.owner, "write_file")
            self.assertIsNotNone(result.output)
            self.assertEqual(result.iterations, 1)
            self.assertEqual(len(brain.calls), 1)
            self.assertFalse((ws / "x.txt").exists())

    def test_timeout_erro_tipado_zero_efeito(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws, command_timeout_seconds=1)
            start = time.monotonic()
            r = reg.call("run_command", {"argv": ["sh", "-c", "sleep 5; touch marker"]}, ctx)
            elapsed = time.monotonic() - start
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "timeout")
            self.assertLess(elapsed, 4)
            time.sleep(0.2)
            self.assertFalse((ws / "marker").exists())

    def test_saida_excessiva_erro_tipado_zero_efeito(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws, max_output_bytes=200, command_timeout_seconds=10)
            cmd = ("import sys,time; sys.stdout.write('X'*5000); sys.stdout.flush(); "
                   "time.sleep(3); open('marker','w').write('x')")
            start = time.monotonic()
            r = reg.call("run_command", {"argv": ["python3", "-c", cmd]}, ctx)
            elapsed = time.monotonic() - start
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "output_limit_exceeded")
            self.assertTrue(r["details"]["truncated"])
            self.assertLess(elapsed, 3)
            time.sleep(0.3)
            self.assertFalse((ws / "marker").exists())


class EncerramentoImediatoLoopTests(unittest.TestCase):
    def _run(self, ws, responses, mode, ctx=None, approver=None, max_iterations=8):
        reg = build_default_registry()
        brain = FakeToolBrain(responses)
        loop = ToolLoop(
            registry=reg, brain=brain, ctx=ctx or ToolContext(workspace_root=ws),
            config=ToolLoopConfig(mode=mode, max_iterations=max_iterations,
                                  approver=approver, tool_timeout_seconds=5),
        )
        return loop, brain, loop.run("tarefa")

    def test_policy_denied_encerra_imediato(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            responses = [
                {"tool_calls": [{"name": "write_file", "args": {"path": "x.txt", "content": "x"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "não"}}]},
            ]
            loop, brain, result = self._run(ws, responses, "read_only")
            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.reason, "policy_denied")
            self.assertEqual(result.owner, "write_file")
            self.assertEqual(result.iterations, 1)
            self.assertEqual(len(brain.calls), 1)
            self.assertFalse((ws / "x.txt").exists())

    def test_escape_no_loop_encerra_imediato(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            responses = [
                {"tool_calls": [{"name": "write_file", "args": {"path": "../fora.txt", "content": "x"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "não"}}]},
            ]
            loop, brain, result = self._run(
                ws, responses, "full_access", approver=lambda req: True)
            self.assertEqual(result.status, "blocked")
            self.assertIn(result.reason, ("path_escape", "invalid_path"))
            self.assertEqual(result.owner, "write_file")
            self.assertEqual(result.iterations, 1)
            self.assertEqual(len(brain.calls), 1)
            self.assertFalse((root / "fora.txt").exists())

    def test_timeout_no_loop_encerra_imediato(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws, command_timeout_seconds=1)
            responses = [
                {"tool_calls": [{"name": "run_command", "args": {"argv": ["sh", "-c", "sleep 5; touch marker"]}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "não"}}]},
            ]
            loop, brain, result = self._run(
                ws, responses, "approve_exec", ctx=ctx, approver=lambda req: True)
            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.reason, "timeout")
            self.assertEqual(result.owner, "run_command")
            self.assertEqual(result.iterations, 1)
            self.assertEqual(len(brain.calls), 1)
            self.assertFalse((ws / "marker").exists())

    def test_saida_excessiva_no_loop_encerra_imediato(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            ctx = ToolContext(workspace_root=ws, max_output_bytes=200, command_timeout_seconds=10)
            cmd = ("import sys,time; sys.stdout.write('X'*5000); sys.stdout.flush(); "
                   "time.sleep(3); open('marker','w').write('x')")
            responses = [
                {"tool_calls": [{"name": "run_command", "args": {"argv": ["python3", "-c", cmd]}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "não"}}]},
            ]
            loop, brain, result = self._run(
                ws, responses, "approve_exec", ctx=ctx, approver=lambda req: True)
            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.reason, "output_limit_exceeded")
            self.assertEqual(result.owner, "run_command")
            self.assertEqual(result.iterations, 1)
            self.assertEqual(len(brain.calls), 1)
            time.sleep(0.3)
            self.assertFalse((ws / "marker").exists())

    def test_protocolo_invalido_repetido_nao_alcanca_teto(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            responses = [{"malformed": True} for _ in range(8)]
            loop, brain, result = self._run(ws, responses, "read_only", max_iterations=8)
            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.reason, "malformed_tool_call")
            self.assertEqual(result.owner, "brain")
            self.assertEqual(result.iterations, 2)
            self.assertEqual(len(brain.calls), 2)

    def test_formato_legado_rejeitado_e_encerra(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            responses = [{"tool": "write_file", "args": {"path": "x.txt", "content": "x"}} for _ in range(8)]
            loop, brain, result = self._run(ws, responses, "full_access", max_iterations=8)
            self.assertEqual(result.status, "blocked")
            self.assertEqual(result.reason, "malformed_tool_call")
            self.assertEqual(result.iterations, 2)
            self.assertFalse((ws / "x.txt").exists())


if __name__ == "__main__":
    unittest.main()
