import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.tools import ToolContext, build_default_registry


def make_ws(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir()
    return ws


class RunCommandTests(unittest.TestCase):
    def test_run_command_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("run_command", {"argv": ["echo", "hello"]}, ctx)
            self.assertTrue(r["ok"])
            self.assertEqual(r["data"]["exit_code"], 0)
            self.assertIn("hello", r["data"]["stdout"])

    def test_run_command_error_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("run_command", {"argv": ["sh", "-c", "exit 7"]}, ctx)
            # command executed but exit code non-zero: tool returns ok with exit_code, not tool failure
            self.assertTrue(r["ok"])
            self.assertEqual(r["data"]["exit_code"], 7)

    def test_run_command_timeout_kills_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws, command_timeout_seconds=1)
            start = time.monotonic()
            r = reg.call("run_command", {"argv": ["sh", "-c", "sleep 30"]}, ctx)
            elapsed = time.monotonic() - start
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "timeout")
            self.assertLess(elapsed, 10)

    def test_run_command_output_limited(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws, max_output_bytes=200)
            r = reg.call("run_command", {"argv": ["python3", "-c", "print('X'*5000)"]}, ctx)
            # saída excessiva é erro tipado (processo encerrado), não sucesso truncado
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "output_limit_exceeded")
            self.assertTrue(r["details"]["truncated"])
            self.assertLessEqual(len(r["details"]["stdout"].encode("utf-8")), 400)

    def test_run_command_no_shell_metacharacters(self):
        # sem shell: '*' não expande
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("a", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("run_command", {"argv": ["echo", "*"]}, ctx)
            self.assertTrue(r["ok"])
            self.assertEqual(r["data"]["stdout"].strip(), "*")

    def test_run_command_cwd_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("run_command", {"argv": ["pwd"], "cwd": "../"}, ctx)
            self.assertFalse(r["ok"])
            self.assertIn(r["error_code"], ("path_escape", "invalid_path"))

    def test_run_command_sanitizes_sensitive_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            # Set a secret in process env to ensure it is not leaked to child
            os.environ["TAMAKOSHI_TEST_SECRET"] = "super-secret"
            try:
                r = reg.call("run_command", {"argv": ["env"]}, ctx)
            finally:
                del os.environ["TAMAKOSHI_TEST_SECRET"]
            self.assertTrue(r["ok"])
            self.assertNotIn("super-secret", r["data"]["stdout"])
            self.assertNotIn("TAMAKOSHI_TEST_SECRET=super-secret", r["data"]["stdout"])


class RunShellTests(unittest.TestCase):
    def test_run_shell_class_c(self):
        reg = build_default_registry()
        spec = reg.get("run_shell")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.action_class, "C")

    def test_run_shell_runs(self):
        # tool itself executes when called; policy gate is responsible for approval
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("run_shell", {"command": "echo shell-ok"}, ctx)
            self.assertTrue(r["ok"])
            self.assertIn("shell-ok", r["data"]["stdout"])


if __name__ == "__main__":
    unittest.main()
