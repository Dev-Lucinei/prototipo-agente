"""Fase 6 — retenção e limpeza de sessões antigas.

Requisitos (pedido da fase + README/AGENTS):
- política configurável por idade e/ou quantidade;
- nunca apagar a sessão ativa;
- dry-run por padrão ou comando explícito de limpeza;
- não inventar requisitos; mudanças mínimas.
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.cli import main
from prototype_agent.core import AgentHome, Session, cleanup_sessions, list_session_dirs
from prototype_agent.daemon import AgentDaemon
from prototype_agent.model import MockBrain


def make_home(root: Path) -> Path:
    (root / "IDENTITY.md").write_text(
        "# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    (root / "AGENTS.md").write_text(
        "# Protocolos\n\nRegra um.\n", encoding="utf-8")
    return root


def make_session(home: AgentHome, session_id: str, updated_at: datetime) -> Session:
    session = Session(home, session_id=session_id)
    session.append("user", f"msg {session_id}")
    session.append("assistant", f"ok {session_id}")
    # Ajusta updated_at no metadata para simular idade.
    meta = json.loads(session.metadata_path.read_text(encoding="utf-8"))
    iso = updated_at.isoformat(timespec="seconds")
    meta["sessions"][0]["created_at"] = iso
    meta["sessions"][0]["updated_at"] = iso
    session.metadata_path.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return session


class CleanupCoreTests(unittest.TestCase):
    def test_list_session_dirs_returns_sessions_with_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            make_session(home, "s1", now)
            make_session(home, "s2", now - timedelta(days=10))
            items = list_session_dirs(home)
            ids = {i["session_id"] for i in items}
            self.assertEqual(ids, {"s1", "s2"})
            by_id = {i["session_id"]: i for i in items}
            self.assertTrue(by_id["s1"]["path"].endswith("agent-s1"))

    def test_dry_run_is_default_and_does_not_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            make_session(home, "velha", now - timedelta(days=30))
            make_session(home, "nova", now)
            report = cleanup_sessions(home, max_age_days=7, now=now)
            self.assertTrue(report["dry_run"])
            self.assertIn("velha", report["candidates"])
            self.assertNotIn("nova", report["candidates"])
            self.assertEqual(report["removed"], [])
            # nada apagado
            self.assertTrue((home.root / "agents" / "agent-velha").exists())
            self.assertTrue((home.root / "agents" / "agent-nova").exists())

    def test_apply_removes_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            make_session(home, "velha", now - timedelta(days=30))
            make_session(home, "nova", now)
            report = cleanup_sessions(home, max_age_days=7, now=now, apply=True)
            self.assertFalse(report["dry_run"])
            self.assertEqual(report["removed"], ["velha"])
            self.assertFalse((home.root / "agents" / "agent-velha").exists())
            self.assertTrue((home.root / "agents" / "agent-nova").exists())

    def test_never_deletes_active_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            make_session(home, "ativa", now - timedelta(days=30))
            make_session(home, "antiga", now - timedelta(days=30))
            report = cleanup_sessions(
                home, max_age_days=7, now=now, apply=True,
                active_session_ids={"ativa"})
            self.assertIn("ativa", report["protected"])
            self.assertNotIn("ativa", report["removed"])
            self.assertIn("ativa", report["kept"])
            self.assertIn("antiga", report["removed"])
            self.assertTrue((home.root / "agents" / "agent-ativa").exists())
            self.assertFalse((home.root / "agents" / "agent-antiga").exists())

    def test_policy_by_max_count_keeps_most_recent(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            make_session(home, "s1", now - timedelta(days=3))
            make_session(home, "s2", now - timedelta(days=2))
            make_session(home, "s3", now - timedelta(days=1))
            report = cleanup_sessions(home, max_count=2, now=now, apply=True)
            # mantém as 2 mais recentes: s3, s2
            self.assertEqual(sorted(report["kept"]), ["s2", "s3"])
            self.assertEqual(report["removed"], ["s1"])
            self.assertFalse((home.root / "agents" / "agent-s1").exists())

    def test_policy_age_or_count_combined(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            # ordem por recência: s3 (1h), s1 (1d), s2 (40d)
            make_session(home, "s1", now - timedelta(days=1))
            make_session(home, "s2", now - timedelta(days=40))
            make_session(home, "s3", now - timedelta(hours=1))
            report = cleanup_sessions(home, max_age_days=30, max_count=2, now=now)
            # s2: velha (>30d) e também fora do max_count=2 -> candidata
            self.assertIn("s2", report["candidates"])
            # s1: recente e dentro do count -> mantida
            self.assertNotIn("s1", report["candidates"])
            # s3: mais recente -> mantida
            self.assertNotIn("s3", report["candidates"])

            # caso onde count remove o que a idade não removeria
            report2 = cleanup_sessions(home, max_age_days=365, max_count=2, now=now)
            self.assertIn("s2", report2["candidates"])   # fora do count
            self.assertNotIn("s1", report2["candidates"])
            self.assertNotIn("s3", report2["candidates"])

    def test_no_policy_means_nothing_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = AgentHome(make_home(Path(tmp)))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            make_session(home, "velha", now - timedelta(days=999))
            report = cleanup_sessions(home, now=now, apply=True)
            self.assertEqual(report["candidates"], [])
            self.assertEqual(report["removed"], [])
            self.assertTrue((home.root / "agents" / "agent-velha").exists())


class CleanupIntegrationTests(unittest.TestCase):
    def test_daemon_cleanup_sessions_protects_loaded_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_home(Path(tmp))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            home = AgentHome(root)
            make_session(home, "ativa", now - timedelta(days=30))
            make_session(home, "velha", now - timedelta(days=30))
            daemon = AgentDaemon(root, brain=MockBrain())
            # carrega a sessão ativa em memória
            daemon.session("ativa")
            report = daemon.cleanup_sessions(max_age_days=7, now=now, apply=True)
            self.assertIn("ativa", report["protected"])
            self.assertTrue((home.root / "agents" / "agent-ativa").exists())
            self.assertFalse((home.root / "agents" / "agent-velha").exists())

    def test_cli_cleanup_is_dry_run_by_default_and_apply_removes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_home(Path(tmp))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            home = AgentHome(root)
            make_session(home, "velha", now - timedelta(days=30))

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(["--home", str(root), "--brain", "mock",
                             "cleanup", "--max-age-days", "7"])
            self.assertEqual(code, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["dry_run"])
            self.assertIn("velha", out["candidates"])
            self.assertTrue((home.root / "agents" / "agent-velha").exists())

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(["--home", str(root), "--brain", "mock",
                             "cleanup", "--max-age-days", "7", "--apply"])
            self.assertEqual(code, 0)
            out = json.loads(buf.getvalue())
            self.assertFalse(out["dry_run"])
            self.assertIn("velha", out["removed"])
            self.assertFalse((home.root / "agents" / "agent-velha").exists())

    def test_cli_cleanup_protects_named_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_home(Path(tmp))
            now = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
            home = AgentHome(root)
            make_session(home, "default", now - timedelta(days=30))
            make_session(home, "outra", now - timedelta(days=30))

            buf = io.StringIO()
            with redirect_stdout(buf):
                code = main(["--home", str(root), "--brain", "mock",
                             "cleanup", "--max-age-days", "7", "--apply",
                             "--session", "default"])
            self.assertEqual(code, 0)
            out = json.loads(buf.getvalue())
            self.assertIn("default", out["protected"])
            self.assertTrue((home.root / "agents" / "agent-default").exists())
            self.assertFalse((home.root / "agents" / "agent-outra").exists())


if __name__ == "__main__":
    unittest.main()
