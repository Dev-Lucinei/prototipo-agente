"""Camada de ferramentas (tool calling) do Tamakoshi.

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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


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
    allow_sensitive: bool = False  # only when explicitly approved by policy layer

    def __post_init__(self) -> None:
        self.workspace_root = Path(self.workspace_root).expanduser().resolve()


# ---------------------------------------------------------------------------
# Path security
# ---------------------------------------------------------------------------

SENSITIVE_BASENAMES = {
    ".env",
    ".npmrc",
    ".pypirc",
    ".netrc",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "credentials",
    "credentials.json",
    "service-account.json",
}
SENSITIVE_SUFFIXES = (
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore",
    ".kdbx",
)
SENSITIVE_DIR_NAMES = {".ssh", ".aws", ".gnupg"}


def _is_env_secret_name(name: str) -> bool:
    # .env is sensitive, .env.* also sensitive EXCEPT .env.example (and .env.sample/.env.template)
    if name == ".env":
        return True
    if name.startswith(".env."):
        allowed = {".env.example", ".env.sample", ".env.template"}
        return name not in allowed
    return False


def is_sensitive_path(path: Path, workspace_root: Path) -> bool:
    """Detecta caminhos sensíveis por nome/localização.

    Exceção explícita: .env.example/.env.sample/.env.template.
    """
    try:
        rel = path.resolve().relative_to(workspace_root.resolve())
    except Exception:
        # if we can't relativize, use the name only
        rel = path
    parts = rel.parts if isinstance(rel, Path) else Path(rel).parts
    name = path.name.lower()
    # sensitive dirs in path
    for part in parts:
        if part.lower() in SENSITIVE_DIR_NAMES:
            return True
    # env variants
    if _is_env_secret_name(name) or _is_env_secret_name(path.name):
        # explicit allowlist
        if path.name in {".env.example", ".env.sample", ".env.template"}:
            return False
        return True
    if name in SENSITIVE_BASENAMES:
        return True
    # private key / cert-with-key patterns
    for suf in SENSITIVE_SUFFIXES:
        if name.endswith(suf):
            return True
    # common credential filenames
    if "credential" in name and not name.endswith(".example"):
        return True
    if name.startswith("secret") and not name.endswith(".example"):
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

    # block .git writes
    if for_write:
        try:
            rel = norm.resolve(strict=False).relative_to(root)
        except Exception:
            rel = Path(raw)
        rel_parts = rel.parts
        if rel_parts and rel_parts[0] == ".git":
            raise ToolError("git_write_blocked", "escrita em .git/ não permitida", {"path": raw})

    # sensitive paths
    sensitive = is_sensitive_path(norm, root)
    if sensitive and not (allow_sensitive or ctx.allow_sensitive):
        raise ToolError("sensitive_path", "acesso a caminho sensível bloqueado", {"path": raw})

    return norm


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
                ["git", "-C", str(root), "check-ignore", "-q", "--no-index", "--", str(rel)],
                capture_output=True, text=True, check=False,
            )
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
            rel = _rel(full, root)
            if d == ".git":
                continue
            if _check_symlink_escape(full, root):
                continue
            if is_gitignored(full, root):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            full = dirpath_p / name
            if _check_symlink_escape(full, root):
                continue
            if is_gitignored(full, root):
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
        cp = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30)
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
            kept.append(d)
        dirnames[:] = kept
        for name in sorted(filenames):
            full = dirpath_p / name
            rel = _rel(full, root)
            if _check_symlink_escape(full, root) or is_gitignored(full, root):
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


def _git_cmd(ctx: ToolContext, args: list[str], timeout: int = 30) -> dict[str, Any]:
    root = ctx.workspace_root.resolve()
    if not (root / ".git").exists():
        # maybe inside a git repo but .git is above? check
        probe = subprocess.run(["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
                               capture_output=True, text=True, check=False)
        if probe.returncode != 0:
            return err("not_a_git_repo", "workspace não é um repositório git", {"cwd": str(root)})
    cmd = [
        "git",
        "-c", "core.hooksPath=/dev/null",
        "-c", "core.pager=cat",
        "-c", "diff.external=",
        "-c", "diff.noprefix=false",
        "-C", str(root),
        *args,
    ]
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout,
                            env={**os.environ, "GIT_PAGER": "cat", "PAGER": "cat"})
    except subprocess.TimeoutExpired:
        return err("timeout", "git command timeout", {"args": args})
    except Exception as e:
        return err("git_error", f"falha ao executar git: {e}", {"args": args})
    out = cp.stdout or ""
    err_out = cp.stderr or ""
    combined = out
    if err_out.strip():
        combined = (out + ("\n" if out and not out.endswith("\n") else "") + err_out)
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

    return reg
