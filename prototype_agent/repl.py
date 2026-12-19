"""Modo interativo (REPL) da CLI Kodama — stdlib apenas.

Conversa contínua na mesma sessão, comandos slash reaproveitando os fluxos
reais do daemon (política A/B/C e auditoria intactas) e tarefas pelo
ToolLoop real com o prompt de aprovação [a]/[r]/[s] do Kodama Forest.
Erros do cérebro (cota/timeout/indisponível) mostram a causa em português
e voltam ao prompt, sem derrubar o REPL nem reenviar a mensagem.
"""
from __future__ import annotations

import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable, TextIO

from . import terminal_ui
from .model import BrainUnavailable
from .quotas import QuotaExceeded

PROMPT = "❯ "
EXIT_COMMANDS = {"/sair", "/exit", "/quit", "/q"}


def _setup_readline(history_path: Path | None) -> Callable[[], None]:
    """Histórico com setas via readline (stdlib); degrada sem ele."""
    try:
        import readline
    except Exception:
        return lambda: None
    try:
        readline.set_history_length(500)
        if history_path is not None and history_path.exists():
            readline.read_history_file(str(history_path))
    except Exception:
        pass

    def save() -> None:
        if history_path is None:
            return
        try:
            history_path.parent.mkdir(parents=True, exist_ok=True)
            readline.write_history_file(str(history_path))
        except Exception:
            pass

    return save


def _history_path(daemon: Any) -> Path | None:
    root = getattr(getattr(daemon, "home", None), "root", None)
    if root is None:
        return None
    return Path(root) / "state" / "repl-history"


class AlwaysGranular:
    """[s]empre permitir granular: só mesma ferramenta+alvo, com
    expiração, nunca classe C, sem promover o modo global."""

    def __init__(self, ttl_seconds: float = 300.0):
        self.ttl = ttl_seconds
        self._grants: dict[tuple, float] = {}

    @staticmethod
    def _key(req: dict[str, Any]) -> tuple:
        tool = str(req.get("tool") or req.get("action") or "")
        args = req.get("args") or {}
        target = (req.get("path") or args.get("path") or args.get("src")
                  or req.get("cwd") or args.get("cwd") or "")
        if tool == "run_command":
            import hashlib, json
            raw = json.dumps(
                {"argv": req.get("argv") or args.get("argv"),
                 "cwd": req.get("cwd") or args.get("cwd")},
                ensure_ascii=False, sort_keys=True, default=str)
            target = "argv:" + hashlib.sha256(raw.encode()).hexdigest()
        return (tool, str(target))

    def allows(self, req: dict[str, Any]) -> bool:
        if str(req.get("action_class")) == "C":
            return False
        expires = self._grants.get(self._key(req))
        return bool(expires and expires > time.monotonic())

    def remember(self, req: dict[str, Any]) -> bool:
        if str(req.get("action_class")) == "C":
            return False
        self._grants[self._key(req)] = time.monotonic() + self.ttl
        return True


def _make_approver(colors: terminal_ui.Colors, spinner: terminal_ui.Spinner,
                   output: TextIO,
                   read_line: Callable[[str], str]):
    """Aprovador [a]/[r]/[s] ligado ao ToolLoop real (A/B/C intactos)."""
    always = AlwaysGranular()
    counter = {"n": 0}

    def approver(req: dict[str, Any]) -> dict[str, Any]:
        counter["n"] += 1
        approval_id = f"repl-{counter['n']:04d}"
        if always.allows(req):
            return {"approved": True, "approval_id": f"{approval_id}-always"}
        spinner.pause()
        try:
            choice = terminal_ui.ask_approval(
                req, colors=colors, output=output, read_line=read_line)
        finally:
            spinner.resume()
        if choice == "s":
            always.remember(req)
            return {"approved": True, "approval_id": f"{approval_id}-always"}
        if choice == "a":
            return {"approved": True, "approval_id": approval_id}
        return {"approved": False, "approval_id": approval_id,
                "reason": "rejeitado pelo usuário no modo interativo"}

    return approver


def _render_tools(daemon: Any, colors: terminal_ui.Colors) -> str:
    specs = []
    registry = getattr(daemon, "tool_registry", None)
    if registry is not None and callable(getattr(registry, "list_specs", None)):
        try:
            specs = list(registry.list_specs())
        except Exception:
            specs = []
    lines = [colors.bold(colors.paint("Ferramentas registradas", "cream"))]
    if specs:
        for spec in specs:
            lines.append(
                f"  {colors.paint(spec.name, 'moss')} "
                f"(classe {spec.action_class})")
    else:
        for name in (daemon.status().get("tools") or []):
            lines.append(f"  {colors.paint(str(name), 'moss')}")
    lines.append(colors.paint(
        "A = automática · B = escrita/execução conforme o modo · "
        "C = sempre aprovação explícita", "sage"))
    return "\n".join(lines)


def _render_status(daemon: Any, colors: terminal_ui.Colors,
                   server: str, server_addr: str) -> str:
    usage = None
    usage_store = getattr(daemon, "usage", None)
    if usage_store is not None and callable(getattr(usage_store, "report", None)):
        try:
            usage = usage_store.report()
        except Exception:
            usage = None
    return terminal_ui.render_status(
        daemon.status(), colors=colors, server=server,
        server_addr=server_addr, usage=usage,
        quotas=getattr(daemon, "quotas", None))


def _handle_pending(daemon: Any, message: str, session_id: str,
                    colors: terminal_ui.Colors, spinner: terminal_ui.Spinner,
                    output: TextIO, read_line: Callable[[str], str],
                    reply: str) -> str:
    """Aprovações pendentes do chat, decididas inline com [a]/[r]/[s]."""
    processed: set[str] = set()
    always = AlwaysGranular()
    for _ in range(6):
        pending_fn = getattr(daemon, "pending_approvals", None)
        if not callable(pending_fn):
            break
        try:
            pending = [p for p in pending_fn()
                       if str(p.get("approval_id")) not in processed]
        except Exception:
            break
        if not pending:
            break
        item = pending[-1]
        approval_id = item.get("approval_id")
        tool = str(item.get("tool") or item.get("action") or "desconhecida")
        if always.allows(item):
            choice = "s"
        else:
            spinner.pause()
            try:
                choice = terminal_ui.ask_approval(
                    item, colors=colors, output=output, read_line=read_line)
            finally:
                spinner.resume()
        processed.add(str(approval_id))
        if choice not in ("a", "s"):
            reject_fn = getattr(daemon, "reject", None)
            if callable(reject_fn):
                try:
                    reject_fn(approval_id)
                except Exception:
                    pass
            return reply + "\nAção rejeitada: nenhum efeito colateral foi executado."
        approve_fn = getattr(daemon, "approve", None)
        if callable(approve_fn):
            try:
                approve_fn(approval_id, always_allow=(choice == "s"))
            except TypeError:
                approve_fn(approval_id)
            except Exception:
                pass
        with spinner:
            reply = daemon.chat(message, session_id=session_id,
                                approved_id=approval_id)
    return reply


def run_repl(daemon: Any, *, colors: terminal_ui.Colors,
             spinner: terminal_ui.Spinner,
             input_fn: Callable[[str], str] | None = None,
             output: TextIO | None = None,
             session_id: str = "default",
             mode: str = "approve_writes",
             brain_name: str = "opencode",
             server: str = "offline",
             server_addr: str = "127.0.0.1:8765",
             max_iterations: int = 8,
             tool_timeout: int = 30) -> int:
    """Loop interativo. Ctrl+C/Ctrl+D e /sair encerram limpo (rc 0)."""
    output = output if output is not None else sys.stdout
    read_line = input_fn if input_fn is not None else input
    save_history = _setup_readline(_history_path(daemon)) \
        if input_fn is None else (lambda: None)
    approver = _make_approver(colors, spinner, output, read_line)
    prompt = colors.prompt(PROMPT, "moss")

    def emit(text: str = "") -> None:
        output.write(text + "\n")
        output.flush()

    emit(terminal_ui.render_banner(
        colors=colors, brain=brain_name, mode=mode,
        server=server, server_addr=server_addr))
    emit(colors.paint(
        "Modo interativo — converse, use /help para comandos, /sair para sair.",
        "sage"))
    try:
        while True:
            try:
                raw = read_line(prompt)
            except (EOFError, KeyboardInterrupt):
                emit()
                break
            message = (raw or "").strip()
            if not message:
                continue
            command = message.split(maxsplit=1)[0].lower()
            arg = message[len(command):].strip()
            try:
                if command in EXIT_COMMANDS:
                    break
                if command == "/help":
                    emit(terminal_ui.render_slash_help(colors=colors))
                    emit(terminal_ui.render_footer(colors=colors))
                elif command == "/status":
                    emit(_render_status(daemon, colors, server, server_addr))
                elif command in ("/ferramentas", "/tools"):
                    emit(_render_tools(daemon, colors))
                elif command == "/nova":
                    session_id = f"repl-{uuid.uuid4().hex[:8]}"
                    emit(colors.paint(
                        f"Nova sessão iniciada ({session_id}).", "sage"))
                elif command == "/tarefa":
                    if not arg:
                        emit("Uso: /tarefa <descrição da tarefa>")
                        continue
                    with spinner:
                        result = daemon.run_tool_task(
                            arg, mode=mode, approver=approver,
                            max_iterations=max_iterations,
                            tool_timeout_seconds=tool_timeout,
                            session_id=session_id)
                    summary = str(result.get("summary") or "").strip()
                    status = str(result.get("status") or "?")
                    emit(terminal_ui.render_reply(
                        summary or f"Tarefa encerrada com status: {status}.",
                        colors=colors))
                    if status != "done" and summary:
                        emit(colors.paint(f"(status: {status})", "earth"))
                elif command in ("/lembrar", "/memoria", "/shell"):
                    if not arg:
                        emit(f"Uso: {command} <texto>")
                        continue
                    with spinner:
                        reply = daemon.chat(message, session_id=session_id)
                    reply = _handle_pending(
                        daemon, message, session_id, colors, spinner,
                        output, read_line, reply)
                    emit(terminal_ui.render_reply(reply, colors=colors))
                elif message.startswith("/"):
                    emit(f"Comando não reconhecido: {command}. "
                         "Use /help para ver os comandos.")
                else:
                    with spinner:
                        reply = daemon.chat(message, session_id=session_id)
                    reply = _handle_pending(
                        daemon, message, session_id, colors, spinner,
                        output, read_line, reply)
                    emit(terminal_ui.render_reply(reply, colors=colors))
            except QuotaExceeded as exc:
                emit(colors.paint(
                    f"Cota esgotada: {exc} Nenhuma ação foi executada; "
                    "a conversa continua quando a cota renovar.", "warn"))
            except BrainUnavailable as exc:
                emit(colors.paint(
                    f"Cérebro indisponível: {exc} "
                    "Tente de novo em instantes.", "warn"))
            except KeyboardInterrupt:
                emit()
                break
            except Exception as exc:  # REPL não cai por erro de uma mensagem
                emit(colors.paint(
                    f"Não consegui concluir ({type(exc).__name__}): {exc}",
                    "warn"))
    finally:
        save_history()
    emit(colors.paint("Até logo.", "sage"))
    return 0
