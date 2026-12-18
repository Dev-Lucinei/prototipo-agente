"""Demonstração da camada de ferramentas (read-only no repo real + edição/execução em repo temporário)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from prototype_agent.policy import ToolMode
from prototype_agent.tool_loop import FakeToolBrain, ToolLoop, ToolLoopConfig
from prototype_agent.tools import ToolContext, build_default_registry


def show(title, obj):
    print(f"\n=== {title} ===")
    print(json.dumps(obj, ensure_ascii=False, indent=2)[:4000])


def main():
    reg = build_default_registry()

    # 1) Explorar repo real em read-only
    real_root = ROOT
    ctx = ToolContext(workspace_root=real_root)
    # chamadas diretas (read-only)
    show("list_files(.)", reg.call("list_files", {"path": "."}, ctx))
    show("search_text('ToolLoop')", reg.call("search_text", {"pattern": "ToolLoop", "path": "prototype_agent"}, ctx))
    show("git_status", reg.call("git_status", {}, ctx))
    show("read_file(README.md, 1-20)", reg.call("read_file", {"path": "README.md", "offset": 1, "limit": 20}, ctx))

    # loop em read-only no repo real
    brain = FakeToolBrain([
        {"tool_calls": [{"name": "search_text", "args": {"pattern": "def run_tool_task", "path": "prototype_agent"}}]},
        {"tool_calls": [{"name": "read_file", "args": {"path": "prototype_agent/daemon.py", "offset": 1, "limit": 40}}]},
        {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "exploração read-only concluída"}}]},
    ])
    loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.READ_ONLY, max_iterations=6))
    result = loop.run("Explore o repo e encontre run_tool_task")
    show("loop read-only result", {"status": result.status, "summary": result.summary, "iterations": result.iterations, "submitted": result.submitted})

    # 2) Edição + execução em repo Git temporário (sem commitar alteração demonstrativa)
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "repo"
        ws.mkdir()
        subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "demo@example.com"], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Demo"], cwd=ws, check=True, capture_output=True)
        (ws / "calc.py").write_text("def add(a,b):\n    return a-b\n", encoding="utf-8")
        (ws / "test_calc.py").write_text(
            "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=ws, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True, capture_output=True)

        ctx2 = ToolContext(workspace_root=ws)
        show("temp git_status (clean)", reg.call("git_status", {}, ctx2))
        show("temp search_text('return a-b')", reg.call("search_text", {"pattern": "return a-b"}, ctx2))

        # editar
        show("edit_file", reg.call("edit_file", {"path": "calc.py", "old_string": "return a-b", "new_string": "return a+b"}, ctx2))
        # executar testes
        show("run_command pytest-like (unittest)", reg.call("run_command", {"argv": ["python3", "-m", "unittest", "discover", "-s", ".", "-p", "test_*.py"]}, ctx2))
        # diff
        show("git_diff", reg.call("git_diff", {}, ctx2))
        show("temp git_status (modified, not committed)", reg.call("git_status", {}, ctx2))
        # demonstra que não houve commit da alteração demonstrativa
        log = subprocess.run(["git", "log", "--oneline"], cwd=ws, capture_output=True, text=True)
        show("git log (sem commit da alteração)", {"stdout": log.stdout.strip()})

    print("\n=== DEMO OK ===")


if __name__ == "__main__":
    main()
