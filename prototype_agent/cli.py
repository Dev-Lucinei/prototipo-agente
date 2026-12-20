"""CLI do protótipo. Cérebro padrão: OpenCode."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from typing import Any, TextIO

from . import terminal_ui
from .core import init_home
from .daemon import AgentDaemon, SecurityError, background, serve
from .model import (BrainQuotaExhausted, BrainTimeout,
                    BrainUnavailable, MockBrain, OpenCodeBrain, doctor)
from .quotas import QuotaExceeded
from .repl import run_repl
from .tenants import TenantConfigError, TenantManager, sha256_text

DEFAULT_HOME = Path(__file__).resolve().parent.parent / "home"


class _KodamaHelpFormatter(argparse.RawDescriptionHelpFormatter):
    def add_usage(self, usage, actions, groups, prefix=None):
        if prefix is None:
            prefix = "uso: "
        return super().add_usage(usage, actions, groups, prefix)


class _KodamaParser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: erro: {message}\n")


def _stream_is_tty(stream: TextIO | None) -> bool:
    try:
        return bool(stream is not None and stream.isatty())
    except Exception:
        return False


def _configure_parser(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser._positionals.title = "argumentos"
    parser._optionals.title = "opções"
    return parser


def _subparser(sub, name: str, help_text: str,
               aliases: list[str] | None = None) -> argparse.ArgumentParser:
    parser = sub.add_parser(
        name,
        aliases=aliases or [],
        help=help_text,
        description=help_text,
        add_help=False,
        formatter_class=_KodamaHelpFormatter,
    )
    _configure_parser(parser)
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    # Aceita --no-color também depois do subcomando sem sobrescrever o global.
    parser.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS,
                        help=argparse.SUPPRESS)
    return parser


def build_parser(default_home: str) -> argparse.ArgumentParser:
    parser = _KodamaParser(
        prog="kodama",
        description=(
            "Kodama — agente pessoal com cérebro OpenCode e experiência Kodama Forest."
        ),
        epilog=(
            "Exemplos:\n"
            "  kodama                      (terminal interativo: abre o modo interativo)\n"
            "  kodama repl                 (modo interativo explícito)\n"
            "  kodama --home ~/kodama --brain mock chat \"olá\"\n"
            "  kodama --brain mock tool-task \"WRITE_FILE path=a.txt content=ok\"\n"
            "  kodama status\n"
            "  kodama doctor\n"
            "Comandos de barra no chat: /help, /status, /lembrar, /memoria, /shell"
        ),
        add_help=False,
        formatter_class=_KodamaHelpFormatter,
    )
    _configure_parser(parser)
    parser.add_argument("-h", "--help", action="help", help="mostra esta ajuda e sai")
    parser.add_argument("--no-color", action="store_true",
                        help="desativa cores ANSI (também respeita NO_COLOR e TERM=dumb)")
    parser.add_argument("--home", default=default_home, help="casa do agente")
    parser.add_argument("--brain", choices=["opencode", "mock"], default="opencode",
                        help="opencode é o cérebro normal; mock é só para testes")
    parser.add_argument("--allow-shell", action="store_true",
                        help="habilita /shell com lista de comandos permitidos")
    parser.add_argument("--tool-mode",
                        choices=["read-only", "approve-writes", "approve-exec", "full-access",
                                 "read_only", "approve_writes", "approve_exec", "full_access"],
                        default="approve-writes",
                        help="modo de permissão das ferramentas (padrão: approve-writes)")

    sub = parser.add_subparsers(dest="command", required=False, title="comandos",
                                metavar="<comando>")
    init_parser = _subparser(
        sub, "init", "cria a casa do agente (e copia template opcional)")
    init_parser.add_argument("--template", default=None,
                             help="diretório de template (IDENTITY.md, AGENTS.md etc.)")
    serve_parser = _subparser(sub, "serve", "sobe chat web + API local")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.add_argument("--tenants-file", default=None,
                              help="JSON de tenants (padrão: env KODAMA_TENANTS_FILE)")
    serve_parser.add_argument("--template-home", default=None,
                              help="template para semear casas de tenant")
    serve_parser.add_argument("--allow-non-loopback", action="store_true",
                              help="permite bind fora de loopback (exige auth por tenant)")
    bg_parser = _subparser(sub, "background",
                           "roda heartbeat periódico (container daemon)")
    bg_parser.add_argument("--interval", type=int, default=60)
    repl_parser = _subparser(
        sub, "repl", "modo interativo (conversa contínua no terminal)",
        aliases=["interactive"])
    repl_parser.add_argument("--session", default="default")
    repl_parser.add_argument("--max-iterations", type=int, default=8)
    repl_parser.add_argument("--tool-timeout", type=int, default=30)
    chat_parser = _subparser(sub, "chat",
                             "envia uma mensagem e imprime a resposta")
    chat_parser.add_argument("message")
    chat_parser.add_argument("--session", default="default")
    task_parser = _subparser(sub, "tool-task", "executa tarefa pelo tool loop")
    task_parser.add_argument("message")
    task_parser.add_argument("--max-iterations", type=int, default=8)
    task_parser.add_argument("--tool-timeout", type=int, default=30)
    _subparser(sub, "status", "mostra estado do agente")
    _subparser(sub, "doctor", "diagnostica o cérebro OpenCode")
    _subparser(sub, "hash-key",
               "lê uma API key do stdin e imprime o sha256 (api_key_sha256)")
    tenants_parser = _subparser(sub, "tenants",
                                "lista tenants configurados (sem segredos)")
    tenants_parser.add_argument("--tenants-file", default=None)
    cleanup = _subparser(sub, "cleanup",
                         "planeja/limpa sessões antigas (dry-run por padrão)")
    cleanup.add_argument("--max-age-days", type=int, default=None,
                         help="remove sessões mais antigas que N dias")
    cleanup.add_argument("--max-count", type=int, default=None,
                         help="mantém no máximo N sessões mais recentes")
    cleanup.add_argument("--apply", action="store_true",
                         help="aplica a limpeza (sem isso, apenas simula)")
    cleanup.add_argument("--session", default="default",
                         help="id de sessão ativa a proteger (padrão: default)")
    return parser


def _cmd_hash_key() -> int:
    if sys.stdin.isatty():
        key = getpass.getpass("API key (não será ecoada): ")
    else:
        key = sys.stdin.readline().rstrip("\r\n")
    if not key:
        print("erro: chave vazia", file=sys.stderr)
        return 2
    print(sha256_text(key))
    return 0


def _server_state() -> tuple[str, str]:
    host, port = terminal_ui.server_endpoint()
    online = terminal_ui.probe_server(host, port)
    return ("online" if online else "offline"), f"{host}:{port}"


def _make_interactive_approver(colors: terminal_ui.Colors,
                               spinner: terminal_ui.Spinner | None = None):
    """Aprovador interativo ligado ao approver real do ToolLoop (A/B/C intactos)."""
    from .repl import AlwaysGranular
    always = AlwaysGranular()
    counter = {"n": 0}

    def approver(req: dict[str, Any]) -> dict[str, Any]:
        tool = str(req.get("tool") or req.get("action") or "desconhecida")
        counter["n"] += 1
        approval_id = f"cli-{counter['n']:04d}"
        if always.allows(req):
            return {"approved": True, "approval_id": f"{approval_id}-always"}
        if spinner is not None:
            spinner.pause()
        try:
            choice = terminal_ui.ask_approval(req, colors=colors, output=sys.stdout)
        finally:
            if spinner is not None:
                spinner.resume()
        if choice == "s":
            always.remember(req)  # granular; classe C nunca memoriza
            return {"approved": True, "approval_id": f"{approval_id}-always"}
        if choice == "a":
            return {"approved": True, "approval_id": approval_id}
        return {"approved": False, "approval_id": approval_id,
                "reason": "rejeitado pelo usuário no CLI"}

    return approver


def _handle_pending_chat(daemon, args, colors: terminal_ui.Colors,
                         spinner: terminal_ui.Spinner, initial_reply: str) -> str:
    """Fluxo interativo de aprovação para chat: aprova/rejeita via daemon real."""
    reply = initial_reply
    processed: set[str] = set()
    from .repl import AlwaysGranular
    always = AlwaysGranular()
    for _ in range(6):
        pending_fn = getattr(daemon, "pending_approvals", None)
        if not callable(pending_fn):
            break
        try:
            pending = [p for p in pending_fn()
                       if p.get("approval_id") not in processed]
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
            choice = terminal_ui.ask_approval(item, colors=colors, output=sys.stdout)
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
        try:
            with spinner:
                reply = daemon.chat(args.message, session_id=args.session,
                                    approved_id=approval_id)
        except TypeError:
            with spinner:
                reply = daemon.chat(args.message, session_id=args.session)
    return reply


def main(argv: list[str] | None = None) -> int:
    default_home = os.environ.get("KODAMA_HOME", str(DEFAULT_HOME))
    parser = build_parser(default_home)
    args = parser.parse_args(argv)
    # Nomes documentados usam hífen; internamente o enum usa underscore.
    args.tool_mode = args.tool_mode.replace("-", "_")

    if args.command == "interactive":
        args.command = "repl"
    stdin_tty = _stream_is_tty(sys.stdin)
    stdout_tty = _stream_is_tty(sys.stdout)
    if args.command is None:
        if stdin_tty and stdout_tty:
            # `kodama` sem argumentos num terminal abre o modo interativo.
            args.command = "repl"
            args.session = "default"
            args.max_iterations = 8
            args.tool_timeout = 30
        else:
            parser.print_help()
            return 0
    if args.command == "repl" and not (stdin_tty and stdout_tty):
        print("erro: o modo interativo requer um terminal (TTY) em "
              "stdin e stdout; use `kodama chat \"mensagem\"` em scripts.",
              file=sys.stderr)
        return 2

    interactive = stdout_tty
    colors = terminal_ui.Colors.detect(
        sys.stdout, no_color=bool(getattr(args, "no_color", False)))
    spinner_enabled = interactive and _stream_is_tty(sys.stderr)
    spinner = terminal_ui.Spinner(sys.stderr, enabled=spinner_enabled, colors=colors)

    home = Path(args.home)
    if args.command == "hash-key":
        return _cmd_hash_key()
    if args.command == "init":
        print(json.dumps(init_home(home, template=args.template),
                         ensure_ascii=False, indent=2))
        return 0

    env_template = os.environ.get("KODAMA_TEMPLATE_HOME")
    if args.command == "tenants":
        tenants_file = args.tenants_file or os.environ.get("KODAMA_TENANTS_FILE")
        if not tenants_file:
            print("erro: defina --tenants-file ou KODAMA_TENANTS_FILE", file=sys.stderr)
            return 2
        try:
            tm = TenantManager.from_file(home, tenants_file, environ=os.environ)
        except TenantConfigError as exc:
            print(f"erro de configuração: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({"tenants": tm.describe_tenants()}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "serve":
        tenants_file = args.tenants_file or os.environ.get("KODAMA_TENANTS_FILE")
        if tenants_file:
            template_home = args.template_home or env_template
            brain_factory = (lambda cfg, root: MockBrain()) if args.brain == "mock" else None
            try:
                tm = TenantManager.from_file(home, tenants_file, brain_factory=brain_factory,
                                             template_home=template_home, environ=os.environ)
            except TenantConfigError as exc:
                print(f"erro de configuração: {exc}", file=sys.stderr)
                return 2
            allow = args.allow_non_loopback or os.environ.get("KODAMA_ALLOW_NON_LOOPBACK") == "1"
            try:
                serve(daemon=None, host=args.host, port=args.port, tenant_manager=tm,
                      allow_non_loopback=allow)
            except SecurityError as exc:
                print(f"erro de segurança: {exc}", file=sys.stderr)
                return 2
            return 0

    brain = MockBrain() if args.brain == "mock" else OpenCodeBrain(home)
    if env_template and args.command == "background":
        init_home(home, template=env_template)
    daemon = AgentDaemon(home, brain=brain, allow_shell=args.allow_shell, tool_mode=args.tool_mode)

    if args.command == "repl":
        server_state, server_addr = _server_state()
        brain_name = getattr(getattr(daemon, "brain", None), "name", args.brain)
        return run_repl(
            daemon, colors=colors, spinner=spinner,
            session_id=args.session, mode=args.tool_mode,
            brain_name=brain_name, server=server_state,
            server_addr=server_addr,
            max_iterations=args.max_iterations,
            tool_timeout=args.tool_timeout)
    elif args.command == "serve":
        try:
            serve(daemon, host=args.host, port=args.port)
        except SecurityError as exc:
            print(f"erro de segurança: {exc}", file=sys.stderr)
            return 2
    elif args.command == "background":
        background(daemon, interval=args.interval)
    elif args.command == "chat":
        if args.message.strip() == "/help":
            print(terminal_ui.render_slash_help(colors=colors))
            if interactive:
                print(terminal_ui.render_footer(colors=colors))
            return 0
        if interactive:
            server_state, server_addr = _server_state()
            brain_name = getattr(getattr(daemon, "brain", None), "name", args.brain)
            print(terminal_ui.render_banner(
                colors=colors, brain=brain_name, mode=args.tool_mode,
                server=server_state, server_addr=server_addr))
        try:
            with spinner:
                reply = daemon.chat(args.message, session_id=args.session)
            if interactive:
                reply = _handle_pending_chat(daemon, args, colors, spinner, reply)
            print(terminal_ui.render_reply(reply, colors=colors)
                  if interactive else reply)
        except QuotaExceeded as exc:
            print(f"erro de cota: {exc}", file=sys.stderr)
            return 2
        except BrainUnavailable as exc:
            print(f"cérebro indisponível: {exc}", file=sys.stderr)
            return 2
        if interactive:
            print(terminal_ui.render_footer(colors=colors))
    elif args.command == "status":
        status = daemon.status()
        if interactive:
            server_state, server_addr = _server_state()
            usage = None
            usage_store = getattr(daemon, "usage", None)
            if usage_store is not None and callable(getattr(usage_store, "report", None)):
                try:
                    usage = usage_store.report()
                except Exception:
                    usage = None
            quotas = getattr(daemon, "quotas", None)
            print(terminal_ui.render_status(
                status, colors=colors, server=server_state,
                server_addr=server_addr, usage=usage, quotas=quotas))
        else:
            print(json.dumps(status, ensure_ascii=False, indent=2))
    elif args.command == "doctor":
        print(json.dumps(doctor(), ensure_ascii=False, indent=2))
    elif args.command == "cleanup":
        report = daemon.cleanup_sessions(
            max_age_days=args.max_age_days,
            max_count=args.max_count,
            active_session_ids={args.session} if args.session else set(),
            apply=args.apply,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.command == "tool-task":
        if args.message.strip() == "/help":
            print(terminal_ui.render_slash_help(colors=colors))
            if interactive:
                print(terminal_ui.render_footer(colors=colors))
            return 0
        if interactive:
            server_state, server_addr = _server_state()
            brain_name = getattr(getattr(daemon, "brain", None), "name", args.brain)
            print(terminal_ui.render_banner(
                colors=colors, brain=brain_name, mode=args.tool_mode,
                server=server_state, server_addr=server_addr))
        approver = _make_interactive_approver(colors, spinner) if interactive else None
        kwargs: dict[str, Any] = {
            "mode": args.tool_mode,
            "max_iterations": args.max_iterations,
            "tool_timeout_seconds": args.tool_timeout,
        }
        if approver is not None:
            kwargs["approver"] = approver
        try:
            with spinner:
                result = daemon.run_tool_task(args.message, **kwargs)
        except BrainQuotaExhausted as exc:
            print(json.dumps({
                "status": "blocked", "reason": "brain_quota_exhausted",
                "owner": "brain", "submitted": False, "iterations": 0,
                "summary": f"bloqueado (brain_quota_exhausted); {exc}",
                "output": {"error_code": "brain_quota_exhausted"},
            }, ensure_ascii=False, indent=2))
            return 2
        except BrainTimeout as exc:
            print(json.dumps({
                "status": "blocked", "reason": "brain_timeout",
                "owner": "brain", "submitted": False, "iterations": 0,
                "summary": f"bloqueado (brain_timeout); {exc}",
                "output": {"error_code": "brain_timeout"},
            }, ensure_ascii=False, indent=2))
            return 2
        except BrainUnavailable as exc:
            print(json.dumps({
                "status": "blocked", "reason": "brain_unavailable",
                "owner": "brain", "submitted": False, "iterations": 0,
                "summary": f"bloqueado (brain_unavailable); {exc}",
                "output": {"error_code": "brain_unavailable"},
            }, ensure_ascii=False, indent=2))
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if interactive:
            print(terminal_ui.render_footer(colors=colors))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
