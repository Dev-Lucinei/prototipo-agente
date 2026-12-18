#!/usr/bin/env python3
"""Lint local sem dependências externas (stdlib only).

- compila todos os .py (sintaxe/AST);
- valida `bash -n` no instalador;
- recusa segredos óbvios versionados (chaves privadas, tokens reais);
- garante que .env não está rastreado pelo git (quando houver git).
"""
from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9]{24,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{24,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
]


def iter_files(pattern: str):
    for path in sorted(ROOT.rglob(pattern)):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.is_file():
            yield path


def main() -> int:
    errors: list[str] = []
    py_files = list(iter_files("*.py"))
    for path in py_files:
        try:
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(path))
        except (SyntaxError, UnicodeDecodeError) as exc:
            errors.append(f"{path.relative_to(ROOT)}: {exc}")

    installer = ROOT / "scripts" / "install.sh"
    if installer.exists():
        proc = subprocess.run(["bash", "-n", str(installer)], capture_output=True, text=True)
        if proc.returncode != 0:
            errors.append(f"scripts/install.sh: {proc.stderr.strip()}")

    for path in list(iter_files("*")):
        if path.suffix in {".png", ".jpg", ".gz", ".zip"} or path.name in {".gitignore"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if path.name == "lint.py":
            continue
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                errors.append(f"{path.relative_to(ROOT)}: possível segredo (padrão {pat.pattern})")
        if path.name == ".env":
            errors.append(".env encontrado na árvore; não versione segredos")

    if errors:
        for err in errors:
            print(f"LINT FAIL: {err}", file=sys.stderr)
        return 1
    print(f"Lint OK: {len(py_files)} arquivos Python, instalador shell e segredos verificados.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
