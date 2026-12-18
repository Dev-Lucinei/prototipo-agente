"""CLI do protótipo. Cérebro padrão: OpenCode."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from pathlib import Path

from .core import init_home
from .daemon import AgentDaemon, SecurityError, background, serve
from .model import MockBrain, OpenCodeBrain, doctor
from .quotas import QuotaExceeded
from .tenants import TenantConfigError, TenantManager, sha256_text

DEFAULT_HOME = Path(__file__).resolve().parent.parent / "home"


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


def main(argv: list[str] | None = None) -> int:
    default_home = os.environ.get("TAMAKOSHI_HOME", str(DEFAULT_HOME))
    parser = argparse.ArgumentParser(description="Protótipo de agente pessoal (cérebro: OpenCode)")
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
    sub = parser.add_subparsers(dest="command", required=True)
    init_parser = sub.add_parser("init", help="cria a casa do agente (e copia template opcional)")
    init_parser.add_argument("--template", default=None,
                             help="diretório de template (IDENTITY.md, AGENTS.md etc.)")
    serve_parser = sub.add_parser("serve", help="sobe chat web + API local")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)
    serve_parser.add_argument("--tenants-file", default=None,
                              help="JSON de tenants (padrão: env TAMAKOSHI_TENANTS_FILE)")
    serve_parser.add_argument("--template-home", default=None,
                              help="template para semear casas de tenant")
    serve_parser.add_argument("--allow-non-loopback", action="store_true",
                              help="permite bind fora de loopback (exige auth por tenant)")
    bg_parser = sub.add_parser("background", help="roda heartbeat periódico (container daemon)")
    bg_parser.add_argument("--interval", type=int, default=60)
    chat_parser = sub.add_parser("chat", help="envia uma mensagem e imprime a resposta")
    chat_parser.add_argument("message")
    chat_parser.add_argument("--session", default="default")
    task_parser = sub.add_parser("tool-task", help="executa tarefa pelo tool loop")
    task_parser.add_argument("message")
    task_parser.add_argument("--max-iterations", type=int, default=8)
    task_parser.add_argument("--tool-timeout", type=int, default=30)
    sub.add_parser("status", help="mostra estado do agente")
    sub.add_parser("doctor", help="diagnostica o cérebro OpenCode")
    sub.add_parser("hash-key", help="lê uma API key do stdin e imprime o sha256 (api_key_sha256)")
    tenants_parser = sub.add_parser("tenants", help="lista tenants configurados (sem segredos)")
    tenants_parser.add_argument("--tenants-file", default=None)
    cleanup = sub.add_parser("cleanup", help="planeja/limpa sessões antigas (dry-run por padrão)")
    cleanup.add_argument("--max-age-days", type=int, default=None,
                         help="remove sessões mais antigas que N dias")
    cleanup.add_argument("--max-count", type=int, default=None,
                         help="mantém no máximo N sessões mais recentes")
    cleanup.add_argument("--apply", action="store_true",
                         help="aplica a limpeza (sem isso, apenas simula)")
    cleanup.add_argument("--session", default="default",
                         help="id de sessão ativa a proteger (padrão: default)")
    args = parser.parse_args(argv)
    # Nomes documentados usam hífen; internamente o enum usa underscore.
    args.tool_mode = args.tool_mode.replace("-", "_")

    home = Path(args.home)
    if args.command == "hash-key":
        return _cmd_hash_key()
    if args.command == "init":
        print(json.dumps(init_home(home, template=args.template),
                         ensure_ascii=False, indent=2))
        return 0

    env_template = os.environ.get("TAMAKOSHI_TEMPLATE_HOME")
    if args.command == "tenants":
        tenants_file = args.tenants_file or os.environ.get("TAMAKOSHI_TENANTS_FILE")
        if not tenants_file:
            print("erro: defina --tenants-file ou TAMAKOSHI_TENANTS_FILE", file=sys.stderr)
            return 2
        try:
            tm = TenantManager.from_file(home, tenants_file, environ=os.environ)
        except TenantConfigError as exc:
            print(f"erro de configuração: {exc}", file=sys.stderr)
            return 2
        print(json.dumps({"tenants": tm.describe_tenants()}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "serve":
        tenants_file = args.tenants_file or os.environ.get("TAMAKOSHI_TENANTS_FILE")
        if tenants_file:
            template_home = args.template_home or env_template
            brain_factory = (lambda cfg, root: MockBrain()) if args.brain == "mock" else None
            try:
                tm = TenantManager.from_file(home, tenants_file, brain_factory=brain_factory,
                                             template_home=template_home, environ=os.environ)
            except TenantConfigError as exc:
                print(f"erro de configuração: {exc}", file=sys.stderr)
                return 2
            allow = args.allow_non_loopback or os.environ.get("TAMAKOSHI_ALLOW_NON_LOOPBACK") == "1"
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

    if args.command == "serve":
        try:
            serve(daemon, host=args.host, port=args.port)
        except SecurityError as exc:
            print(f"erro de segurança: {exc}", file=sys.stderr)
            return 2
    elif args.command == "background":
        background(daemon, interval=args.interval)
    elif args.command == "chat":
        try:
            print(daemon.chat(args.message, session_id=args.session))
        except QuotaExceeded as exc:
            print(f"erro de cota: {exc}", file=sys.stderr)
            return 2
    elif args.command == "status":
        print(json.dumps(daemon.status(), ensure_ascii=False, indent=2))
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
        result = daemon.run_tool_task(
            args.message,
            mode=args.tool_mode,
            max_iterations=args.max_iterations,
            tool_timeout_seconds=args.tool_timeout,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
