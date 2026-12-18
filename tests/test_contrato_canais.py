"""Mesmo contrato/política/auditoria nos canais chat, API HTTP e CLI."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.daemon import AgentDaemon, make_server
from prototype_agent.tool_loop import FakeToolBrain


def _events(home: Path) -> list[dict]:
    path = home / "state" / "events.jsonl"
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


class CanaisContratoTests(unittest.TestCase):
    def test_chat_usa_toolloop_real_e_audita(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            daemon = AgentDaemon(home, brain=FakeToolBrain([
                {"tool_calls": [{"name": "write_file", "args": {"path": "chat.txt", "content": "via chat"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "done", "summary": "arquivo criado pelo loop"}}]},
            ]), tool_mode="full_access")
            reply = daemon.chat("crie chat.txt")
            self.assertIn("arquivo criado pelo loop", reply)
            self.assertEqual((home / "workspace" / "chat.txt").read_text(encoding="utf-8"), "via chat")
            evs = _events(home)
            tools = [e.get("tool") for e in evs if e.get("event_type") == "tool_call"]
            self.assertIn("write_file", tools)
            self.assertIn("submit_result", tools)

    def test_chat_escrita_sem_aprovacao_fica_pendente_sem_efeito(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            daemon = AgentDaemon(home, brain=FakeToolBrain([
                {"tool_calls": [{"name": "write_file", "args": {"path": "pend.txt", "content": "SECRET_VALUE_XYZ"}}]},
                {"tool_calls": [{"name": "submit_result", "args": {"status": "blocked", "summary": "aguardando"}}]},
            ]), tool_mode="approve_writes")
            reply = daemon.chat("crie pend.txt")
            self.assertIn("pendente de aprovação", reply)
            self.assertFalse((home / "workspace" / "pend.txt").exists())
            pending = daemon.pending_approvals()
            self.assertTrue(pending)
            self.assertIn(pending[0]["approval_id"], reply)
            # auditoria registra pendência com aprovação, sem conteúdo do arquivo
            raw = (home / "state" / "events.jsonl").read_text(encoding="utf-8")
            self.assertIn("approval_required", raw)
            self.assertNotIn("SECRET_VALUE_XYZ", raw)

    def test_api_e_chat_mesmo_contrato_erro(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            daemon = AgentDaemon(home, brain=FakeToolBrain([]), tool_mode="read_only")
            server = make_server(daemon, host="127.0.0.1", port=0)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                req = Request(
                    f"http://127.0.0.1:{port}/api/tools/call",
                    data=json.dumps({"name": "write_file", "args": {"path": "api.txt", "content": "x"}}).encode(),
                    headers={"Content-Type": "application/json"},
                )
                with urlopen(req, timeout=5) as resp:
                    body = json.loads(resp.read().decode())
            finally:
                server.shutdown()
                server.server_close()
            self.assertFalse(body["ok"])
            self.assertEqual(body["error_code"], "policy_denied")
            self.assertFalse((home / "workspace" / "api.txt").exists())
            # mesmo contrato de erro no tool loop/chat (classe C negada em read-only)
            reply = daemon.chat("/status")
            self.assertIn('"tool_mode": "read_only"', reply)

    def test_cli_mesma_politica_e_contrato(self):
        repo = Path(__file__).resolve().parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cmd = [
                sys.executable, str(repo / "run.py"),
                "--home", str(home), "--brain", "mock",
                "--tool-mode", "read-only", "tool-task",
                "WRITE_FILE path=cli.txt content=ok",
            ]
            proc = subprocess.run(cmd, cwd=str(repo), capture_output=True, text=True,
                                  env=os.environ.copy())
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["status"], "blocked")
            self.assertEqual(out["reason"], "policy_denied")
            self.assertEqual(out["owner"], "write_file")
            self.assertIsNotNone(out["output"])
            self.assertFalse((home / "workspace" / "cli.txt").exists())
            evs = _events(home)
            denied = [e for e in evs if e.get("event_type") == "tool_call"
                      and e.get("error_code") == "policy_denied"]
            self.assertTrue(denied)


if __name__ == "__main__":
    unittest.main()
