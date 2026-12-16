import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.tools import (
    ToolContext,
    ToolError,
    build_default_registry,
    err,
    ok,
)


def make_ws(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir()
    return ws


class ToolResultTests(unittest.TestCase):
    def test_ok_shape(self):
        self.assertEqual(ok({"x": 1}), {"ok": True, "data": {"x": 1}})

    def test_err_shape(self):
        r = err("bad", "nope", {"a": 1})
        self.assertEqual(r["ok"], False)
        self.assertEqual(r["error_code"], "bad")
        self.assertEqual(r["message"], "nope")
        self.assertEqual(r["details"], {"a": 1})


class ListFilesTests(unittest.TestCase):
    def test_lists_files_and_respects_gitignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("a", encoding="utf-8")
            (ws / "sub").mkdir()
            (ws / "sub" / "b.py").write_text("b", encoding="utf-8")
            (ws / "ignored.log").write_text("x", encoding="utf-8")
            (ws / ".gitignore").write_text("ignored.log\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("list_files", {"path": "."}, ctx)
            self.assertTrue(r["ok"])
            names = [e["path"] for e in r["data"]["entries"]]
            self.assertIn("a.txt", names)
            self.assertIn("sub/b.py", names)
            self.assertNotIn("ignored.log", names)

    def test_ignores_binary_and_does_not_follow_symlink_outside(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "outside"
            outside.mkdir()
            (outside / "secret.txt").write_text("segredo", encoding="utf-8")
            (ws / "bin.dat").write_bytes(b"\x00\x01\x02")
            # symlink to outside dir
            link = ws / "leak"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("symlink not supported")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("list_files", {"path": "."}, ctx)
            self.assertTrue(r["ok"])
            names = [e["path"] for e in r["data"]["entries"]]
            self.assertNotIn("leak/secret.txt", names)
            # binary files are ignored from listings by default
            self.assertNotIn("bin.dat", names)


class ReadFileTests(unittest.TestCase):
    def test_read_paginated_with_line_numbers(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("l1\nl2\nl3\nl4\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("read_file", {"path": "f.txt", "offset": 2, "limit": 2}, ctx)
            self.assertTrue(r["ok"])
            data = r["data"]
            self.assertEqual(data["start_line"], 2)
            self.assertIn("2: l2", data["content"])
            self.assertIn("3: l3", data["content"])
            self.assertNotIn("1: l1", data["content"])
            self.assertNotIn("4: l4", data["content"])
            self.assertTrue(data["truncated"])

    def test_read_binary_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "b.bin").write_bytes(b"abc\x00def")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("read_file", {"path": "b.bin"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "binary_file")

    def test_read_large_truncated_by_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "big.txt").write_text("x" * 5000, encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws, max_read_bytes=100)
            r = reg.call("read_file", {"path": "big.txt"}, ctx)
            self.assertTrue(r["ok"])
            self.assertTrue(r["data"]["truncated"])
            self.assertLessEqual(len(r["data"]["content"].encode("utf-8")), 200)

    def test_read_sensitive_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".env").write_text("SECRET=1\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("read_file", {"path": ".env"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "sensitive_path")

    def test_read_env_example_allowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".env.example").write_text("SECRET=\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("read_file", {"path": ".env.example"}, ctx)
            self.assertTrue(r["ok"])
            self.assertIn("SECRET=", r["data"]["content"])


class SearchTextTests(unittest.TestCase):
    def test_search_finds_and_no_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("hello world\nbye\n", encoding="utf-8")
            (ws / "b.txt").write_text("nothing here\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("search_text", {"pattern": "hello"}, ctx)
            self.assertTrue(r["ok"])
            self.assertTrue(any(m["path"] == "a.txt" for m in r["data"]["matches"]))
            r2 = reg.call("search_text", {"pattern": "zzzzzz"}, ctx)
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["data"]["matches"], [])

    def test_search_respects_gitignore_and_skips_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".gitignore").write_text("ignored/\n", encoding="utf-8")
            (ws / "ignored").mkdir()
            (ws / "ignored" / "x.txt").write_text("hello secret\n", encoding="utf-8")
            (ws / "ok.txt").write_text("hello ok\n", encoding="utf-8")
            (ws / "bin.dat").write_bytes(b"hello\x00bin")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("search_text", {"pattern": "hello"}, ctx)
            self.assertTrue(r["ok"])
            paths = [m["path"] for m in r["data"]["matches"]]
            self.assertIn("ok.txt", paths)
            self.assertNotIn("ignored/x.txt", paths)
            self.assertNotIn("bin.dat", paths)


class FindFilesTests(unittest.TestCase):
    def test_find_files_glob(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.py").write_text("a", encoding="utf-8")
            (ws / "b.txt").write_text("b", encoding="utf-8")
            (ws / "sub").mkdir()
            (ws / "sub" / "c.py").write_text("c", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("find_files", {"pattern": "*.py"}, ctx)
            self.assertTrue(r["ok"])
            paths = r["data"]["files"]
            self.assertIn("a.py", paths)
            self.assertIn("sub/c.py", paths)
            self.assertNotIn("b.txt", paths)


class GitToolsTests(unittest.TestCase):
    def _git(self, cwd, *args):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)

    def test_git_status_and_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            self._git(ws, "init")
            self._git(ws, "config", "user.email", "t@t.com")
            self._git(ws, "config", "user.name", "T")
            (ws / "f.txt").write_text("one\n", encoding="utf-8")
            self._git(ws, "add", "f.txt")
            self._git(ws, "commit", "-m", "init")
            (ws / "f.txt").write_text("two\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            s = reg.call("git_status", {}, ctx)
            self.assertTrue(s["ok"])
            self.assertIn("f.txt", s["data"]["stdout"])
            d = reg.call("git_diff", {}, ctx)
            self.assertTrue(d["ok"])
            self.assertIn("f.txt", d["data"]["stdout"])
            self.assertIn("+two", d["data"]["stdout"])

    def test_git_diff_no_hooks_no_external(self):
        # We can't fully prove absence, but we ensure it runs in a repo with a hook
        # that would fail if executed; the tool must not invoke hooks.
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            self._git(ws, "init")
            self._git(ws, "config", "user.email", "t@t.com")
            self._git(ws, "config", "user.name", "T")
            (ws / "f.txt").write_text("one\n", encoding="utf-8")
            self._git(ws, "add", "f.txt")
            self._git(ws, "commit", "-m", "init")
            (ws / "f.txt").write_text("two\n", encoding="utf-8")
            hook = ws / ".git" / "hooks" / "pre-commit"
            hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            hook.chmod(0o755)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            d = reg.call("git_diff", {}, ctx)
            self.assertTrue(d["ok"])  # diff should not trigger pre-commit


class PathSecurityTests(unittest.TestCase):
    def test_traversal_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "outside.txt"
            outside.write_text("nope", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("read_file", {"path": "../outside.txt"}, ctx)
            self.assertFalse(r["ok"])
            self.assertIn(r["error_code"], ("path_escape", "not_found", "invalid_path"))

    def test_symlink_escape_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "outside.txt"
            outside.write_text("nope", encoding="utf-8")
            link = ws / "link.txt"
            try:
                link.symlink_to(outside)
            except OSError:
                self.skipTest("symlink not supported")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("read_file", {"path": "link.txt"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "path_escape")


class PlanAndSubmitTests(unittest.TestCase):
    def test_update_plan_and_submit_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            p = reg.call("update_plan", {"steps": ["a", "b"], "status": "in_progress"}, ctx)
            self.assertTrue(p["ok"])
            self.assertEqual(p["data"]["steps"], ["a", "b"])
            s = reg.call("submit_result", {"status": "done", "summary": "ok"}, ctx)
            self.assertTrue(s["ok"])
            self.assertEqual(s["data"]["status"], "done")
            self.assertTrue(s["data"]["submitted"])


if __name__ == "__main__":
    unittest.main()
