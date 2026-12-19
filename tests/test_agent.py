import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.core import AgentHome, MemoryStore, Session
from prototype_agent.daemon import AgentDaemon
from prototype_agent.executor import CommandDenied, Executor
from prototype_agent.model import MockBrain, OpenCodeBrain, parse_opencode_events


def make_home(root: Path) -> Path:
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Kodama\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n\nRegra um.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n\n- fato guardado\n", encoding="utf-8")
    return root


class CoreTests(unittest.TestCase):
    def test_context_precedence_and_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            self.assertEqual(home.identity_name(), "Kodama")
            context = home.load_context()
            self.assertLess(context.index("AGENTS.md"), context.index("IDENTITY.md"))
            self.assertLess(context.index("IDENTITY.md"), context.index("MEMORY.md"))

    def test_memory_add_and_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(AgentHome(make_home(Path(tmp))))
            store.add_note("reunião sobre arquitetura")
            hits = store.search("arquitetura")
            self.assertEqual(len(hits), 1)
            self.assertIn("reunião", hits[0]["text"])

    def test_session_persistence_and_compaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            session = Session(home, session_id="teste", compaction_threshold=4, keep_recent=2)
            for i in range(6):
                session.append("user", f"mensagem {i}")
            self.assertEqual(len(session.messages()), 6)
            self.assertTrue(session.summary_path.exists())
            metadata = json.loads(session.metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(metadata["sessions"][0]["item_count"], 6)
            self.assertGreaterEqual(metadata["sessions"][0]["compaction_count"], 1)


class BrainTests(unittest.TestCase):
    def test_parse_opencode_events(self):
        stdout = "\n".join([
            json.dumps({"type": "step_start", "sessionID": "ses_123"}),
            json.dumps({"type": "text", "sessionID": "ses_123",
                        "part": {"type": "text", "text": "Olá"}}),
            json.dumps({"type": "text", "sessionID": "ses_123",
                        "part": {"type": "text", "text": "mundo"}}),
        ])
        text, session_id = parse_opencode_events(stdout)
        self.assertEqual(text, "Olá\nmundo")
        self.assertEqual(session_id, "ses_123")

    def test_opencode_command_uses_run_json_and_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            brain = OpenCodeBrain(Path(tmp), binary="opencode",
                                  model="provider/model", agent="build")
            command = brain.build_command("oi", "ses_123")
            self.assertEqual(command[:4], ["opencode", "run", "--format", "json"])
            self.assertIn("--model", command)
            self.assertIn("provider/model", command)
            self.assertIn("--agent", command)
            self.assertIn("--session", command)
            self.assertIn("ses_123", command)
            self.assertNotIn("oi", command)  # prompt vai por stdin, fora do ps


class ExecutorAndDaemonTests(unittest.TestCase):
    def test_executor_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = Executor(Path(tmp), enabled=True)
            self.assertEqual(executor.run("echo oi")["stdout"], "oi")
            with self.assertRaises(CommandDenied):
                executor.run("rm -rf .")
            with self.assertRaises(CommandDenied):
                Executor(Path(tmp), enabled=False).run("echo oi")

    def test_daemon_commands_and_mock_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain(), allow_shell=True)
            self.assertIn("Guardei", daemon.chat("/lembrar testar o protótipo"))
            self.assertIn("testar o protótipo", daemon.chat("/memoria protótipo"))
            self.assertEqual(daemon.chat("/shell echo pronto"), "pronto")
            reply = daemon.chat("olá")
            # mock determinístico: ou responde no chat (legacy) ou bloqueia declarado (não finge execução)
            self.assertTrue(("Kodama" in reply) or ("blocked" in reply.lower()))
            status = json.loads(daemon.chat("/status"))
            self.assertEqual(status["brain"], "mock")
            heartbeat = daemon.heartbeat_once()
            self.assertEqual(heartbeat["agent"], "Kodama")


if __name__ == "__main__":
    unittest.main()
