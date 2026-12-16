"""CLI do protótipo. Cérebro padrão: OpenCode."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .daemon import AgentDaemon, serve
from .model import MockBrain, OpenCodeBrain, doctor

DEFAULT_HOME = Path(__file__).resolve().parent.parent / "home"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Protótipo de agente pessoal (cérebro: OpenCode)")
    parser.add_argument("--home", default=str(DEFAULT_HOME), help="casa do agente")
    parser.add_argument("--brain", choices=["opencode", "mock"], default="opencode",
                        help="opencode é o cérebro normal; mock é só para testes")
    parser.add_argument("--allow-shell", action="store_true",
                        help="habilita /shell com lista de comandos permitidos")
    sub = parser.add_subparsers(dest="command", required=True)
    serve_parser = sub.add_parser("serve", help="sobe chat web + API local")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)
    chat_parser = sub.add_parser("chat", help="envia uma mensagem e imprime a resposta")
    chat_parser.add_argument("message")
    chat_parser.add_argument("--session", default="default")
    sub.add_parser("status", help="mostra estado do agente")
    sub.add_parser("doctor", help="diagnostica o cérebro OpenCode")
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

    home = Path(args.home)
    brain = MockBrain() if args.brain == "mock" else OpenCodeBrain(home)
    daemon = AgentDaemon(home, brain=brain, allow_shell=args.allow_shell)

    if args.command == "serve":
        serve(daemon, host=args.host, port=args.port)
    elif args.command == "chat":
        print(daemon.chat(args.message, session_id=args.session))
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
