"""Daemon coordenador: sessões, contexto, memória, ferramentas e fundo.

O cérebro é o OpenCode (ver model.py). Este daemon é a camada equivalente
ao hatch: mantém a casa do agente, carrega identidade/memória, persiste
sessões, oferece canais (CLI/HTTP) e roda heartbeat/agendamentos.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .core import AgentHome, MemoryStore, Session, cleanup_sessions, utcnow
from .executor import CommandDenied, Executor
from .model import BrainUnavailable, MockBrain, OpenCodeBrain

UI = """<!doctype html><html lang="pt-BR"><meta charset="utf-8">
<title>Protótipo de agente</title>
<style>body{font-family:system-ui;max-width:760px;margin:40px auto;padding:0 16px}
#log{white-space:pre-wrap;border:1px solid #ccc;border-radius:12px;padding:16px;min-height:300px}
form{display:flex;gap:8px;margin-top:12px}input{flex:1;padding:10px}button{padding:10px 16px}</style>
<h1>Protótipo de agente</h1><p>Cérebro: OpenCode. Comandos: /lembrar, /memoria, /shell, /status</p>
<div id="log"></div>
<form id="f"><input id="m" autocomplete="off" placeholder="Mensagem"><button>Enviar</button></form>
<script>
const log=document.getElementById('log'),f=document.getElementById('f'),m=document.getElementById('m');
f.onsubmit=async e=>{e.preventDefault();const text=m.value.trim();if(!text)return;m.value='';
log.textContent+='\\nVocê: '+text+'\\n';const r=await fetch('/api/chat',{method:'POST',
headers:{'Content-Type':'application/json'},body:JSON.stringify({message:text})});
const d=await r.json();log.textContent+='Agente: '+(d.reply||d.error)+'\\n';};
</script></html>"""


class AgentDaemon:
    def __init__(self, home_root: str | Path, brain=None, allow_shell: bool = False) -> None:
        self.home = AgentHome(Path(home_root))
        self.memory = MemoryStore(self.home)
        self.brain = brain or OpenCodeBrain(self.home.root)
        self.executor = Executor(self.home.root / "workspace", enabled=allow_shell)
        self._sessions: dict[str, Session] = {}
        self._stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None

    def session(self, session_id: str = "default") -> Session:
        if session_id not in self._sessions:
            self._sessions[session_id] = Session(self.home, session_id=session_id)
        return self._sessions[session_id]

    def status(self) -> dict:
        return {
            "agent": self.home.identity_name(),
            "brain": self.brain.name,
            "home": str(self.home.root),
            "sessions_loaded": sorted(self._sessions),
            "shell_enabled": self.executor.enabled,
            "time": utcnow(),
        }

    def chat(self, message: str, session_id: str = "default") -> str:
        message = message.strip()
        if not message:
            return "Mensagem vazia."
        session = self.session(session_id)
        session.append("user", message)
        try:
            reply = self._dispatch(message, session)
        except (BrainUnavailable, CommandDenied) as exc:
            reply = f"Não consegui concluir: {exc}"
        session.append("assistant", reply)
        return reply

    def _dispatch(self, message: str, session: Session) -> str:
        if message.startswith("/lembrar "):
            note = message.removeprefix("/lembrar ").strip()
            path = self.memory.add_note(note)
            return f"Guardei na memória diária ({path.name}): {note}"
        if message.startswith("/memoria "):
            query = message.removeprefix("/memoria ").strip()
            hits = self.memory.search(query)
            if not hits:
                return f"Nada encontrado na memória para “{query}”."
            return "\n".join(f"{h['file']}:{h['line']} — {h['text']}" for h in hits)
        if message.startswith("/shell "):
            result = self.executor.run(message.removeprefix("/shell ").strip())
            return result["stdout"] or result["stderr"] or f"(exit {result['exit_code']})"
        if message == "/status":
            return json.dumps(self.status(), ensure_ascii=False, indent=2)
        system = self.home.load_context()
        return self.brain.complete(
            system, session.prompt_messages(), self.home.identity_name(),
            session_key=session.session_id)

    # --- trabalhos de fundo -------------------------------------------------
    def heartbeat_once(self) -> dict:
        state = {"at": utcnow(), "agent": self.home.identity_name(),
                 "brain": self.brain.name, "due": self._due_schedules()}
        path = self.home.root / "state" / "heartbeat.json"
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return state

    def cleanup_sessions(self, *, max_age_days=None, max_count=None,
                         active_session_ids=None, now=None,
                         apply: bool = False) -> dict:
        """Limpa sessões antigas, protegendo as sessões carregadas em memória."""
        active = set(active_session_ids or set())
        active.update(self._sessions.keys())
        return cleanup_sessions(
            self.home,
            max_age_days=max_age_days,
            max_count=max_count,
            active_session_ids=active,
            now=now,
            apply=apply,
        )

    def _due_schedules(self) -> list[str]:
        """Agendamentos simples em config/schedules.json: [{time: HH:MM, message}]."""
        path = self.home.root / "config" / "schedules.json"
        if not path.exists():
            return []
        try:
            items = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
        now = datetime.now().strftime("%H:%M")
        return [str(item.get("message", "")) for item in items
                if isinstance(item, dict) and item.get("time") == now]

    def start_heartbeat(self, interval: int = 60) -> None:
        def loop() -> None:
            while not self._stop.is_set():
                self.heartbeat_once()
                self._stop.wait(interval)
        self._heartbeat_thread = threading.Thread(target=loop, daemon=True)
        self._heartbeat_thread.start()

    def stop(self) -> None:
        self._stop.set()


def make_server(daemon: AgentDaemon, host: str = "127.0.0.1",
                port: int = 8765) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # silencia log padrão
            pass

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/api/status":
                body = json.dumps(daemon.status(), ensure_ascii=False).encode()
                self._send(200, body, "application/json; charset=utf-8")
            else:
                self._send(200, UI.encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            if self.path != "/api/chat":
                self._send(404, b'{"error":"not found"}', "application/json")
                return
            length = int(self.headers.get("Content-Length", 0))
            try:
                payload = json.loads(self.rfile.read(length) or b"{}")
                reply = daemon.chat(str(payload.get("message", "")),
                                    str(payload.get("session_id", "default")))
                body = json.dumps({"reply": reply}, ensure_ascii=False).encode()
                self._send(200, body, "application/json; charset=utf-8")
            except Exception as exc:  # resposta de erro simples para o protótipo
                body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode()
                self._send(500, body, "application/json; charset=utf-8")

    return ThreadingHTTPServer((host, port), Handler)


def serve(daemon: AgentDaemon, host: str = "127.0.0.1", port: int = 8765) -> None:
    daemon.start_heartbeat()
    server = make_server(daemon, host=host, port=port)
    print(f"Agente em http://{host}:{port}  (cérebro: {daemon.brain.name})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        daemon.stop()
        server.server_close()
