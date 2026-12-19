"""Camada de ferramentas (tool calling) do Kodama.

Núcleo: registro, schemas JSON, validação, despacho e ferramentas.
Somente biblioteca padrão. Todas as ferramentas retornam:
- sucesso: {"ok": True, "data": {...}}
- erro:    {"ok": False, "error_code": str, "message": str, "details": {...}}
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .env_safety import minimal_env


# ---------------------------------------------------------------------------
# Result helpers
# ---------------------------------------------------------------------------

def ok(data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"ok": True, "data": data or {}}


def err(error_code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": error_code,
        "message": message,
        "details": details or {},
    }


class ToolError(Exception):
    def __init__(self, error_code: str, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.details = details or {}

    def to_result(self) -> dict[str, Any]:
        return err(self.error_code, self.message, self.details)


# ---------------------------------------------------------------------------
# Context / config
# ---------------------------------------------------------------------------

DEFAULT_MAX_READ_LINES = 200
DEFAULT_MAX_READ_BYTES = 64_000
DEFAULT_MAX_LIST_ENTRIES = 500
DEFAULT_MAX_SEARCH_MATCHES = 200
DEFAULT_MAX_SEARCH_FILES = 500
DEFAULT_MAX_OUTPUT_BYTES = 64_000
DEFAULT_MAX_FILE_BYTES = 512_000
DEFAULT_COMMAND_TIMEOUT_SECONDS = 30


@dataclass
class ToolContext:
    workspace_root: Path
    max_read_lines: int = DEFAULT_MAX_READ_LINES
    max_read_bytes: int = DEFAULT_MAX_READ_BYTES
    max_list_entries: int = DEFAULT_MAX_LIST_ENTRIES
    max_search_matches: int = DEFAULT_MAX_SEARCH_MATCHES
    max_search_files: int = DEFAULT_MAX_SEARCH_FILES
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    command_timeout_seconds: int = DEFAULT_COMMAND_TIMEOUT_SECONDS
    allow_sensitive: bool = False  # only when explicitly approved by policy layer
    cancel_event: Any = None  # threading.Event opcional

    def __post_init__(self) -> None:
        self.workspace_root = Path(self.workspace_root).expanduser().resolve()


# ---------------------------------------------------------------------------
# Path security
# ---------------------------------------------------------------------------

SENSITIVE_BASENAMES = {
    ".env",
    ".envrc",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".git-credentials",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "credentials",
    "credentials.json",
    "service-account.json",
    "auth.json",
    "terraform.tfstate",
    "terraform.tfstate.backup",
    "kubeconfig",
    "token.txt",
}
SENSITIVE_SUFFIXES = (
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore",
    ".kdbx", ".tfstate", ".tfvars",
)
SENSITIVE_DIR_NAMES = {".ssh", ".aws", ".gnupg", ".kube", ".docker"}


def _is_env_secret_name(name: str) -> bool:
    # .env is sensitive, .env.* also sensitive EXCEPT .env.example (and .env.sample/.env.template)
    if name == ".env":
        return True
    if name.startswith(".env."):
        allowed = {".env.example", ".env.sample", ".env.template"}
        return name not in allowed
    return False


def is_sensitive_path(path: Path, workspace_root: Path, *,
                      for_write: bool = False) -> bool:
    """Detecta caminhos sensíveis por nome/localização.

    Exceção explícita: .env.example/.env.sample/.env.template.
    ``.git`` em qualquer nível é sensível (ilegível sem aprovação classe C);
    escrita em ``.github/workflows/`` (CI) também é classe C.
    Hardlink (st_nlink > 1) é sensível: pode apontar para fora do workspace
    sem nenhum sinal no caminho.
    """
    try:
        rel = path.resolve().relative_to(workspace_root.resolve())
    except Exception:
        # if we can't relativize, use the name only
        rel = path
    parts = rel.parts if isinstance(rel, Path) else Path(rel).parts
    name = path.name.lower()
    if any(part == ".git" for part in parts):
        return True
    if for_write and len(parts) >= 2 and parts[0] == ".github" \
            and parts[1] == "workflows":
        return True
    # sensitive dirs in path
    for part in parts:
        if part.lower() in SENSITIVE_DIR_NAMES:
            return True
    try:
        if path.is_file() and not path.is_symlink() \
                and path.stat().st_nlink > 1:
            return True
    except OSError:
        pass
    # env variants
    if _is_env_secret_name(name) or _is_env_secret_name(path.name):
        # explicit allowlist
        if path.name in {".env.example", ".env.sample", ".env.template"}:
            return False
        return True
    if name in SENSITIVE_BASENAMES:
        return True
    # variantes de env: prod.env, staging.env (exceto exemplos)
    if name.endswith(".env") and not name.endswith(
            (".example.env", ".sample.env", ".template.env")):
        return True
    # private key / cert-with-key patterns
    for suf in SENSITIVE_SUFFIXES:
        if name.endswith(suf):
            return True
    # common credential filenames
    if "credential" in name and not name.endswith(".example"):
        return True
    if "secret" in name and not name.endswith(".example"):
        return True
    if "token" in name and not name.endswith(".example"):
        return True
    if name.startswith("auth") and name.endswith(".json"):
        return True
    return False


def _is_under(root: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(root.resolve())
        return True
    except Exception:
        return False


def resolve_workspace_path(raw: str, ctx: ToolContext, *, for_write: bool = False,
                           allow_sensitive: bool = False) -> Path:
    """Resolve caminho de usuário dentro do workspace com confinamento.

    - rejeita absoluto e traversal
    - bloqueia fuga por symlink
    - para escrita em arquivo novo, valida o pai real
    - bloqueia escrita em .git/
    - bloqueia caminhos sensíveis (salvo allow_sensitive explícito)
    """
    if raw is None or str(raw).strip() == "":
        raise ToolError("invalid_path", "caminho vazio", {"path": raw})
    raw = str(raw)
    # reject absolute paths (including windows-style drive letters just in case)
    p = Path(raw)
    if p.is_absolute():
        raise ToolError("invalid_path", "caminho absoluto não permitido", {"path": raw})
    # reject explicit traversal components
    parts = Path(raw).parts
    if any(part == ".." for part in parts):
        raise ToolError("path_escape", "travessia '..' não permitida", {"path": raw})

    root = ctx.workspace_root.resolve()
    candidate = (root / p)

    # lexical check after normalization (no .. but be safe)
    try:
        norm = candidate.resolve(strict=False)
    except Exception as e:
        raise ToolError("invalid_path", "caminho inválido", {"path": raw, "error": str(e)}) from e
    if not _is_under(root, norm):
        raise ToolError("path_escape", "caminho fora do workspace", {"path": raw})

    # walk existing prefix to detect symlink escapes
    cur = root
    for part in Path(raw).parts:
        cur = cur / part
        try:
            if cur.exists() or cur.is_symlink():
                real = cur.resolve()
                if not _is_under(root, real):
                    raise ToolError("path_escape", "symlink aponta para fora do workspace", {"path": raw})
        except OSError:
            break

    # for new files, validate real parent
    if for_write:
        parent = norm.parent
        try:
            parent_real = parent.resolve()
        except Exception as e:
            raise ToolError("invalid_path", "pai do caminho inválido", {"path": raw, "error": str(e)}) from e
        if not _is_under(root, parent_real):
            raise ToolError("path_escape", "pai real fora do workspace", {"path": raw})
        # also ensure no component up to parent is escaping symlink (already checked above)

    # .git em qualquer nível: escrita só com aprovação classe C
    # (allow_sensitive); sem ela, bloqueio tipado e zero efeito.
    lexical_parts = Path(raw).parts
    if for_write and ".git" in lexical_parts \
            and not (allow_sensitive or ctx.allow_sensitive):
        raise ToolError("git_write_blocked",
                        "escrita em .git/ exige aprovação explícita (classe C)",
                        {"path": raw})

    # sensitive paths (inclui .git leitura, CI escrita, hardlink)
    sensitive = is_sensitive_path(norm, root, for_write=for_write)
    if sensitive and not (allow_sensitive or ctx.allow_sensitive):
        raise ToolError("sensitive_path", "acesso a caminho sensível bloqueado", {"path": raw})

    # Retorna o caminho LÉXICO (não resolvido): symlink age no link
    # aprovado, nunca silenciosamente no alvo. O confinamento já foi
    # validado sobre o caminho real acima.
    return candidate


# ---------------------------------------------------------------------------
# Helpers: gitignore, binary detection, formatting
# ---------------------------------------------------------------------------

def _is_git_repo(root: Path) -> bool:
    return (root / ".git").exists()


def is_gitignored(path: Path, root: Path) -> bool:
    """Retorna True se o caminho é ignorado pelo .gitignore."""
    try:
        rel = path.resolve().relative_to(root.resolve())
    except Exception:
        rel = path
    # never ignore .git itself by gitignore logic here; callers handle .git
    if _is_git_repo(root):
        try:
            # --no-index allows checking files not in index; respects .gitignore
            cp = subprocess.run(
                ["git", "-c", "core.fsmonitor=", "-c", "core.hooksPath=/dev/null",
                 "-C", str(root), "check-ignore", "-q", "--no-index", "--", str(rel)],
                capture_output=True, text=True, check=False,
                stdin=subprocess.DEVNULL, env=minimal_env())
            if cp.returncode == 0:
                return True
            if cp.returncode == 1:
                return False
            # other errors: fall back to manual
        except Exception:
            pass
    # fallback: simple .gitignore parsing (last-match-wins not fully implemented; basic)
    return _simple_gitignore_match(rel, root)


def _simple_gitignore_match(rel: Path, root: Path) -> bool:
    patterns = []
    for name in (".gitignore",):
        p = root / name
        if p.exists():
            try:
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    patterns.append(line)
            except OSError:
                pass
    if not patterns:
        return False
    rel_str = str(rel).replace(os.sep, "/")
    name = rel.name
    ignored = False
    for pat in patterns:
        neg = pat.startswith("!")
        if neg:
            pat = pat[1:]
        if not pat:
            continue
        matched = False
        # directory pattern
        if pat.endswith("/"):
            dirpat = pat.rstrip("/")
            if rel_str == dirpat or rel_str.startswith(dirpat + "/") or any(part == dirpat for part in rel.parts):
                matched = True
        elif "/" in pat:
            matched = fnmatch.fnmatch(rel_str, pat) or fnmatch.fnmatch(rel_str, pat.lstrip("/"))
        else:
            matched = fnmatch.fnmatch(name, pat) or any(fnmatch.fnmatch(part, pat) for part in rel.parts)
        if matched:
            ignored = not neg
    return ignored


def is_probably_binary(path: Path, sniff_bytes: int = 8192) -> bool:
    try:
        with path.open("rb") as fh:
            chunk = fh.read(sniff_bytes)
    except OSError:
        return True
    if not chunk:
        return False
    if b"\x00" in chunk:
        return True
    # high ratio of non-text controls
    text_chars = bytearray({7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100)))
    nontext = sum(1 for b in chunk if b not in text_chars)
    return nontext / max(len(chunk), 1) > 0.30


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve())).replace(os.sep, "/")
    except Exception:
        return str(path)


def _check_symlink_escape(path: Path, root: Path) -> bool:
    try:
        return not _is_under(root, path.resolve())
    except Exception:
        return True


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

@dataclass
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]
    action_class: str  # 'A', 'B', 'C'
    handler: Callable[[ToolContext, dict[str, Any]], dict[str, Any]]
    requires_approval: bool = False  # convenience; policy decides


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def list_specs(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "name": s.name,
                "description": s.description,
                "input_schema": s.schema,
                "action_class": s.action_class,
            }
            for s in self._tools.values()
        ]

    def call(self, name: str, args: dict[str, Any] | None, ctx: ToolContext) -> dict[str, Any]:
        spec = self._tools.get(name)
        if spec is None:
            return err("unknown_tool", f"ferramenta desconhecida: {name}", {"name": name})
        args = args or {}
        if not isinstance(args, dict):
            return err("invalid_args", "argumentos devem ser um objeto JSON", {"name": name})
        val_error = _validate_args(spec.schema, args)
        if val_error:
            return err("invalid_args", val_error, {"name": name})
        try:
            return spec.handler(ctx, args)
        except ToolError as e:
            return e.to_result()
        except Exception as e:  # noqa: BLE001
            return err("tool_error", f"erro interno na ferramenta: {e}", {"name": name})


def _validate_args(schema: dict[str, Any], args: dict[str, Any]) -> str | None:
    """Validação mínima de JSON schema (tipos, required, enum, additionalProperties)."""
    if not isinstance(args, dict):
        return "args must be object"
    props = schema.get("properties", {})
    required = schema.get("required", [])
    for k in required:
        if k not in args:
            return f"campo obrigatório ausente: {k}"
    if schema.get("additionalProperties") is False:
        extra = set(args.keys()) - set(props.keys())
        if extra:
            return f"campos não permitidos: {sorted(extra)}"
    for k, v in args.items():
        if k not in props:
            continue
        spec = props[k]
        expected = spec.get("type")
        if expected and not _type_ok(v, expected):
            return f"campo '{k}' deve ser do tipo {expected}"
        if "enum" in spec and v not in spec["enum"]:
            return f"campo '{k}' deve ser um de {spec['enum']}"
        if expected == "string":
            if "minLength" in spec and len(v) < spec["minLength"]:
                return f"campo '{k}' muito curto"
            if "maxLength" in spec and len(v) > spec["maxLength"]:
                return f"campo '{k}' muito longo"
        if expected == "integer":
            if "minimum" in spec and v < spec["minimum"]:
                return f"campo '{k}' abaixo do mínimo"
            if "maximum" in spec and v > spec["maximum"]:
                return f"campo '{k}' acima do máximo"
        if expected == "array":
            if "items" in spec and isinstance(spec["items"], dict):
                item_type = spec["items"].get("type")
                if item_type:
                    for i, item in enumerate(v):
                        if not _type_ok(item, item_type):
                            return f"item {i} de '{k}' deve ser {item_type}"
    return None


def _type_ok(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    return True


# ---------------------------------------------------------------------------
# Tool handlers (stage 1: read-only + plan/submit)
# ---------------------------------------------------------------------------

def _tool_list_files(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    raw = args.get("path", ".")
    base = resolve_workspace_path(raw, ctx, for_write=False)
    if not base.exists():
        return err("not_found", "caminho não encontrado", {"path": raw})
    if not base.is_dir():
        return err("not_a_directory", "caminho não é diretório", {"path": raw})
    entries = []
    truncated = False
    root = ctx.workspace_root.resolve()
    # walk manually to control symlinks and gitignore
    for dirpath, dirnames, filenames in os.walk(base, topdown=True, followlinks=False):
        dirpath_p = Path(dirpath)
        # filter dirnames in-place
        kept_dirs = []
        for d in sorted(dirnames):
            full = dirpath_p / d
            if d == ".git":
                continue
            if _check_symlink_escape(full, root):
                continue
            if is_gitignored(full, root):
                continue
            if is_sensitive_path(full, root) and not ctx.allow_sensitive:
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            full = dirpath_p / name
            if _check_symlink_escape(full, root):
                continue
            if is_gitignored(full, root):
                continue
            if is_sensitive_path(full, root) and not ctx.allow_sensitive:
                continue
            if is_probably_binary(full):
                continue
            try:
                st = full.lstat()
            except OSError:
                continue
            rel = _rel(full, root)
            entries.append({
                "path": rel,
                "type": "file",
                "size": st.st_size,
            })
            if len(entries) >= ctx.max_list_entries:
                truncated = True
                break
        if truncated:
            break
        # also include dirs? useful but keep simple; include non-ignored dirs
        for d in dirnames:
            full = dirpath_p / d
            rel = _rel(full, root)
            entries.append({"path": rel + "/", "type": "dir", "size": None})
            if len(entries) >= ctx.max_list_entries:
                truncated = True
                break
        if truncated:
            break
    # stable sort
    entries.sort(key=lambda e: e["path"])
    return ok({"entries": entries, "truncated": truncated, "root": _rel(base, root)})


def _tool_read_file(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    raw = args["path"]
    path = resolve_workspace_path(raw, ctx, for_write=False)
    if not path.exists():
        return err("not_found", "arquivo não encontrado", {"path": raw})
    if not path.is_file():
        return err("not_a_file", "caminho não é arquivo regular", {"path": raw})
    if is_probably_binary(path):
        return err("binary_file", "arquivo binário não suportado para leitura", {"path": raw})
    offset = int(args.get("offset", 1))
    limit = int(args.get("limit", ctx.max_read_lines))
    if offset < 1:
        return err("invalid_args", "offset deve ser >= 1", {"offset": offset})
    if limit < 1:
        return err("invalid_args", "limit deve ser >= 1", {"limit": limit})
    limit = min(limit, ctx.max_read_lines)
    # read lines with byte cap
    lines = []
    total_lines = 0
    bytes_used = 0
    truncated = False
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for i, line in enumerate(fh, start=1):
            total_lines = i
            if i < offset:
                continue
            if len(lines) >= limit:
                truncated = True
                # continue counting? no, just mark truncated
                # but we don't know total; cheap to stop
                break
            text = line.rstrip("\n").rstrip("\r")
            numbered = f"{i}: {text}"
            b = len(numbered.encode("utf-8")) + 1
            if bytes_used + b > ctx.max_read_bytes and lines:
                truncated = True
                break
            # if single line exceeds cap, truncate the line content
            if b > ctx.max_read_bytes and not lines:
                max_chars = max(0, ctx.max_read_bytes - len(f"{i}: ") - 20)
                text = text[:max_chars] + " [TRUNCATED]"
                numbered = f"{i}: {text}"
                lines.append(numbered)
                truncated = True
                bytes_used += len(numbered.encode("utf-8"))
                break
            lines.append(numbered)
            bytes_used += b
    # detect if there were more lines after our window
    if not truncated:
        # check if file had more lines beyond offset+len(lines)-1
        try:
            # quick check: if we read until end, total_lines known; compare
            end_line = offset + len(lines) - 1
            # if we stopped because of EOF, not truncated; if we stopped due to limit we set truncated
            # Re-open to see if there are more lines after end_line when we broke by limit/bytes
            pass
        except Exception:
            pass
    else:
        # If we broke by limit but didn't count rest, mark truncated (already true)
        pass
    # Better truncation detection: if we collected limit lines, there may be more
    # (we set truncated when limit reached)
    content = "\n".join(lines)
    return ok({
        "path": _rel(path, ctx.workspace_root),
        "content": content,
        "start_line": offset,
        "lines_returned": len(lines),
        "truncated": truncated,
    })


def _run_search_rg(pattern: str, base: Path, root: Path, max_matches: int) -> list[dict[str, Any]] | None:
    rg = shutil.which("rg")
    if not rg:
        return None
    cmd = [
        rg, "--no-heading", "--line-number", "--color", "never",
        "--max-count", str(max_matches),
        "--fixed-strings",
        "-g", "!.git",
        "--", pattern, str(base),
    ]
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30,
                                stdin=subprocess.DEVNULL, env=minimal_env())
    except Exception:
        return None
    # rg exit 0 = matches, 1 = no matches, others = error
    if cp.returncode not in (0, 1):
        return None
    matches = []
    for line in cp.stdout.splitlines():
        # format: file:line:text
        m = re.match(r"^(.*?):(\d+):(.*)$", line)
        if not m:
            continue
        path = Path(m.group(1))
        if _check_symlink_escape(path, root):
            continue
        # respect gitignore already handled by rg, but also our sensitive/binary rules
        try:
            if not _is_under(root, path.resolve()):
                continue
        except Exception:
            continue
        if is_probably_binary(path):
            continue
        rel = _rel(path, root)
        # skip .git
        if rel.startswith(".git/") or rel == ".git":
            continue
        matches.append({"path": rel, "line": int(m.group(2)), "text": m.group(3)[:500]})
        if len(matches) >= max_matches:
            break
    return matches


def _run_search_fallback(pattern: str, base: Path, root: Path, max_matches: int, max_files: int) -> list[dict[str, Any]]:
    matches = []
    files_seen = 0
    for dirpath, dirnames, filenames in os.walk(base, topdown=True, followlinks=False):
        dirpath_p = Path(dirpath)
        kept = []
        for d in sorted(dirnames):
            full = dirpath_p / d
            if d == ".git" or _check_symlink_escape(full, root) or is_gitignored(full, root):
                continue
            kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            full = dirpath_p / name
            if _check_symlink_escape(full, root) or is_gitignored(full, root):
                continue
            if is_probably_binary(full):
                continue
            files_seen += 1
            if files_seen > max_files:
                return matches
            try:
                with full.open("r", encoding="utf-8", errors="replace") as fh:
                    for i, line in enumerate(fh, start=1):
                        if pattern in line:
                            matches.append({"path": _rel(full, root), "line": i, "text": line.rstrip("\n")[:500]})
                            if len(matches) >= max_matches:
                                return matches
            except OSError:
                continue
    return matches


def _tool_search_text(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    pattern = args["pattern"]
    raw_path = args.get("path", ".")
    base = resolve_workspace_path(raw_path, ctx, for_write=False)
    if not base.exists():
        return err("not_found", "caminho não encontrado", {"path": raw_path})
    max_matches = min(int(args.get("max_results", ctx.max_search_matches)), ctx.max_search_matches)
    root = ctx.workspace_root.resolve()
    matches = _run_search_rg(pattern, base, root, max_matches)
    engine = "rg"
    if matches is None:
        matches = _run_search_fallback(pattern, base, root, max_matches, ctx.max_search_files)
        engine = "python"
    # filter sensitive paths and gitignored from results (defense-in-depth)
    filtered = []
    for m in matches:
        p = root / m["path"]
        if is_gitignored(p, root):
            continue
        if is_sensitive_path(p, root) and not ctx.allow_sensitive:
            continue
        filtered.append(m)
    truncated = len(filtered) >= max_matches
    return ok({"matches": filtered, "truncated": truncated, "engine": engine})


def _tool_find_files(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    pattern = args["pattern"]
    raw_path = args.get("path", ".")
    base = resolve_workspace_path(raw_path, ctx, for_write=False)
    if not base.exists():
        return err("not_found", "caminho não encontrado", {"path": raw_path})
    root = ctx.workspace_root.resolve()
    found = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(base, topdown=True, followlinks=False):
        dirpath_p = Path(dirpath)
        kept = []
        for d in sorted(dirnames):
            full = dirpath_p / d
            if d == ".git" or _check_symlink_escape(full, root) or is_gitignored(full, root):
                continue
            if is_sensitive_path(full, root) and not ctx.allow_sensitive:
                continue
            kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            full = dirpath_p / name
            rel = _rel(full, root)
            if _check_symlink_escape(full, root) or is_gitignored(full, root):
                continue
            if is_sensitive_path(full, root) and not ctx.allow_sensitive:
                continue
            if is_probably_binary(full):
                continue
            # match against basename and relpath
            if fnmatch.fnmatch(name, pattern) or fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(rel, f"**/{pattern}"):
                found.append(rel)
                if len(found) >= ctx.max_list_entries:
                    truncated = True
                    break
        if truncated:
            break
    found.sort()
    return ok({"files": found, "truncated": truncated})


def _redact_sensitive_diff(text: str, root: Path) -> str:
    "Remove seções de diff de arquivos sensíveis."
    if not text:
        return text
    lines = text.splitlines(keepends=True)
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("diff --git "):
            # extract paths
            m = re.match(r"^diff --git a/(.+) b/(.+)$", line.rstrip("\n"))
            sensitive = False
            if m:
                for p in (m.group(1), m.group(2)):
                    if is_sensitive_path((root / p), root):
                        sensitive = True
                        break
            if sensitive:
                # skip until next diff header
                out.append("diff --git [REDACTED SENSITIVE]\n")
                i += 1
                while i < len(lines) and not lines[i].startswith("diff --git "):
                    i += 1
                continue
        out.append(line)
        i += 1
    return "".join(out)


def _git_cmd(ctx: ToolContext, args: list[str], timeout: int = 30) -> dict[str, Any]:
    root = ctx.workspace_root.resolve()
    if not (root / ".git").exists():
        # maybe inside a git repo but .git is above? check
        probe = subprocess.run(["git", "-c", "core.fsmonitor=", "-C", str(root),
                                "rev-parse", "--is-inside-work-tree"],
                               capture_output=True, text=True, check=False,
                               stdin=subprocess.DEVNULL, env=minimal_env())
        if probe.returncode != 0:
            return err("not_a_git_repo", "workspace não é um repositório git", {"cwd": str(root)})
    cmd = [
        "git",
        "-c", "core.hooksPath=/dev/null",
        "-c", "core.fsmonitor=",
        "-c", "core.pager=cat",
        "-c", "diff.external=",
        "-c", "diff.noprefix=false",
        "-C", str(root),
        *args,
    ]
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout,
                            stdin=subprocess.DEVNULL,
                            env=minimal_env())
    except subprocess.TimeoutExpired:
        return err("timeout", "git command timeout", {"args": args})
    except Exception as e:
        return err("git_error", f"falha ao executar git: {e}", {"args": args})
    out = cp.stdout or ""
    err_out = cp.stderr or ""
    combined = out
    if err_out.strip():
        combined = (out + ("\n" if out and not out.endswith("\n") else "") + err_out)
    # redacta diffs de arquivos sensíveis
    combined = _redact_sensitive_diff(combined, root)
    truncated = False
    maxb = ctx.max_output_bytes
    if len(combined.encode("utf-8")) > maxb:
        combined = combined.encode("utf-8")[:maxb].decode("utf-8", errors="replace") + "\n[TRUNCATED]"
        truncated = True
    return ok({
        "stdout": combined,
        "exit_code": cp.returncode,
        "truncated": truncated,
    })


def _tool_git_status(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    return _git_cmd(ctx, ["status", "--short", "--branch"])


def _tool_git_diff(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    cmd = ["diff", "--no-ext-diff", "--no-textconv"]
    if args.get("staged"):
        cmd.append("--staged")
    if args.get("path"):
        # validate path is inside workspace
        raw = args["path"]
        resolve_workspace_path(raw, ctx, for_write=False)
        cmd.extend(["--", raw])
    return _git_cmd(ctx, cmd)


def _tool_update_plan(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    steps = args.get("steps", [])
    status = args.get("status", "in_progress")
    # validate steps
    if not isinstance(steps, list) or not all(isinstance(s, str) for s in steps):
        return err("invalid_args", "steps deve ser lista de strings")
    return ok({"steps": steps, "status": status, "updated": True})


def _tool_submit_result(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    status = args.get("status", "done")
    summary = args.get("summary", "")
    if status not in ("done", "blocked", "partial"):
        return err("invalid_args", "status inválido", {"status": status})
    return ok({"status": status, "summary": summary, "submitted": True})


# ---------------------------------------------------------------------------
# Registry builder
# ---------------------------------------------------------------------------

def build_default_registry() -> ToolRegistry:
    reg = ToolRegistry()

    reg.register(ToolSpec(
        name="list_files",
        description="Lista arquivos/diretórios no workspace (respeita .gitignore, ignora binários, não segue symlinks para fora).",
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Caminho relativo ao workspace", "default": "."},
            },
            "additionalProperties": False,
        },
        action_class="A",
        handler=_tool_list_files,
    ))

    reg.register(ToolSpec(
        name="read_file",
        description="Lê arquivo de texto com linhas numeradas e paginação.",
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "offset": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1},
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        action_class="A",
        handler=_tool_read_file,
    ))

    reg.register(ToolSpec(
        name="search_text",
        description="Busca texto no workspace (rg se disponível, fallback Python). Respeita .gitignore e ignora binários.",
        schema={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "minLength": 1},
                "path": {"type": "string"},
                "max_results": {"type": "integer", "minimum": 1},
            },
            "required": ["pattern"],
            "additionalProperties": False,
        },
        action_class="A",
        handler=_tool_search_text,
    ))

    reg.register(ToolSpec(
        name="find_files",
        description="Encontra arquivos por padrão glob no workspace.",
        schema={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "minLength": 1},
                "path": {"type": "string"},
            },
            "required": ["pattern"],
            "additionalProperties": False,
        },
        action_class="A",
        handler=_tool_find_files,
    ))

    reg.register(ToolSpec(
        name="git_status",
        description="Mostra status git do workspace (sem hooks).",
        schema={"type": "object", "properties": {}, "additionalProperties": False},
        action_class="A",
        handler=_tool_git_status,
    ))

    reg.register(ToolSpec(
        name="git_diff",
        description="Mostra diff git (sem hooks, sem diff externo/textconv).",
        schema={
            "type": "object",
            "properties": {
                "staged": {"type": "boolean"},
                "path": {"type": "string"},
            },
            "additionalProperties": False,
        },
        action_class="A",
        handler=_tool_git_diff,
    ))

    reg.register(ToolSpec(
        name="update_plan",
        description="Atualiza o plano de execução atual.",
        schema={
            "type": "object",
            "properties": {
                "steps": {"type": "array", "items": {"type": "string"}},
                "status": {"type": "string"},
            },
            "required": ["steps"],
            "additionalProperties": False,
        },
        action_class="A",
        handler=_tool_update_plan,
    ))

    reg.register(ToolSpec(
        name="submit_result",
        description="Encerra a tarefa com resultado final estruturado (apenas uma vez).",
        schema={
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["done", "blocked", "partial"]},
                "summary": {"type": "string"},
            },
            "required": ["status", "summary"],
            "additionalProperties": False,
        },
        action_class="A",
        handler=_tool_submit_result,
    ))

    # Stage 2: escrita/patch (B) e delete/move (C)
    reg.register(ToolSpec(
        name="write_file",
        description="Escreve arquivo de texto de forma atômica (cria/overwrite).",
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        action_class="B",
        handler=_tool_write_file,
    ))

    reg.register(ToolSpec(
        name="edit_file",
        description="Substitui ocorrência única exata em arquivo de texto (atômico).",
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
            },
            "required": ["path", "old_string", "new_string"],
            "additionalProperties": False,
        },
        action_class="B",
        handler=_tool_edit_file,
    ))

    reg.register(ToolSpec(
        name="apply_patch",
        description="Aplica unified diff validando tudo antes; atômico com rollback.",
        schema={
            "type": "object",
            "properties": {
                "patch": {"type": "string", "minLength": 1},
            },
            "required": ["patch"],
            "additionalProperties": False,
        },
        action_class="B",
        handler=_tool_apply_patch,
    ))

    reg.register(ToolSpec(
        name="delete_file",
        description="Remove arquivo (classe C, requer aprovação).",
        schema={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
        action_class="C",
        handler=_tool_delete_file,
    ))

    reg.register(ToolSpec(
        name="move_file",
        description="Move/renomeia arquivo (classe C, requer aprovação).",
        schema={
            "type": "object",
            "properties": {
                "src": {"type": "string"},
                "dst": {"type": "string"},
            },
            "required": ["src", "dst"],
            "additionalProperties": False,
        },
        action_class="C",
        handler=_tool_move_file,
    ))

    # Stage 3: execução
    reg.register(ToolSpec(
        name="run_command",
        description="Executa comando sem shell (argv), classe C (sempre requer aprovação explícita: argv livre equivale a shell, ex. python3 -c/sh -c), cwd validado, stdin fechado, saída limitada, timeout com kill de process group, env mínimo allowlist. Sem sandbox do SO: comando aprovado pode acessar rede/caminhos externos.",
        schema={
            "type": "object",
            "properties": {
                "argv": {"type": "array", "items": {"type": "string"}},
                "cwd": {"type": "string"},
            },
            "required": ["argv"],
            "additionalProperties": False,
        },
        action_class="C",
        handler=_tool_run_command,
    ))

    reg.register(ToolSpec(
        name="run_shell",
        description="Executa comando via shell (classe C, sempre requer aprovação explícita). Sem sandbox do SO.",
        schema={
            "type": "object",
            "properties": {
                "command": {"type": "string", "minLength": 1},
                "cwd": {"type": "string"},
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        action_class="C",
        handler=_tool_run_shell,
    ))

    return reg


# ---------------------------------------------------------------------------
# Stage 2: write / edit / patch / delete / move
# ---------------------------------------------------------------------------

def _atomic_write(path: Path, content: str, *, make_dirs: bool = True) -> None:
    if make_dirs:
        path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".tmp-{os.getpid()}-{os.urandom(4).hex()}"
    try:
        with tmp.open("w", encoding="utf-8", newline="") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise


def _tool_write_file(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    raw = args["path"]
    content = args["content"]
    path = resolve_workspace_path(raw, ctx, for_write=True)
    # don't overwrite a symlink (resolve_workspace_path already checked escape, but be safe)
    if path.exists() and path.is_symlink():
        real = path.resolve()
        if not _is_under(ctx.workspace_root.resolve(), real):
            return err("path_escape", "symlink aponta para fora do workspace", {"path": raw})
        # also refuse to write through symlink even inside? safer to refuse symlink targets
        return err("symlink_target", "não é permitido escrever através de symlink", {"path": raw})
    if path.exists() and path.is_dir():
        return err("is_directory", "caminho é um diretório", {"path": raw})
    # binary content guard (text tool)
    if "\x00" in content:
        return err("binary_content", "conteúdo binário não suportado", {"path": raw})
    _atomic_write(path, content)
    return ok({"path": _rel(path, ctx.workspace_root), "bytes_written": len(content.encode("utf-8"))})


def _tool_edit_file(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    raw = args["path"]
    old = args["old_string"]
    new = args["new_string"]
    if old == new:
        return err("invalid_args", "old_string e new_string devem ser diferentes")
    path = resolve_workspace_path(raw, ctx, for_write=True)
    if not path.exists():
        return err("not_found", "arquivo não encontrado", {"path": raw})
    if not path.is_file():
        return err("not_a_file", "caminho não é arquivo regular", {"path": raw})
    if path.is_symlink():
        return err("symlink_target", "não é permitido editar através de symlink", {"path": raw})
    if is_probably_binary(path):
        return err("binary_file", "arquivo binário não suportado", {"path": raw})
    original = path.read_text(encoding="utf-8", errors="replace")
    count = original.count(old)
    if count == 0:
        return err("not_found_match", "old_string não encontrada", {"path": raw})
    if count > 1:
        return err("ambiguous_match", f"old_string encontrada {count} vezes; deve ser única", {"path": raw, "count": count})
    updated = original.replace(old, new, 1)
    _atomic_write(path, updated)
    return ok({"path": _rel(path, ctx.workspace_root), "replacements": 1})


@dataclass
class _Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[str]  # includes prefix ' ', '-', '+'


@dataclass
class _PatchFile:
    old_path: str | None
    new_path: str | None
    hunks: list[_Hunk] = field(default_factory=list)
    raw_headers: list[str] = field(default_factory=list)


def _parse_unified_patch(patch: str) -> list[_PatchFile]:
    lines = patch.splitlines()
    i = 0
    files: list[_PatchFile] = []
    # reject binary/mode change markers globally
    for line in lines:
        if line.startswith("GIT binary patch") or line.startswith("Binary files "):
            raise ToolError("invalid_patch", "patch binário não suportado")
        if line.startswith("old mode ") or line.startswith("new mode "):
            raise ToolError("invalid_patch", "mudança de modo não suportada")
        if line.startswith("similarity index ") or line.startswith("dissimilarity index "):
            # rename/copy metadata - allowed to parse but path checks will apply; mode changes already blocked
            pass
        if line.startswith("rename from ") or line.startswith("rename to ") or line.startswith("copy from ") or line.startswith("copy to "):
            pass
    while i < len(lines):
        line = lines[i]
        if line.startswith("--- "):
            old_path = line[4:].strip()
            i += 1
            if i >= len(lines) or not lines[i].startswith("+++ "):
                raise ToolError("invalid_patch", "patch inválido: esperado '+++' após '---'")
            new_path = lines[i][4:].strip()
            i += 1
            pf = _PatchFile(old_path=old_path, new_path=new_path)
            # parse hunks
            while i < len(lines):
                if lines[i].startswith("--- "):
                    break
                if lines[i].startswith("diff --git "):
                    break
                if lines[i].startswith("@@ "):
                    m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[i])
                    if not m:
                        raise ToolError("invalid_patch", f"hunk header inválido: {lines[i]}")
                    old_start = int(m.group(1))
                    old_count = int(m.group(2) if m.group(2) is not None else "1")
                    new_start = int(m.group(3))
                    new_count = int(m.group(4) if m.group(4) is not None else "1")
                    i += 1
                    hunk_lines = []
                    while i < len(lines):
                        hl = lines[i]
                        if hl.startswith("@@ ") or hl.startswith("--- ") or hl.startswith("diff --git "):
                            break
                        if hl.startswith("\\ No newline at end of file"):
                            hunk_lines.append(hl)
                            i += 1
                            break
                        if hl.startswith(("+", "-", " ")):
                            hunk_lines.append(hl)
                            i += 1
                            continue
                        if hl == "":
                            # could be an empty context line in some diffs; treat as context if plausible
                            # but standard unified diff uses ' ' for empty context
                            # treat as end of hunk/file
                            break
                        # unknown line inside hunk
                        break
                    pf.hunks.append(_Hunk(old_start, old_count, new_start, new_count, hunk_lines))
                    continue
                # skip other headers between files
                if line.startswith("diff --git "):
                    break
                i += 1
            if not pf.hunks:
                raise ToolError("invalid_patch", "patch inválido: arquivo sem hunks")
            files.append(pf)
            continue
        elif line.startswith("diff --git "):
            # consume headers until --- or next diff
            i += 1
            while i < len(lines) and not lines[i].startswith("--- ") and not lines[i].startswith("diff --git "):
                # detect binary/mode in this block
                hl = lines[i]
                if hl.startswith("GIT binary patch") or hl.startswith("Binary files "):
                    raise ToolError("invalid_patch", "patch binário não suportado")
                if hl.startswith("old mode ") or hl.startswith("new mode "):
                    raise ToolError("invalid_patch", "mudança de modo não suportada")
                i += 1
            continue
        else:
            i += 1
    if not files:
        raise ToolError("invalid_patch", "nenhum arquivo encontrado no patch")
    return files


def _norm_patch_path(p: str) -> str | None:
    p = p.strip()
    if p == "/dev/null":
        return None
    # strip a/ b/ prefixes
    if p.startswith("a/") or p.startswith("b/"):
        p = p[2:]
    return p


def _apply_hunks(original: str, hunks: list[_Hunk]) -> str:
    # work on lines without losing final newline info
    orig_lines = original.splitlines(keepends=True)
    # normalize to no-trailing-newline representation for matching
    def strip_nl(s: str) -> str:
        if s.endswith("\r\n"):
            return s[:-2]
        if s.endswith("\n") or s.endswith("\r"):
            return s[:-1]
        return s

    # build a mutable list of line contents (without nl)
    cur = [strip_nl(l) for l in orig_lines]
    had_final_nl = original.endswith("\n") or original.endswith("\r\n")
    final_nl = had_final_nl
    offset = 0
    for hunk in hunks:
        idx = hunk.old_start - 1 + offset
        old_lines = []
        new_lines = []
        # track whether this hunk affects the final line and no-newline markers
        old_side_no_nl = False
        new_side_no_nl = False
        last_old_seen = False
        last_new_seen = False
        # first pass: collect
        parsed = []
        for hl in hunk.lines:
            if hl.startswith("\\ No newline at end of file"):
                parsed.append(("marker", hl))
                continue
            prefix = hl[:1]
            content = hl[1:]
            parsed.append((prefix, content))
        # compute old/new lists and marker meaning
        for j, (kind, content) in enumerate(parsed):
            if kind == "marker":
                # marker refers to previous line
                # find previous non-marker
                prev = None
                for k in range(j - 1, -1, -1):
                    if parsed[k][0] != "marker":
                        prev = parsed[k][0]
                        break
                if prev in ("-", " "):
                    old_side_no_nl = True
                if prev in ("+", " "):
                    new_side_no_nl = True
                continue
            if kind == " ":
                old_lines.append(content)
                new_lines.append(content)
            elif kind == "-":
                old_lines.append(content)
            elif kind == "+":
                new_lines.append(content)

        # verify
        actual = cur[idx:idx + len(old_lines)]
        if actual != old_lines:
            raise ToolError("patch_mismatch", "hunk não confere com o arquivo alvo", {
                "expected_at": hunk.old_start,
                "expected": old_lines[:5],
                "actual": actual[:5],
            })
        # determine if this hunk touches EOF
        touches_eof = (hunk.old_start - 1 + len(old_lines) == len(cur))
        cur[idx:idx + len(old_lines)] = new_lines
        offset += len(new_lines) - len(old_lines)
        if touches_eof:
            # if new side ended with no-newline marker, no final nl
            # if old side had no-newline marker but new side doesn't, add nl
            if new_side_no_nl:
                final_nl = False
            elif old_side_no_nl and not new_side_no_nl:
                final_nl = True
            # otherwise preserve existing final_nl

    if not cur:
        return ""
    result = "\n".join(cur)
    if final_nl:
        result = result + "\n"
    return result


def _tool_apply_patch(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    patch_text = args["patch"]
    if not isinstance(patch_text, str) or not patch_text.strip():
        return err("invalid_patch", "patch vazio")
    files = _parse_unified_patch(patch_text)
    root = ctx.workspace_root.resolve()

    # validate and compute new contents before applying anything
    planned: list[tuple[Path, str, str]] = []  # (path, original, new)
    seen_paths: set[str] = set()
    for pf in files:
        old_p = _norm_patch_path(pf.old_path) if pf.old_path else None
        new_p = _norm_patch_path(pf.new_path) if pf.new_path else None
        # determine target path
        target_raw = new_p or old_p
        if not target_raw:
            return err("invalid_patch", "patch sem caminho de arquivo alvo")
        if old_p and new_p and old_p != new_p:
            # rename/move not supported in this minimal tool
            return err("invalid_patch", "renomeação/mudança de caminho não suportada por apply_patch; use move_file", {"from": old_p, "to": new_p})
        # reject absolute/traversal via resolver
        target = resolve_workspace_path(target_raw, ctx, for_write=True)
        rel = _rel(target, root)
        if rel in seen_paths:
            return err("invalid_patch", "arquivo duplicado no patch", {"path": rel})
        seen_paths.add(rel)
        # reject symlink target
        if target.exists() and target.is_symlink():
            return err("symlink_target", "não é permitido aplicar patch em symlink", {"path": target_raw})
        # reject binary
        if target.exists() and is_probably_binary(target):
            return err("binary_file", "patch em arquivo binário não suportado", {"path": target_raw})
        # creation / deletion
        is_create = old_p is None
        is_delete = new_p is None
        if is_create or is_delete:
            return err("invalid_patch", "criação/deleção por patch não suportada; use write_file/delete_file", {"path": target_raw})
        if not target.exists():
            return err("not_found", "arquivo alvo do patch não existe", {"path": target_raw})
        original = target.read_text(encoding="utf-8", errors="replace")
        new_content = _apply_hunks(original, pf.hunks)
        if "\x00" in new_content:
            return err("binary_content", "resultado do patch seria binário", {"path": target_raw})
        planned.append((target, original, new_content))

    # apply atomically with rollback
    applied: list[tuple[Path, str]] = []
    try:
        for path, original, new_content in planned:
            _atomic_write(path, new_content)
            applied.append((path, original))
    except Exception as e:
        # rollback
        for path, original in reversed(applied):
            try:
                _atomic_write(path, original)
            except Exception:
                pass
        return err("patch_apply_failed", f"falha ao aplicar patch: {e}")

    return ok({
        "files_changed": [_rel(p, root) for p, _, _ in planned],
        "hunks_applied": sum(len(pf.hunks) for pf in files),
    })


def _tool_delete_file(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    raw = args["path"]
    path = resolve_workspace_path(raw, ctx, for_write=True)
    if not path.exists():
        return err("not_found", "arquivo não encontrado", {"path": raw})
    if path.is_dir():
        return err("is_directory", "remoção de diretório não suportada; informe arquivo", {"path": raw})
    if path.is_symlink():
        # removing a symlink itself is a file operation; allow only if link is inside workspace
        # resolve_workspace_path already blocked escape; but we should not follow it
        pass
    path.unlink()
    return ok({"path": _rel(path, ctx.workspace_root), "deleted": True})


def _tool_move_file(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    src_raw = args["src"]
    dst_raw = args["dst"]
    src = resolve_workspace_path(src_raw, ctx, for_write=True)
    dst = resolve_workspace_path(dst_raw, ctx, for_write=True)
    if not src.exists():
        return err("not_found", "origem não encontrada", {"path": src_raw})
    if src.is_dir():
        return err("is_directory", "mover diretório não suportado nesta ferramenta", {"path": src_raw})
    if dst.exists() and dst.is_dir():
        return err("is_directory", "destino é um diretório existente", {"path": dst_raw})
    if src.is_symlink() or (dst.exists() and dst.is_symlink()):
        return err("symlink_target", "não é permitido mover symlink", {"src": src_raw, "dst": dst_raw})
    dst.parent.mkdir(parents=True, exist_ok=True)
    # atomic within same fs
    os.replace(src, dst)
    return ok({
        "src": _rel(src, ctx.workspace_root),
        "dst": _rel(dst, ctx.workspace_root),
        "moved": True,
    })


# ---------------------------------------------------------------------------
# Stage 3: execution
# ---------------------------------------------------------------------------

def _sanitize_env(extra_allow: set[str] | None = None) -> dict[str, str]:
    """Env mínimo allowlist (ver env_safety). Nomes extras explícitos só
    passam se não parecerem segredo."""
    env = minimal_env()
    for key in (extra_allow or set()):
        if key in os.environ and not any(
                pat in key.upper() for pat in
                ("SECRET", "TOKEN", "PASSWORD", "PRIVATE", "CREDENTIAL",
                 "API_KEY", "AUTH")):
            env[key] = os.environ[key]
    return env


def _read_limited_output(proc: subprocess.Popen, max_bytes: int, timeout: int, cancel_event=None) -> tuple[str, str, bool, bool, bool, bool]:
    """Read stdout/stderr with byte cap during execution.

    Returns (out, err, truncated, timed_out, cancelled, limit_exceeded).
    Ao exceder o limite, para de ler imediatamente; o chamador mata o grupo.
    """
    import selectors
    sel = selectors.DefaultSelector()
    assert proc.stdout is not None
    assert proc.stderr is not None
    # make non-blocking
    os.set_blocking(proc.stdout.fileno(), False)
    os.set_blocking(proc.stderr.fileno(), False)
    sel.register(proc.stdout, selectors.EVENT_READ, "stdout")
    sel.register(proc.stderr, selectors.EVENT_READ, "stderr")
    out_parts: list[bytes] = []
    err_parts: list[bytes] = []
    total = 0
    truncated = False
    limit_exceeded = False
    deadline = time.monotonic() + timeout
    timed_out = False
    cancelled = False
    while sel.get_map():
        if cancel_event is not None and getattr(cancel_event, 'is_set', lambda: False)():
            cancelled = True
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        events = sel.select(timeout=min(0.2, remaining))
        if not events:
            if proc.poll() is not None and not events:
                # one more non-blocking drain
                for key in list(sel.get_map().values()):
                    try:
                        chunk = os.read(key.fileobj.fileno(), 65536)
                    except Exception:
                        chunk = b""
                    if chunk:
                        if total < max_bytes:
                            take = chunk[: max_bytes - total]
                            if key.data == "stdout":
                                out_parts.append(take)
                            else:
                                err_parts.append(take)
                            total += len(take)
                            if len(take) < len(chunk):
                                truncated = True
                                limit_exceeded = True
                                break
                        else:
                            truncated = True
                            limit_exceeded = True
                            break
                if limit_exceeded:
                    break
                break
            continue
        for key, _ in events:
            try:
                chunk = os.read(key.fileobj.fileno(), 65536)
            except BlockingIOError:
                continue
            except Exception:
                chunk = b""
            if not chunk:
                try:
                    sel.unregister(key.fileobj)
                except Exception:
                    pass
                continue
            if total < max_bytes:
                take = chunk[: max_bytes - total]
                if key.data == "stdout":
                    out_parts.append(take)
                else:
                    err_parts.append(take)
                total += len(take)
                if len(take) < len(chunk):
                    truncated = True
                    limit_exceeded = True
                    break
            else:
                truncated = True
                limit_exceeded = True
                break
        if limit_exceeded:
            break
        if proc.poll() is not None and not sel.get_map():
            break
    # final drain (only when process ended/limit not exceeded)
    if not limit_exceeded:
        for stream, parts, name in ((proc.stdout, out_parts, "stdout"), (proc.stderr, err_parts, "stderr")):
            try:
                while True:
                    chunk = os.read(stream.fileno(), 65536)
                    if not chunk:
                        break
                    if total < max_bytes:
                        take = chunk[: max_bytes - total]
                        parts.append(take)
                        total += len(take)
                        if len(take) < len(chunk):
                            truncated = True
                            limit_exceeded = True
                            break
                    else:
                        truncated = True
                        limit_exceeded = True
                        break
            except Exception:
                pass
    try:
        sel.close()
    except Exception:
        pass
    return (
        b"".join(out_parts).decode("utf-8", errors="replace"),
        b"".join(err_parts).decode("utf-8", errors="replace"),
        truncated,
        timed_out,
        cancelled,
        limit_exceeded,
    )


def _kill_process_group(proc: subprocess.Popen) -> None:
    """Mata o grupo inteiro (líder + filhos/netos), incondicional.

    SIGTERM no grupo, espera curta e SIGKILL se restar alguém — inclusive
    neto em background após o líder sair normalmente.
    """
    import signal as _signal
    pgid = proc.pid  # start_new_session: pgid == pid do líder
    try:
        os.killpg(pgid, _signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except Exception:
            pass
    leader_exited = True
    try:
        proc.wait(timeout=2)
    except Exception:
        leader_exited = False
    if not leader_exited:
        try:
            os.killpg(pgid, _signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.wait(timeout=2)
        except Exception:
            pass
    # resta alguém no grupo?
    for _ in range(10):
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError, OSError):
            return
        time.sleep(0.05)
    try:
        os.killpg(pgid, _signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=2)
    except Exception:
        pass


def _run_exec(argv: list[str], cwd: Path, ctx: ToolContext, *, shell: bool = False,
              command_str: str | None = None) -> dict[str, Any]:
    root = ctx.workspace_root.resolve()
    # validate cwd
    try:
        cwd_real = cwd.resolve()
    except Exception as e:
        return err("invalid_path", "cwd inválido", {"error": str(e)})
    if not _is_under(root, cwd_real):
        return err("path_escape", "cwd fora do workspace", {"cwd": str(cwd)})
    if not cwd_real.exists() or not cwd_real.is_dir():
        return err("not_found", "cwd não existe", {"cwd": str(cwd)})

    env = _sanitize_env()
    timeout = max(1, int(ctx.command_timeout_seconds))
    try:
        if shell:
            proc = subprocess.Popen(
                command_str or "",
                cwd=str(cwd_real),
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
                text=False,
            )
        else:
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd_real),
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
                text=False,
            )
    except FileNotFoundError as e:
        return err("command_not_found", f"comando não encontrado: {e}", {"argv": argv})
    except Exception as e:
        return err("exec_error", f"falha ao executar: {e}", {"argv": argv})

    try:
        out, err_out, truncated, timed_out, cancelled, limit_exceeded = _read_limited_output(proc, ctx.max_output_bytes, timeout, cancel_event=getattr(ctx, 'cancel_event', None))
        if cancelled:
            _kill_process_group(proc)
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
            return err("cancelled", "comando cancelado", {
                "argv": argv if not shell else None,
                "command": command_str if shell else None,
                "stdout": out,
                "stderr": err_out,
                "truncated": truncated,
            })
        if limit_exceeded:
            _kill_process_group(proc)
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
            return err("output_limit_exceeded", f"saída excedeu o limite de {ctx.max_output_bytes} bytes; processo encerrado", {
                "argv": argv if not shell else None,
                "command": command_str if shell else None,
                "stdout": out,
                "stderr": err_out,
                "truncated": True,
                "max_output_bytes": ctx.max_output_bytes,
                "output_limit_exceeded": True,
            })
        if timed_out:
            _kill_process_group(proc)
            try:
                proc.wait(timeout=1)
            except Exception:
                pass
            return err("timeout", f"comando excedeu timeout de {timeout}s", {
                "argv": argv if not shell else None,
                "command": command_str if shell else None,
                "stdout": out,
                "stderr": err_out,
                "truncated": truncated,
                "timeout_seconds": timeout,
            })

        try:
            exit_code = proc.wait(timeout=1)
        except Exception:
            _kill_process_group(proc)
            try:
                exit_code = proc.wait(timeout=2)
            except Exception:
                exit_code = -1

        return ok({
            "exit_code": exit_code,
            "stdout": out,
            "stderr": err_out,
            "truncated": truncated,
            "timed_out": False,
        })
    finally:
        _kill_process_group(proc)
        for s in (proc.stdout, proc.stderr):
            try:
                if s:
                    s.close()
            except Exception:
                pass


def _normalize_cwd(raw: str) -> str:
    """Normaliza cwd relativo à raiz do workspace.

    Modelos às vezes passam "workspace" ou "workspace/..." achando que o
    workspace é um subdiretório; como a raiz já É o workspace, normalizamos
    para "." / subcaminho equivalente. Não altera caminhos absolutos nem
    outros nomes.
    """
    if raw in ("", "."):
        return "."
    s = raw.replace("\\", "/")
    if s == "workspace":
        return "."
    if s.startswith("workspace/"):
        rest = s[len("workspace/"):]
        return rest if rest else "."
    return raw


def _tool_run_command(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    argv = args.get("argv")
    if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
        return err("invalid_args", "argv deve ser lista de strings não vazia")
    cwd_raw = _normalize_cwd(str(args.get("cwd", ".")))
    cwd = resolve_workspace_path(cwd_raw, ctx, for_write=False)
    return _run_exec(argv, cwd, ctx, shell=False)


def _tool_run_shell(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return err("invalid_args", "command deve ser string não vazia")
    cwd_raw = _normalize_cwd(str(args.get("cwd", ".")))
    cwd = resolve_workspace_path(cwd_raw, ctx, for_write=False)
    # run_shell exists but is class C + always requires approval at policy layer.
    # We still execute when called (policy enforces gating).
    return _run_exec([], cwd, ctx, shell=True, command_str=command)
