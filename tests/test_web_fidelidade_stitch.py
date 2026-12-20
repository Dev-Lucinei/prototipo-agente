"""Fidelidade da interface web ao design do Stitch (3 colunas).

Cobre: layout/painel, busca e agrupamento de sessões, endpoints reais
de sessões/memória (ler/editar/apagar com confinamento), permissão
efetiva das ferramentas por modo global e card de aprovação detalhado
com "Sempre permitir" granular da Fase 2 (classe B, ferramenta+alvo;
classe C nunca; modo global não é promovido).
"""
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.daemon import AgentDaemon, make_server
from prototype_agent.model import MockBrain
from prototype_agent.web_ui import UI
from tests.test_agent import make_home


class StitchLayoutTests(unittest.TestCase):
    def test_three_columns_and_panel(self):
        for piece in ('id="sidebar"', 'id="panel"', 'id="memory-panel"',
                      'id="tools-panel"', 'id="panel-toggle"',
                      "Memória &amp; Ferramentas", "Memória local ativa",
                      "Fatos e preferências lembrados",
                      "capacidades conectadas"):
            self.assertIn(piece, UI)

    def test_sidebar_search_and_groups(self):
        for piece in ('id="session-search"', "Buscar sessões",
                      "'Hoje'", "'Ontem'", "'Anteriores'",
                      "sessionGroup", "/api/sessions"):
            self.assertIn(piece, UI)

    def test_memory_and_tools_panels_real_endpoints(self):
        for piece in ("/api/memory", "/api/memory/update",
                      "/api/memory/delete", "/api/tools",
                      "Sempre permitir", "Perguntar antes", "Nunca",
                      "modo global", "memory-count"):
            self.assertIn(piece, UI)

    def test_detailed_approval_card(self):
        for piece in ("Kodama quer executar uma ferramenta",
                      "Risco médio · classe B", "Risco alto · classe C",
                      "✓ Aprovar", "✕ Rejeitar", "Sempre permitir",
                      "Kodama aguardando sua aprovação",
                      "always_allow", "Nada é executado sem a sua aprovação"):
            self.assertIn(piece, UI)

    def test_no_invented_telemetry_or_cdn(self):
        for fake in ("99,98", "24ms", "uptime", "latência",
                     "http://", "https://", "<link"):
            self.assertNotIn(fake, UI)


class StitchEndpointsTests(unittest.TestCase):
    def _serve(self, tmp, **kwargs):
        home = make_home(Path(tmp))
        daemon = AgentDaemon(home, brain=MockBrain(), allow_shell=True, **kwargs)
        server = make_server(daemon, host="127.0.0.1", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return daemon, home, f"http://127.0.0.1:{server.server_address[1]}"

    def _get(self, base, path):
        with urllib.request.urlopen(base + path, timeout=5) as resp:
            return resp.status, json.loads(resp.read())

    def _post(self, base, path, payload):
        req = urllib.request.Request(
            base + path, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_sessions_list_real_dates_and_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _home, base = self._serve(tmp)
            daemon.chat("/status", session_id="hoje")
            old = daemon.session("antiga")
            old.append("user", "pergunta antiga")
            # envelhece a transcrição para cair em Anteriores
            lines = old.transcript_path.read_text(encoding="utf-8").splitlines()
            msg = json.loads(lines[0])
            msg["at"] = (datetime.now() - timedelta(days=5)).isoformat()
            old.transcript_path.write_text(json.dumps(msg) + "\n",
                                           encoding="utf-8")
            status, body = self._get(base, "/api/sessions")
            self.assertEqual(status, 200)
            sessions = {s["session_id"]: s for s in body["data"]["sessions"]}
            self.assertIn("hoje", sessions)
            self.assertEqual(sessions["antiga"]["title"], "pergunta antiga")
            self.assertLess(sessions["antiga"]["updated_at"],
                            sessions["hoje"]["updated_at"])

    def test_memory_crud_and_confinement(self):
        with tempfile.TemporaryDirectory() as tmp:
            daemon, home, base = self._serve(tmp)
            daemon.chat("/lembrar prefere respostas curtas #estilo")
            status, body = self._get(base, "/api/memory")
            self.assertEqual(status, 200)
            entries = body["data"]["entries"]
            self.assertGreaterEqual(body["data"]["count"], 1)
            entry = next(e for e in entries if "respostas curtas" in e["text"])
            self.assertEqual(entry["tag"], "estilo")
            # editar de verdade
            status, body = self._post(base, "/api/memory/update",
                                      {"id": entry["id"],
                                       "text": "prefere respostas diretas"})
            self.assertEqual(status, 200)
            _, body = self._get(base, "/api/memory")
            texts = [e["text"] for e in body["data"]["entries"]]
            self.assertIn("prefere respostas diretas", texts)
            # confinamento: fora de MEMORY.md/memory/** é recusado
            status, body = self._post(base, "/api/memory/delete",
                                      {"id": "../IDENTITY.md:1"})
            self.assertEqual(status, 400)
            self.assertFalse(body["ok"])
            # apagar de verdade
            _, body = self._get(base, "/api/memory")
            entry = next(e for e in body["data"]["entries"]
                         if "respostas diretas" in e["text"])
            status, _ = self._post(base, "/api/memory/delete",
                                   {"id": entry["id"]})
            self.assertEqual(status, 200)
            _, body = self._get(base, "/api/memory")
            self.assertNotIn("prefere respostas diretas",
                             [e["text"] for e in body["data"]["entries"]])

    def test_tools_effective_permission_by_global_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            _daemon, _home, base = self._serve(tmp)
            status, body = self._get(base, "/api/tools")
            self.assertEqual(status, 200)
            data = body["data"]
            self.assertEqual(data["mode"], "approve_writes")
            self.assertEqual(data["permission_scope"], "global")
            tools = {t["name"]: t for t in data["tools"]}
            self.assertEqual(len(tools), 15)
            self.assertEqual(tools["read_file"]["permission"], "always_allow")
            self.assertEqual(tools["write_file"]["permission"], "ask_first")
            self.assertEqual(tools["delete_file"]["permission"], "ask_first")
            self.assertEqual(tools["delete_file"]["action_class"], "C")

    def test_tools_read_only_never_for_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            _daemon, _home, base = self._serve(tmp, tool_mode="read_only")
            _, body = self._get(base, "/api/tools")
            tools = {t["name"]: t for t in body["data"]["tools"]}
            self.assertEqual(tools["write_file"]["permission"], "never")
            self.assertEqual(tools["read_file"]["permission"], "always_allow")

    def test_always_allow_class_b_granular_class_c_does_not(self):
        # Fase 2 supersede o comportamento antigo (full-access): o grant é
        # granular (tenant+sessão+ferramenta+alvo, com expiração) e o modo
        # global não muda; classe C nunca ganha grant.
        with tempfile.TemporaryDirectory() as tmp:
            daemon, _home, base = self._serve(tmp)
            daemon._pending_approvals["apr-b"] = {
                "approval_id": "apr-b", "tool": "write_file",
                "action_class": "B", "approved": False,
                "status": "pending", "tenant_id": daemon.tenant_id,
                "session_id": "default", "target": "path:nota.txt",
                "action": "write_file",
                "_expires_mono": time.monotonic() + 300}
            status, body = self._post(base, "/api/approvals/approve",
                                      {"approval_id": "apr-b",
                                       "always_allow": True})
            self.assertEqual(status, 200)
            self.assertTrue(body["data"]["always_allow_granular"])
            self.assertEqual(body["data"]["tool_mode"], "approve_writes")
            _, tools_body = self._get(base, "/api/tools")
            tools = {t["name"]: t for t in tools_body["data"]["tools"]}
            # permissão global inalterada: grant é por ferramenta+alvo
            self.assertEqual(tools["write_file"]["permission"], "ask_first")
            self.assertEqual(tools["delete_file"]["permission"], "ask_first")
            # classe C com always_allow não ganha grant nem libera C
            daemon._pending_approvals["apr-c"] = {
                "approval_id": "apr-c", "tool": "delete_file",
                "action_class": "C", "approved": False,
                "status": "pending", "tenant_id": daemon.tenant_id,
                "session_id": "default", "target": "path:nota.txt",
                "action": "delete_file",
                "_expires_mono": time.monotonic() + 300}
            status, body = self._post(base, "/api/approvals/approve",
                                      {"approval_id": "apr-c",
                                       "always_allow": True})
            self.assertEqual(status, 200)
            self.assertFalse(body["data"]["always_allow_granular"])
            _, tools_body = self._get(base, "/api/tools")
            tools = {t["name"]: t for t in tools_body["data"]["tools"]}
            self.assertEqual(tools["delete_file"]["permission"], "ask_first")

if __name__ == "__main__":
    unittest.main()
