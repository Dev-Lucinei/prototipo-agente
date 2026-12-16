import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.tools import ToolContext, build_default_registry


class CwdNormalizationTests(unittest.TestCase):
    def test_run_command_normalizes_workspace_cwd(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "workspace").mkdir()
            (root / "workspace" / "x.txt").write_text("ok", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=root / "workspace")
            # model sometimes passes cwd="workspace" thinking workspace is a subdir
            res = reg.call("run_command", {"argv": ["ls"], "cwd": "workspace"}, ctx)
            self.assertTrue(res["ok"], res)
            self.assertIn("x.txt", res["data"]["stdout"])

    def test_run_command_workspace_dot_subpath(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "workspace"
            (ws / "sub").mkdir(parents=True)
            (ws / "sub" / "a.txt").write_text("a", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            res = reg.call("run_command", {"argv": ["ls"], "cwd": "workspace/sub"}, ctx)
            self.assertTrue(res["ok"], res)
            self.assertIn("a.txt", res["data"]["stdout"])


if __name__ == "__main__":
    unittest.main()
