"""Cobertura das bordas de parsing, diagnóstico e execução do cérebro."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.model import (
    BrainUnavailable,
    MockBrain,
    OpenCodeBrain,
    _nonneg_int,
    _usage_from_dict,
    doctor,
    parse_opencode_error,
    parse_opencode_events,
    parse_opencode_usage,
    resolve_opencode_binary,
)


def make_fake_bin(directory: Path) -> Path:
    fake = directory / "opencode"
    fake.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    fake.chmod(0o755)
    return fake


class ResolveBinaryTests(unittest.TestCase):
    def test_env_and_path_resolution(self):
        self.assertEqual(resolve_opencode_binary("/explicito/bin"), "/explicito/bin")
        with mock.patch.dict("os.environ", {"OPENCODE_BIN": "/env/bin/opencode"}):
            self.assertEqual(resolve_opencode_binary(), "/env/bin/opencode")
        with mock.patch.dict("os.environ", {}, clear=True):
            with mock.patch("prototype_agent.model.shutil.which", return_value="/usr/bin/opencode"):
                self.assertEqual(resolve_opencode_binary(), "/usr/bin/opencode")

    def test_typical_home_install_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            exe = home / ".opencode" / "bin" / "opencode"
            exe.parent.mkdir(parents=True)
            exe.write_text("x", encoding="utf-8")
            with mock.patch.dict("os.environ", {}, clear=True):
                with mock.patch("prototype_agent.model.shutil.which", return_value=None):
                    with mock.patch("prototype_agent.model.Path.home", return_value=home):
                        self.assertEqual(resolve_opencode_binary(), str(exe))


class DoctorTests(unittest.TestCase):
    def test_not_installed_returns_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "nao-existe")
            report = doctor(missing)
        self.assertFalse(report["installed"])
        self.assertFalse(report["ready"])
        self.assertIsNone(report["version"])

    def test_execution_error_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = make_fake_bin(Path(tmp))
            with mock.patch("prototype_agent.model._run_capture", side_effect=OSError("sem exec")):
                report = doctor(str(fake))
        self.assertTrue(report["installed"])
        self.assertIn("sem exec", report["error"])
        self.assertFalse(report["ready"])


class ParseEventsEdgeTests(unittest.TestCase):
    def test_events_ignore_noise_and_accept_part_text(self):
        stdout = "\n".join([
            "linha livre",
            "{nao-json}",
            json.dumps({"sessionId": "s1"}),
            json.dumps({"type": "other", "part": {"type": "text", "text": "via part"}}),
        ])
        text, session_id = parse_opencode_events(stdout)
        self.assertEqual(text, "via part")
        self.assertEqual(session_id, "s1")

    def test_usage_edge_values_and_bad_lines(self):
        self.assertIsNone(_nonneg_int(True))
        self.assertIsNone(_nonneg_int(-3))
        self.assertEqual(_nonneg_int(4.7), 4)
        self.assertIsNone(_usage_from_dict({"input": "x"}))
        self.assertIsNone(_usage_from_dict("nao-dict"))
        self.assertEqual(_usage_from_dict({"input": 2, "output": 3}),
                         {"tokens_input": 2, "tokens_output": 3, "tokens_total": 5})

        stdout = "\n".join([
            "texto",
            "{invalido}",
            "[1,2]",
            json.dumps({"usage": {"input": 5, "output": 1}}),
        ])
        usage = parse_opencode_usage(stdout)
        self.assertEqual(usage, {"tokens_input": 5, "tokens_output": 1, "tokens_total": 6})

    def test_error_parsing_variants(self):
        stdout = "\n".join([
            "texto",
            "{invalido}",
            json.dumps({"type": "error", "error": "falha simples"}),
        ])
        self.assertEqual(parse_opencode_error(stdout), "falha simples")
        stdout2 = "\n".join([
            json.dumps({"type": "error", "error": {"name": "ErrNome"}}),
        ])
        self.assertEqual(parse_opencode_error(stdout2), "ErrNome")


class BrainAuditAndMappingTests(unittest.TestCase):
    def test_record_usage_recorder_failure_is_swallowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def boom(event, payload):
                calls.append(event)
                raise RuntimeError("falha")

            brain = OpenCodeBrain(Path(tmp), binary="opencode", usage_recorder=boom)
            brain._record_usage(json.dumps({"usage": {"input": 1, "output": 1}}), "s", "m")
        self.assertEqual(calls, ["tokens"])

    def test_log_attempt_io_error_and_event_log_error_are_swallowed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            log_path = home / "state" / "brain-log.jsonl"
            log_path.mkdir(parents=True)

            class BadEventLog:
                def append(self, *args, **kwargs):
                    raise RuntimeError("evento falhou")

            brain = OpenCodeBrain(home, binary="opencode", event_log=BadEventLog())
            brain._log_attempt("s", "m", "success", 0.0, error="erro")
            self.assertTrue(log_path.is_dir())

    def test_audit_summary_skips_invalid_json_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            brain = OpenCodeBrain(home, binary="opencode")
            brain.log_path.parent.mkdir(parents=True)
            brain.log_path.write_text(
                "{invalido}\n" + json.dumps({"outcome": "success", "model": "m1"}) + "\n",
                encoding="utf-8")
            summary = brain.audit_summary()
        self.assertEqual(summary["attempts"], 1)
        self.assertEqual(summary["by_outcome"], {"success": 1})
        self.assertEqual(summary["by_model"], {"m1": {"success": 1}})

    def test_mapping_corrupted_returns_empty_and_command_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            brain = OpenCodeBrain(home, binary="opencode", standalone=True,
                                  auto_permissions=True, agent="dev", attach_url="http://x")
            brain.mapping_path.parent.mkdir(parents=True)
            brain.mapping_path.write_text("{invalido", encoding="utf-8")
            self.assertEqual(brain._mapping(), {})
            cmd = brain.build_command("oi", "ses-1", model="m")
            self.assertIn("--standalone", cmd)
            self.assertIn("--auto", cmd)
            self.assertIn("--session", cmd)
            self.assertIn("--agent", cmd)
            self.assertIn("--server", cmd)


class NextToolResponseTests(unittest.TestCase):
    def test_missing_binary_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(Path(tmp), binary=str(Path(tmp) / "ausente"))
            with self.assertRaisesRegex(BrainUnavailable, "não encontrado"):
                brain.next_tool_response([{"role": "user", "content": "oi"}])

    def test_fallback_models_and_logging(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake_bin(home)
            brain = OpenCodeBrain(home, binary=str(fake),
                                  models=["m-limit-free", "m-ok"])
            calls = []

            def fake_run(prompt, model=None, session_key="tool-loop", attempt_timeout=None):
                calls.append(model)
                if model == "m-limit-free":
                    raise BrainUnavailable("connection reset")
                return '{"tool_calls": []}'

            with mock.patch.object(brain, "_run_text_prompt", side_effect=fake_run):
                result = brain.next_tool_response([{"role": "user", "content": "oi"}])
            self.assertEqual(calls, ["m-limit-free", "m-ok"])
            self.assertIn("tool_calls", result["content"])
            summary = brain.audit_summary()
            self.assertEqual(summary["by_outcome"].get("error"), 1)
            self.assertEqual(summary["by_outcome"].get("success"), 1)

    def test_all_models_failing_raises_last_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake_bin(home)
            brain = OpenCodeBrain(home, binary=str(fake), models=["m1"])
            with mock.patch.object(brain, "_run_text_prompt",
                                   side_effect=BrainUnavailable("falha geral")):
                with self.assertRaisesRegex(BrainUnavailable, "falha geral"):
                    brain.next_tool_response([{"role": "user", "content": "oi"}])

    def test_no_models_raises_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            fake = make_fake_bin(home)
            brain = OpenCodeBrain(home, binary=str(fake), models=["m"])
            with mock.patch.object(brain, "models", []):
                with self.assertRaisesRegex(BrainUnavailable, "indisponível"):
                    brain.next_tool_response([{"role": "user", "content": "oi"}])

    def test_prompt_for_tool_loop_includes_schema_and_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(Path(tmp), binary="opencode")
            prompt = brain._prompt_for_tool_loop(
                [{"role": "user", "content": "faca"}],
                tools_schema=[{"name": "read_file", "action_class": "A",
                               "description": "le", "input_schema": {"type": "object"}}],
                agent_name="Kodama")
        self.assertIn("Ferramentas registradas", prompt)
        self.assertIn("read_file", prompt)
        self.assertIn("[user] faca", prompt)


class RunTextPromptTests(unittest.TestCase):
    def test_timeout_and_error_and_exit_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(Path(tmp), binary="opencode", timeout=2)
            from prototype_agent.model import BrainTimeout
            with mock.patch("prototype_agent.model._run_process",
                            side_effect=BrainTimeout("cérebro não respondeu em 2s")):
                with self.assertRaisesRegex(BrainUnavailable, "não respondeu"):
                    brain._run_text_prompt("oi")

            err_event = json.dumps({"type": "error", "error": {"message": "negado"}})
            cp = subprocess.CompletedProcess([], 0, stdout=err_event, stderr="")
            with mock.patch("prototype_agent.model._run_process", return_value=cp):
                with self.assertRaisesRegex(BrainUnavailable, "negado"):
                    brain._run_text_prompt("oi")

            cp_fail = subprocess.CompletedProcess([], 1, stdout="", stderr="quebrou tudo")
            with mock.patch("prototype_agent.model._run_process", return_value=cp_fail):
                with self.assertRaisesRegex(BrainUnavailable, "exit 1"):
                    brain._run_text_prompt("oi")

    def test_success_returns_raw_text_and_records_usage(self):
        with tempfile.TemporaryDirectory() as tmp:
            events = []
            brain = OpenCodeBrain(Path(tmp), binary="opencode",
                                  usage_recorder=lambda e, p: events.append((e, p)))
            cp = subprocess.CompletedProcess(
                [], 0,
                stdout=json.dumps({"type": "text", "part": {"type": "text", "text": "ok"}})
                + "\n" + json.dumps({"usage": {"input": 2, "output": 1}}),
                stderr="")
            with mock.patch("prototype_agent.model._run_process", return_value=cp):
                text = brain._run_text_prompt("oi", session_key="s1", model="m")
        self.assertEqual(text, "ok")
        self.assertEqual(events[0][0], "tokens")
        self.assertEqual(events[0][1]["tokens_total"], 3)


class MockBrainEdgeTests(unittest.TestCase):
    def test_complete_and_write_task_regex_variants(self):
        brain = MockBrain("Kodama")
        reply = brain.complete("ctx", [{"role": "user", "content": "oi"}], "Kodama")
        self.assertIn("Kodama", reply)
        self.assertEqual(brain._extract_write_task("WRITE_FILE path=a.txt content=oi"), ("a.txt", "oi"))
        parsed = brain._extract_write_task('crie o arquivo "b.txt" com conteúdo "texto"')
        self.assertEqual(parsed, ("b.txt", "texto"))
        self.assertIsNone(brain._extract_write_task("tarefa qualquer"))

    def test_next_tool_response_error_and_fallback_states(self):
        brain = MockBrain()
        user = [{"role": "user", "content": "WRITE_FILE path=a.txt content=oi"}]
        denied = brain.next_tool_response(user + [
            {"role": "tool_observation", "content": json.dumps(
                {"ok": False, "error_code": "approval_denied", "message": "negado"})},
        ])
        call = denied["tool_calls"][0]
        self.assertEqual(call["name"], "submit_result")
        self.assertEqual(call["args"]["status"], "blocked")
        self.assertIn("approval_denied", call["args"]["summary"])

        other_error = brain.next_tool_response(user + [
            {"role": "tool_observation", "content": json.dumps(
                {"ok": False, "error_code": "tool_error", "message": "quebrou"})},
        ])
        self.assertIn("tool_error", other_error["tool_calls"][0]["args"]["summary"])

        invalid_json = brain.next_tool_response(user + [
            {"role": "tool_observation", "content": "nao-json"},
        ])
        self.assertEqual(invalid_json["tool_calls"][0]["args"]["status"], "blocked")
        self.assertIn("erro de ferramenta", invalid_json["tool_calls"][0]["args"]["summary"])

        unknown_shape = brain.next_tool_response(user + [
            {"role": "tool_observation", "content": "[]"},
        ])
        self.assertEqual(unknown_shape["tool_calls"][0]["args"]["status"], "blocked")
        self.assertIn("não reconhecido", unknown_shape["tool_calls"][0]["args"]["summary"])

    def test_next_tool_response_partial_when_read_content_mismatches(self):
        brain = MockBrain()
        messages = [
            {"role": "user", "content": "WRITE_FILE path=a.txt content=esperado"},
            {"role": "tool_observation", "content": json.dumps(
                {"ok": True, "data": {"path": "a.txt", "content": "1: outro"}})},
        ]
        result = brain.next_tool_response(messages)
        call = result["tool_calls"][0]
        self.assertEqual(call["args"]["status"], "partial")
        self.assertIn("não confere", call["args"]["summary"])


if __name__ == "__main__":
    unittest.main()
