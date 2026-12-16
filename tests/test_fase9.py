import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.core import AgentHome
from prototype_agent.daemon import AgentDaemon
from prototype_agent.events import EventLog
from prototype_agent.model import MockBrain, OpenCodeBrain


def make_home(root: Path) -> Path:
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n\nRegra um.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n\n- fato guardado\n", encoding="utf-8")
    return root


class EventLogTests(unittest.TestCase):
    def test_append_writes_required_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = EventLog(Path(tmp) / "events.jsonl")
            entry = log.append("brain_attempt", {"session_id": "s1", "outcome": "success"})
            self.assertTrue(entry["event_id"])
            self.assertEqual(entry["event_type"], "brain_attempt")
            self.assertTrue(entry["ts"])
            lines = (Path(tmp) / "events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            stored = json.loads(lines[0])
            self.assertEqual(stored["event_type"], "brain_attempt")
            self.assertEqual(stored["session_id"], "s1")
            self.assertEqual(stored["outcome"], "success")

    def test_idempotent_by_event_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = EventLog(Path(tmp) / "events.jsonl")
            first = log.append("cleanup", {"removed": 1}, event_id="evt-1")
            second = log.append("cleanup", {"removed": 999}, event_id="evt-1")
            self.assertIsNotNone(first)
            self.assertIsNone(second)  # duplicado ignorado
            lines = (Path(tmp) / "events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            self.assertEqual(json.loads(lines[0])["removed"], 1)

    def test_summary_counts_by_type_and_outcome(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = EventLog(Path(tmp) / "events.jsonl")
            log.append("brain_attempt", {"outcome": "success"})
            log.append("brain_attempt", {"outcome": "error"})
            log.append("policy_decision", {"decision": "blocked"})
            summary = log.summary()
            self.assertEqual(summary["total"], 3)
            self.assertEqual(summary["by_type"]["brain_attempt"], 2)
            self.assertEqual(summary["by_type"]["policy_decision"], 1)

    def test_append_never_raises_on_io_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            # path points to a directory to force write error
            bad = Path(tmp) / "dir"
            bad.mkdir()
            log = EventLog(bad)  # can't append to a dir
            # should not raise
            result = log.append("x", {"a": 1})
            self.assertIsNone(result)

    def test_no_sensitive_content_helper(self):
        # garante que o log não recebe campos proibidos por convenção do chamador;
        # o EventLog filtra chaves sensíveis conhecidas.
        with tempfile.TemporaryDirectory() as tmp:
            log = EventLog(Path(tmp) / "events.jsonl")
            log.append("policy_decision", {
                "action": "lembrar",
                "content": "senha secreta",
                "prompt": "texto privado",
                "message": "oi privado",
                "note": "segredo",
            })
            stored = json.loads((Path(tmp) / "events.jsonl").read_text().strip())
            self.assertNotIn("content", stored)
            self.assertNotIn("prompt", stored)
            self.assertNotIn("message", stored)
            self.assertNotIn("note", stored)
            self.assertEqual(stored["action"], "lembrar")


class EventLogIntegrationTests(unittest.TestCase):
    def test_daemon_cleanup_logs_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            for sid in ("s1", "s2"):
                s = home.root / "agents" / f"agent-{sid}" / "sessions"
                s.mkdir(parents=True, exist_ok=True)
                (s / f"{sid}.jsonl").write_text('{"role":"user","content":"oi"}\n', encoding="utf-8")
                (s / "sessions.json").write_text(json.dumps({
                    "version": 1, "sessions": [{"session_id": sid, "updated_at": "2026-01-01T00:00:00+00:00"}]
                }), encoding="utf-8")
            daemon = AgentDaemon(home.root, brain=MockBrain())
            report = daemon.cleanup_sessions(max_count=1, apply=True)
            self.assertEqual(len(report["removed"]), 1)
            events = (home.root / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()
            cleanup_events = [json.loads(l) for l in events if json.loads(l)["event_type"] == "cleanup"]
            self.assertEqual(len(cleanup_events), 1)
            self.assertEqual(cleanup_events[0]["removed_count"], 1)

    def test_policy_decision_also_logged_to_unified_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
            daemon.chat("/status")
            events = (Path(tmp) / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()
            types = [json.loads(l)["event_type"] for l in events]
            self.assertIn("policy_decision", types)

    def test_brain_attempt_logged_to_unified_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            make_home(home)
            event_log = EventLog(home / "state" / "events.jsonl")
            brain = OpenCodeBrain(home, binary="/bin/false", event_log=event_log)
            # força um registro direto (sem chamar opencode real)
            brain._log_attempt("sess1", "model-x", "error", __import__('time').monotonic(), "falhou")
            events = (home / "state" / "events.jsonl").read_text(encoding="utf-8").splitlines()
            brain_events = [json.loads(l) for l in events if json.loads(l)["event_type"] == "brain_attempt"]
            self.assertTrue(brain_events)
            self.assertEqual(brain_events[0]["outcome"], "error")
            self.assertEqual(brain_events[0]["session_id"], "sess1")
            # sem conteúdo sensível
            self.assertNotIn("prompt", brain_events[0])

    def test_unified_log_has_no_message_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
            daemon.chat("olá segredo")
            daemon.chat("/lembrar minha senha é 123")
            raw = (Path(tmp) / "state" / "events.jsonl").read_text(encoding="utf-8")
            self.assertNotIn("segredo", raw)
            self.assertNotIn("minha senha", raw)


if __name__ == "__main__":
    unittest.main()
