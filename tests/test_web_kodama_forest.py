"""Interface web embutida Kodama Forest: página servida, tema e comandos."""
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.daemon import AgentDaemon, make_server
from prototype_agent.model import MockBrain
from prototype_agent.web_ui import UI
from tests.test_agent import make_home


class WebUiContentTests(unittest.TestCase):
    def test_design_system_tokens(self):
        for token in ("#144227", "#FBF9F4", "#131411", "Kodama",
                      'data-theme="light"', "prefers-color-scheme"):
            self.assertIn(token, UI)

    def test_no_external_cdn(self):
        self.assertNotIn("http://", UI)
        self.assertNotIn("https://", UI)
        self.assertNotIn("<link", UI)

    def test_real_commands_and_endpoints(self):
        for cmd in ("/status", "/memoria", "/lembrar", "/shell"):
            self.assertIn(cmd, UI)
        for endpoint in ("/api/chat", "/api/status", "/api/approvals",
                         "/api/approvals/approve"):
            self.assertIn(endpoint, UI)

    def test_layout_pieces(self):
        for piece in ('id="sidebar"', 'id="sessions"', 'id="new-session"',
                      'id="chat"', 'id="composer"', 'id="theme"',
                      'id="server-status"', "Nova sessão"):
            self.assertIn(piece, UI)

    def test_no_invented_telemetry(self):
        for fake in ("99,98", "24ms", "uptime", "latência"):
            self.assertNotIn(fake, UI)


class WebUiServerTests(unittest.TestCase):
    def _serve(self, tmp):
        home = make_home(Path(tmp))
        daemon = AgentDaemon(home, brain=MockBrain(), allow_shell=True)
        server = make_server(daemon, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return daemon, f"http://127.0.0.1:{server.server_address[1]}"

    def test_page_served_at_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            _daemon, base = self._serve(tmp)
            with urllib.request.urlopen(base + "/", timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("text/html", resp.headers["Content-Type"])
                body = resp.read().decode("utf-8")
            self.assertIn("Kodama", body)
            self.assertIn("#144227", body)
            self.assertNotIn("Protótipo de agente</h1>", body)

    def test_status_and_chat_still_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            _daemon, base = self._serve(tmp)
            with urllib.request.urlopen(base + "/api/status", timeout=5) as resp:
                status = json.loads(resp.read())
            self.assertEqual(len(status["tools"]), 15)
            req = urllib.request.Request(
                base + "/api/chat",
                data=json.dumps({"message": "/status",
                                 "session_id": "web-test"}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                reply = json.loads(resp.read())["reply"]
            self.assertIn("tools", reply)

    def test_chat_accepts_approved_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon, base = self._serve(tmp)
            # /shell sem aprovação: bloqueado com approval_id
            req = urllib.request.Request(
                base + "/api/chat",
                data=json.dumps({"message": "/shell printf oi"}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                blocked = json.loads(resp.read())["reply"]
            self.assertIn("approval_id=", blocked)
            approval_id = blocked.rsplit("approval_id=", 1)[1].strip()
            self.assertTrue(daemon.approve(approval_id)["approved"])
            req = urllib.request.Request(
                base + "/api/chat",
                data=json.dumps({"message": "/shell printf oi",
                                 "approved_id": approval_id}).encode(),
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                reply = json.loads(resp.read())["reply"]
            self.assertNotIn("bloqueada pela política", reply)


if __name__ == "__main__":
    unittest.main()
