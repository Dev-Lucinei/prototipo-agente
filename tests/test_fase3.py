"""Fase 3 — desempenho de sessões longas sem mudar o formato em disco.

Requisito: appends repetidos não relêem a transcrição inteira a cada
mensagem (custo quadrático), mas uma escrita externa continua visível.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.core import AgentHome, Session
from tests.test_agent import make_home


class LongSessionPerformanceTests(unittest.TestCase):
    def test_repeated_appends_do_not_reread_transcript_each_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(AgentHome(make_home(Path(tmp))), session_id="longa")
            original_read_text = Path.read_text
            transcript_reads = []

            def counting_read_text(path, *args, **kwargs):
                if path == session.transcript_path:
                    transcript_reads.append(path)
                return original_read_text(path, *args, **kwargs)

            with patch.object(Path, "read_text", counting_read_text):
                for index in range(60):
                    session.append("user", f"mensagem {index}")

            # No máximo a leitura inicial; o resto vem do cache incremental.
            self.assertLessEqual(len(transcript_reads), 1)
            self.assertEqual(len(session.messages()), 60)
            metadata = json.loads(session.metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(metadata["sessions"][0]["item_count"], 60)

    def test_external_append_is_still_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session(AgentHome(make_home(Path(tmp))), session_id="externa")
            session.append("user", "primeira")
            with session.transcript_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(
                    {"role": "assistant", "content": "externa",
                     "at": "2026-12-15T00:00:00+00:00"}) + "\n")
            contents = [m["content"] for m in session.messages()]
            self.assertEqual(contents, ["primeira", "externa"])
            session.append("user", "terceira")
            self.assertEqual(
                [m["content"] for m in session.messages()],
                ["primeira", "externa", "terceira"])


if __name__ == "__main__":
    unittest.main()
