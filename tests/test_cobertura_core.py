"""Cobertura das bordas de memória, sessões e limpeza (core)."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.core import (
    AgentHome,
    MemoryStore,
    Session,
    _parse_iso8601,
    _session_updated_at,
    cleanup_sessions,
    list_session_dirs,
)


class MemorySearchEdgeTests(unittest.TestCase):
    def test_empty_query_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(Path(tmp))
            self.assertEqual(MemoryStore(home).search("   "), [])

    def test_missing_candidates_and_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(Path(tmp))
            store = MemoryStore(home)
            # sem MEMORY.md e sem arquivos de memória: nada encontrado
            self.assertEqual(store.search("nada"), [])

            (home.root / "MEMORY.md").write_text("agulha 1\nagulha 2\nagulha 3\n", encoding="utf-8")
            hits = store.search("agulha", limit=2)
            self.assertEqual(len(hits), 2)
            self.assertEqual(hits[0]["file"], "MEMORY.md")


class SessionEdgeTests(unittest.TestCase):
    def test_write_metadata_without_messages_and_compaction_count_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(Path(tmp))
            session = Session(home, session_id="s1")
            session._write_metadata()
            meta = json.loads(session.metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(meta["sessions"][0]["item_count"], 0)
            self.assertEqual(meta["sessions"][0]["compaction_count"], 0)

            # summary corrompido => contagem 0 (cache novo)
            session.summary_path.write_text("nao-json", encoding="utf-8")
            session._compaction_count_cache = None
            self.assertEqual(session._compaction_count(), 0)

            # summary válido com contagem explícita
            session.summary_path.write_text(json.dumps({"compaction_count": 2}), encoding="utf-8")
            session._compaction_count_cache = None
            self.assertEqual(session._compaction_count(), 2)

    def test_compact_without_args_and_prompt_messages_with_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(Path(tmp))
            session = Session(home, session_id="s2")
            for i in range(12):
                session.append("user", f"mensagem {i}")
            summary = session.compact()
            self.assertEqual(summary["compaction_count"], 1)
            self.assertIn("user: mensagem 0", summary["summary"])

            prompt = session.prompt_messages()
            self.assertEqual(prompt[0]["role"], "system")
            self.assertIn("Resumo de contexto anterior", prompt[0]["content"])
            self.assertEqual(len(prompt), 11)


class IsoAndListSessionsTests(unittest.TestCase):
    def test_parse_iso8601_edges(self):
        self.assertIsNone(_parse_iso8601(""))
        self.assertIsNone(_parse_iso8601("nao-e-data"))
        naive = _parse_iso8601("2026-01-02T03:04:05")
        self.assertEqual(naive.tzinfo, timezone.utc)

    def test_list_sessions_missing_root_non_agent_and_mtime_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(Path(tmp))

            class FakeHome:
                root = home.root

            # remove agentes para simular raiz ausente
            (home.root / "agents").rmdir()
            self.assertEqual(list_session_dirs(FakeHome()), [])
            (home.root / "agents").mkdir()

            # diretório que não começa com agent- é ignorado
            (home.root / "agents" / "outro").mkdir()
            agent_dir = home.root / "agents" / "agent-s-meta"
            (agent_dir / "sessions").mkdir(parents=True)
            (agent_dir / "sessions" / "sessions.json").write_text("{invalido", encoding="utf-8")
            # fallback de mtime
            (agent_dir / "sessions" / "transcript.jsonl").write_text("x\n", encoding="utf-8")
            updated = _session_updated_at(agent_dir)
            self.assertIsNotNone(updated)

            # diretório sem nenhum arquivo => None
            empty_agent = home.root / "agents" / "agent-s-empty"
            empty_agent.mkdir()
            self.assertIsNone(_session_updated_at(empty_agent))

            items = list_session_dirs(FakeHome())
            ids = [i["session_id"] for i in items]
            self.assertIn("s-meta", ids)
            self.assertIn("s-empty", ids)
            self.assertNotIn("outro", ids)
            # sessão sem data vai para o fim da ordenação
            self.assertEqual(ids[-1], "s-empty")


class CleanupEdgeTests(unittest.TestCase):
    def test_naive_now_and_age_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(Path(tmp))
            old_session = Session(home, session_id="velha")
            old_session.append("user", "oi")
            (home.root / "agents" / "agent-sem-meta").mkdir()

            now = (datetime.now(timezone.utc) + timedelta(days=40)).replace(tzinfo=None)
            report = cleanup_sessions(home, max_age_days=7, now=now, apply=False)
            self.assertEqual(report["candidates"], ["velha"])
            self.assertNotIn("velha", report["kept"])
            self.assertIn("sem-meta", report["kept"])
            self.assertEqual(report["removed"], [])

    def test_apply_with_no_sessions_removes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(Path(tmp))
            report = cleanup_sessions(home, max_count=0, apply=True)
            self.assertEqual(report["removed"], [])
            self.assertFalse(report["dry_run"])
            self.assertEqual(report["total"], 0)


if __name__ == "__main__":
    unittest.main()
