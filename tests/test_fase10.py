import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.daemon import AgentDaemon
from prototype_agent.delegation import OpenCodeDelegationClient
from prototype_agent.model import MockBrain


def make_home(root: Path) -> Path:
    (root / "IDENTITY.md").write_text("# Identidade\n\n- **Nome:** Tamakoshi\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# Protocolos\n\nRegra um.\n", encoding="utf-8")
    (root / "MEMORY.md").write_text("# Memória\n\n- fato guardado\n", encoding="utf-8")
    return root


class FakeOpenCodeHandler(BaseHTTPRequestHandler):
    sessions = []
    prompts = []
    response_text = """## Resumo do Subagente
- objetivo: responder tarefa
- acao executada: analisou o pedido
- resultado/artefato: resposta textual
- evidencia: cmd: echo ok
- status: done
"""
    delay = 0

    def log_message(self, *args):
        pass

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw.decode("utf-8"))

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.delay:
            time.sleep(self.delay)
        payload = self._read_json()
        if self.path == "/api/session":
            self.sessions.append(payload)
            self._send(200, {"id": f"ses_{len(self.sessions)}", "title": payload.get("title")})
            return
        if self.path.startswith("/api/session/") and self.path.endswith("/prompt"):
            session_id = self.path.split("/")[3]
            self.prompts.append({"session_id": session_id, "payload": payload})
            self._send(200, {"sessionID": session_id, "text": self.response_text})
            return
        self._send(404, {"error": "not found"})


def start_fake_server(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class DelegationClientTests(unittest.TestCase):
    def test_client_creates_session_and_sends_prompt(self):
        handler = type("H", (FakeOpenCodeHandler,), {"sessions": [], "prompts": [], "delay": 0,
                        "response_text": FakeOpenCodeHandler.response_text})
        server = start_fake_server(handler)
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            client = OpenCodeDelegationClient(base_url=base, timeout=5)
            result = client.delegate("faça algo", title="tarefa")
            self.assertEqual(len(handler.sessions), 1)
            self.assertEqual(len(handler.prompts), 1)
            self.assertEqual(handler.prompts[0]["session_id"], "ses_1")
            self.assertIn("faça algo", handler.prompts[0]["payload"].get("prompt", ""))
        finally:
            server.shutdown()
            server.server_close()

    def test_valid_summary_is_accepted(self):
        handler = type("H", (FakeOpenCodeHandler,), {"sessions": [], "prompts": [], "delay": 0,
                        "response_text": FakeOpenCodeHandler.response_text})
        server = start_fake_server(handler)
        try:
            client = OpenCodeDelegationClient(base_url=f"http://127.0.0.1:{server.server_port}", timeout=5)
            result = client.delegate("tarefa")
            self.assertTrue(result.ok)
            self.assertTrue(result.summary_ok)
            self.assertEqual(result.status, "done")
            self.assertEqual(result.session_id, "ses_1")
        finally:
            server.shutdown()
            server.server_close()

    def test_invalid_summary_is_rejected(self):
        bad = """## Resumo do Subagente
- objetivo: x
- acao executada: y
- resultado/artefato: z
- evidencia: [LACUNA]
- status: done
"""
        handler = type("H", (FakeOpenCodeHandler,), {"sessions": [], "prompts": [], "delay": 0, "response_text": bad})
        server = start_fake_server(handler)
        try:
            client = OpenCodeDelegationClient(base_url=f"http://127.0.0.1:{server.server_port}", timeout=5)
            result = client.delegate("tarefa")
            self.assertFalse(result.ok)
            self.assertFalse(result.summary_ok)
            self.assertTrue(result.errors)
        finally:
            server.shutdown()
            server.server_close()

    def test_done_not_accepted_rejected(self):
        bad = """## Resumo do Subagente
- objetivo: x
- acao executada: y
- resultado/artefato: z
- evidencia: cmd: echo ok
- status: accepted
"""
        handler = type("H", (FakeOpenCodeHandler,), {"sessions": [], "prompts": [], "delay": 0, "response_text": bad})
        server = start_fake_server(handler)
        try:
            client = OpenCodeDelegationClient(base_url=f"http://127.0.0.1:{server.server_port}", timeout=5)
            result = client.delegate("tarefa")
            self.assertFalse(result.ok)
            self.assertTrue(any("status" in e.lower() for e in result.errors))
        finally:
            server.shutdown()
            server.server_close()

    def test_timeout_returns_error_result(self):
        handler = type("H", (FakeOpenCodeHandler,), {"sessions": [], "prompts": [], "delay": 1.5,
                        "response_text": FakeOpenCodeHandler.response_text})
        server = start_fake_server(handler)
        try:
            client = OpenCodeDelegationClient(base_url=f"http://127.0.0.1:{server.server_port}", timeout=0.2)
            result = client.delegate("tarefa")
            self.assertFalse(result.ok)
            self.assertIn("timeout", (result.error or "").lower())
        finally:
            server.shutdown()
            server.server_close()


class DaemonDelegationIntegrationTests(unittest.TestCase):
    def test_daemon_delegate_uses_policy_gate_and_logs_events(self):
        handler = type("H", (FakeOpenCodeHandler,), {"sessions": [], "prompts": [], "delay": 0,
                        "response_text": FakeOpenCodeHandler.response_text})
        server = start_fake_server(handler)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
                result = daemon.delegate_task(
                    "faça algo", base_url=f"http://127.0.0.1:{server.server_port}", timeout=5)
                self.assertTrue(result["ok"])
                # policy gate registrado
                policy_log = (Path(tmp) / "state" / "policy-decisions.jsonl").read_text(encoding="utf-8")
                self.assertIn("delegation", policy_log)
                # eventos unificados
                events = [json.loads(l) for l in (Path(tmp) / "state" / "events.jsonl").read_text().splitlines() if l.strip()]
                types = [e["event_type"] for e in events]
                self.assertIn("delegation", types)
                self.assertIn("subagent_result", types)
        finally:
            server.shutdown()
            server.server_close()

    def test_daemon_delegate_rejects_invalid_summary_and_logs(self):
        bad = """## Resumo do Subagente
- objetivo: x
- acao executada: y
- resultado/artefato: z
- evidencia: 
- status: done
"""
        handler = type("H", (FakeOpenCodeHandler,), {"sessions": [], "prompts": [], "delay": 0, "response_text": bad})
        server = start_fake_server(handler)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
                result = daemon.delegate_task(
                    "faça algo", base_url=f"http://127.0.0.1:{server.server_port}", timeout=5)
                self.assertFalse(result["ok"])
                self.assertFalse(result["summary_ok"])
                events = [json.loads(l) for l in (Path(tmp) / "state" / "events.jsonl").read_text().splitlines() if l.strip()]
                sub = [e for e in events if e["event_type"] == "subagent_result"]
                self.assertTrue(sub)
                self.assertEqual(sub[-1]["outcome"], "rejected")
        finally:
            server.shutdown()
            server.server_close()

    def test_daemon_delegate_blocked_by_policy_c(self):
        # força policy C via monkeypatch simples: ação desconhecida/externa não é o caso;
        # usamos um gate que recusa delegação simulando approval_needed.
        handler = type("H", (FakeOpenCodeHandler,), {"sessions": [], "prompts": [], "delay": 0,
                        "response_text": FakeOpenCodeHandler.response_text})
        server = start_fake_server(handler)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                daemon = AgentDaemon(make_home(Path(tmp)), brain=MockBrain())
                # registra uma política que trata delegation como C
                from prototype_agent.policy import PolicyDecision, ActionClass
                daemon.policy.evaluate = lambda *a, **k: PolicyDecision(
                    action="delegation", action_class=ActionClass.C, allowed=False,
                    requires_approval=True, reason="teste")
                result = daemon.delegate_task(
                    "faça algo", base_url=f"http://127.0.0.1:{server.server_port}", timeout=5)
                self.assertFalse(result["ok"])
                self.assertTrue(result.get("blocked"))
                # não deve ter chamado o servidor
                self.assertEqual(len(handler.sessions), 0)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
