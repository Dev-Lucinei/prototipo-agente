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
from .delegation import OpenCodeDelegationClient
from .events import EventLog
from .executor import CommandDenied, Executor
from .model import BrainUnavailable, MockBrain, OpenCodeBrain
from .policy import PolicyGate, evaluate_action, DEFAULT_TOOL_MODE, ToolMode
from .tool_loop import ToolLoop, ToolLoopConfig
from .tools import ToolContext, build_default_registry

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
    def __init__(self, home_root: str | Path, brain=None, allow_shell: bool = False,
                 tool_mode: str | ToolMode = DEFAULT_TOOL_MODE) -> None:
        self.home = AgentHome(Path(home_root))
        self.memory = MemoryStore(self.home)
        self.brain = brain or OpenCodeBrain(self.home.root)
        self.executor = Executor(self.home.root / "workspace", enabled=allow_shell)
        self.policy = PolicyGate()
        self.event_log = EventLog(self.home.root / "state" / "events.jsonl")
        if hasattr(self.brain, "event_log") and self.brain.event_log is None:
            self.brain.event_log = self.event_log
        self.tool_registry = build_default_registry()
        self.tool_mode = tool_mode
        self._sessions: dict[str, Session] = {}
        self._stop = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None
        self._pending_approvals: dict[str, dict] = {}
        self._approved_ids: set[str] = set()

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
            "tool_mode": self.tool_mode.value if hasattr(self.tool_mode, 'value') else str(self.tool_mode),
            "tools": [s.name for s in self.tool_registry.list_specs()],
            "time": utcnow(),
        }

    def _policy_log_path(self) -> Path:
        return self.home.root / "state" / "policy-decisions.jsonl"

    def _log_policy_decision(self, record: dict) -> None:
        record = {"ts": utcnow(), **record}
        try:
            self._policy_log_path().parent.mkdir(parents=True, exist_ok=True)
            with self._policy_log_path().open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            pass  # auditoria nunca derruba a conversa
        try:
            self.event_log.append("policy_decision", dict(record))
        except Exception:
            pass

    def pending_approvals(self) -> list[dict]:
        return [dict(v) for v in self._pending_approvals.values() if not v.get("approved")]

    def approve(self, approval_id: str) -> dict:
        item = self._pending_approvals.get(approval_id)
        if not item:
            return {"approved": False, "approval_id": approval_id, "reason": "not_found"}
        item["approved"] = True
        item["approved_at"] = utcnow()
        self._approved_ids.add(approval_id)
        self._log_policy_decision({
            "action": item.get("action"),
            "action_class": item.get("action_class"),
            "decision": "approved",
            "approval_id": approval_id,
            "reason": "aprovação explícita registrada",
        })
        return {"approved": True, "approval_id": approval_id}

    def _make_tool_approver(self, session_id: str):
        def approver(req: dict) -> dict:
            import uuid as _uuid
            # Reuse an existing approved matching approval (same tool+fingerprint)
            fp = req.get("fingerprint")
            for aid, item in self._pending_approvals.items():
                if not item.get("approved"):
                    continue
                if item.get("consumed"):
                    continue
                if item.get("tool") == req.get("tool") and item.get("fingerprint") == fp:
                    item["consumed"] = True
                    return {"approved": True, "approval_id": aid}
            approval_id = "apr-" + _uuid.uuid4().hex[:10]
            pending = {
                "approval_id": approval_id,
                "action": req.get("tool"),
                "action_class": req.get("action_class"),
                "tool": req.get("tool"),
                "args_summary": req.get("args_summary"),
                "path": req.get("path"),
                "command": req.get("command"),
                "argv": req.get("argv"),
                "cwd": req.get("cwd"),
                "reason": req.get("reason"),
                "sensitive": req.get("sensitive"),
                "fingerprint": req.get("fingerprint"),
                "session_id": session_id,
                "created_at": utcnow(),
                "approved": False,
            }
            self._pending_approvals[approval_id] = pending
            self._log_policy_decision({
                "action": req.get("tool"),
                "action_class": req.get("action_class"),
                "decision": "pending",
                "approval_id": approval_id,
                "reason": req.get("reason"),
                "session_id": session_id,
            })
            return {
                "approved": False,
                "pending": True,
                "approval_id": approval_id,
                "reason": f"aprovação explícita pendente (approval_id={approval_id})",
            }
        return approver

    def _classify_message(self, message: str, approved: bool = False):
        if message.startswith("/lembrar "):
            return evaluate_action("lembrar", detail="memory_write", approved=approved)
        if message.startswith("/memoria "):
            return evaluate_action("memoria", detail="memory_search", approved=approved)
        if message.startswith("/shell "):
            cmd = message.removeprefix("/shell ").strip()
            return evaluate_action("shell", command=cmd, approved=approved)
        if message == "/status":
            return evaluate_action("status", approved=approved)
        return evaluate_action("chat", approved=approved)

    def chat(self, message: str, session_id: str = "default", approved_id: str | None = None) -> str:
        message = message.strip()
        if not message:
            return "Mensagem vazia."
        session = self.session(session_id)
        session.append("user", message)
        try:
            reply = self._dispatch(message, session, approved_id=approved_id)
        except (BrainUnavailable, CommandDenied) as exc:
            reply = f"Não consegui concluir: {exc}"
        session.append("assistant", reply)
        return reply

    def _dispatch(self, message: str, session: Session, approved_id: str | None = None) -> str:
        approved = bool(approved_id and approved_id in self._approved_ids)
        decision = self._classify_message(message, approved=approved)

        if decision.requires_approval and not decision.allowed:
            import uuid as _uuid
            approval_id = "apr-" + _uuid.uuid4().hex[:10]
            pending = {
                "approval_id": approval_id,
                "action": decision.action,
                "action_class": decision.action_class.value,
                "command": decision.command,
                "reason": decision.reason,
                "session_id": session.session_id,
                "created_at": utcnow(),
                "approved": False,
            }
            self._pending_approvals[approval_id] = pending
            self._log_policy_decision({
                **decision.to_record(),
                "decision": "blocked",
                "approval_id": approval_id,
                "session_id": session.session_id,
            })
            return (
                f"Ação bloqueada pela política (classe {decision.action_class.value}). "
                f"Motivo: {decision.reason}. "
                f"Requer aprovação explícita. approval_id={approval_id}"
            )

        # Decisão permitida (A/B, ou C com aprovação explícita)
        log_record = {
            **decision.to_record(),
            "decision": "allowed_by_approval" if (approved and decision.action_class.value == "C") else "allowed",
            "session_id": session.session_id,
        }
        if approved_id:
            log_record["approval_id"] = approved_id
        self._log_policy_decision(log_record)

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
        # Chat normal: integra com ToolLoop (modelo pede ferramenta -> policy/aprovação -> executa -> observação -> submit_result)
        system_context = self.home.load_context()
        # inclui histórico recente como contexto textual (sem inferência de tool call)
        history_lines = []
        for m in session.prompt_messages()[:-1]:
            history_lines.append(f"{m.get('role')}: {m.get('content','')}")
        if history_lines:
            system_context = system_context + "\n\nHistórico recente:\n" + "\n".join(history_lines[-20:])
        ctx = ToolContext(workspace_root=self.home.root / "workspace")
        config = ToolLoopConfig(
            mode=self.tool_mode,
            max_iterations=8,
            tool_timeout_seconds=30,
            approver=self._make_tool_approver(session.session_id),
            event_log=self.event_log,
            system_context=system_context,
        )
        loop = ToolLoop(registry=self.tool_registry, brain=self.brain, ctx=ctx, config=config)
        result = loop.run(message)

        # Se houve aprovação pendente, retornar ação exata
        pending = [p for p in self._pending_approvals.values() if p.get("session_id") == session.session_id and not p.get("approved")]
        if pending and result.status in ("blocked", "incomplete"):
            last = pending[-1]
            return (
                f"Ação pendente de aprovação explícita (approval_id={last['approval_id']}). "
                f"Ferramenta={last.get('tool')} classe={last.get('action_class')} "
                f"path={last.get('path')} argv={last.get('argv')} cwd={last.get('cwd')} "
                f"args={json.dumps(last.get('args_summary'), ensure_ascii=False)}. "
                f"Motivo: {last.get('reason')}. "
                f"Status do loop: {result.status}. Resumo: {result.summary}"
            )
        if result.status == "done":
            return result.summary or "(sem resumo)"
        return f"[{result.status}] {result.summary}".strip()

    # --- trabalhos de fundo -------------------------------------------------
    def heartbeat_once(self) -> dict:
        state = {"at": utcnow(), "agent": self.home.identity_name(),
                 "brain": self.brain.name, "due": self._due_schedules()}
        path = self.home.root / "state" / "heartbeat.json"
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        return state

    def delegate_task(self, task: str, base_url: str, timeout: float = 30.0,
                      title: str | None = None, approved_id: str | None = None,
                      session_id: str = "default") -> dict:
        """Delega tarefa a um subagente OpenCode via API local, com gate/contrato/eventos."""
        approved = bool(approved_id and approved_id in self._approved_ids)
        decision = self.policy.evaluate("delegation", detail="subagent_delegation", approved=approved)
        if decision.requires_approval and not decision.allowed:
            import uuid as _uuid
            approval_id = "apr-" + _uuid.uuid4().hex[:10]
            self._pending_approvals[approval_id] = {
                "approval_id": approval_id,
                "action": decision.action,
                "action_class": decision.action_class.value,
                "reason": decision.reason,
                "session_id": session_id,
                "created_at": utcnow(),
                "approved": False,
            }
            self._log_policy_decision({
                **decision.to_record(),
                "decision": "blocked",
                "approval_id": approval_id,
                "session_id": session_id,
            })
            self.event_log.append("delegation", {
                "session_id": session_id,
                "outcome": "blocked",
                "approval_id": approval_id,
            })
            return {"ok": False, "blocked": True, "approval_id": approval_id,
                    "reason": decision.reason, "action_class": decision.action_class.value}

        self._log_policy_decision({
            **decision.to_record(),
            "decision": "allowed_by_approval" if (approved and decision.action_class.value == "C") else "allowed",
            "session_id": session_id,
            **({"approval_id": approved_id} if approved_id else {}),
        })
        self.event_log.append("delegation", {
            "session_id": session_id,
            "outcome": "started",
            "action_class": decision.action_class.value,
        })

        client = OpenCodeDelegationClient(base_url=base_url, timeout=timeout)
        result = client.delegate(task, title=title)

        outcome = "accepted" if result.ok else "rejected"
        self.event_log.append("subagent_result", {
            "session_id": session_id,
            "subagent_session_id": result.session_id,
            "outcome": outcome,
            "summary_ok": result.summary_ok,
            "status": result.status,
            "error": (result.error or "")[:200] if result.error else None,
        })
        return {
            "ok": result.ok,
            "blocked": False,
            "session_id": result.session_id,
            "status": result.status,
            "summary_ok": result.summary_ok,
            "errors": result.errors,
            "error": result.error,
            "text": result.text,
        }

    def run_tool_task(self, task: str, *, mode: str | ToolMode | None = None,
                       approver=None, max_iterations: int = 8,
                       tool_timeout_seconds: int = 30,
                       cancel_event: threading.Event | None = None) -> dict:
        """Executa uma tarefa pelo tool loop (ferramentas + política)."""
        mode = mode or self.tool_mode
        ctx = ToolContext(workspace_root=self.home.root / "workspace")
        config = ToolLoopConfig(
            mode=mode,
            max_iterations=max_iterations,
            tool_timeout_seconds=tool_timeout_seconds,
            approver=approver or self._make_tool_approver("tool_task"),
            event_log=self.event_log,
            cancel_event=cancel_event,
        )
        loop = ToolLoop(registry=self.tool_registry, brain=self.brain, ctx=ctx, config=config)
        result = loop.run(task)
        # evento de resumo (sem conteúdo sensível)
        try:
            self.event_log.append("tool_task", {
                "status": result.status,
                "iterations": result.iterations,
                "submitted": result.submitted,
            })
        except Exception:
            pass
        return {
            "status": result.status,
            "summary": result.summary,
            "iterations": result.iterations,
            "submitted": result.submitted,
        }

    def cleanup_sessions(self, *, max_age_days=None, max_count=None,
                         active_session_ids=None, now=None,
                         apply: bool = False) -> dict:
        """Limpa sessões antigas, protegendo as sessões carregadas em memória."""
        active = set(active_session_ids or set())
        active.update(self._sessions.keys())
        report = cleanup_sessions(
            self.home,
            max_age_days=max_age_days,
            max_count=max_count,
            active_session_ids=active,
            now=now,
            apply=apply,
        )
        try:
            self.event_log.append("cleanup", {
                "dry_run": report.get("dry_run"),
                "removed_count": len(report.get("removed", [])),
                "protected_count": len(report.get("protected", [])),
                "total": report.get("total"),
            })
        except Exception:
            pass
        return report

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
