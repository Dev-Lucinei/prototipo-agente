import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import MockBrain
from prototype_agent.tools import ToolContext, build_default_registry
from prototype_agent.tool_loop import ToolLoop, ToolLoopConfig, FakeToolBrain


class MockToolTaskTests(unittest.TestCase):
    def test_mock_tool_task_writes_file_verifiably(self):
        """Defeito 1: mock não pode fingir conclusão; deve executar ferramenta de verdade."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            daemon = AgentDaemon(root, brain=MockBrain(), tool_mode="approve_writes")
            # pre-approve? approve_writes requires approval for B writes.
            # Use approver that approves to simulate explicit approval.
            def approver(req):
                return {"approved": True, "approval_id": "apr-test"}
            result = daemon.run_tool_task(
                "WRITE_FILE path=ola.txt content=hello",
                mode="approve_writes",
                approver=approver,
                max_iterations=6,
            )
            self.assertEqual(result["status"], "done")
            self.assertTrue(result["submitted"])
            target = root / "workspace" / "ola.txt"
            self.assertTrue(target.exists(), "arquivo deveria ter sido criado pelo tool loop")
            self.assertEqual(target.read_text(encoding="utf-8"), "hello")

    def test_mock_tool_task_blocks_when_cannot_execute_verifiably(self):
        """Defeito 1: tarefa não determinística => blocked declarado, nunca 'done' fingido."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            daemon = AgentDaemon(root, brain=MockBrain(), tool_mode="approve_writes")
            result = daemon.run_tool_task("faça algo vago", mode="approve_writes", max_iterations=4)
            self.assertEqual(result["status"], "blocked")
            self.assertNotEqual(result["status"], "done")
            self.assertIn("não consegue executar esta tarefa de forma verificável", result["summary"])
            # não criou nenhum arquivo (nenhum efeito colateral)
            self.assertEqual(list((root / "workspace").iterdir()), [])
            # não fingiu conclusão bem-sucedida
            self.assertNotEqual(result["summary"], "faça algo vago")

    def test_cli_tool_task_mock_creates_file(self):
        """Defeito 1 via CLI: cria arquivo real ou bloqueia declarado."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            env = os.environ.copy()
            # need to run from repo
            repo = Path(__file__).resolve().parent.parent
            cmd = [sys.executable, "-m", "prototype_agent", "--home", str(root), "--brain", "mock",
                   "--tool-mode", "full_access", "tool-task", "WRITE_FILE path=from_cli.txt content=ok"]
            # use run.py
            cmd = [sys.executable, str(repo / "run.py"), "--home", str(root), "--brain", "mock",
                   "--tool-mode", "full_access", "tool-task", "WRITE_FILE path=from_cli.txt content=ok"]
            proc = subprocess.run(cmd, cwd=str(repo), capture_output=True, text=True, env=env)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["status"], "done")
            self.assertTrue((root / "workspace" / "from_cli.txt").exists())
            self.assertEqual((root / "workspace" / "from_cli.txt").read_text(encoding="utf-8"), "ok")


class ApprovalDenialStopsLoopTests(unittest.TestCase):
    def test_approval_denied_stops_immediately(self):
        """Defeito 2: negação explícita encerra tipado, sem gastar iterações."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            registry = build_default_registry()
            brain = FakeToolBrain(responses=[
                {"tool_calls": [{"name": "write_file", "args": {"path": "x.txt", "content": "nope"}}]},
                {"tool_calls": [{"name": "write_file", "args": {"path": "x.txt", "content": "nope"}}]},
                {"tool_calls": [{"name": "write_file", "args": {"path": "x.txt", "content": "nope"}}]},
            ])
            def approver(req):
                return {"approved": False, "reason": "negado pelo teste", "approval_id": "apr-deny"}
            ctx = ToolContext(workspace_root=root / "workspace")
            loop = ToolLoop(registry=registry, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode="approve_writes", max_iterations=8, approver=approver))
            result = loop.run("escreva x")
            self.assertEqual(result.status, "blocked")
            self.assertIn("approval_denied", result.summary)
            self.assertIn("write_file", result.summary)
            self.assertIn("apr-deny", result.summary)
            self.assertFalse(result.submitted)
            self.assertEqual(result.iterations, 1, "deve encerrar na primeira iteração")
            self.assertEqual(len(brain.calls), 1, "não deve repetir chamada após negação")
            self.assertFalse((root / "workspace" / "x.txt").exists())

    def test_missing_approver_stops_immediately(self):
        """Defeito 2: sem aprovador => blocked tipado imediato."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            registry = build_default_registry()
            brain = FakeToolBrain(responses=[
                {"tool_calls": [{"name": "write_file", "args": {"path": "y.txt", "content": "nope"}}]},
                {"tool_calls": [{"name": "write_file", "args": {"path": "y.txt", "content": "nope"}}]},
            ])
            ctx = ToolContext(workspace_root=root / "workspace")
            loop = ToolLoop(registry=registry, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode="approve_writes", max_iterations=8, approver=None))
            result = loop.run("escreva y")
            self.assertEqual(result.status, "blocked")
            self.assertIn("approval_denied", result.summary)
            self.assertFalse(result.submitted)
            self.assertEqual(result.iterations, 1)
            self.assertEqual(len(brain.calls), 1)
            self.assertFalse((root / "workspace" / "y.txt").exists())

    def test_pending_approval_does_not_block_loop(self):
        """Fluxo daemon UI: pending approval continua como observação (não negação)."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            registry = build_default_registry()
            brain = FakeToolBrain(responses=[
                {"tool_calls": [{"name": "write_file", "args": {"path": "z.txt", "content": "nope"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "aguardando aprovação"}}]},
            ])
            def approver(req):
                return {"approved": False, "pending": True, "approval_id": "apr-pend", "reason": "aprovação pendente"}
            ctx = ToolContext(workspace_root=root / "workspace")
            loop = ToolLoop(registry=registry, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode="approve_writes", max_iterations=8, approver=approver))
            result = loop.run("escreva z")
            # pending is not a denial: model gets observation and can submit blocked
            self.assertEqual(result.status, "blocked")
            self.assertTrue(result.submitted)
            self.assertEqual(result.iterations, 2)
            self.assertFalse((root / "workspace" / "z.txt").exists())


if __name__ == "__main__":
    unittest.main()
