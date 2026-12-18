import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.policy import ActionClass, ToolMode, evaluate_tool_call
from prototype_agent.tools import ToolContext, build_default_registry
from prototype_agent.tool_loop import FakeToolBrain, ToolLoop, ToolLoopConfig


def make_ws(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir()
    return ws


class RegressaoAchadosTests(unittest.TestCase):
    def test_1_read_only_nega_sensivel_mesmo_com_aprovacao(self):
        d = evaluate_tool_call("read_file", "A", ToolMode.READ_ONLY, sensitive=True, approved=True)
        self.assertFalse(d.allowed)
        d2 = evaluate_tool_call("read_file", "A", "read-only", sensitive=True, approved=True)
        self.assertFalse(d2.allowed)

    def test_2_fingerprint_apply_patch_muda_quando_arquivo_muda(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("line1\nline2\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            patch = (
                "--- a/f.txt\n+++ b/f.txt\n@@ -1,2 +1,2 @@\n line1\n-line2\n+line2 changed\n"
            )
            # approval granted but file changes between approval and execution
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "apply_patch", "args": {"patch": patch}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "blocked"}}]},
            ])
            def approver(req):
                # mutate target after fingerprint capture point? approver is called after fingerprint
                (ws / "f.txt").write_text("line1\nHACKED\n", encoding="utf-8")
                return True
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_WRITES, approver=approver))
            result = loop.run("patch")
            # file must not become patched over hacked content
            content = (ws / "f.txt").read_text(encoding="utf-8")
            self.assertIn("HACKED", content)
            self.assertNotIn("line2 changed", content)

    def test_3_patch_em_arquivo_sensivel_pede_aprovacao_classe_c(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".env.example").write_text("SECRET=\n", encoding="utf-8")
            # .env is sensitive
            (ws / ".env").write_text("SECRET=old\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            patch = (
                "--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-SECRET=old\n+SECRET=new\n"
            )
            seen = {}
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "apply_patch", "args": {"patch": patch}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "blocked"}}]},
            ])
            def approver(req):
                seen.update(req)
                return False
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.FULL_ACCESS, approver=approver))
            loop.run("patch")
            self.assertEqual(seen.get("action_class"), "C")
            self.assertTrue(seen.get("sensitive"))

    def test_4_list_files_e_find_files_omitem_sensiveis(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
            (ws / ".env.example").write_text("SECRET=\n", encoding="utf-8")
            (ws / "ok.txt").write_text("ok\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            lf = reg.call("list_files", {"path": "."}, ctx)
            names = [e["path"] for e in lf["data"]["entries"]]
            self.assertNotIn(".env", names)
            self.assertIn(".env.example", names)
            ff = reg.call("find_files", {"pattern": "*"}, ctx)
            files = ff["data"]["files"]
            self.assertNotIn(".env", files)
            self.assertIn(".env.example", files)

    def test_5_newline_final_preservado_em_write_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            # write sem newline final
            reg.call("write_file", {"path": "a.txt", "content": "no-nl"}, ctx)
            self.assertEqual((ws / "a.txt").read_bytes(), b"no-nl")
            # edit preserva ausencia de newline final
            (ws / "b.txt").write_text("hello world", encoding="utf-8")  # no nl
            reg.call("edit_file", {"path": "b.txt", "old_string": "world", "new_string": "there"}, ctx)
            self.assertEqual((ws / "b.txt").read_bytes(), b"hello there")

    def test_6_fingerprint_hash_real_detecta_mudanca(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("v1", encoding="utf-8")
            from prototype_agent.tool_loop import _hash_file, _approval_fingerprint
            ctx = ToolContext(workspace_root=ws)
            h1 = _hash_file(ws / "f.txt")
            self.assertIsNotNone(h1)
            fp1 = _approval_fingerprint("edit_file", {"path": "f.txt"}, ctx)
            (ws / "f.txt").write_text("v2", encoding="utf-8")
            fp2 = _approval_fingerprint("edit_file", {"path": "f.txt"}, ctx)
            self.assertNotEqual(fp1, fp2)

    def test_7_write_sensivel_negado_em_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".env").write_text("SECRET=old\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "write_file", "args": {"path": ".env", "content": "SECRET=new\n"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "blocked"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.READ_ONLY, approver=lambda req: True))
            loop.run("write")
            self.assertEqual((ws / ".env").read_text(encoding="utf-8"), "SECRET=old\n")

    def test_8_git_diff_redige_sensivel(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=ws, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "T"], cwd=ws, check=True, capture_output=True)
            (ws / ".env.example").write_text("SECRET=\n", encoding="utf-8")
            (ws / "ok.txt").write_text("ok\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=ws, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True, capture_output=True)
            # create a sensitive file that is tracked? better: tracked .env.example changed is fine,
            # but .env should not leak. Simulate .env being tracked in this test repo.
            (ws / ".env").write_text("SECRET=TOPSECRET\n", encoding="utf-8")
            subprocess.run(["git", "add", "-f", ".env"], cwd=ws, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "add env"], cwd=ws, check=True, capture_output=True)
            (ws / ".env").write_text("SECRET=TOPSECRET2\n", encoding="utf-8")
            (ws / "ok.txt").write_text("ok2\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            d = reg.call("git_diff", {}, ctx)
            self.assertTrue(d["ok"])
            self.assertNotIn("TOPSECRET", d["data"]["stdout"])
            self.assertIn("ok2", d["data"]["stdout"])

    def test_9_argv_mascarado_no_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            log_path = Path(tmp) / "events.jsonl"
            from prototype_agent.events import EventLog
            elog = EventLog(log_path)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "run_command", "args": {"argv": ["echo", "SUPER_SECRET_TOKEN_123"]}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "ok"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_EXEC, event_log=elog))
            loop.run("run")
            raw = log_path.read_text(encoding="utf-8")
            # argv content must not appear as raw full string in log entry
            self.assertNotIn("SUPER_SECRET_TOKEN_123", raw)

    def test_10_modos_hifen_aceitos(self):
        for mode in ("read-only", "approve-writes", "approve-exec", "full-access"):
            d = evaluate_tool_call("read_file", "A", mode, sensitive=False, approved=False)
            self.assertTrue(d.allowed, (mode, d.reason))

    def test_11_timeout_aplicado_durante_execucao(self):
        # tool loop enforces timeout while waiting; run_command enforces its own too
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws, command_timeout_seconds=1)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "run_command", "args": {"argv": ["sh", "-c", "sleep 30"]}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "timeout"}}]},
            ])
            import time
            start = time.monotonic()
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_EXEC, tool_timeout_seconds=1))
            loop.run("run")
            elapsed = time.monotonic() - start
            self.assertLess(elapsed, 8)


if __name__ == "__main__":
    unittest.main()
