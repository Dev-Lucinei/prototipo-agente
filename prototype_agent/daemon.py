"""Daemon coordenador: sessões, contexto, memória, ferramentas e fundo.

O cérebro é o OpenCode (ver model.py). Este daemon é a camada equivalente
ao hatch: mantém a casa do agente, carrega identidade/memória, persiste
sessões, oferece canais (CLI/HTTP) e roda heartbeat/agendamentos.
"""
from __future__ import annotations

import ipaddress
import json
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .core import AgentHome, MemoryStore, Session, cleanup_sessions, utcnow
from .delegation import OpenCodeDelegationClient
from .events import EventLog
from .executor import CommandDenied, Executor
from .model import BrainUnavailable, MockBrain, OpenCodeBrain
from .policy import PolicyGate, evaluate_action, DEFAULT_TOOL_MODE, ToolMode
from .quotas import QuotaExceeded, QuotaLimits
from .tool_loop import ToolLoop, ToolLoopConfig, _args_summary
from .tools import ToolContext, build_default_registry
from .usage import UsageStore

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
                 tool_mode: str | ToolMode = DEFAULT_TOOL_MODE, *,
                 tenant_id: str = "default", usage_store: UsageStore | None = None,
                 quotas: QuotaLimits | dict | None = None) -> None:
        self.tenant_id = tenant_id
        if isinstance(quotas, dict):
            quotas = QuotaLimits.from_dict(quotas, tenant_id=tenant_id)
        self.quotas: QuotaLimits | None = quotas
        self.home = AgentHome(Path(home_root))
        self.memory = MemoryStore(self.home)
        self.brain = brain or OpenCodeBrain(self.home.root)
        self.executor = Executor(self.home.root / "workspace", enabled=allow_shell)
        self.policy = PolicyGate()
        self.event_log = EventLog(self.home.root / "state" / "events.jsonl")
        self.usage = usage_store or UsageStore(self.home.root / "state" / "usage.jsonl")
        if hasattr(self.brain, "event_log") and self.brain.event_log is None:
            self.brain.event_log = self.event_log
        if hasattr(self.brain, "usage_recorder") and getattr(self.brain, "usage_recorder", None) is None:
            self.brain.usage_recorder = lambda event_type, payload: self.usage.record(event_type, **payload)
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
            "tenant": self.tenant_id,
            "home": str(self.home.root),
            "sessions_loaded": sorted(self._sessions),
            "shell_enabled": self.executor.enabled,
            "tool_mode": self.tool_mode.value if hasattr(self.tool_mode, 'value') else str(self.tool_mode),
            "tools": [s.name for s in self.tool_registry.list_specs()],
            "time": utcnow(),
        }

    def _policy_log_path(self) -> Path:
        return self.home.root / "state" / "policy-decisions.jsonl"

    def _sanitize_audit_value(self, key: str, value):
        """Mascara campos sensíveis antes de persistir em auditoria."""
        if value is None:
            return None
        if key in {"command", "cmd"} and isinstance(value, str):
            import hashlib
            return {"len": len(value), "sha256": hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:16]}
        if key == "argv" and isinstance(value, list):
            safe = []
            for item in value[:8]:
                if not isinstance(item, str):
                    safe.append(type(item).__name__)
                    continue
                if any(x in item.lower() for x in ("token", "secret", "password", "passwd", "key=", "authorization", "bearer")) or len(item) > 80:
                    import hashlib
                    safe.append({"redacted": True, "len": len(item), "sha256": hashlib.sha256(item.encode("utf-8", errors="replace")).hexdigest()[:12]})
                else:
                    safe.append(item)
            if len(value) > 8:
                safe.append(f"...(+{len(value)-8})")
            return safe
        if key == "args" and isinstance(value, dict):
            return _args_summary(value)
        if key == "args_summary" and isinstance(value, dict):
            return _args_summary(value)
        if isinstance(value, str) and len(value) > 500:
            return value[:500] + f"...(+{len(value)-500})"
        return value

    def _sanitize_audit_record(self, record: dict) -> dict:
        out = {}
        for k, v in record.items():
            if k in ("command", "argv", "args", "args_summary", "patch", "content", "stdout", "stderr"):
                out[k] = self._sanitize_audit_value(k, v)
            elif isinstance(v, dict):
                out[k] = {kk: (self._sanitize_audit_value(kk, vv) if kk in ("command","argv","args","args_summary","patch","content") else vv) for kk, vv in v.items()}
            else:
                out[k] = v
        return out

    def _log_policy_decision(self, record: dict) -> None:
        record = {"ts": utcnow(), **record}
        safe = self._sanitize_audit_record(record)
        try:
            self._policy_log_path().parent.mkdir(parents=True, exist_ok=True)
            with self._policy_log_path().open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(safe, ensure_ascii=False) + "\n")
        except OSError:
            pass  # auditoria nunca derruba a conversa
        try:
            self.event_log.append("policy_decision", dict(safe))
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
                "args_summary": self._sanitize_audit_value("args_summary", req.get("args_summary") or {}),
                "path": req.get("path"),
                "command": self._sanitize_audit_value("command", req.get("command")) if req.get("command") else None,
                "argv": self._sanitize_audit_value("argv", req.get("argv")) if req.get("argv") else None,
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

    def quota_exceeded(self, kind: str) -> QuotaExceeded | None:
        """Verifica cotas configuradas sem registrar uso/evento (sem efeito colateral)."""
        if self.quotas is None:
            return None
        return self.quotas.check(self.usage.report(), kind, self.tenant_id)

    def _quota_check_payload(self, kind: str) -> dict | None:
        exceeded = self.quota_exceeded(kind)
        return exceeded.to_dict() if exceeded is not None else None

    def _usage_tool_recorder(self, session_id: str):
        def record(payload: dict) -> None:
            self.usage.record("tool_call", session_id=session_id, **payload)
        return record

    def chat(self, message: str, session_id: str = "default", approved_id: str | None = None) -> str:
        message = message.strip()
        if not message:
            return "Mensagem vazia."
        exceeded = self.quota_exceeded("chat_request")
        if exceeded is not None:
            raise exceeded
        started = time.monotonic()
        record_usage = True
        try:
            session = self.session(session_id)
            session.append("user", message)
            try:
                reply = self._dispatch(message, session, approved_id=approved_id)
            except QuotaExceeded:
                record_usage = False
                raise
            except (BrainUnavailable, CommandDenied) as exc:
                reply = f"Não consegui concluir: {exc}"
            session.append("assistant", reply)
            return reply
        finally:
            if record_usage:
                self.usage.record("chat_request", session_id=session_id,
                                  duration_ms=int((time.monotonic() - started) * 1000),
                                  ok=True, endpoint="chat")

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
            # persiste versão sanitizada (não vaza comando bruto em memória/log)
            safe_pending = dict(pending)
            safe_pending["command"] = self._sanitize_audit_value("command", pending.get("command"))
            self._pending_approvals[approval_id] = safe_pending
            self._log_policy_decision({
                **self._sanitize_audit_record(decision.to_record()),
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
            **self._sanitize_audit_record(decision.to_record()),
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
            usage_recorder=self._usage_tool_recorder(session.session_id),
            quota_check=self._quota_check_payload,
        )
        loop = ToolLoop(registry=self.tool_registry, brain=self.brain, ctx=ctx, config=config)
        result = loop.run(message)
        if result.status == "blocked" and result.reason == "quota_exceeded":
            raise QuotaExceeded.from_dict(result.output or {})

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

    def call_tool(self, name: str, args: dict | None = None, *, session_id: str = "default",
                  approved_id: str | None = None) -> dict:
        exceeded = self.quota_exceeded("tool_call")
        if exceeded is not None:
            return exceeded.to_dict()
        started = time.monotonic()
        result = self._call_tool_impl(name, args, session_id=session_id, approved_id=approved_id)
        payload = {
            "tool": name,
            "ok": bool(result.get("ok")),
            "duration_ms": int((time.monotonic() - started) * 1000),
            "session_id": session_id,
        }
        if not result.get("ok"):
            payload["error_code"] = result.get("error_code")
        self.usage.record("tool_call", **payload)
        return result

    def _call_tool_impl(self, name: str, args: dict | None = None, *, session_id: str = "default",
                        approved_id: str | None = None) -> dict:
        """Chama uma ferramenta diretamente com política/aprovação/auditoria.

        Retorna envelope ok/data ou ok:false/error_code/message/details.
        Não executa efeito colateral quando bloqueado/negado.
        """
        from .policy import evaluate_tool_call
        from .tools import is_sensitive_path, resolve_workspace_path
        from .tool_loop import _args_summary, _approval_fingerprint, _hash_file

        args = args or {}
        if not isinstance(args, dict):
            return {"ok": False, "error_code": "invalid_args", "message": "args deve ser um objeto", "details": {"name": name}}
        spec = self.tool_registry.get(name)
        if spec is None:
            res = {"ok": False, "error_code": "unknown_tool", "message": f"ferramenta desconhecida: {name}", "details": {"name": name}}
            try: self.event_log.append("tool_call", {"tool": name, "ok": False, "error_code": "unknown_tool", "session_id": session_id})
            except Exception: pass
            return res

        # valida args antes de policy/execução
        from .tools import _validate_args
        val_error = _validate_args(spec.schema, args)
        if val_error:
            res = {"ok": False, "error_code": "invalid_args", "message": val_error, "details": {"name": name}}
            try: self.event_log.append("tool_call", {"tool": name, "action_class": spec.action_class, "ok": False, "error_code": "invalid_args", "session_id": session_id})
            except Exception: pass
            return res

        ctx = ToolContext(workspace_root=self.home.root / "workspace")
        # detecta sensibilidade (mesma heurística do ToolLoop)
        sensitive = False
        for key in ("path", "src", "dst", "cwd"):
            v = args.get(key)
            if isinstance(v, str):
                try:
                    p = resolve_workspace_path(v, ctx, for_write=False, allow_sensitive=True)
                    if is_sensitive_path(p, ctx.workspace_root):
                        sensitive = True
                        break
                except Exception:
                    try:
                        if is_sensitive_path(Path(ctx.workspace_root / v), ctx.workspace_root):
                            sensitive = True
                            break
                    except Exception:
                        pass
        if not sensitive and name == "apply_patch" and isinstance(args.get("patch"), str):
            for line in args["patch"].splitlines():
                if line.startswith("+++ ") or line.startswith("--- "):
                    p = line[4:].strip()
                    if p == "/dev/null":
                        continue
                    if p.startswith("a/") or p.startswith("b/"):
                        p = p[2:]
                    try:
                        if is_sensitive_path(Path(ctx.workspace_root / p), ctx.workspace_root):
                            sensitive = True
                            break
                    except Exception:
                        pass

        fingerprint = _approval_fingerprint(name, args, ctx)
        approved = bool(approved_id and approved_id in self._approved_ids)
        decision = evaluate_tool_call(name, spec.action_class, self.tool_mode, sensitive=sensitive, approved=approved)

        if decision.requires_approval and not decision.allowed:
            # cria pending approval real
            import uuid as _uuid
            approval_id = "apr-" + _uuid.uuid4().hex[:10]
            pending = {
                "approval_id": approval_id,
                "action": name,
                "action_class": spec.action_class,
                "tool": name,
                "args_summary": _args_summary(args),
                "path": args.get("path"),
                "command": self._sanitize_audit_value("command", args.get("command")) if args.get("command") else None,
                "argv": self._sanitize_audit_value("argv", args.get("argv")) if args.get("argv") else None,
                "cwd": args.get("cwd"),
                "reason": decision.reason,
                "sensitive": sensitive,
                "fingerprint": fingerprint,
                "session_id": session_id,
                "created_at": utcnow(),
                "approved": False,
            }
            self._pending_approvals[approval_id] = pending
            self._log_policy_decision({
                "action": name,
                "action_class": spec.action_class,
                "decision": "pending",
                "approval_id": approval_id,
                "reason": decision.reason,
                "session_id": session_id,
            })
            try:
                self.event_log.append("tool_call", {"tool": name, "action_class": spec.action_class, "ok": False, "error_code": "approval_required", "approval": "pending", "approval_id": approval_id, "session_id": session_id})
            except Exception:
                pass
            return {"ok": False, "error_code": "approval_required", "message": decision.reason,
                    "details": {"tool": name, "action_class": spec.action_class, "approval_id": approval_id, "fingerprint": fingerprint, "args_summary": _args_summary(args)}}

        if not decision.allowed:
            try:
                self.event_log.append("tool_call", {"tool": name, "action_class": spec.action_class, "ok": False, "error_code": "policy_denied", "session_id": session_id})
            except Exception:
                pass
            return {"ok": False, "error_code": "policy_denied", "message": decision.reason,
                    "details": {"tool": name, "action_class": spec.action_class}}

        # aprovação concedida: revalida fingerprint antes de executar
        if approved:
            item = self._pending_approvals.get(approved_id)
            if item and item.get("fingerprint") and item.get("fingerprint") != fingerprint:
                try:
                    self.event_log.append("tool_call", {"tool": name, "action_class": spec.action_class, "ok": False, "error_code": "approval_invalidated", "approval_id": approved_id, "session_id": session_id})
                except Exception:
                    pass
                return {"ok": False, "error_code": "approval_invalidated", "message": "aprovação invalidada: alvo mudou entre aprovação e execução",
                        "details": {"tool": name, "approval_id": approved_id}}

        # execução
        exec_ctx = ctx
        if approved and sensitive:
            exec_ctx = ToolContext(
                workspace_root=ctx.workspace_root,
                max_read_lines=ctx.max_read_lines, max_read_bytes=ctx.max_read_bytes,
                max_list_entries=ctx.max_list_entries, max_search_matches=ctx.max_search_matches,
                max_search_files=ctx.max_search_files, max_output_bytes=ctx.max_output_bytes,
                max_file_bytes=ctx.max_file_bytes, command_timeout_seconds=ctx.command_timeout_seconds,
                allow_sensitive=True,
            )
        started = __import__("time").monotonic()
        try:
            result = self.tool_registry.call(name, args, exec_ctx)
        except Exception as e:
            result = {"ok": False, "error_code": "tool_error", "message": f"erro interno: {e}", "details": {"name": name}}
        duration_ms = int((__import__("time").monotonic() - started) * 1000)

        # auditoria (sem conteúdo/segredo/saída completa)
        payload = {
            "tool": name,
            "action_class": spec.action_class,
            "ok": bool(result.get("ok")),
            "duration_ms": duration_ms,
            "args": _args_summary(args),
            "session_id": session_id,
        }
        if not result.get("ok"):
            payload["error_code"] = result.get("error_code")
        if approved:
            payload["approval"] = "approved"
            payload["approval_id"] = approved_id
        try:
            self.event_log.append("tool_call", payload)
        except Exception:
            pass
        return result

    def run_tool_task(self, task: str, *, mode: str | ToolMode | None = None,
                       approver=None, max_iterations: int = 8,
                       tool_timeout_seconds: int = 30,
                       cancel_event: threading.Event | None = None,
                       session_id: str = "tool_task") -> dict:
        """Executa uma tarefa pelo tool loop (ferramentas + política)."""
        exceeded = self.quota_exceeded("chat_request")
        if exceeded is not None:
            return {
                "status": "blocked",
                "summary": f"bloqueado (quota_exceeded); {exceeded}",
                "iterations": 0,
                "submitted": False,
                "reason": "quota_exceeded",
                "owner": "quota",
                "output": exceeded.to_dict(),
            }
        mode = mode or self.tool_mode
        ctx = ToolContext(workspace_root=self.home.root / "workspace")
        config = ToolLoopConfig(
            mode=mode,
            max_iterations=max_iterations,
            tool_timeout_seconds=tool_timeout_seconds,
            approver=approver or self._make_tool_approver(session_id),
            event_log=self.event_log,
            usage_recorder=self._usage_tool_recorder(session_id),
            quota_check=self._quota_check_payload,
            cancel_event=cancel_event,
        )
        loop = ToolLoop(registry=self.tool_registry, brain=self.brain, ctx=ctx, config=config)
        started = time.monotonic()
        result = loop.run(task)
        duration_ms = int((time.monotonic() - started) * 1000)
        try:
            self.event_log.append("tool_task", {
                "status": result.status,
                "iterations": result.iterations,
                "submitted": result.submitted,
                "reason": result.reason,
                "owner": result.owner,
            })
        except Exception:
            pass
        self.usage.record("chat_request", session_id=session_id, duration_ms=duration_ms,
                          ok=result.status == "done", endpoint="tool_task",
                          status=result.status)
        out = result.as_dict()
        return out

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


class SecurityError(RuntimeError):
    """Violação de política de exposição/bind (falha fechada)."""


def is_loopback_host(host: str) -> bool:
    host = (host or "").strip().strip("[]")
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def enforce_bind_policy(host: str, *, allow_non_loopback: bool = False,
                        auth_enabled: bool = False) -> None:
    """Padrão loopback; bind externo exige opt-in explícito E auth multi-tenant."""
    if is_loopback_host(host):
        return
    if not allow_non_loopback:
        raise SecurityError(
            f"bind não-loopback recusado para {host!r}: padrão é 127.0.0.1. "
            "Use reverse proxy TLS/túnel ou libere explicitamente com "
            "TAMAKOSHI_ALLOW_NON_LOOPBACK=1.")
    if not auth_enabled:
        raise SecurityError(
            "bind não-loopback exige autenticação por tenant habilitada "
            "(configure TAMAKOSHI_TENANTS_FILE); sem auth não exponha a rede.")


class _BodyError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def make_server(daemon: AgentDaemon | None = None, host: str = "127.0.0.1",
                port: int = 8765, *, tenant_manager=None,
                allow_non_loopback: bool = False,
                max_body_bytes: int = 1024 * 1024) -> ThreadingHTTPServer:
    if daemon is None and tenant_manager is None:
        raise ValueError("make_server exige daemon ou tenant_manager")
    enforce_bind_policy(host, allow_non_loopback=allow_non_loopback,
                        auth_enabled=tenant_manager is not None)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # silencia log padrão (sem headers/chaves)
            pass

        def _send(self, code: int, body: bytes, content_type: str,
                  headers: dict[str, str] | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, code: int, payload: dict,
                       headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(code, body, "application/json; charset=utf-8", headers=headers)

        def _read_json(self) -> dict:
            raw_len = self.headers.get("Content-Length", "0")
            try:
                length = int(raw_len or 0)
            except ValueError:
                raise _BodyError(400, "invalid_content_length", "Content-Length inválido")
            if length < 0:
                raise _BodyError(400, "invalid_content_length", "Content-Length inválido")
            if length > int(self.server.max_body_bytes):  # type: ignore[attr-defined]
                raise _BodyError(413, "payload_too_large",
                                 "corpo da requisição excede o limite permitido")
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw or b"{}")
            except Exception:
                raise _BodyError(400, "invalid_json", "JSON inválido")
            if not isinstance(payload, dict):
                raise _BodyError(400, "invalid_json", "JSON deve ser um objeto")
            return payload

        def _auth_daemon(self):
            tm = getattr(self.server, "tenant_manager", None)
            fallback = getattr(self.server, "daemon", None)
            if tm is None:
                return fallback, None
            auth = self.headers.get("Authorization")
            key = None
            if auth is not None:
                parts = auth.strip().split(None, 1)
                if len(parts) == 2 and parts[0].lower() == "bearer":
                    key = parts[1].strip()
            else:
                key = self.headers.get("X-API-Key")
            tenant_id = tm.authenticate(key)
            if not tenant_id:
                self._send_json(
                    401,
                    {"ok": False, "error_code": "unauthorized",
                     "message": "autenticação obrigatória: envie Authorization: Bearer <api_key> ou X-API-Key",
                     "details": {}},
                    headers={"WWW-Authenticate": 'Bearer realm="tamakoshi"'})
                return None
            try:
                active = tm.get_daemon(tenant_id)
            except Exception:
                self._send_json(503, {"ok": False, "error_code": "tenant_unavailable",
                                      "message": "tenant indisponível no momento",
                                      "details": {"tenant": tenant_id}})
                return None
            return active, tenant_id

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            path = url.path
            if path == "/api/health":
                self._send_json(200, {"ok": True, "service": "tamakoshi"})
                return
            resolved = self._auth_daemon()
            if resolved is None:
                return
            active, tenant_id = resolved
            if path == "/api/status":
                self._send_json(200, active.status())
            elif path == "/api/whoami":
                self._send_json(200, {"ok": True, "data": {
                    "tenant": tenant_id or active.tenant_id,
                    "brain": active.brain.name,
                    "tool_mode": active.tool_mode.value if hasattr(active.tool_mode, "value") else str(active.tool_mode),
                }})
            elif path == "/api/tools":
                tools = []
                for s in active.tool_registry.list_specs():
                    tools.append({
                        "name": s.name,
                        "description": s.description,
                        "action_class": s.action_class,
                        "input_schema": s.schema,
                    })
                mode_value = active.tool_mode.value if hasattr(active.tool_mode, "value") else str(active.tool_mode)
                self._send_json(200, {"ok": True, "data": {"tools": tools, "mode": mode_value}})
            elif path == "/api/approvals":
                self._send_json(200, {"ok": True, "data": {"pending": active.pending_approvals()}})
            elif path == "/api/audit/export":
                qs = parse_qs(url.query)
                fmt = (qs.get("format") or ["jsonl"])[0].lower()
                tid = tenant_id or active.tenant_id
                if fmt == "json":
                    self._send_json(200, {"ok": True, "data": {
                        "tenant": tid,
                        "events": active.event_log.iter_events(),
                        "chain": active.event_log.verify_chain(),
                    }})
                    return
                raw = active.event_log.export_jsonl().encode("utf-8")
                self._send(200, raw, "application/x-ndjson; charset=utf-8",
                           headers={"Content-Disposition": f'attachment; filename="audit-{tid}.jsonl"'})
            elif path == "/api/audit/verify":
                self._send_json(200, {"ok": True, "data": active.event_log.verify_chain()})
            elif path in ("/api/usage", "/api/usage/report"):
                tid = tenant_id or active.tenant_id
                qs = parse_qs(url.query)
                fmt = (qs.get("format") or ["json"])[0].lower()
                if path == "/api/usage/report" and fmt == "csv":
                    raw = active.usage.export_csv().encode("utf-8")
                    self._send(200, raw, "text/csv; charset=utf-8",
                               headers={"Content-Disposition": f'attachment; filename="usage-{tid}.csv"'})
                    return
                report = active.usage.report()
                self._send_json(200, {"ok": True, "data": {"tenant": tid, **report}})
            else:
                self._send(200, UI.encode(), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            resolved = self._auth_daemon()
            if resolved is None:
                return
            active, _tenant_id = resolved
            try:
                payload = self._read_json()
            except _BodyError as exc:
                self._send_json(exc.status, {
                    "ok": False, "error_code": exc.code,
                    "message": exc.message, "details": {}})
                return

            if path == "/api/chat":
                try:
                    reply = active.chat(str(payload.get("message", "")),
                                        str(payload.get("session_id", "default")))
                    self._send_json(200, {"reply": reply})
                except QuotaExceeded as exc:
                    self._send_json(429, exc.to_dict())
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error_code": "internal_error",
                                          "message": str(exc), "details": {}})
                return

            if path == "/api/tools/call":
                try:
                    name = str(payload.get("name") or payload.get("tool") or "")
                    args = payload.get("args") or {}
                    session_id = str(payload.get("session_id", "default"))
                    approved_id = payload.get("approved_id")
                    if not name:
                        result = {"ok": False, "error_code": "invalid_args",
                                  "message": "campo 'name' é obrigatório", "details": {}}
                    else:
                        result = active.call_tool(name, args if isinstance(args, dict) else None,
                                                  session_id=session_id, approved_id=approved_id)
                    status = 429 if result.get("error_code") == "quota_exceeded" else 200
                    self._send_json(status, result)
                except QuotaExceeded as exc:
                    self._send_json(429, exc.to_dict())
                except Exception as exc:
                    self._send_json(500, {"ok": False, "error_code": "internal_error",
                                          "message": str(exc), "details": {}})
                return

            if path == "/api/approvals/approve":
                approval_id = str(payload.get("approval_id") or "")
                if not approval_id:
                    self._send_json(400, {"ok": False, "error_code": "invalid_args",
                                          "message": "approval_id é obrigatório", "details": {}})
                    return
                result = active.approve(approval_id)
                self._send_json(200, {"ok": bool(result.get("approved")), "data": result})
                return

            self._send_json(404, {"ok": False, "error_code": "not_found",
                                  "message": "not found", "details": {"path": path}})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon = daemon  # type: ignore[attr-defined]
    server.tenant_manager = tenant_manager  # type: ignore[attr-defined]
    server.max_body_bytes = int(max_body_bytes)  # type: ignore[attr-defined]
    return server


def serve(daemon: AgentDaemon | None = None, host: str = "127.0.0.1", port: int = 8765,
          *, tenant_manager=None, allow_non_loopback: bool = False) -> None:
    if daemon is not None:
        daemon.start_heartbeat()
    server = make_server(daemon, host=host, port=port, tenant_manager=tenant_manager,
                         allow_non_loopback=allow_non_loopback)
    brain_name = daemon.brain.name if daemon is not None else f"multi-tenant ({len(tenant_manager.tenants)} tenants)"
    print(f"Agente em http://{host}:{port}  (cérebro: {brain_name})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if daemon is not None:
            daemon.stop()
        server.server_close()


def background(daemon: AgentDaemon, interval: int = 60) -> None:
    """Processo de fundo: heartbeat periódico (usado no container daemon)."""
    import time
    interval = max(1, int(interval))
    print(f"Heartbeat em segundo plano a cada {interval}s (casa: {daemon.home.root})")
    try:
        while True:
            daemon.heartbeat_once()
            time.sleep(interval)
    except KeyboardInterrupt:
        pass
    finally:
        daemon.stop()
