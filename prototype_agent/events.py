"""Event log unificado (JSONL) para auditoria do agente.

Registra eventos operacionais (cérebro, policy/gates, cleanup, delegação)
sem conteúdo sensível da conversa. Append-only, idempotente por event_id.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SENSITIVE_KEYS = {
    "content", "prompt", "message", "note", "text", "messages",
    "system", "stdout", "stderr", "raw",
}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _scrub(payload: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in payload.items():
        if key in SENSITIVE_KEYS:
            continue
        clean[key] = value
    return clean


class EventLog:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._seen_ids: set[str] = set()
        self._loaded = False

    def _load_seen(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.path.exists():
            return
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                event_id = item.get("event_id")
                if event_id:
                    self._seen_ids.add(event_id)
        except OSError:
            pass

    def append(self, event_type: str, payload: dict[str, Any] | None = None,
               event_id: str | None = None) -> dict[str, Any] | None:
        """Anexa evento. Retorna o registro ou None se duplicado/falha."""
        try:
            self._load_seen()
            event_id = event_id or uuid.uuid4().hex
            if event_id in self._seen_ids:
                return None
            entry: dict[str, Any] = {
                "ts": _utcnow(),
                "event_id": event_id,
                "event_type": event_type,
            }
            if payload:
                entry.update(_scrub(payload))
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._seen_ids.add(event_id)
            return entry
        except OSError:
            return None

    def iter_events(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        events: list[dict[str, Any]] = []
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except OSError:
            return []
        return events

    def summary(self) -> dict[str, Any]:
        events = self.iter_events()
        by_type: dict[str, int] = {}
        by_outcome: dict[str, int] = {}
        for event in events:
            et = str(event.get("event_type", "unknown"))
            by_type[et] = by_type.get(et, 0) + 1
            outcome = event.get("outcome") or event.get("decision")
            if outcome:
                key = f"{et}:{outcome}"
                by_outcome[key] = by_outcome.get(key, 0) + 1
        return {"total": len(events), "by_type": by_type, "by_outcome": by_outcome}
