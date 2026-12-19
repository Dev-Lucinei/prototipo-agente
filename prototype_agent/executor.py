"""Executor isolado, equivalente simplificado ao hatch-execd.

Somente comandos de uma lista permitida, sem shell, com timeout e
diretório de trabalho restrito à área de trabalho do agente.
"""
from __future__ import annotations

import shlex
import subprocess
from pathlib import Path

from .env_safety import minimal_env

ALLOWED_COMMANDS = {"echo", "date", "pwd", "ls", "whoami"}


class CommandDenied(PermissionError):
    pass


class Executor:
    def __init__(self, workspace: Path, enabled: bool = False, timeout: int = 10) -> None:
        self.workspace = Path(workspace).resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.enabled = enabled
        self.timeout = timeout

    def run(self, command: str) -> dict:
        if not self.enabled:
            raise CommandDenied(
                "execução de comandos desativada; inicie com --allow-shell para habilitar")
        parts = shlex.split(command)
        if not parts:
            raise CommandDenied("comando vazio")
        if parts[0] not in ALLOWED_COMMANDS:
            raise CommandDenied(
                f"comando não permitido: {parts[0]} "
                f"(permitidos: {', '.join(sorted(ALLOWED_COMMANDS))})")
        if any(arg.startswith("/") or ".." in arg.split("/") for arg in parts[1:]):
            raise CommandDenied("caminhos absolutos e '..' não são permitidos")
        completed = subprocess.run(
            parts, cwd=self.workspace, capture_output=True, text=True,
            timeout=self.timeout, check=False, stdin=subprocess.DEVNULL,
            env=minimal_env())
        return {
            "command": command,
            "exit_code": completed.returncode,
            "stdout": completed.stdout.strip(),
            "stderr": completed.stderr.strip(),
        }
