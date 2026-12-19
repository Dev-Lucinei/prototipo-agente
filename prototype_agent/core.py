"""Contexto, memória e sessões do protótipo.

A precedência é explícita desde o início — uma das fragilidades encontradas
na investigação do agente de referência:

1. AGENTS.md      protocolos operacionais
2. IDENTITY.md    nome do agente
3. SOUL.md        persona e tom
4. USER.md        usuário e timezone
5. MEMORY.md      memória longa curada
6. síntese de alinhamento e snapshots, quando existirem
"""
from __future__ import annotations

import json
import re
import shutil
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def validate_session_id(session_id) -> str:
    """Valida session_id antes de virar caminho em disco.

    Erro tipado em português, sem vazar caminho. Rejeita travessia,
    separadores, espaços e ids longos demais.
    """
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
        raise ValueError(
            "session_id inválido: use 1-64 caracteres [A-Za-z0-9_-], "
            "começando por letra ou número")
    return session_id


CONTEXT_FILES = [
    ("AGENTS.md", "Protocolos operacionais"),
    ("IDENTITY.md", "Identidade"),
    ("SOUL.md", "Persona"),
    ("USER.md", "Usuário"),
    ("MEMORY.md", "Memória longa"),
    ("dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md", "Síntese de alinhamento (derivada)"),
]


def init_home(root: str | Path, template: str | Path | None = None) -> dict:
    """Cria a estrutura da casa do agente e, opcionalmente, copia um template.

    Nunca sobrescreve arquivos existentes. O template é usado para semear
    identidade/memória iniciais (sem state/agents/workspace do template).
    """
    home = AgentHome(Path(root))
    copied: list[str] = []
    if template is not None:
        tpl = Path(template).expanduser().resolve()
        if tpl.exists() and tpl != home.root:
            for name in ("AGENTS.md", "IDENTITY.md", "SOUL.md", "USER.md",
                         "MEMORY.md"):
                src = tpl / name
                dst = home.root / name
                if src.is_file() and not dst.exists():
                    shutil.copyfile(src, dst)
                    copied.append(name)
            src_cfg = tpl / "config" / "schedules.json"
            dst_cfg = home.root / "config" / "schedules.json"
            if src_cfg.is_file() and not dst_cfg.exists():
                shutil.copyfile(src_cfg, dst_cfg)
                copied.append("config/schedules.json")
    return {"ok": True, "home": str(home.root), "copied": copied}


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class AgentHome:
    root: Path

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser().resolve()
        for sub in ("memory/people", "memory/groups", "memory/topics",
                    "config", "workspace", "agents", "state"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    def read(self, relative: str) -> str:
        path = self.root / relative
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def identity_name(self) -> str:
        match = re.search(r"\*\*Nome:\*\*\s*(.+)", self.read("IDENTITY.md"))
        return match.group(1).strip() if match else "Agente"

    def load_context(self) -> str:
        parts = []
        for relative, title in CONTEXT_FILES:
            text = self.read(relative).strip()
            if text:
                parts.append(f"## {title} ({relative})\n\n{text}")
        return "\n\n".join(parts)


@dataclass
class MemoryStore:
    home: AgentHome

    def add_note(self, text: str, when: datetime | None = None) -> Path:
        when = when or datetime.now()
        path = self.home.root / "memory" / f"{when:%Y-%m-%d}.md"
        if not path.exists():
            path.write_text(f"# Memória de {when:%Y-%m-%d}\n\n", encoding="utf-8")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"- [{when:%H:%M}] {text.strip()}\n")
        return path

    def search(self, query: str, limit: int = 10) -> list[dict]:
        query = query.strip().lower()
        if not query:
            return []
        results = []
        candidates = [self.home.root / "MEMORY.md"]
        candidates += sorted((self.home.root / "memory").rglob("*.md"))
        for path in candidates:
            if not path.exists():
                continue
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if query in line.lower():
                    results.append({
                        "file": str(path.relative_to(self.home.root)),
                        "line": number,
                        "text": line.strip(),
                    })
                    if len(results) >= limit:
                        return results
        return results


@dataclass
class Session:
    home: AgentHome
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    compaction_threshold: int = 20
    keep_recent: int = 10
    _messages_cache: list[dict] | None = field(default=None, repr=False, compare=False)
    _cache_stamp: tuple[int, int] | None = field(default=None, repr=False, compare=False)
    _compaction_count_cache: int | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        validate_session_id(self.session_id)

    @property
    def directory(self) -> Path:
        path = self.home.root / "agents" / f"agent-{self.session_id}" / "sessions"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def transcript_path(self) -> Path:
        return self.directory / f"{self.session_id}.jsonl"

    @property
    def metadata_path(self) -> Path:
        return self.directory / "sessions.json"

    @property
    def summary_path(self) -> Path:
        return self.directory / f"prompt-continuity-{self.session_id}.json"

    def _transcript_stamp(self) -> tuple[int, int] | None:
        try:
            stat = self.transcript_path.stat()
        except FileNotFoundError:
            return None
        return (stat.st_size, stat.st_mtime_ns)

    def messages(self) -> list[dict]:
        """Transcrição com cache incremental.

        O carimbo (tamanho, mtime) invalida o cache quando outro processo
        escreve no arquivo; sem mudança externa, nada é relido do disco.
        """
        stamp = self._transcript_stamp()
        if stamp is None:
            self._messages_cache, self._cache_stamp = [], None
            return []
        if self._messages_cache is not None and stamp == self._cache_stamp:
            return list(self._messages_cache)
        messages = [json.loads(line) for line in
                    self.transcript_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()]
        self._messages_cache, self._cache_stamp = messages, stamp
        return list(messages)

    def append(self, role: str, content: str) -> dict:
        messages = self.messages()
        message = {"role": role, "content": content, "at": utcnow()}
        with self.transcript_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(message, ensure_ascii=False) + "\n")
        messages.append(message)
        self._messages_cache = messages
        self._cache_stamp = self._transcript_stamp()
        self._write_metadata(messages)
        if len(messages) > self.compaction_threshold:
            self.compact(messages)
        return message

    def _write_metadata(self, messages: list[dict] | None = None) -> None:
        if messages is None:
            messages = self.messages()
        metadata = {
            "version": 1,
            "sessions": [{
                "session_id": self.session_id,
                "agent_id": f"agent-{self.session_id}",
                "transcript_path": str(self.transcript_path.relative_to(self.home.root)),
                "created_at": messages[0]["at"] if messages else utcnow(),
                "updated_at": messages[-1]["at"] if messages else utcnow(),
                "item_count": len(messages),
                "compaction_count": self._compaction_count(),
            }],
        }
        self.metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

    def _compaction_count(self) -> int:
        if self._compaction_count_cache is not None:
            return self._compaction_count_cache
        if not self.summary_path.exists():
            self._compaction_count_cache = 0
            return 0
        try:
            count = int(json.loads(self.summary_path.read_text(encoding="utf-8"))
                        .get("compaction_count", 0))
        except (ValueError, json.JSONDecodeError):
            count = 0
        self._compaction_count_cache = count
        return count

    def compact(self, messages: list[dict] | None = None) -> dict:
        """Resume mensagens antigas sem apagar a transcrição."""
        if messages is None:
            messages = self.messages()
        old = messages[:-self.keep_recent] if len(messages) > self.keep_recent else []
        summary = {
            "session_id": self.session_id,
            "compaction_count": self._compaction_count() + 1,
            "compacted_at": utcnow(),
            "summary": " | ".join(
                f"{m['role']}: {m['content'][:120]}" for m in old[-10:]),
            "memory_flush_watermark": len(messages),
        }
        self.summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        self._compaction_count_cache = summary["compaction_count"]
        self._write_metadata(messages)
        return summary

    def prompt_messages(self) -> list[dict]:
        messages = self.messages()
        recent = messages[-self.keep_recent:]
        prompt = []
        if self.summary_path.exists():
            summary = json.loads(self.summary_path.read_text(encoding="utf-8"))
            if summary.get("summary"):
                prompt.append({"role": "system",
                               "content": f"Resumo de contexto anterior: {summary['summary']}"})
        prompt += [{"role": m["role"], "content": m["content"]} for m in recent]
        return prompt


def _parse_iso8601(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _session_updated_at(agent_dir):
    meta_path = agent_dir / "sessions" / "sessions.json"
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            sessions = meta.get("sessions") or []
            if sessions:
                entry = sessions[0]
                for key in ("updated_at", "created_at"):
                    dt = _parse_iso8601(entry.get(key))
                    if dt:
                        return dt
        except (OSError, json.JSONDecodeError, AttributeError):
            pass
    # fallback: mtime mais recente dentro do diretório
    latest = None
    try:
        for child in agent_dir.rglob("*"):
            if child.is_file():
                mtime = child.stat().st_mtime
                if latest is None or mtime > latest:
                    latest = mtime
    except OSError:
        return None
    if latest is None:
        return None
    return datetime.fromtimestamp(latest, tz=timezone.utc)


def list_session_dirs(home):
    """Lista sessões persistidas em home/agents/ com metadados básicos."""
    agents_root = home.root / "agents"
    items = []
    if not agents_root.exists():
        return items
    for agent_dir in sorted(agents_root.iterdir()):
        if not agent_dir.is_dir() or not agent_dir.name.startswith("agent-"):
            continue
        session_id = agent_dir.name.removeprefix("agent-")
        updated_at = _session_updated_at(agent_dir)
        items.append({
            "session_id": session_id,
            "path": str(agent_dir.relative_to(home.root)),
            "updated_at": updated_at.isoformat(timespec="seconds") if updated_at else None,
        })

    def sort_key(item):
        dt = _parse_iso8601(item.get("updated_at"))
        if dt is None:
            return (0, datetime.min.replace(tzinfo=timezone.utc), item["session_id"])
        return (1, dt, item["session_id"])

    items.sort(key=sort_key, reverse=True)
    return items


def cleanup_sessions(
    home,
    *,
    max_age_days=None,
    max_count=None,
    active_session_ids=None,
    now=None,
    apply=False,
):
    """Planeja/remove sessões antigas conforme política de idade e/ou quantidade.

    - Dry-run por padrão (apply=False): não remove nada.
    - Nunca remove sessões ativas.
    - Sem política (sem idade e sem quantidade), nada é candidato.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)
    active = set(active_session_ids or [])

    sessions = list_session_dirs(home)
    total = len(sessions)

    by_age = set()
    by_count = set()

    if max_age_days is not None:
        for item in sessions:
            updated = _parse_iso8601(item.get("updated_at"))
            if updated is None:
                # Sem data conhecida: conservador, não remove por idade.
                continue
            age_days = (now - updated).total_seconds() / 86400
            if age_days > max_age_days:
                by_age.add(item["session_id"])

    if max_count is not None and max_count >= 0:
        # sessions já está ordenada da mais recente para a mais antiga
        for item in sessions[max_count:]:
            by_count.add(item["session_id"])

    if max_age_days is None and max_count is None:
        candidates = []
    else:
        candidates = sorted(by_age | by_count)

    protected = sorted(sid for sid in candidates if sid in active)
    to_remove = [sid for sid in candidates if sid not in active]
    kept = sorted([item["session_id"] for item in sessions if item["session_id"] not in to_remove])

    removed = []
    if apply:
        for sid in to_remove:
            agent_dir = home.root / "agents" / f"agent-{sid}"
            if agent_dir.exists():
                shutil.rmtree(agent_dir)
            removed.append(sid)

    return {
        "dry_run": not apply,
        "policy": {
            "max_age_days": max_age_days,
            "max_count": max_count,
        },
        "active_session_ids": sorted(active),
        "total": total,
        "kept": kept,
        "candidates": list(candidates),
        "protected": protected,
        "removed": removed,
    }
