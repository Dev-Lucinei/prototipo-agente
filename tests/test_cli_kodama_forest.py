"""Testes da experiência Kodama Forest na CLI (banner, cores, aprovação, status)."""
from __future__ import annotations

import io
import json
import os
import socket
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent import terminal_ui as ui
from prototype_agent.cli import main


class TTYStringIO(io.StringIO):
    def isatty(self) -> bool:
        return True


class FakeDaemon:
    def __init__(self, *args, **kwargs):
        self.init_args = args
        self.init_kwargs = kwargs
        self.chat_reply = "resposta do daemon"
        self.status_value = {
            "agent": "Kodama", "brain": "mock", "tool_mode": "approve_writes",
            "tools": [f"t{i}" for i in range(15)], "sessions_loaded": ["default"],
        }
        self.cleanup_value = {"dry_run": True}
        self.tool_task_value = {"status": "done", "summary": "ok"}

    def chat(self, message, session_id="default", approved_id=None):
        self.last_chat = {"message": message, "session_id": session_id,
                          "approved_id": approved_id}
        return self.chat_reply

    def status(self):
        return self.status_value

    def cleanup_sessions(self, **kwargs):
        return self.cleanup_value

    def run_tool_task(self, message, **kwargs):
        self.tool_task_kwargs = {"message": message, **kwargs}
        return self.tool_task_value


class ColorsTests(unittest.TestCase):
    def test_detect_tty_enabled_and_palette_hex(self):
        c = ui.Colors.detect(TTYStringIO(), env={"TERM": "xterm-256color"})
        self.assertTrue(c.enabled)
        painted = c.paint("x", "primary")
        self.assertIn("\x1b[38;2;143;208;160m", painted)  # primary legível no escuro
        self.assertTrue(painted.endswith("\x1b[0m"))
        self.assertEqual(c.bold("b"), "\x1b[1mb\x1b[0m")
        self.assertIn("\x1b[", c.paint("ok", "cor-inexistente"))

    def test_detect_disables_for_non_tty_no_color_dumb_and_no_color_flag(self):
        self.assertFalse(ui.Colors.detect(io.StringIO(), env={}).enabled)
        self.assertFalse(ui.Colors.detect(TTYStringIO(), env={"NO_COLOR": ""}).enabled)
        self.assertFalse(ui.Colors.detect(TTYStringIO(), env={"TERM": "dumb"}).enabled)
        self.assertFalse(ui.Colors.detect(TTYStringIO(), no_color=True, env={}).enabled)

        class Broken:
            def isatty(self):
                raise OSError("boom")

        self.assertFalse(ui.Colors.detect(Broken(), env={}).enabled)
        c = ui.Colors(False)
        self.assertEqual(c.paint("texto", "moss"), "texto")
        self.assertEqual(c.bold("texto"), "texto")


class BannerFooterHelpTests(unittest.TestCase):
    def test_banner_plain_has_logo_fields_and_real_server_label(self):
        text = ui.render_banner(brain="mock", mode="approve_writes",
                                server="offline", server_addr="127.0.0.1:8765",
                                home="/tmp/casa")
        self.assertIn(r".-~~~-.", text)
        self.assertIn("Kodama CLI", text)
        self.assertIn("Cérebro: mock", text)
        self.assertIn("Modo: approve_writes", text)
        self.assertIn("Servidor: ○ offline (127.0.0.1:8765)", text)
        self.assertIn("Casa: /tmp/casa", text)
        self.assertNotIn("\x1b[", text)
        online = ui.render_banner(brain="opencode", mode="full_access",
                                  server="online", server_addr="127.0.0.1:8765")
        self.assertIn("Servidor: ● online", online)
        colored = ui.render_banner(colors=ui.Colors(True), brain="mock")
        self.assertIn("\x1b[", colored)

    def test_footer_and_slash_help(self):
        footer = ui.render_footer()
        for token in ("[a]provar", "[r]ejeitar", "[s]empre permitir", "/help"):
            self.assertIn(token, footer)
        help_text = ui.render_slash_help(colors=ui.Colors(True))
        plain = "\n".join(ui.iter_plain_lines(help_text))
        for token in ("/help", "/status", "/lembrar", "/memoria", "/shell"):
            self.assertIn(token, plain)
        self.assertIn("\x1b[", help_text)

    def test_cli_chat_help_lists_commands_without_calling_daemon(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "--brain", "mock", "chat", "/help"])
            self.assertEqual(rc, 0)
            for token in ("/help", "/lembrar", "/memoria", "/shell", "/status"):
                self.assertIn(token, out.getvalue())
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with redirect_stdout(io.StringIO()):
                    rc2 = main(["--home", tmp, "--brain", "mock", "tool-task", "/help"])
            self.assertEqual(rc2, 0)

    def test_cli_chat_non_tty_has_no_banner_footer_or_ansi(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with redirect_stdout(out):
                    rc = main(["--home", tmp, "--brain", "mock", "chat", "oi"])
            self.assertEqual(rc, 0)
            self.assertEqual(out.getvalue(), "resposta do daemon\n")
            self.assertNotIn("\x1b[", out.getvalue())

    def test_cli_chat_tty_prints_banner_footer_and_colors(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = TTYStringIO()
            err = io.StringIO()
            with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
                with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                    with mock.patch("prototype_agent.terminal_ui.probe_server", return_value=False):
                        with redirect_stdout(out), redirect_stderr(err):
                            rc = main(["--home", tmp, "--brain", "mock", "chat", "oi"])
            text = out.getvalue()
            self.assertEqual(rc, 0)
            self.assertIn("Kodama CLI", text)
            self.assertIn("resposta do daemon", text)
            self.assertIn("[a]provar", text)
            self.assertIn("\x1b[", text)
            self.assertEqual(err.getvalue(), "")

    def test_cli_tty_no_color_flag_and_env_disable_ansi(self):
        for extra_args, env in [
            (["--no-color"], {"TERM": "xterm-256color"}),
            ([], {"TERM": "xterm-256color", "NO_COLOR": "1"}),
            ([], {"TERM": "dumb"}),
        ]:
            with self.subTest(extra=extra_args, env=env):
                with tempfile.TemporaryDirectory() as tmp:
                    out = TTYStringIO()
                    with mock.patch.dict(os.environ, env, clear=False):
                        if "NO_COLOR" not in env:
                            with mock.patch.dict(os.environ, {}, clear=False):
                                os.environ.pop("NO_COLOR", None)
                                with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                                    with mock.patch("prototype_agent.terminal_ui.probe_server",
                                                    return_value=False):
                                        with redirect_stdout(out):
                                            rc = main([*extra_args, "--home", tmp, "--brain", "mock",
                                                       "chat", "oi"])
                        else:
                            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                                with mock.patch("prototype_agent.terminal_ui.probe_server",
                                                return_value=False):
                                    with redirect_stdout(out):
                                        rc = main([*extra_args, "--home", tmp, "--brain", "mock",
                                                   "chat", "oi"])
                    self.assertEqual(rc, 0)
                    self.assertIn("Kodama CLI", out.getvalue())
                    self.assertNotIn("\x1b[", out.getvalue())


class ApprovalPromptTests(unittest.TestCase):
    def test_render_approval_prompt_block_fields_and_diff(self):
        req = {
            "tool": "edit_file", "path": "src/app.py", "action_class": "C",
            "reason": "classe C requer aprovação explícita", "sensitive": True,
        }
        diff = "\n".join(f"-old{i}\n+new{i}" for i in range(6))
        text = ui.render_approval_prompt(req, diff=diff)
        self.assertIn("╭───", text)
        self.assertIn("Ferramenta: edit_file", text)
        self.assertIn("Alvo: arquivo src/app.py", text)
        self.assertIn("Risco: ALTO (classe C)", text)
        self.assertIn("caminho sensível", text)
        self.assertIn("Diff resumido:", text)
        self.assertIn("-old0", text)
        self.assertIn("diff truncado", text)
        self.assertIn("Escopo:", text)
        self.assertIn("[a]provar", text)
        self.assertIn("[r]ejeitar", text)
        self.assertIn("[s]empre permitir", text)
        self.assertNotIn("\x1b[", text)
        colored = ui.render_approval_prompt(req, colors=ui.Colors(True))
        self.assertIn("\x1b[", colored)

    def test_target_variants_and_risk_levels(self):
        cmd = ui.render_approval_prompt({"tool": "run_command", "command": "rm x",
                                         "action_class": "B"})
        self.assertIn("Alvo: comando rm x", cmd)
        self.assertIn("Risco: MODERADO (classe B)", cmd)
        argv = ui.render_approval_prompt({"tool": "run_command", "argv": ["ls", "-la"],
                                          "action_class": "A"})
        self.assertIn("Alvo: comando ls -la", argv)
        self.assertIn("Risco: BAIXO", argv)
        summary = ui.render_approval_prompt({
            "action": "write_file", "action_class": "?",
            "args_summary": {
                "path": "a.txt",
                "content": {"len": 4, "sha256": "abcdef1234567890"},
                "argv": {"count": 2, "items": ["ls", "-l"]},
                "steps": ["a", "b"],
            },
            "diff_summary": "-x\n+y",
        })
        self.assertIn("sha256:abcdef123456…", summary)
        self.assertIn("argv=ls -l", summary)
        self.assertIn("steps=a b", summary)
        self.assertIn("-x", summary)
        self.assertIn("Risco: DESCONHECIDO", summary)
        empty = ui.render_approval_prompt({"tool": "t"})
        self.assertIn("(alvo não especificado)", empty)
        self.assertIn("history=x", ui.render_approval_prompt(
            {"tool": "t", "args_summary": {"history": "x"}}))

    def test_ask_approval_choices_invalid_and_eof(self):
        out = io.StringIO()
        answers = iter(["x", "a\n"])
        choice = ui.ask_approval({"tool": "write_file", "path": "a"}, output=out,
                                 read_line=lambda prompt: next(answers))
        self.assertEqual(choice, "a")
        self.assertIn("Opção inválida", out.getvalue())

        self.assertEqual(ui.ask_approval({"tool": "t"}, output=io.StringIO(),
                                         read_line=lambda p: "r\n"), "r")
        self.assertEqual(ui.ask_approval({"tool": "t"}, output=io.StringIO(),
                                         read_line=lambda p: "s\n"), "s")
        self.assertEqual(ui.ask_approval({"tool": "t"}, output=io.StringIO(),
                                         read_line=lambda p: ""), "r")
        self.assertEqual(ui.normalize_choice(" sempre "), "s")
        self.assertEqual(ui.normalize_choice("aprovar"), "a")
        self.assertEqual(ui.normalize_choice("não"), "r")
        self.assertIsNone(ui.normalize_choice("talvez"))

        def eof(prompt):
            raise EOFError

        self.assertEqual(ui.ask_approval({"tool": "t"}, output=io.StringIO(),
                                         read_line=eof), "r")

        def interrupt(prompt):
            raise KeyboardInterrupt

        self.assertEqual(ui.ask_approval({"tool": "t"}, output=io.StringIO(),
                                         read_line=interrupt), "r")

    def test_ask_approval_default_reader_reads_sys_stdin(self):
        out = TTYStringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("a\n")):
            with redirect_stdout(out):
                choice = ui.ask_approval({"tool": "t"})
        self.assertEqual(choice, "a")
        self.assertIn("Decisão [a/r/s]:", out.getvalue())

    def test_interactive_approver_a_r_s_and_spinner_pause_resume(self):
        from prototype_agent.cli import _make_interactive_approver
        spinner = mock.Mock()
        colors = ui.Colors(False)
        with mock.patch("prototype_agent.terminal_ui.ask_approval", return_value="s") as ask:
            approver = _make_interactive_approver(colors, spinner)
            r1 = approver({"tool": "write_file", "path": "a"})
            r2 = approver({"tool": "write_file", "path": "a"})  # mesmo alvo: [s] granular
        self.assertTrue(r1["approved"])
        self.assertTrue(r2["approved"])
        self.assertEqual(ask.call_count, 1)
        self.assertTrue(spinner.pause.called)
        self.assertTrue(spinner.resume.called)
        with mock.patch("prototype_agent.terminal_ui.ask_approval", return_value="a"):
            res = _make_interactive_approver(colors)({"tool": "write_file"})
        self.assertTrue(res["approved"])
        with mock.patch("prototype_agent.terminal_ui.ask_approval", return_value="r"):
            res = _make_interactive_approver(colors)({"tool": "write_file"})
        self.assertFalse(res["approved"])
        self.assertIn("rejeitado", res["reason"])


class CliApprovalIntegrationTests(unittest.TestCase):
    def _run_tool_task(self, tmp: str, answer: str):
        out = TTYStringIO()
        err = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(answer)):
            with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
                with redirect_stdout(out), redirect_stderr(err):
                    rc = main(["--home", tmp, "--brain", "mock", "--tool-mode", "approve-writes",
                               "tool-task", "WRITE_FILE path=cli.txt content=ok"])
        return rc, out.getvalue(), err.getvalue()

    def test_tool_task_tty_deny_has_no_side_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, text, _ = self._run_tool_task(tmp, "r\n")
            self.assertEqual(rc, 0)
            self.assertIn("Kodama CLI", text)
            self.assertIn("Ferramenta: write_file", text)
            self.assertIn("[s]empre permitir", text)
            self.assertIn("approval_denied", text)
            self.assertIn('"status": "blocked"', text)
            self.assertFalse((Path(tmp) / "workspace" / "cli.txt").exists())

    def test_tool_task_tty_approve_executes(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, text, _ = self._run_tool_task(tmp, "a\n")
            self.assertEqual(rc, 0)
            self.assertIn('"status": "done"', text)
            target = Path(tmp) / "workspace" / "cli.txt"
            self.assertTrue(target.exists())
            self.assertEqual(target.read_text(encoding="utf-8"), "ok")

    def test_tool_task_tty_always_executes(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, text, _ = self._run_tool_task(tmp, "s\n")
            self.assertEqual(rc, 0)
            self.assertIn('"status": "done"', text)
            self.assertTrue((Path(tmp) / "workspace" / "cli.txt").exists())

    def test_chat_tty_pending_approval_reject_and_approve(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = TTYStringIO()
            with mock.patch.object(sys, "stdin", io.StringIO("r\n")):
                with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
                    with redirect_stdout(out), redirect_stderr(io.StringIO()):
                        rc = main(["--home", tmp, "--brain", "mock",
                                   "chat", "WRITE_FILE path=deny.txt content=no"])
            self.assertEqual(rc, 0)
            self.assertIn("Ação rejeitada", out.getvalue())
            self.assertFalse((Path(tmp) / "workspace" / "deny.txt").exists())

        with tempfile.TemporaryDirectory() as tmp:
            out = TTYStringIO()
            with mock.patch.object(sys, "stdin", io.StringIO("a\n")):
                with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}, clear=False):
                    with redirect_stdout(out), redirect_stderr(io.StringIO()):
                        rc = main(["--home", tmp, "--brain", "mock",
                                   "chat", "WRITE_FILE path=ok.txt content=yes"])
            self.assertEqual(rc, 0)
            self.assertTrue((Path(tmp) / "workspace" / "ok.txt").exists())
            self.assertEqual((Path(tmp) / "workspace" / "ok.txt").read_text(encoding="utf-8"), "yes")

    def test_handle_pending_chat_always_allows_and_breaks_without_pending(self):
        from prototype_agent.cli import _handle_pending_chat
        args = types.SimpleNamespace(message="oi", session="default")
        spinner = ui.Spinner(io.StringIO(), enabled=False)
        colors = ui.Colors(False)
        # Sem pending_approvals: retorna reply original
        daemon = mock.Mock(spec=["chat"])
        reply = _handle_pending_chat(daemon, args, colors, spinner, "inicial")
        self.assertEqual(reply, "inicial")
        # Pending com same tool já liberada por 's': aprova e refaz
        calls = {"n": 0}

        def pending():
            calls["n"] += 1
            if calls["n"] == 1:
                return [{"approval_id": "a1", "tool": "write_file"}]
            return [{"approval_id": "a2", "tool": "write_file"}]

        class D:
            def pending_approvals(self):
                return pending()

            def approve(self, aid):
                return {"approved": True}

            def chat(self, message, session_id="default", approved_id=None):
                return f"ok:{approved_id}"

        with mock.patch("prototype_agent.terminal_ui.ask_approval", side_effect=["s", "a"]):
            with mock.patch.object(D, "chat", autospec=True,
                                   side_effect=lambda self, m, session_id="default", approved_id=None:
                                   f"ok:{approved_id}") as chat_mock:
                reply = _handle_pending_chat(D(), args, colors, spinner, "inicial")
        self.assertIn("ok:a2", reply)
        self.assertGreaterEqual(chat_mock.call_count, 2)


class StatusTableTests(unittest.TestCase):
    def test_format_bar_and_usage_quotas(self):
        self.assertEqual(ui.format_bar(3, 10), "[███░░░░░░░] 30%")
        self.assertEqual(ui.format_bar(20, 10), "[██████████] 100%")
        self.assertEqual(ui.format_bar(0, 0), "[██████████] 100%")
        self.assertEqual(ui.format_bar(0, 10), "[░░░░░░░░░░] 0%")
        usage = {
            "events": 4,
            "tokens_measured": True,
            "totals": {"tool_calls": 5, "chat_requests": 2, "tokens_total": 100,
                       "duration_ms": 50},
            "today": {"tool_calls": 2, "chat_requests": 1, "duration_ms": 10,
                      "tokens_total": 20},
        }
        quotas = {
            "tool_calls_per_day": 10, "tool_calls_total": 20,
            "chat_requests_per_day": 4, "tokens_total": 200,
            "duration_ms_per_day": 100, "desconhecida": 1,
        }
        text = ui.render_usage(usage, quotas)
        self.assertIn("Uso e cotas reais", text)
        self.assertIn("2/10", text)
        self.assertIn("[██░░░░░░░░] 20%", text)
        self.assertIn("5/20", text)
        self.assertIn("100/200", text)
        self.assertIn("[█████░░░░░] 50%", text)
        self.assertNotIn("desconhecida", text)

    def test_usage_without_quotas_and_without_usage(self):
        usage = {
            "events": 3, "tokens_measured": True,
            "totals": {"tool_calls": 2, "chat_requests": 1, "tokens_total": 7},
            "today": {"tool_calls": 1, "chat_requests": 0},
        }
        text = ui.render_usage(usage)
        self.assertIn("Uso real registrado", text)
        self.assertIn("chamadas de ferramenta: hoje=1 total=2", text)
        self.assertIn("tokens:                 total=7", text)
        no_tokens = dict(usage, tokens_measured=False)
        self.assertNotIn("tokens:", ui.render_usage(no_tokens))
        empty = ui.render_usage({"events": 0, "totals": {}, "today": {}})
        self.assertIn("sem eventos registrados", empty)
        self.assertEqual(ui.render_usage(None), "")
        # quotas com bool/negativo são ignorados
        self.assertIn("sem eventos registrados",
                      ui.render_usage({"events": 0, "totals": {}, "today": {}},
                                      {"tool_calls_total": True, "tokens_total": -1}))
        self.assertIn("0/5",
                      ui.render_usage({"events": 0, "totals": {}, "today": {}},
                                      {"tool_calls_total": 5}))

    def test_render_status_table_aligned_fields_and_usage(self):
        status = {
            "agent": "Kodama", "brain": "mock", "tool_mode": "approve_writes",
            "tools": [f"tool_{i}" for i in range(15)],
            "sessions_loaded": ["default", "s2"],
        }
        usage = {"events": 1, "tokens_measured": False,
                 "totals": {"tool_calls": 1, "chat_requests": 0},
                 "today": {"tool_calls": 1, "chat_requests": 0}}
        text = ui.render_status(status, server="online",
                                server_addr="127.0.0.1:8765", usage=usage)
        for token in ("Agente", "Kodama", "Cérebro", "mock", "Modo", "approve_writes",
                      "Ferramentas", "15 registradas", "Sessões", "default, s2",
                      "Servidor", "online (127.0.0.1:8765)", "Uso real registrado"):
            self.assertIn(token, text)
        self.assertNotIn("\x1b[", text)
        # linhas da tabela têm a mesma largura
        table_lines = [line for line in text.splitlines() if line[:1] in "╭├│╰"]
        self.assertGreater(len(table_lines), 4)
        self.assertEqual(len({len(line) for line in table_lines}), 1)
        colored = ui.render_status(status, colors=ui.Colors(True), server="offline")
        self.assertIn("\x1b[", colored)

    def test_render_status_defaults_and_string_sessions(self):
        text = ui.render_status({"sessions_loaded": "s1", "tools": None,
                                 "server": "online"}, server_addr="x:1")
        self.assertIn("s1", text)
        self.assertIn("0 registradas", text)
        self.assertIn("online (x:1)", text)
        text2 = ui.render_status({"tools": [], "sessions_loaded": []}, server="custom")
        self.assertIn("Servidor", text2)
        self.assertIn("custom", text2)
        self.assertIn("nenhuma", text2)
        self.assertIn("—", text2)

    def test_cli_status_tty_table_non_tty_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = TTYStringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with mock.patch("prototype_agent.terminal_ui.probe_server", return_value=True):
                    with redirect_stdout(out):
                        rc = main(["--home", tmp, "--brain", "mock", "status"])
            text = out.getvalue()
            self.assertEqual(rc, 0)
            self.assertIn("Ferramentas", text)
            self.assertIn("15 registradas", text)
            self.assertIn("online (127.0.0.1:8765)", text)
            with self.assertRaises(json.JSONDecodeError):
                json.loads(text)

            out2 = io.StringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with redirect_stdout(out2):
                    rc2 = main(["--home", tmp, "--brain", "mock", "status"])
            self.assertEqual(rc2, 0)
            self.assertEqual(json.loads(out2.getvalue())["brain"], "mock")
            self.assertNotIn("\x1b[", out2.getvalue())

    def test_cli_status_tty_real_daemon_usage_and_quotas(self):
        from prototype_agent.daemon import AgentDaemon
        from prototype_agent.model import MockBrain
        from prototype_agent.quotas import QuotaLimits

        with tempfile.TemporaryDirectory() as tmp:
            real = AgentDaemon(Path(tmp), brain=MockBrain(),
                               quotas=QuotaLimits(tool_calls_total=10))
            real.usage.record("tool_call", tool="read_file", ok=True, duration_ms=1)
            out = TTYStringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", return_value=real):
                with mock.patch("prototype_agent.terminal_ui.probe_server", return_value=False):
                    with redirect_stdout(out):
                        rc = main(["--home", tmp, "--brain", "mock", "status"])
            text = out.getvalue()
            self.assertEqual(rc, 0)
            self.assertIn("Uso e cotas reais", text)
            self.assertIn("1/10", text)

    def test_cli_status_tty_usage_report_error_ignored(self):
        class BrokenUsage:
            def report(self):
                raise RuntimeError("falhou")

        with tempfile.TemporaryDirectory() as tmp:
            d = FakeDaemon()
            d.usage = BrokenUsage()

            def factory(*args, **kwargs):
                return d

            out = TTYStringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", side_effect=factory):
                with mock.patch("prototype_agent.terminal_ui.probe_server", return_value=False):
                    with redirect_stdout(out):
                        rc = main(["--home", tmp, "--brain", "mock", "status"])
            self.assertEqual(rc, 0)
            self.assertIn("Servidor", out.getvalue())


class SpinnerAndServerTests(unittest.TestCase):
    def test_spinner_disabled_writes_nothing(self):
        out = io.StringIO()
        with ui.Spinner(out, enabled=False, interval=0.01) as sp:
            sp.pause()
            sp.resume()
            sp.start()
        self.assertEqual(out.getvalue(), "")

    def test_spinner_enabled_writes_frames_and_clears(self):
        out = TTYStringIO()
        sp = ui.Spinner(out, interval=0.01, message="pensando...")
        sp.start()
        time.sleep(0.035)
        sp.pause()
        self.assertIn("pensando...", out.getvalue())
        self.assertIn("\r", out.getvalue())
        sp.resume()
        time.sleep(0.015)
        sp.stop()
        sp.stop()  # idempotente
        self.assertGreater(len(out.getvalue()), 0)

    def test_spinner_auto_detect_and_error_stream(self):
        class BadStream:
            def isatty(self):
                return True

            def write(self, text):
                raise OSError("fechado")

            def flush(self):
                raise OSError("fechado")

        sp = ui.Spinner(BadStream(), interval=0.005)
        self.assertTrue(sp.enabled)
        sp._write_frame("|")
        sp._clear()
        sp.start()
        time.sleep(0.02)
        sp.stop()

    def test_probe_server_real_socket_and_invalid(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        try:
            self.assertTrue(ui.probe_server("127.0.0.1", port))
        finally:
            server.close()
        self.assertFalse(ui.probe_server("127.0.0.1", port, timeout=0.05))
        self.assertFalse(ui.probe_server("127.0.0.1", "invalida"))

    def test_server_endpoint_env_and_fallback(self):
        self.assertEqual(ui.server_endpoint({}), ("127.0.0.1", 8765))
        self.assertEqual(ui.server_endpoint({"KODAMA_SERVER_HOST": "localhost",
                                             "KODAMA_SERVER_PORT": "9000"}),
                         ("localhost", 9000))
        self.assertEqual(ui.server_endpoint({"KODAMA_SERVER_PORT": "xx"}),
                         ("127.0.0.1", 8765))

    def test_cli_tool_task_non_tty_keeps_json_without_spinner(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = io.StringIO()
            err = TTYStringIO()
            with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                with redirect_stdout(out), redirect_stderr(err):
                    rc = main(["--home", tmp, "--brain", "mock", "tool-task", "oi"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(out.getvalue())["status"], "done")
            self.assertEqual(err.getvalue(), "")
            self.assertNotIn("\x1b[", out.getvalue())


class HelpPtTests(unittest.TestCase):
    def test_root_help_in_portuguese_keeps_flags_and_commands(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = out.getvalue()
        self.assertIn("uso: kodama", text)
        self.assertNotIn("usage:", text)
        for token in ("opções:", "comandos:",
                      "--home", "--brain", "--allow-shell", "--tool-mode",
                      "--no-color"):
            self.assertIn(token, text)
        for cmd in ("init", "serve", "background", "chat", "tool-task", "status",
                    "doctor", "hash-key", "tenants", "cleanup"):
            self.assertIn(cmd, text)
        self.assertIn("mostra esta ajuda e sai", text)

    def test_subcommand_help_in_portuguese(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                main(["chat", "--help"])
        self.assertEqual(ctx.exception.code, 0)
        text = out.getvalue()
        self.assertIn("uso: kodama chat", text)
        self.assertIn("opções:", text)
        self.assertIn("argumentos:", text)
        self.assertIn("--session", text)

    def test_no_color_after_subcommand_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = TTYStringIO()
            with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}):
                with mock.patch("prototype_agent.cli.AgentDaemon", FakeDaemon):
                    with mock.patch("prototype_agent.terminal_ui.probe_server",
                                    return_value=False):
                        with redirect_stdout(out):
                            rc = main(["--home", tmp, "--brain", "mock", "status", "--no-color"])
            self.assertEqual(rc, 0)
            self.assertIn("Ferramentas", out.getvalue())
            self.assertNotIn("\x1b[", out.getvalue())

    def test_iter_plain_lines_strips_ansi(self):
        lines = list(ui.iter_plain_lines("\x1b[38;2;1;2;3mok\x1b[0m\nplain"))
        self.assertEqual(lines, ["ok", "plain"])


if __name__ == "__main__":
    unittest.main()
