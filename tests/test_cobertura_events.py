"""Cobertura das bordas de I/O e validação do EventLog."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.events import EventLog


class EventLogIOTests(unittest.TestCase):
    def test_missing_file_is_empty_and_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = EventLog(Path(tmp) / "nao-existe.jsonl")
            self.assertEqual(log.iter_events(), [])
            self.assertEqual(log.export_jsonl(), "")
            self.assertEqual(log.verify_chain()["valid"], True)
            self.assertEqual(log.verify_chain()["events"], 0)
            self.assertEqual(log.summary()["total"], 0)

    def test_load_skips_blank_and_invalid_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text('\n{nao-json}\n{"event_id": "e1", "event_type": "x"}\n',
                            encoding="utf-8")
            log = EventLog(path)
            # append carrega o arquivo e preserva o evento legado
            entry = log.append("novo", {"v": 1})
            self.assertIsNotNone(entry)
            self.assertEqual(entry["prev_hash"], None)
            self.assertEqual(len(log.iter_events()), 2)

    def test_iter_events_skips_blank_and_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text('\n{invalido}\n{"event_type": "ok"}\n', encoding="utf-8")
            events = EventLog(path).iter_events()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["event_type"], "ok")

    def test_read_errors_return_empty_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "dir.jsonl"
            directory.mkdir()
            log = EventLog(directory)
            self.assertEqual(log.iter_events(), [])
            self.assertEqual(log.export_jsonl(), "")
            result = log.verify_chain()
            self.assertFalse(result["valid"])
            self.assertIn("io_error", result["error"])

    def test_export_adds_trailing_newline_when_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text('{"a": 1}', encoding="utf-8")
            self.assertEqual(EventLog(path).export_jsonl(), '{"a": 1}\n')

    def test_verify_chain_detects_invalid_json_and_non_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            path.write_text('{nao-json}\n', encoding="utf-8")
            result = EventLog(path).verify_chain()
            self.assertFalse(result["valid"])
            self.assertEqual(result["error"], "invalid_json")
            self.assertEqual(result["index"], 0)

            path.write_text('[1, 2]\n', encoding="utf-8")
            result = EventLog(path).verify_chain()
            self.assertFalse(result["valid"])
            self.assertEqual(result["error"], "not_object")

    def test_verify_chain_detects_prev_hash_mismatch_and_skips_blank(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            log = EventLog(path)
            log.append("a", {"v": 1}, event_id="e1")
            log.append("b", {"v": 2}, event_id="e2")
            lines = path.read_text(encoding="utf-8").splitlines()
            # insere linha em branco no meio: contador ignora
            lines.insert(1, "")
            # corrompe prev_hash do segundo evento
            second = json.loads(lines[2])
            second["prev_hash"] = "forjado"
            lines[2] = json.dumps(second, ensure_ascii=False)
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            result = log.verify_chain()
            self.assertFalse(result["valid"])
            self.assertEqual(result["error"], "prev_hash_mismatch")
            self.assertEqual(result["events"], 2)

    def test_summary_counts_outcome_or_decision(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "events.jsonl"
            log = EventLog(path)
            log.append("tool", {"outcome": "ok"}, event_id="1")
            log.append("tool", {"decision": "blocked"}, event_id="2")
            log.append("outro", {}, event_id="3")
            summary = log.summary()
            self.assertEqual(summary["total"], 3)
            self.assertEqual(summary["by_type"], {"tool": 2, "outro": 1})
            self.assertEqual(summary["by_outcome"], {"tool:ok": 1, "tool:blocked": 1})

    def test_append_returns_none_when_path_cannot_be_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "nao-e-arquivo"
            directory.mkdir()
            log = EventLog(directory)
            self.assertIsNone(log.append("x", {"v": 1}))


if __name__ == "__main__":
    unittest.main()
