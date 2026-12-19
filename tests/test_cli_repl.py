"""Testes do modo interativo (REPL) da CLI Kodama."""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent import terminal_ui as ui
from prototype_agent.cli import main
from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import MockBrain
from prototype_agent.quotas import QuotaExceeded
from prototype_agent.repl import run_repl


def make_home(root: Path) -> Path:
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Kodama\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n", encoding="utf-8")
    return root


class TTYStringIO(io.StringIO):
    def isatty(self):
        return True


def scripted(lines):
    it = iter(lines)
    prompts = []

    def read(prompt=""):
        prompts.append(prompt)
        try:
            return next(it)
        except StopIteration:
            raise EOFError

    return read, prompts


class FakeDaemon:
    def __init__(self):
        self.brain = MockBrain()
        self.calls = []
        self._pending = []

    def status(self):
        return {"agent": "Kodama", "brain": "mock", "tool_mode": "approve_writes",
                "tools": ["list_files", "write_file"], "sessions_loaded": ["default"]}

    def pending_approvals(self):
        return list(self._pending)

    def approve(self, approval_id):
        self._pending = [p for p in self._pending if p["approval_id"] != approval_id]
        return {"approved": True, "approval_id": approval_id}

    def chat(self, message, session_id="default", approved_id=None):
        self.calls.append((message, session_id, approved_id))
        if message == "explode":
            raise QuotaExceeded(tenant_id="default", quota="chat_requests_per_day",
                                limit=1, used=1, window="day")
        if message.startswith("/lembrar "):
            return f"Guardei na memória diária: {message[9:]}"
        if message.startswith("/memoria "):
            return f"hit: {message[9:]}"
        return f"resposta: {message}"


class ReplTests(unittest.TestCase):
    def run_fake(self, lines, daemon=None):
        daemon = daemon or FakeDaemon()
        out = io.StringIO()
        read, prompts = scripted(lines)
        rc = run_repl(daemon, colors=ui.Colors(False),
                      spinner=ui.Spinner(io.StringIO(), enabled=False),
                      input_fn=read, output=out, mode="approve_writes",
                      brain_name="mock", server="offline")
        return rc, out.getvalue(), daemon, prompts

    def test_banner_prompt_chat_and_clean_exit(self):
        rc, text, daemon, prompts = self.run_fake(["olá", "/sair"])
        self.assertEqual(rc, 0)
        self.assertIn("Kodama CLI", text)
        self.assertIn("resposta: olá", text)
        self.assertTrue(any("❯" in p for p in prompts))
        self.assertEqual(daemon.calls, [("olá", "default", None)])

    def test_eof_and_keyboard_interrupt_exit_clean(self):
        rc, _, _, _ = self.run_fake([])
        self.assertEqual(rc, 0)

        def boom(prompt=""):
            raise KeyboardInterrupt

        out = io.StringIO()
        rc = run_repl(FakeDaemon(), colors=ui.Colors(False),
                      spinner=ui.Spinner(io.StringIO(), enabled=False),
                      input_fn=boom, output=out, mode="approve_writes")
        self.assertEqual(rc, 0)

    def test_slash_commands(self):
        rc, text, daemon, _ = self.run_fake(
            ["/help", "/status", "/ferramentas", "/lembrar fato x",
             "/memoria fato", "/desconhecido", "/sair"])
        self.assertEqual(rc, 0)
        for token in ("/nova", "/sair", "Kodama Forest — status",
                      "list_files", "Guardei", "hit: fato", "não reconhecido"):
            self.assertIn(token, text)
        # /help, /status, /ferramentas e desconhecido não chamam o cérebro
        self.assertEqual([c[0] for c in daemon.calls],
                         ["/lembrar fato x", "/memoria fato"])

    def test_nova_session_changes_session_id(self):
        rc, text, daemon, _ = self.run_fake(["um", "/nova", "dois", "/sair"])
        self.assertEqual(rc, 0)
        self.assertIn("Nova sessão", text)
        self.assertEqual(daemon.calls[0][1], "default")
        self.assertNotEqual(daemon.calls[1][1], "default")

    def test_brain_error_returns_to_prompt_without_duplicate(self):
        rc, text, daemon, _ = self.run_fake(["explode", "olá", "/sair"])
        self.assertEqual(rc, 0)
        self.assertIn("cota", text.lower())
        self.assertIn("resposta: olá", text)
        self.assertEqual([c[0] for c in daemon.calls], ["explode", "olá"])

    def test_empty_lines_reprompt(self):
        rc, text, daemon, _ = self.run_fake(["", "   ", "/sair"])
        self.assertEqual(rc, 0)
        self.assertEqual(daemon.calls, [])

    def test_tarefa_approval_denied_no_effect_real_daemon(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp))
            daemon = AgentDaemon(home, brain=MockBrain())
            out = io.StringIO()
            read, _ = scripted(
                ["/tarefa WRITE_FILE path=nota.txt content=oi", "r", "/sair"])
            rc = run_repl(daemon, colors=ui.Colors(False),
                          spinner=ui.Spinner(io.StringIO(), enabled=False),
                          input_fn=read, output=out, mode="approve_writes",
                          brain_name="mock", server="offline")
            self.assertEqual(rc, 0)
            self.assertIn("[a]provar", out.getvalue())
            self.assertFalse((home / "workspace" / "nota.txt").exists())

    def test_tarefa_approval_approved_writes_real_daemon(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp))
            daemon = AgentDaemon(home, brain=MockBrain())
            out = io.StringIO()
            read, _ = scripted(
                ["/tarefa WRITE_FILE path=nota.txt content=oi", "a", "/sair"])
            rc = run_repl(daemon, colors=ui.Colors(False),
                          spinner=ui.Spinner(io.StringIO(), enabled=False),
                          input_fn=read, output=out, mode="approve_writes",
                          brain_name="mock", server="offline")
            self.assertEqual(rc, 0)
            self.assertEqual((home / "workspace" / "nota.txt").read_text(), "oi")

    def test_real_chat_session_history_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp))
            daemon = AgentDaemon(home, brain=MockBrain())
            out = io.StringIO()
            read, _ = scripted(["/lembrar fato repl", "/memoria fato repl", "/sair"])
            rc = run_repl(daemon, colors=ui.Colors(False),
                          spinner=ui.Spinner(io.StringIO(), enabled=False),
                          input_fn=read, output=out, mode="approve_writes",
                          brain_name="mock", server="offline")
            self.assertEqual(rc, 0)
            self.assertIn("Guardei", out.getvalue())
            self.assertIn("fato repl", out.getvalue())


class CliReplIntegrationTests(unittest.TestCase):
    def test_repl_non_tty_does_not_hang(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(sys, "stdin", io.StringIO("")):
                with redirect_stdout(out), redirect_stderr(err):
                    rc = main(["--home", tmp, "--brain", "mock", "repl"])
            self.assertEqual(rc, 2)
            self.assertIn("terminal", (out.getvalue() + err.getvalue()).lower())

    def test_no_args_non_tty_shows_help_without_hang(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO("")):
            with redirect_stdout(out), redirect_stderr(err):
                rc = main(["--brain", "mock"])
        self.assertIn(rc, (0, 2))
        self.assertIn("uso: kodama", out.getvalue() + err.getvalue())

    def test_no_args_tty_opens_repl(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_home(Path(tmp))
            out = TTYStringIO()
            lines = iter(["/status", "/sair"])

            def fake_input(prompt=""):
                out.write(prompt)
                return next(lines)

            with mock.patch.object(sys, "stdin", TTYStringIO()):
                with mock.patch("builtins.input", fake_input):
                    with mock.patch("prototype_agent.terminal_ui.probe_server",
                                    return_value=False):
                        with redirect_stdout(out), redirect_stderr(io.StringIO()):
                            rc = main(["--home", tmp, "--brain", "mock"])
            self.assertEqual(rc, 0)
            self.assertIn("Kodama CLI", out.getvalue())
            self.assertIn("❯", out.getvalue())

    def test_interactive_alias_in_help(self):
        out = io.StringIO()
        with redirect_stdout(out):
            with self.assertRaises(SystemExit) as ctx:
                main(["--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("repl", out.getvalue())


if __name__ == "__main__":
    unittest.main()
