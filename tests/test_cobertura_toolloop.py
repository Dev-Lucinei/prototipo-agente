"""Cobertura das bordas de parsing, sumarização e execução do ToolLoop."""
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.policy import ToolMode
from prototype_agent.tool_loop import (
    FakeToolBrain,
    ToolCallRequest,
    ToolLoop,
    ToolLoopConfig,
    _args_summary,
    _hash_file,
    _parse_tool_calls_from_response,
    _parse_tool_calls_from_text,
    _public_output,
)
from prototype_agent.tools import ToolContext, ToolSpec, ToolRegistry, build_default_registry


class ParseResponseEdgeTests(unittest.TestCase):
    def test_public_output_passthrough_and_strip_markers(self):
        self.assertEqual(_public_output("texto"), "texto")
        self.assertEqual(_public_output({"ok": True, "data": {}, "_submit": True}),
                         {"ok": True, "data": {}})

    def test_none_and_non_dict_envelopes(self):
        calls, errors = _parse_tool_calls_from_response(None)
        self.assertEqual(calls, [])
        self.assertEqual(errors[0]["error_code"], "malformed_tool_call")

        _, errors = _parse_tool_calls_from_response(123)
        self.assertEqual(errors[0]["error_code"], "malformed_tool_call")

        _, errors = _parse_tool_calls_from_response({"tool_calls": "x"})
        self.assertIn("tool_calls deve ser lista", errors[0]["message"])

        _, errors = _parse_tool_calls_from_response({"outro": 1})
        self.assertIn("sem tool_calls", errors[0]["message"])

    def test_mixed_invalid_items_record_errors(self):
        calls, errors = _parse_tool_calls_from_response({"tool_calls": [
            "nao-dict",
            {"args": {}},
            {"name": "read_file", "args": "x"},
            {"name": "read_file", "args": None},
        ]})
        self.assertEqual(len(errors), 3)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].name, "read_file")
        self.assertEqual(calls[0].args, {})

    def test_content_and_string_responses_fall_back_to_text_parser(self):
        calls, errors = _parse_tool_calls_from_response(
            {"content": json.dumps({"tool_calls": [{"name": "list_files", "args": {}}]})})
        self.assertEqual(errors, [])
        self.assertEqual(calls[0].name, "list_files")

        calls, errors = _parse_tool_calls_from_response(
            json.dumps({"tool_calls": [{"name": "list_files", "args": {}}]}))
        self.assertEqual(calls[0].name, "list_files")

    def test_text_parser_rejects_non_strict_inputs(self):
        _, errors = _parse_tool_calls_from_text(123)
        self.assertEqual(errors[0]["message"], "resposta não é texto")
        _, errors = _parse_tool_calls_from_text("   ")
        self.assertIn("vazia", errors[0]["message"])
        _, errors = _parse_tool_calls_from_text("texto livre")
        self.assertIn("não é envelope JSON estrito", errors[0]["message"])
        _, errors = _parse_tool_calls_from_text("[1,2]")
        self.assertIn("deve ser objeto", errors[0]["message"])
        _, errors = _parse_tool_calls_from_text('{"tool": "x"}')
        self.assertIn("formato inválido", errors[0]["message"])
        _, errors = _parse_tool_calls_from_text('{"x": 1}')
        self.assertIn("sem tool_calls", errors[0]["message"])


class ArgsSummaryEdgeTests(unittest.TestCase):
    def test_covers_all_field_types(self):
        out = _args_summary({
            "content": "abc",
            "content2": None,
            "path": "a.txt",
            "pattern": "x" * 130,
            "steps": ["um", "dois"],
            "argv": ["echo", "y" * 90],
            "command": "echo oi",
            "summary": "resumo",
            "custom": {"a": 1},
        })
        self.assertEqual(out["content"]["len"], 3)
        self.assertEqual(len(out["pattern"]), 120)
        self.assertEqual(out["steps"], {"count": 2})
        self.assertEqual(out["argv"]["count"], 2)
        self.assertTrue(out["argv"]["items"][1].endswith("..."))
        self.assertEqual(out["command"]["len"], 7)
        self.assertEqual(out["summary"]["len"], 6)
        self.assertEqual(out["custom"], "dict")

    def test_non_expected_types_are_described_by_type(self):
        out = _args_summary({
            "pattern": 42,
            "steps": "nao-lista",
            "argv": "nao-lista",
            "command": 7,
            "summary": 9,
        })
        self.assertEqual(out["pattern"], 42)
        self.assertEqual(out["steps"], {"type": "str"})
        self.assertEqual(out["argv"], {"type": "str"})
        self.assertEqual(out["command"], {"type": "int"})
        self.assertEqual(out["summary"], {"type": "int"})

    def test_non_string_secret_content_reports_type(self):
        out = _args_summary({"content": ["x"]})
        self.assertEqual(out["content"], {"type": "list"})


class HashFileEdgeTests(unittest.TestCase):
    def test_missing_and_directory_return_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(_hash_file(Path(tmp) / "nao-existe"))
            self.assertIsNone(_hash_file(Path(tmp)))

    def test_open_exception_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "a.txt"
            f.write_text("x", encoding="utf-8")
            with mock.patch.object(Path, "open", side_effect=OSError("disco")):
                self.assertIsNone(_hash_file(f))


class CountingBrain:
    def __init__(self, responses):
        self._responses = list(responses)

    def next_tool_response(self, messages):
        return self._responses.pop(0)


class NoToolBrain:
    def complete(self, *args, **kwargs):
        return "texto"


class BrokenBrain:
    pass


class ToolLoopEdgeTests(unittest.TestCase):
    def _loop(self, tmp, brain, **config_kwargs):
        ws = Path(tmp) / "ws"
        ws.mkdir(exist_ok=True)
        reg = build_default_registry()
        ctx = ToolContext(workspace_root=ws)
        return ToolLoop(registry=reg, brain=brain, ctx=ctx,
                        config=ToolLoopConfig(**config_kwargs)), ws

    def test_fake_brain_exhaustion_returns_incomplete_submit(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop, _ = self._loop(tmp, FakeToolBrain([]), max_iterations=2)
            result = loop.run("tarefa")
        self.assertEqual(result.status, "incomplete")
        self.assertFalse(result.submitted)
        self.assertEqual(result.reason, "iteration_limit")

    def test_empty_calls_continue_until_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = FakeToolBrain([{"tool_calls": []}, {"tool_calls": []}])
            loop, _ = self._loop(tmp, brain, max_iterations=2)
            result = loop.run("tarefa")
        self.assertEqual(result.status, "incomplete")
        self.assertEqual(len(result.observations), 2)
        self.assertEqual(result.observations[0]["error_code"], "malformed_tool_call")

    def test_cancelled_before_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = threading.Event()
            ev.set()
            loop, _ = self._loop(tmp, FakeToolBrain([]), cancel_event=ev)
            result = loop.run("tarefa")
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.reason, "cancelled")

    def test_cancel_during_execution_marks_cancelled_result(self):
        class CancelBrain:
            def __init__(self, ev):
                self.ev = ev

            def next_tool_response(self, messages, tools_schema=None):
                self.ev.set()
                return {"tool_calls": [{"name": "list_files", "args": {}}]}

        with tempfile.TemporaryDirectory() as tmp:
            ev = threading.Event()
            loop, _ = self._loop(tmp, CancelBrain(ev), cancel_event=ev)
            result = loop.run("tarefa")
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(result.observations[0]["error_code"], "cancelled")

    def test_execute_impl_cancelled_directly(self):
        with tempfile.TemporaryDirectory() as tmp:
            ev = threading.Event()
            ev.set()
            loop, _ = self._loop(tmp, FakeToolBrain([]), cancel_event=ev)
            res = loop._execute_one_impl(ToolCallRequest("list_files", {}))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "cancelled")

    def test_brain_next_typeerror_fallback_to_positional(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = CountingBrain([{"tool_calls": [{"name": "submit_result",
                                                    "args": {"status": "done", "summary": "ok"}}]}])
            loop, _ = self._loop(tmp, brain)
            result = loop.run("tarefa")
        self.assertEqual(result.status, "done")

    def test_brain_next_complete_fallback_and_unsupported(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop, _ = self._loop(tmp, NoToolBrain())
            self.assertEqual(loop._brain_next([]), "texto")
            loop2, _ = self._loop(tmp, BrokenBrain())
            with self.assertRaisesRegex(RuntimeError, "no supported"):
                loop2._brain_next([])

    def test_log_swallows_event_log_failure(self):
        class BadLog:
            def append(self, *args, **kwargs):
                raise RuntimeError("falhou")

        with tempfile.TemporaryDirectory() as tmp:
            loop, _ = self._loop(tmp, FakeToolBrain([
                {"tool_calls": [{"name": "submit_result",
                                 "args": {"status": "done", "summary": "ok"}}]},
            ]), event_log=BadLog())
            result = loop.run("tarefa")
        self.assertEqual(result.status, "done")

    def test_usage_recorder_failure_is_swallowed(self):
        def boom(payload):
            raise RuntimeError("falhou")

        with tempfile.TemporaryDirectory() as tmp:
            loop, _ = self._loop(tmp, FakeToolBrain([
                {"tool_calls": [{"name": "submit_result",
                                 "args": {"status": "done", "summary": "ok"}}]},
            ]), usage_recorder=boom)
            result = loop.run("tarefa")
        self.assertEqual(result.status, "done")

    def test_parallel_future_exception_becomes_tool_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop, _ = self._loop(tmp, FakeToolBrain([]))
            with mock.patch.object(loop, "_execute_one", side_effect=RuntimeError("explodiu")):
                out = loop._run_parallel([ToolCallRequest("list_files", {})])
        self.assertFalse(out[0]["ok"])
        self.assertEqual(out[0]["error_code"], "tool_error")

    def test_batch_gathering_breaks_on_non_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop, _ = self._loop(tmp, FakeToolBrain([]))
            calls = [
                ToolCallRequest("list_files", {}),
                ToolCallRequest("write_file", {"path": "x.txt", "content": "a"}),
                ToolCallRequest("list_files", {}),
            ]
            with mock.patch.object(loop, "_execute_one",
                                   side_effect=lambda c: {"ok": True, "data": {"name": c.name}}):
                results = loop._execute_calls(calls)
        self.assertEqual(len(results), 3)

    def test_duplicate_submit_direct_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop, _ = self._loop(tmp, FakeToolBrain([]))
            call = ToolCallRequest("submit_result", {"status": "done", "summary": "ok"})
            first = loop._execute_one_impl(call)
            second = loop._execute_one_impl(call)
        self.assertTrue(first.get("_submit"))
        self.assertEqual(second["error_code"], "duplicate_submit")

    def test_tool_exception_in_run_with_timeout_caught_in_impl(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop, _ = self._loop(tmp, FakeToolBrain([]))
            with mock.patch.object(loop, "_run_with_timeout", side_effect=RuntimeError("boom")):
                res = loop._execute_one_impl(ToolCallRequest("list_files", {}))
        self.assertEqual(res["error_code"], "tool_error")

    def test_approver_receives_command_and_cwd_and_denies(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            reg = build_default_registry()
            seen = []

            def approver(req):
                seen.append(req)
                return {"approved": False}

            loop = ToolLoop(registry=reg, brain=FakeToolBrain([]),
                            ctx=ToolContext(workspace_root=ws),
                            config=ToolLoopConfig(mode=ToolMode.APPROVE_WRITES,
                                                  approver=approver))
            res = loop._execute_one(ToolCallRequest(
                "run_shell", {"command": "echo oi", "cwd": "."}))
        self.assertFalse(res["ok"])
        self.assertEqual(res["error_code"], "approval_denied")
        self.assertEqual(seen[0]["command"], "echo oi")
        self.assertEqual(seen[0]["cwd"], ".")

    def test_sensitive_call_detection_variants(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()
            loop = ToolLoop(registry=build_default_registry(), brain=FakeToolBrain([]),
                            ctx=ToolContext(workspace_root=ws), config=ToolLoopConfig())
            self.assertTrue(loop._is_sensitive_call(ToolCallRequest("read_file", {"path": "../.env"})))
            self.assertTrue(loop._is_sensitive_call(ToolCallRequest("list_files", {"cwd": ".ssh"})))
            self.assertFalse(loop._is_sensitive_call(ToolCallRequest("list_files", {"cwd": "../fora"})))
            self.assertFalse(loop._is_sensitive_call(ToolCallRequest(
                "apply_patch", {"patch": "--- a/x.txt\n+++ /dev/null\n"})))

    def test_run_with_timeout_cancel_timeout_and_tool_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir()

            class SlowRegistry(ToolRegistry):
                def __init__(self, delay=0.0, cancel=None, raise_exc=None):
                    super().__init__()
                    self.delay = delay
                    self.cancel = cancel
                    self.raise_exc = raise_exc
                    self.register(ToolSpec("slow", "d", {"type": "object", "properties": {}},
                                           "A", lambda ctx, args: {"ok": True, "data": {}}))

                def call(self, name, args, ctx):
                    if self.cancel is not None:
                        threading.Timer(0.05, self.cancel.set).start()
                    if self.raise_exc is not None:
                        raise self.raise_exc
                    time.sleep(self.delay)
                    return {"ok": True, "data": {}}

            ev = threading.Event()
            loop = ToolLoop(registry=SlowRegistry(cancel=ev, delay=0.5), brain=FakeToolBrain([]),
                            ctx=ToolContext(workspace_root=ws),
                            config=ToolLoopConfig(cancel_event=ev, tool_timeout_seconds=2))
            res = loop._run_with_timeout(loop.registry.get("slow"), ToolCallRequest("slow", {}))
            self.assertEqual(res["error_code"], "cancelled")

            loop2 = ToolLoop(registry=SlowRegistry(delay=1.2), brain=FakeToolBrain([]),
                             ctx=ToolContext(workspace_root=ws),
                             config=ToolLoopConfig(tool_timeout_seconds=1))
            res2 = loop2._run_with_timeout(loop2.registry.get("slow"), ToolCallRequest("slow", {}))
            self.assertEqual(res2["error_code"], "timeout")

            loop3 = ToolLoop(registry=SlowRegistry(raise_exc=ValueError("quebrou")),
                             brain=FakeToolBrain([]),
                             ctx=ToolContext(workspace_root=ws),
                             config=ToolLoopConfig(tool_timeout_seconds=2))
            res3 = loop3._run_with_timeout(loop3.registry.get("slow"), ToolCallRequest("slow", {}))
            self.assertEqual(res3["error_code"], "tool_error")
            self.assertIn("quebrou", res3["message"])


if __name__ == "__main__":
    unittest.main()
