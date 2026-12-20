"""Daemon coordenador: sessões, contexto, memória, ferramentas e fundo.

O cérebro é o OpenCode (ver model.py). Este daemon é a camada equivalente
ao hatch: mantém a casa do agente, carrega identidade/memória, persiste
sessões, oferece canais (CLI/HTTP) e roda heartbeat/agendamentos.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .core import (AgentHome, MemoryStore, Session, cleanup_sessions,
                   utcnow, validate_session_id)
from .delegation import OpenCodeDelegationClient
from .events import EventLog
from .executor import CommandDenied, Executor
from .model import BrainUnavailable, MockBrain, OpenCodeBrain
from .policy import (PolicyGate, approval_target, evaluate_action,
                     evaluate_tool_call, DEFAULT_TOOL_MODE, ToolMode)
from .quotas import QuotaExceeded, QuotaLimits
from .tool_loop import ToolLoop, ToolLoopConfig, _args_summary
from .tools import ToolContext, build_default_registry
from .usage import UsageStore
from .web_ui import UI



class AgentDaemon:
    def __init__(self, home_root: str | Path, brain=None, allow_shell: bool = False,
                 tool_mode: str | ToolMode = DEFAULT_TOOL_MODE, *,
                 tenant_id: str = "default", usage_store: UsageStore | None = None,
                 quotas: QuotaLimits | dict | None = None,
                 approval_ttl_seconds: float | None = None) -> None:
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
        # Compat: ids aprovados ainda não consumidos/expirados (derivado).
        self._approved_ids: set[str] = set()
        self._approval_lock = threading.RLock()
        if approval_ttl_seconds is None:
            try:
                approval_ttl_seconds = float(
                    os.environ.get("KODAMA_APPROVAL_TTL_SECONDS", "300"))
            except ValueError:
                approval_ttl_seconds = 300.0
        self.approval_ttl_seconds = max(0.01, float(approval_ttl_seconds))
        # [s]empre permitir granular: (tenant, sessão, ferramenta, alvo)
        # -> expiração monotônica. Nunca classe C, nunca promove o modo.
        self._always_grants: dict[tuple, float] = {}
        # Idempotência de reenvio aprovado no chat: approval_id -> resposta.
        self._approved_chat_replies: dict[str, str] = {}

    def session(self, session_id: str = "default") -> Session:
        validate_session_id(session_id)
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

    # --- aprovações vinculadas, uso único, com expiração -------------------
    def _approval_target(self, tool: str | None, args: dict | None,
                         path=None, argv=None, cwd=None) -> str:
        return approval_target(tool, args, path=path, argv=argv, cwd=cwd)

    def _expire_approvals_locked(self) -> None:
        now = time.monotonic()
        for item in self._pending_approvals.values():
            if item.get("status") in ("pending", "approved") and \
                    now >= float(item.get("_expires_mono") or 0):
                item["status"] = "expired"
                item["approved"] = False
                self._approved_ids.discard(item["approval_id"])
        self._always_grants = {k: v for k, v in self._always_grants.items()
                               if v > now}

    def _new_approval_locked(self, *, action, action_class, tool=None,
                             args=None, fingerprint=None, session_id="default",
                             reason=None, sensitive=None, path=None,
                             command=None, argv=None, cwd=None) -> dict:
        """Cria (ou reaproveita idempotente) pendente vinculado à ação exata."""
        self._expire_approvals_locked()
        args = args or {}
        for item in self._pending_approvals.values():
            if (item.get("status") == "pending"
                    and item.get("tenant_id") == self.tenant_id
                    and item.get("session_id") == session_id
                    and item.get("tool") == tool
                    and item.get("action") == action
                    and item.get("fingerprint") == fingerprint):
                return item
        import uuid as _uuid
        approval_id = "apr-" + _uuid.uuid4().hex[:16]
        now_dt = datetime.now(timezone.utc)
        item = {
            "approval_id": approval_id,
            "action": action,
            "action_class": action_class,
            "tool": tool,
            "args_summary": self._sanitize_audit_value(
                "args_summary", _args_summary(args)) if args else {},
            "path": path if path is not None else args.get("path"),
            "command": self._sanitize_audit_value("command", command)
                       if command else None,
            "argv": self._sanitize_audit_value("argv", argv)
                    if argv else None,
            "cwd": cwd if cwd is not None else args.get("cwd"),
            "reason": reason,
            "sensitive": sensitive,
            "fingerprint": fingerprint,
            "tenant_id": self.tenant_id,
            "session_id": session_id,
            "target": self._approval_target(tool, args, path=path,
                                            argv=argv, cwd=cwd),
            "created_at": now_dt.isoformat(),
            "expires_at": (now_dt + timedelta(
                seconds=self.approval_ttl_seconds)).isoformat(),
            "_expires_mono": time.monotonic() + self.approval_ttl_seconds,
            "status": "pending",
            "approved": False,
            "consumed": False,
        }
        self._pending_approvals[approval_id] = item
        return item

    @staticmethod
    def _public_approval(item: dict) -> dict:
        return {k: v for k, v in item.items() if not k.startswith("_")}

    def pending_approvals(self) -> list[dict]:
        with self._approval_lock:
            self._expire_approvals_locked()
            return [self._public_approval(v)
                    for v in self._pending_approvals.values()
                    if v.get("status") == "pending"]

    def approve(self, approval_id: str, *, always_allow: bool = False) -> dict:
        with self._approval_lock:
            self._expire_approvals_locked()
            item = self._pending_approvals.get(approval_id)
            if not item or item.get("tenant_id") != self.tenant_id:
                return {"approved": False, "approval_id": approval_id,
                        "reason": "not_found"}
            status = item.get("status")
            if status != "pending":
                return {"approved": False, "approval_id": approval_id,
                        "reason": status or "not_pending"}
            item["status"] = "approved"
            item["approved"] = True
            item["approved_at"] = utcnow()
            self._approved_ids.add(approval_id)
            grant = False
            if always_allow and str(item.get("action_class")) != "C":
                key = (self.tenant_id, item.get("session_id"),
                       item.get("tool") or item.get("action"),
                       item.get("target"))
                self._always_grants[key] = (time.monotonic()
                                            + self.approval_ttl_seconds)
                grant = True
            self._log_policy_decision({
                "action": item.get("action"),
                "action_class": item.get("action_class"),
                "decision": "approved",
                "approval_id": approval_id,
                "always_allow_granular": grant,
                "reason": "aprovação explícita registrada",
            })
            return {"approved": True, "approval_id": approval_id,
                    "always_allow_granular": grant,
                    "tool_mode": self.tool_mode.value
                    if hasattr(self.tool_mode, "value")
                    else str(self.tool_mode)}

    def reject(self, approval_id: str) -> dict:
        with self._approval_lock:
            self._expire_approvals_locked()
            item = self._pending_approvals.get(approval_id)
            if not item or item.get("tenant_id") != self.tenant_id:
                return {"rejected": False, "approval_id": approval_id,
                        "reason": "not_found"}
            if item.get("status") != "pending":
                return {"rejected": False, "approval_id": approval_id,
                        "reason": item.get("status") or "not_pending"}
            item["status"] = "rejected"
            item["approved"] = False
            item["rejected_at"] = utcnow()
            self._approved_ids.discard(approval_id)
            self._log_policy_decision({
                "action": item.get("action"),
                "action_class": item.get("action_class"),
                "decision": "rejected",
                "approval_id": approval_id,
                "reason": "rejeição explícita registrada",
            })
            return {"rejected": True, "approval_id": approval_id}

    def _consume_approval(self, approval_id: str | None, *, tool=None,
                          action=None, fingerprint=None,
                          session_id="default") -> tuple[bool, str]:
        """Consome atomicamente se tenant+sessão+ferramenta+fingerprint
        conferirem. Qualquer divergência: zero efeito, sem consumir."""
        if not approval_id:
            return False, "missing"
        with self._approval_lock:
            self._expire_approvals_locked()
            item = self._pending_approvals.get(approval_id)
            if not item or item.get("tenant_id") != self.tenant_id:
                return False, "not_found"
            if item.get("status") != "approved":
                return False, str(item.get("status") or "not_approved")
            if item.get("session_id") != session_id:
                return False, "cross_session"
            if tool is not None and item.get("tool") != tool:
                return False, "tool_mismatch"
            if action is not None and item.get("action") != action:
                return False, "action_mismatch"
            if fingerprint is not None and item.get("fingerprint") != fingerprint:
                return False, "approval_invalidated"
            item["status"] = "consumed"
            item["consumed"] = True
            item["approved"] = False
            self._approved_ids.discard(approval_id)
            return True, "consumed"

    def _has_always_grant(self, *, tool, target, session_id,
                          action_class) -> bool:
        if str(action_class) == "C":
            return False
        with self._approval_lock:
            self._expire_approvals_locked()
            key = (self.tenant_id, session_id, tool, target)
            return key in self._always_grants

    # --- dados reais para a interface web (sessões, memória, ferramentas) ---
    def sessions_list(self) -> list[dict]:
        """Sessões reais em disco + carregadas, mais recentes primeiro."""
        found: dict[str, dict] = {}
        agents_dir = self.home.root / "agents"
        if agents_dir.is_dir():
            for transcript in agents_dir.glob("agent-*/sessions/*.jsonl"):
                sid = transcript.stem
                title, count, last_at = sid, 0, None
                try:
                    lines = [ln for ln in transcript.read_text(
                        encoding="utf-8").splitlines() if ln.strip()]
                    count = len(lines)
                    for ln in lines:
                        try:
                            msg = json.loads(ln)
                        except ValueError:
                            continue
                        if msg.get("at"):
                            last_at = msg["at"]
                        if title == sid and msg.get("role") == "user" \
                                and str(msg.get("content", "")).strip():
                            title = str(msg["content"]).strip()[:80]
                except OSError:
                    continue
                found[sid] = {
                    "session_id": sid, "title": title, "messages": count,
                    "updated_at": last_at or datetime.fromtimestamp(
                        transcript.stat().st_mtime).astimezone().isoformat(
                            timespec="seconds"),
                    "loaded": sid in self._sessions,
                }
        for sid in self._sessions:
            found.setdefault(sid, {
                "session_id": sid, "title": sid, "messages": 0,
                "updated_at": None, "loaded": True})
        return sorted(found.values(),
                      key=lambda s: s["updated_at"] or "", reverse=True)

    def _memory_files(self) -> list[Path]:
        files = []
        long_term = self.home.root / "MEMORY.md"
        if long_term.exists():
            files.append(long_term)
        memory_dir = self.home.root / "memory"
        if memory_dir.is_dir():
            files += sorted(memory_dir.rglob("*.md"), reverse=True)
        return files

    def memory_entries(self, limit: int = 100) -> list[dict]:
        """Fatos/preferências reais: linhas de nota da memória longa e diária."""
        import re as _re
        entries: list[dict] = []
        for path in self._memory_files():
            rel = str(path.relative_to(self.home.root))
            date = path.stem if _re.fullmatch(r"\d{4}-\d{2}-\d{2}", path.stem) else None
            heading = None
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for number, line in enumerate(lines, 1):
                stripped = line.strip()
                if stripped.startswith("#"):
                    heading = stripped.lstrip("# ").strip() or heading
                    continue
                if not stripped.startswith(("- ", "* ")):
                    continue
                text = stripped[2:].strip()
                time_match = _re.match(r"\[(\d{2}:\d{2})\]\s*(.*)", text)
                at = None
                if time_match:
                    at, text = time_match.group(1), time_match.group(2).strip()
                if not text:
                    continue
                tags = _re.findall(r"#([\wÀ-ÿ-]+)", text)
                entries.append({
                    "id": f"{rel}:{number}", "text": text,
                    "tag": tags[0] if tags else (heading if date is None else None),
                    "source": rel, "date": date, "at": at, "line": number,
                })
                if len(entries) >= limit:
                    return entries
        return entries

    def _memory_line_target(self, entry_id: str):
        """Resolve id 'arquivo:linha' só dentro de MEMORY.md/memory/**.md."""
        rel, _, line_raw = str(entry_id).rpartition(":")
        try:
            line_no = int(line_raw)
        except ValueError:
            return None, None, None
        root = self.home.root.resolve()
        path = (root / rel).resolve()
        allowed = path == root / "MEMORY.md" or (
            path.suffix == ".md" and (root / "memory") in path.parents)
        if not allowed or not path.is_file() or line_no < 1:
            return None, None, None
        lines = path.read_text(encoding="utf-8").splitlines()
        if line_no > len(lines) or not lines[line_no - 1].strip().startswith(("- ", "* ")):
            return None, None, None
        return path, lines, line_no

    def memory_update(self, entry_id: str, text: str) -> dict:
        text = str(text).strip()
        if not text or "\n" in text:
            return {"ok": False, "error_code": "invalid_args",
                    "message": "texto da memória deve ser uma linha não vazia"}
        path, lines, line_no = self._memory_line_target(entry_id)
        if path is None:
            return {"ok": False, "error_code": "not_found",
                    "message": "entrada de memória não encontrada"}
        import re as _re
        old = lines[line_no - 1]
        prefix = _re.match(r"^(\s*[-*]\s+(?:\[\d{2}:\d{2}\]\s*)?)", old)
        lines[line_no - 1] = (prefix.group(1) if prefix else "- ") + text
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {"ok": True, "id": entry_id, "text": text}

    def memory_delete(self, entry_id: str) -> dict:
        path, lines, line_no = self._memory_line_target(entry_id)
        if path is None:
            return {"ok": False, "error_code": "not_found",
                    "message": "entrada de memória não encontrada"}
        removed = lines.pop(line_no - 1)
        path.write_text("\n".join(lines) + ("\n" if lines else ""),
                        encoding="utf-8")
        return {"ok": True, "id": entry_id, "removed": removed.strip()}

    def tools_info(self) -> dict:
        """Ferramentas reais com permissão efetiva do modo global atual."""
        mode = self.tool_mode.value if hasattr(self.tool_mode, "value") \
            else str(self.tool_mode)
        tools = []
        for spec in self.tool_registry.list_specs():
            decision = evaluate_tool_call(spec.name, spec.action_class, mode)
            if decision.allowed:
                permission = "always_allow"
            elif decision.requires_approval:
                permission = "ask_first"
            else:
                permission = "never"
            tools.append({
                "name": spec.name, "description": spec.description,
                "action_class": spec.action_class,
                "input_schema": spec.schema, "permission": permission,
                "permission_reason": decision.reason,
            })
        return {"tools": tools, "mode": mode,
                "permission_scope": "global",
                "permission_note": "A permissão é do modo global do agente; "
                                   "não há permissão individual por ferramenta."}

    def _make_tool_approver(self, session_id: str):
        def approver(req: dict) -> dict:
            fp = req.get("fingerprint")
            args = req.get("args") or {}
            target = self._approval_target(
                req.get("tool"), args, path=req.get("path"),
                argv=req.get("argv"), cwd=req.get("cwd"))
            # [s] granular prévio (mesma ferramenta+alvo, nunca C)
            if self._has_always_grant(
                    tool=req.get("tool"), target=target,
                    session_id=session_id,
                    action_class=req.get("action_class")):
                return {"approved": True, "approval_id": "always-granular"}
            # Reaproveita aprovação concedida idêntica consumindo-a uma vez.
            with self._approval_lock:
                candidates = [aid for aid, item in
                              self._pending_approvals.items()
                              if item.get("status") == "approved"
                              and item.get("tool") == req.get("tool")
                              and item.get("fingerprint") == fp
                              and item.get("session_id") == session_id]
            for aid in candidates:
                ok, _ = self._consume_approval(
                    aid, tool=req.get("tool"), fingerprint=fp,
                    session_id=session_id)
                if ok:
                    return {"approved": True, "approval_id": aid}
            with self._approval_lock:
                pending = self._new_approval_locked(
                    action=req.get("tool"),
                    action_class=req.get("action_class"),
                    tool=req.get("tool"), args=args, fingerprint=fp,
                    session_id=session_id, reason=req.get("reason"),
                    sensitive=req.get("sensitive"), path=req.get("path"),
                    command=req.get("command"), argv=req.get("argv"),
                    cwd=req.get("cwd"))
                approval_id = pending["approval_id"]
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
        # Reenvio idêntico já processado com esta aprovação: mesma resposta,
        # sem duplicar mensagem nem efeito.
        if approved_id and approved_id in self._approved_chat_replies:
            return self._approved_chat_replies[approved_id]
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
            if approved_id:
                self._approved_chat_replies[approved_id] = reply
            return reply
        finally:
            if record_usage:
                self.usage.record("chat_request", session_id=session_id,
                                  duration_ms=int((time.monotonic() - started) * 1000),
                                  ok=True, endpoint="chat")

    def _dispatch(self, message: str, session: Session, approved_id: str | None = None) -> str:
        # Fingerprint da mensagem/ação exata: aprovação de outra ação,
        # sessão ou com comando trocado não vale (zero efeito).
        msg_fp = {"action": self._classify_message(message).action,
                  "message_hash": hashlib.sha256(message.encode()).hexdigest()}
        decision0 = self._classify_message(message)
        approved = False
        if approved_id and decision0.requires_approval:
            approved, _why = self._consume_approval(
                approved_id, action=decision0.action, fingerprint=msg_fp,
                session_id=session.session_id)
        decision = self._classify_message(message, approved=approved)

        if decision.requires_approval and not decision.allowed:
            with self._approval_lock:
                pending = self._new_approval_locked(
                    action=decision.action,
                    action_class=decision.action_class.value,
                    args={"command": decision.command},
                    fingerprint=msg_fp, session_id=session.session_id,
                    reason=decision.reason, command=decision.command)
                approval_id = pending["approval_id"]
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
        pending = [p for p in self.pending_approvals() if p.get("session_id") == session.session_id]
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
        deleg_fp = {"action": "delegation",
                    "task_hash": hashlib.sha256(
                        f"{task}\0{base_url}".encode()).hexdigest()}
        approved = False
        if approved_id:
            approved, _why = self._consume_approval(
                approved_id, action="delegation", fingerprint=deleg_fp,
                session_id=session_id)
        decision = self.policy.evaluate("delegation", detail="subagent_delegation", approved=approved)
        if decision.requires_approval and not decision.allowed:
            with self._approval_lock:
                approval_id = self._new_approval_locked(
                    action=decision.action,
                    action_class=decision.action_class.value,
                    fingerprint=deleg_fp, session_id=session_id,
                    reason=decision.reason)["approval_id"]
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

        try:
            validate_session_id(session_id)
        except ValueError as exc:
            return {"ok": False, "error_code": "invalid_session_id",
                    "message": str(exc), "details": {"name": name}}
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
        _write_tools = {"write_file", "edit_file", "apply_patch",
                        "delete_file", "move_file"}
        for key in ("path", "src", "dst", "cwd"):
            v = args.get(key)
            if isinstance(v, str):
                try:
                    p = resolve_workspace_path(v, ctx, for_write=False, allow_sensitive=True)
                    if is_sensitive_path(p, ctx.workspace_root,
                                         for_write=name in _write_tools):
                        sensitive = True
                        break
                except Exception:
                    try:
                        if is_sensitive_path(Path(ctx.workspace_root / v), ctx.workspace_root,
                                             for_write=name in _write_tools):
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
                        if is_sensitive_path(Path(ctx.workspace_root / p), ctx.workspace_root,
                                             for_write=True):
                            sensitive = True
                            break
                    except Exception:
                        pass

        fingerprint = _approval_fingerprint(name, args, ctx)
        target = self._approval_target(name, args)
        approved = False
        approval_error = None
        if approved_id:
            approved, approval_error = self._consume_approval(
                approved_id, tool=name, fingerprint=fingerprint,
                session_id=session_id)
            if not approved:
                # id inválido/replay/trocado/expirado/rejeitado: zero efeito
                try:
                    self.event_log.append("tool_call", {"tool": name, "action_class": spec.action_class, "ok": False, "error_code": "approval_invalidated", "approval_id": approved_id, "session_id": session_id})
                except Exception:
                    pass
                return {"ok": False, "error_code": "approval_invalidated",
                        "message": f"aprovação inválida ({approval_error}): nenhuma ação executada",
                        "details": {"tool": name, "approval_id": approved_id,
                                    "reason": approval_error}}
        if not approved and self._has_always_grant(
                tool=name, target=target, session_id=session_id,
                action_class=spec.action_class):
            approved = True
        decision = evaluate_tool_call(name, spec.action_class, self.tool_mode, sensitive=sensitive, approved=approved)

        if decision.requires_approval and not decision.allowed:
            with self._approval_lock:
                pending = self._new_approval_locked(
                    action=name, action_class=spec.action_class, tool=name,
                    args=args, fingerprint=fingerprint,
                    session_id=session_id, reason=decision.reason,
                    sensitive=sensitive, path=args.get("path"),
                    command=args.get("command"), argv=args.get("argv"),
                    cwd=args.get("cwd"))
                approval_id = pending["approval_id"]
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
            "KODAMA_ALLOW_NON_LOOPBACK=1.")
    if not auth_enabled:
        raise SecurityError(
            "bind não-loopback exige autenticação por tenant habilitada "
            "(configure KODAMA_TENANTS_FILE); sem auth não exponha a rede.")


class _BodyError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def make_server(daemon: AgentDaemon | None = None, host: str = "127.0.0.1",
                port: int = 8765, *, tenant_manager=None,
                allow_non_loopback: bool = False,
                local_token: str | None = None,
                max_body_bytes: int = 1024 * 1024) -> ThreadingHTTPServer:
    """Servidor HTTP com proteção loopback.

    Single-tenant em loopback: Host precisa ser loopback/localhost
    (anti DNS-rebinding), Origin presente precisa ser loopback
    (anti-CSRF de página externa) e, se KODAMA_LOCAL_TOKEN estiver
    definido, exige esse token (Bearer ou X-Kodama-Token). Multi-tenant
    segue com API key por tenant, sem mudança.
    """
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
                    headers={"WWW-Authenticate": 'Bearer realm="kodama"'})
                return None
            try:
                active = tm.get_daemon(tenant_id)
            except Exception:
                self._send_json(503, {"ok": False, "error_code": "tenant_unavailable",
                                      "message": "tenant indisponível no momento",
                                      "details": {"tenant": tenant_id}})
                return None
            return active, tenant_id


        def _loopback_guard(self) -> bool:
            """True se pode prosseguir; responde 403/401 e retorna False."""
            if getattr(self.server, "tenant_manager", None) is not None:
                return True  # multi-tenant: auth por API key decide
            host_header = (self.headers.get("Host") or "").strip()
            hostname = host_header.rsplit(":", 1)[0].strip("[]") \
                if host_header else ""
            if hostname and not is_loopback_host(hostname):
                self._send_json(403, {
                    "ok": False, "error_code": "host_not_allowed",
                    "message": "Host não permitido neste servidor local",
                    "details": {}})
                return False
            origin = (self.headers.get("Origin") or "").strip()
            if origin:
                origin_host = urlsplit(origin).hostname or ""
                if not is_loopback_host(origin_host):
                    self._send_json(403, {
                        "ok": False, "error_code": "origin_not_allowed",
                        "message": "Origin externa não permitida (CSRF)",
                        "details": {}})
                    return False
            token = getattr(self.server, "local_token", None)
            if token:
                auth = (self.headers.get("Authorization") or "").strip()
                presented = auth[7:].strip() if auth.lower().startswith(
                    "bearer ") else (self.headers.get("X-Kodama-Token")
                                     or self.headers.get("X-API-Key") or "")
                import hmac as _hmac
                if not _hmac.compare_digest(presented, token):
                    self._send_json(401, {
                        "ok": False, "error_code": "unauthorized",
                        "message": "token local obrigatório "
                                   "(KODAMA_LOCAL_TOKEN)",
                        "details": {}},
                        headers={"WWW-Authenticate": 'Bearer realm="kodama"'})
                    return False
            return True

        def do_GET(self) -> None:
            if not self._loopback_guard():
                return
            url = urlsplit(self.path)
            path = url.path
            if path == "/api/health":
                self._send_json(200, {"ok": True, "service": "kodama"})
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
                self._send_json(200, {"ok": True, "data": active.tools_info()})
            elif path == "/api/sessions":
                self._send_json(200, {"ok": True, "data": {
                    "sessions": active.sessions_list()}})
            elif path == "/api/memory":
                entries = active.memory_entries()
                self._send_json(200, {"ok": True, "data": {
                    "entries": entries, "count": len(entries),
                    "local": True}})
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
            if not self._loopback_guard():
                return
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
                                        str(payload.get("session_id", "default")),
                                        approved_id=payload.get("approved_id"))
                    self._send_json(200, {"reply": reply})
                except QuotaExceeded as exc:
                    self._send_json(429, exc.to_dict())
                except ValueError as exc:
                    self._send_json(400, {"ok": False,
                                          "error_code": "invalid_session_id",
                                          "message": str(exc), "details": {}})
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

            if path in ("/api/approvals/approve", "/api/approvals/reject"):
                approval_id = str(payload.get("approval_id") or "")
                if not approval_id:
                    self._send_json(400, {"ok": False, "error_code": "invalid_args",
                                          "message": "approval_id é obrigatório", "details": {}})
                    return
                if path.endswith("/approve"):
                    result = active.approve(
                        approval_id,
                        always_allow=bool(payload.get("always_allow")))
                    ok = bool(result.get("approved"))
                else:
                    result = active.reject(approval_id)
                    ok = bool(result.get("rejected"))
                if ok:
                    self._send_json(200, {"ok": True, "data": result})
                elif result.get("reason") == "not_found":
                    self._send_json(404, {"ok": False,
                                          "error_code": "approval_not_found",
                                          "message": "aprovação não encontrada",
                                          "details": result})
                else:
                    self._send_json(409, {"ok": False,
                                          "error_code": "approval_conflict",
                                          "message": f"aprovação em estado {result.get('reason')}",
                                          "details": result})
                return

            if path == "/api/memory/update":
                result = active.memory_update(str(payload.get("id") or ""),
                                              str(payload.get("text") or ""))
                self._send_json(200 if result.get("ok") else 400,
                                {"ok": bool(result.get("ok")), "data": result}
                                if result.get("ok") else
                                {"ok": False, "error_code": result.get("error_code"),
                                 "message": result.get("message"), "details": {}})
                return

            if path == "/api/memory/delete":
                result = active.memory_delete(str(payload.get("id") or ""))
                self._send_json(200 if result.get("ok") else 400,
                                {"ok": bool(result.get("ok")), "data": result}
                                if result.get("ok") else
                                {"ok": False, "error_code": result.get("error_code"),
                                 "message": result.get("message"), "details": {}})
                return

            self._send_json(404, {"ok": False, "error_code": "not_found",
                                  "message": "not found", "details": {"path": path}})

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon = daemon  # type: ignore[attr-defined]
    server.tenant_manager = tenant_manager  # type: ignore[attr-defined]
    server.max_body_bytes = int(max_body_bytes)  # type: ignore[attr-defined]
    server.local_token = local_token or os.environ.get(  # type: ignore[attr-defined]
        "KODAMA_LOCAL_TOKEN") or None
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
