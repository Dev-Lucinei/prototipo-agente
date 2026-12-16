import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.tools import ToolContext, build_default_registry


def make_ws(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir()
    return ws


class WriteFileTests(unittest.TestCase):
    def test_write_file_creates_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("write_file", {"path": "a/b.txt", "content": "hello\n"}, ctx)
            self.assertTrue(r["ok"])
            self.assertEqual((ws / "a/b.txt").read_text(encoding="utf-8"), "hello\n")
            # no temp files left behind
            leftovers = list((ws / "a").glob(".tmp-*"))
            self.assertEqual(leftovers, [])

    def test_write_file_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("old", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("write_file", {"path": "f.txt", "content": "new"}, ctx)
            self.assertTrue(r["ok"])
            self.assertEqual((ws / "f.txt").read_text(encoding="utf-8"), "new")

    def test_write_outside_workspace_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("write_file", {"path": "../outside.txt", "content": "x"}, ctx)
            self.assertFalse(r["ok"])
            self.assertIn(r["error_code"], ("path_escape", "invalid_path"))

    def test_write_to_git_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / ".git").mkdir()
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("write_file", {"path": ".git/hooks/pre-commit", "content": "x"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "git_write_blocked")

    def test_write_sensitive_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("write_file", {"path": ".env", "content": "SECRET=1"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "sensitive_path")

    def test_write_symlink_escape_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "outside"
            outside.mkdir()
            link = ws / "linkdir"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("symlink not supported")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("write_file", {"path": "linkdir/x.txt", "content": "x"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "path_escape")


class EditFileTests(unittest.TestCase):
    def test_edit_exact_single_occurrence(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("hello world\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("edit_file", {"path": "f.txt", "old_string": "world", "new_string": "mundo"}, ctx)
            self.assertTrue(r["ok"])
            self.assertEqual((ws / "f.txt").read_text(encoding="utf-8"), "hello mundo\n")

    def test_edit_nonexistent_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("hello\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("edit_file", {"path": "f.txt", "old_string": "nope", "new_string": "x"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "not_found_match")

    def test_edit_duplicate_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("a\na\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("edit_file", {"path": "f.txt", "old_string": "a", "new_string": "b"}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "ambiguous_match")
            # file unchanged
            self.assertEqual((ws / "f.txt").read_text(encoding="utf-8"), "a\na\n")


class ApplyPatchTests(unittest.TestCase):
    def test_apply_patch_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
            patch = (
                "--- a/f.txt\n"
                "+++ b/f.txt\n"
                "@@ -1,3 +1,3 @@\n"
                " line1\n"
                "-line2\n"
                "+line2 changed\n"
                " line3\n"
            )
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("apply_patch", {"patch": patch}, ctx)
            self.assertTrue(r["ok"])
            self.assertEqual((ws / "f.txt").read_text(encoding="utf-8"), "line1\nline2 changed\nline3\n")

    def test_apply_patch_invalid_no_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("line1\nline2\n", encoding="utf-8")
            patch = (
                "--- a/f.txt\n"
                "+++ b/f.txt\n"
                "@@ -1,2 +1,2 @@\n"
                " line1\n"
                "-WRONG\n"
                "+line2 changed\n"
            )
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("apply_patch", {"patch": patch}, ctx)
            self.assertFalse(r["ok"])
            # unchanged
            self.assertEqual((ws / "f.txt").read_text(encoding="utf-8"), "line1\nline2\n")

    def test_apply_patch_multifile_no_partial_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("a1\na2\n", encoding="utf-8")
            (ws / "b.txt").write_text("b1\nb2\n", encoding="utf-8")
            patch = (
                "--- a/a.txt\n"
                "+++ b/a.txt\n"
                "@@ -1,2 +1,2 @@\n"
                " a1\n"
                "-a2\n"
                "+a2 changed\n"
                "--- a/b.txt\n"
                "+++ b/b.txt\n"
                "@@ -1,2 +1,2 @@\n"
                " b1\n"
                "-MISMATCH\n"
                "+b2 changed\n"
            )
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("apply_patch", {"patch": patch}, ctx)
            self.assertFalse(r["ok"])
            # neither file changed
            self.assertEqual((ws / "a.txt").read_text(encoding="utf-8"), "a1\na2\n")
            self.assertEqual((ws / "b.txt").read_text(encoding="utf-8"), "b1\nb2\n")

    def test_apply_patch_rejects_absolute_and_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("x\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            bad = (
                "--- a/../evil.txt\n"
                "+++ b/../evil.txt\n"
                "@@ -1 +1 @@\n"
                "-x\n"
                "+y\n"
            )
            r = reg.call("apply_patch", {"patch": bad}, ctx)
            self.assertFalse(r["ok"])

    def test_apply_patch_rejects_symlink_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            outside = root / "outside.txt"
            outside.write_text("secret\n", encoding="utf-8")
            link = ws / "link.txt"
            try:
                link.symlink_to(outside)
            except OSError:
                self.skipTest("symlink not supported")
            patch = (
                "--- a/link.txt\n"
                "+++ b/link.txt\n"
                "@@ -1 +1 @@\n"
                "-secret\n"
                "+pwned\n"
            )
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("apply_patch", {"patch": patch}, ctx)
            self.assertFalse(r["ok"])
            self.assertEqual(outside.read_text(encoding="utf-8"), "secret\n")


class DeleteMoveTests(unittest.TestCase):
    def test_delete_file_class_c(self):
        reg = build_default_registry()
        spec = reg.get("delete_file")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.action_class, "C")

    def test_move_file_class_c(self):
        reg = build_default_registry()
        spec = reg.get("move_file")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.action_class, "C")

    def test_delete_and_move_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("a", encoding="utf-8")
            (ws / "b.txt").write_text("b", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            r = reg.call("move_file", {"src": "a.txt", "dst": "moved.txt"}, ctx)
            self.assertTrue(r["ok"])
            self.assertFalse((ws / "a.txt").exists())
            self.assertEqual((ws / "moved.txt").read_text(), "a")
            r2 = reg.call("delete_file", {"path": "b.txt"}, ctx)
            self.assertTrue(r2["ok"])
            self.assertFalse((ws / "b.txt").exists())


if __name__ == "__main__":
    unittest.main()
