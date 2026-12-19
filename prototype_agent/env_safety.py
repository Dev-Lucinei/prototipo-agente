"""Ambiente mínimo (allowlist) para subprocessos.

Nenhum subprocesso herda o ambiente inteiro do servidor: segredos de
outros tenants, GIT_DIR/GIT_WORK_TREE e variáveis desconhecidas ficam
fora. Só passa o que está na allowlist abaixo, mais overrides explícitos
do próprio tenant (BYOK).
"""
from __future__ import annotations

import os

_BASE_KEEP = {
    "PATH", "HOME", "USER", "LOGNAME", "LANG", "TERM", "TMPDIR", "TMP",
    "TEMP", "SHELL", "VIRTUAL_ENV", "PYTHONIOENCODING", "PYTHONUTF8",
    "NO_COLOR", "COLORTERM", "CI",
    # toolchains comuns para build/teste aprovados
    "CARGO_HOME", "RUSTUP_HOME", "GOPATH", "GOROOT", "JAVA_HOME",
    "NODE_PATH",
}
_BASE_PREFIXES = ("LC_", "XDG_")

# Configuração não-secreta do OpenCode que o cérebro pode receber.
# Chaves de provedor NÃO entram: vêm só via env_overrides do tenant.
_OPENCODE_KEEP = {
    "OPENCODE_BIN", "OPENCODE_MODEL", "OPENCODE_MODELS", "OPENCODE_AGENT",
    "OPENCODE_SERVER_URL", "OPENCODE_ATTACH_URL", "OPENCODE_STANDALONE",
    "OPENCODE_AUTO", "OPENCODE_DEADLINE",
}


def minimal_env(extra: dict[str, str] | None = None, *,
                brain: bool = False) -> dict[str, str]:
    """Ambiente allowlist a partir de os.environ + overrides explícitos."""
    env: dict[str, str] = {}
    keep = _BASE_KEEP | (_OPENCODE_KEEP if brain else set())
    for key, value in os.environ.items():
        if key in keep or key.startswith(_BASE_PREFIXES):
            env[key] = value
    env.setdefault("PATH", os.environ.get("PATH", ""))
    env.setdefault("HOME", os.environ.get("HOME", ""))
    env.setdefault("LANG", "C.UTF-8")
    env["PAGER"] = "cat"
    env["GIT_PAGER"] = "cat"
    # git: sem config do sistema/usuário hostil, sem prompts.
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_TERMINAL_PROMPT"] = "0"
    for key, value in (extra or {}).items():
        env[str(key)] = str(value)
    return env
