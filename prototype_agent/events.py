"""Event log unificado (JSONL) para auditoria do agente.

Registra eventos operacionais (cérebro, policy/gates, cleanup, delegação)
sem conteúdo sensível da conversa. Append-only, idempotente por event_id e
encadeado por hash (tamper-evidente) para exportação por tenant.
"""
from __future__ import annotations

import hashlib
import json
import threading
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


def _entry_hash(entry: dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    blob = json.dumps(body, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


class EventLog:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._seen_ids: set[str] = set()
        self._loaded = False
        self._last_hash: str | None = None
        self._lock = threading.Lock()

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
                if isinstance(item.get("hash"), str):
                    self._last_hash = item["hash"]
        except OSError:
            pass

    def append(self, event_type: str, payload: dict[str, Any] | None = None,
               event_id: str | None = None) -> dict[str, Any] | None:
        """Anexa evento append-only. Retorna o registro ou None se duplicado/falha."""
        with self._lock:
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
                entry["prev_hash"] = self._last_hash
                entry["hash"] = _entry_hash(entry)
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                self._seen_ids.add(event_id)
                self._last_hash = entry["hash"]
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

    def export_jsonl(self) -> str:
        """Exporta o log bruto em JSONL (uma linha por evento, ordem original)."""
        if not self.path.exists():
            return ""
        try:
            text = self.path.read_text(encoding="utf-8")
        except OSError:
            return ""
        return text if (not text or text.endswith("\n")) else text + "\n"

    def verify_chain(self) -> dict[str, Any]:
        """Verifica o hash chain dos eventos encadeados.

        Eventos legados sem `hash` são aceitos como prefixo não encadeado;
        a partir do primeiro evento com hash, cada `prev_hash` deve casar.
        """
        if not self.path.exists():
            return {"valid": True, "events": 0, "hashed": 0, "error": None, "index": None}
        total = 0
        hashed = 0
        prev: str | None = None
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            return {"valid": False, "events": 0, "hashed": 0,
                    "error": f"io_error: {exc}", "index": None}
        for idx, line in enumerate(lines):
            if not line.strip():
                continue
            total += 1
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                return {"valid": False, "events": total, "hashed": hashed,
                        "error": "invalid_json", "index": idx}
            if not isinstance(entry, dict):
                return {"valid": False, "events": total, "hashed": hashed,
                        "error": "not_object", "index": idx}
            if "hash" not in entry:
                # prefixo legado sem hash; não entra na cadeia
                continue
            if entry.get("prev_hash") != prev:
                return {"valid": False, "events": total, "hashed": hashed,
                        "error": "prev_hash_mismatch", "index": idx}
            if entry.get("hash") != _entry_hash(entry):
                return {"valid": False, "events": total, "hashed": hashed,
                        "error": "hash_mismatch", "index": idx}
            prev = entry["hash"]
            hashed += 1
        return {"valid": True, "events": total, "hashed": hashed,
                "error": None, "index": None}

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
