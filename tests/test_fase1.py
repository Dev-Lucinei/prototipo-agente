"""Fase 1 — cobertura de requisitos documentados no README.

Requisitos rastreados:
- continuidade de sessão do OpenCode com mapeamento persistido;
- primeira mensagem com contexto completo, seguintes só com a mensagem nova;
- API HTTP local GET /api/status e POST /api/chat;
- executor restrito também contra caminhos absolutos e '..';
- heartbeat com agendamentos simples de config/schedules.json;
- erro claro quando o binário do OpenCode não existe;
- síntese de alinhamento ausente não quebra o carregamento de contexto.
"""
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.core import AgentHome
from prototype_agent.daemon import AgentDaemon, make_server
from prototype_agent.executor import CommandDenied, Executor
from prototype_agent.model import BrainUnavailable, MockBrain, OpenCodeBrain
from tests.test_agent import make_home


FAKE_OPENCODE = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
calls = Path.cwd() / "fake-opencode-calls.jsonl"
with calls.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:], "stdin": sys.stdin.read()}) + "\\n")
print(json.dumps({"type": "step_start", "sessionID": "ses_fake"}))
print(json.dumps({"type": "text", "sessionID": "ses_fake",
                  "part": {"type": "text", "text": "resposta do cérebro"}}))
"""


class OpenCodeContinuityTests(unittest.TestCase):
    def test_first_call_sends_context_and_second_reuses_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp))
            fake = Path(tmp) / "opencode"
            fake.write_text(FAKE_OPENCODE, encoding="utf-8")
            fake.chmod(0o755)
            brain = OpenCodeBrain(home, binary=str(fake))

            reply = brain.complete(
                "CONTEXTO-COMPLETO",
                [{"role": "user", "content": "primeira"}],
                "Kodama", session_key="default")
            self.assertEqual(reply, "resposta do cérebro")

            brain.complete(
                "CONTEXTO-COMPLETO",
                [{"role": "user", "content": "primeira"},
                 {"role": "assistant", "content": "resposta do cérebro"},
                 {"role": "user", "content": "segunda"}],
                "Kodama", session_key="default")

            calls = [json.loads(line) for line in
                     (Path(tmp) / "fake-opencode-calls.jsonl")
                     .read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(calls), 2)
            self.assertIn("CONTEXTO-COMPLETO", calls[0]["stdin"])
            self.assertIn("primeira", calls[0]["stdin"])
            self.assertNotIn("--session", calls[0]["argv"])
            self.assertIn("--session", calls[1]["argv"])
            self.assertIn("ses_fake", calls[1]["argv"])
            self.assertEqual(calls[1]["stdin"], "segunda")

            mapping = json.loads(
                (Path(tmp) / "state" / "opencode-sessions.json")
                .read_text(encoding="utf-8"))
            self.assertEqual(mapping, {"default": "ses_fake"})

    def test_missing_binary_raises_clear_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(Path(tmp), binary="/nao/existe/opencode")
            with self.assertRaises(BrainUnavailable):
                brain.complete("ctx", [{"role": "user", "content": "oi"}], "Kodama")


class HttpApiTests(unittest.TestCase):
    def test_status_and_chat_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
            server = make_server(daemon, host="127.0.0.1", port=0)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/status", timeout=5) as response:
                    status = json.loads(response.read().decode("utf-8"))
                self.assertEqual(status["agent"], "Kodama")
                self.assertEqual(status["brain"], "mock")

                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/chat",
                    data=json.dumps({"message": "/status"}).encode("utf-8"),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(request, timeout=5) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                self.assertIn("Kodama", payload["reply"])
            finally:
                server.shutdown()
                server.server_close()
                daemon.stop()


class GuardrailTests(unittest.TestCase):
    def test_executor_denies_absolute_and_parent_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = Executor(Path(tmp), enabled=True)
            with self.assertRaises(CommandDenied):
                executor.run("ls /etc")
            with self.assertRaises(CommandDenied):
                executor.run("ls ../")

    def test_heartbeat_reports_due_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = make_home(Path(tmp))
            config = Path(tmp) / "config"
            config.mkdir(exist_ok=True)
            (config / "schedules.json").write_text(json.dumps([
                {"time": datetime.now().strftime("%H:%M"), "message": "revisar memória"},
                {"time": "00:00" if datetime.now().strftime("%H:%M") != "00:00" else "23:59",
                 "message": "não vence agora"},
            ]), encoding="utf-8")
            daemon = AgentDaemon(home, brain=MockBrain())
            self.assertEqual(daemon.heartbeat_once()["due"], ["revisar memória"])

    def test_missing_alignment_synthesis_does_not_break_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            context = home.load_context()
            self.assertIn("AGENTS.md", context)
            self.assertNotIn("ALIGNMENT_SYNTHESIS", context)


if __name__ == "__main__":
    unittest.main()
