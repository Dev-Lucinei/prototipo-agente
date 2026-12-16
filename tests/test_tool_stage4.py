import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.policy import ActionClass, ToolMode, evaluate_tool_call
from prototype_agent.tools import ToolContext, build_default_registry
from prototype_agent.tool_loop import (
    ToolCallRequest,
    ToolLoop,
    ToolLoopConfig,
    FakeToolBrain,
)


def make_ws(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir()
    return ws


class PolicyMatrixTests(unittest.TestCase):
    def test_matrix_a_b_c_x_modes(self):
        # (mode, class, sensitive) -> (allowed, requires_approval)
        cases = [
            # read-only
            (ToolMode.READ_ONLY, "A", False, True, False),
            (ToolMode.READ_ONLY, "B", False, False, False),
            (ToolMode.READ_ONLY, "C", False, False, False),
            (ToolMode.READ_ONLY, "A", True, False, False),  # sensitive always denied in read-only
            # approve-writes (default)
            (ToolMode.APPROVE_WRITES, "A", False, True, False),
            (ToolMode.APPROVE_WRITES, "B", False, False, True),
            (ToolMode.APPROVE_WRITES, "C", False, False, True),
            (ToolMode.APPROVE_WRITES, "A", True, False, True),
            # approve-exec
            (ToolMode.APPROVE_EXEC, "A", False, True, False),
            (ToolMode.APPROVE_EXEC, "B", False, True, False),  # write B auto
            (ToolMode.APPROVE_EXEC, "C", False, False, True),
            (ToolMode.APPROVE_EXEC, "B", True, False, True),  # sensitive escalates
            # full-access
            (ToolMode.FULL_ACCESS, "A", False, True, False),
            (ToolMode.FULL_ACCESS, "B", False, True, False),
            (ToolMode.FULL_ACCESS, "C", False, False, True),  # C still needs approval
            (ToolMode.FULL_ACCESS, "A", True, False, True),  # sensitive still blocked
        ]
        for mode, cls, sensitive, allowed, needs_approval in cases:
            with self.subTest(mode=mode.value, cls=cls, sensitive=sensitive):
                d = evaluate_tool_call("some_tool", cls, mode, sensitive=sensitive, approved=False)
                self.assertEqual(d.allowed, allowed, d)
                self.assertEqual(d.requires_approval, needs_approval, d)

    def test_invalid_mode_fails_safe(self):
        d = evaluate_tool_call("x", "A", "bogus", sensitive=False, approved=False)
        self.assertFalse(d.allowed)
        self.assertTrue(d.requires_approval or d.action_class == ActionClass.C)

    def test_sensitive_never_bypassed_by_full_access(self):
        d = evaluate_tool_call("read_file", "A", ToolMode.FULL_ACCESS, sensitive=True, approved=False)
        self.assertFalse(d.allowed)

    def test_approval_allows_c(self):
        d = evaluate_tool_call("run_shell", "C", ToolMode.APPROVE_WRITES, sensitive=False, approved=True)
        self.assertTrue(d.allowed)


class ToolLoopTests(unittest.TestCase):
    def test_malformed_call_returns_structured_observation_and_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("hello\n", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            # First response: malformed (not a valid tool call envelope / bad args)
            # Second: valid read, Third: submit
            brain = FakeToolBrain([
                {"malformed": True, "content": "not json tool call"},
                {"tool_calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "ok"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.READ_ONLY))
            result = loop.run("read a.txt")
            self.assertEqual(result.status, "done")
            # malformed was reported as observation
            observations = [o for o in result.observations if o.get("error_code") == "malformed_tool_call"]
            self.assertTrue(observations)

    def test_unknown_tool_returns_structured_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "nope_tool", "args": {}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "unknown"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.READ_ONLY))
            result = loop.run("x")
            self.assertEqual(result.status, "blocked")
            obs = result.observations[0]
            self.assertFalse(obs["ok"])
            self.assertEqual(obs["error_code"], "unknown_tool")

    def test_reads_parallel_writes_sequential(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "a.txt").write_text("a", encoding="utf-8")
            (ws / "b.txt").write_text("b", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            events = []
            lock = threading.Lock()
            real = reg.call
            def tracked(name, args, c):
                with lock:
                    events.append(("start", name, time.monotonic()))
                if name in ("read_file",):
                    time.sleep(0.2)
                r = real(name, args, c)
                with lock:
                    events.append(("end", name, time.monotonic()))
                return r
            reg.call = tracked  # type: ignore
            brain = FakeToolBrain([
                {"tool_calls": [
                    {"name": "read_file", "args": {"path": "a.txt"}},
                    {"name": "read_file", "args": {"path": "b.txt"}},
                ]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "ok"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.READ_ONLY, max_parallel_reads=4))
            result = loop.run("read both")
            self.assertEqual(result.status, "done")
            # parallel: second read starts before first ends
            starts = [(n,t) for k,n,t in events if k=="start" and n=="read_file"]
            ends = [(n,t) for k,n,t in events if k=="end" and n=="read_file"]
            self.assertEqual(len(starts), 2)
            self.assertLess(starts[1][1], ends[0][1])

    def test_iteration_limit_returns_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            # brain keeps returning a harmless read
            (ws / "a.txt").write_text("a", encoding="utf-8")
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "read_file", "args": {"path": "a.txt"}}]},
            ] * 20)
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.READ_ONLY, max_iterations=3))
            result = loop.run("loop")
            self.assertEqual(result.status, "incomplete")
            self.assertNotEqual(result.status, "done")

    def test_timeout_per_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws, command_timeout_seconds=1)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "run_command", "args": {"argv": ["sh", "-c", "sleep 30"]}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "timeout"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_EXEC, tool_timeout_seconds=1))
            start = time.monotonic()
            result = loop.run("run")
            elapsed = time.monotonic() - start
            self.assertLess(elapsed, 10)
            self.assertEqual(result.status, "blocked")

    def test_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws, command_timeout_seconds=10)
            cancel = threading.Event()
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "run_command", "args": {"argv": ["sh", "-c", "sleep 30"]}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_EXEC, tool_timeout_seconds=10, cancel_event=cancel))
            def cancel_soon():
                time.sleep(0.3)
                cancel.set()
            threading.Thread(target=cancel_soon, daemon=True).start()
            start = time.monotonic()
            result = loop.run("run")
            elapsed = time.monotonic() - start
            self.assertLess(elapsed, 10)
            self.assertIn(result.status, ("blocked", "incomplete", "cancelled"))

    def test_submit_result_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            brain = FakeToolBrain([
                {"tool_calls": [
                    {"name": "submit_result", "args": {"status": "done", "summary": "first"}},
                    {"name": "submit_result", "args": {"status": "done", "summary": "second"}},
                ]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx, config=ToolLoopConfig(mode=ToolMode.READ_ONLY))
            result = loop.run("x")
            self.assertEqual(result.status, "done")
            self.assertEqual(result.summary, "first")

    def test_approval_denied_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("old", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "write_file", "args": {"path": "f.txt", "content": "new"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "denied"}}]},
            ])
            # approver denies
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_WRITES, approver=lambda req: False))
            result = loop.run("write")
            self.assertEqual((ws / "f.txt").read_text(), "old")
            self.assertEqual(result.status, "blocked")

    def test_approval_invalidated_by_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            (ws / "f.txt").write_text("v1", encoding="utf-8")
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            # brain wants to edit based on old content
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "edit_file", "args": {"path": "f.txt", "old_string": "v1", "new_string": "v2"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "changed"}}]},
            ])
            def approver(req):
                # mutate file before approval is applied
                (ws / "f.txt").write_text("CHANGED", encoding="utf-8")
                return True
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_WRITES, approver=approver))
            result = loop.run("edit")
            # edit should not have applied v1->v2 on top of CHANGED; and approval invalidated
            content = (ws / "f.txt").read_text()
            self.assertIn(content, ("CHANGED", "v1"))
            self.assertNotEqual(content, "v2")

    def test_secrets_not_leaked_to_event_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = make_ws(Path(tmp))
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            log_path = Path(tmp) / "events.jsonl"
            from prototype_agent.events import EventLog
            elog = EventLog(log_path)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "write_file", "args": {"path": "f.txt", "content": "SECRET_CONTENT_123"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "ok"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_EXEC, event_log=elog))
            result = loop.run("x")
            raw = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
            self.assertNotIn("SECRET_CONTENT_123", raw)

    def test_write_outside_workspace_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = make_ws(root)
            reg = build_default_registry()
            ctx = ToolContext(workspace_root=ws)
            brain = FakeToolBrain([
                {"tool_calls": [{"name": "write_file", "args": {"path": "../escape.txt", "content": "x"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "blocked"}}]},
            ])
            loop = ToolLoop(registry=reg, brain=brain, ctx=ctx,
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_EXEC))
            result = loop.run("x")
            self.assertFalse((root / "escape.txt").exists())


if __name__ == "__main__":
    unittest.main()
