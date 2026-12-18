"""Medição de uso por tenant (append-only JSONL).

Eventos:
- `tool_call`: tool, ok, duration_ms, session_id, error_code opcional.
- `chat_request`: endpoint, session_id, duration_ms, ok/status opcional.
- `tokens`: tokens_input/tokens_output/tokens_total quando o cérebro reporta.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class UsageStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, event_type: str, **fields: Any) -> dict[str, Any] | None:
        entry: dict[str, Any] = {"ts": _utcnow(), "event_type": event_type}
        for key, value in fields.items():
            if value is not None:
                entry[key] = value
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            return entry
        except OSError:
            return None

    def events(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out: list[dict[str, Any]] = []
        try:
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict):
                    out.append(item)
        except OSError:
            return []
        return out

    @staticmethod
    def _int(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)) and value >= 0:
            return int(value)
        return None

    def report(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        day = now.astimezone(timezone.utc).strftime("%Y-%m-%d")
        events = self.events()
        totals = {
            "tool_calls": 0,
            "tool_errors": 0,
            "chat_requests": 0,
            "sessions": 0,
            "duration_ms": 0,
            "tokens_input": 0,
            "tokens_output": 0,
            "tokens_total": 0,
        }
        today = {
            "date": day,
            "tool_calls": 0,
            "tool_errors": 0,
            "chat_requests": 0,
            "duration_ms": 0,
            "tokens_total": 0,
        }
        by_tool: dict[str, dict[str, int]] = {}
        session_ids: set[str] = set()
        tokens_measured = False

        for ev in events:
            et = ev.get("event_type")
            ts = str(ev.get("ts") or "")
            ev_day = ts[:10]
            dur = self._int(ev.get("duration_ms")) or 0
            is_today = ev_day == day
            if ev.get("session_id") is not None:
                session_ids.add(str(ev.get("session_id")))
            if et == "tool_call":
                ok = ev.get("ok") is not False
                tool = str(ev.get("tool") or "desconhecida")
                bucket = by_tool.setdefault(tool, {"calls": 0, "errors": 0, "duration_ms": 0})
                bucket["calls"] += 1
                bucket["duration_ms"] += dur
                totals["tool_calls"] += 1
                totals["duration_ms"] += dur
                if is_today:
                    today["tool_calls"] += 1
                    today["duration_ms"] += dur
                if not ok:
                    bucket["errors"] += 1
                    totals["tool_errors"] += 1
                    if is_today:
                        today["tool_errors"] += 1
            elif et == "chat_request":
                totals["chat_requests"] += 1
                totals["duration_ms"] += dur
                if is_today:
                    today["chat_requests"] += 1
                    today["duration_ms"] += dur
            # tokens podem vir em evento `tokens` ou anexos em outro evento
            tin = self._int(ev.get("tokens_input"))
            tout = self._int(ev.get("tokens_output"))
            ttot = self._int(ev.get("tokens_total"))
            if tin is not None or tout is not None or ttot is not None:
                tokens_measured = True
                tin = tin or 0
                tout = tout or 0
                if ttot is None:
                    ttot = tin + tout
                totals["tokens_input"] += tin
                totals["tokens_output"] += tout
                totals["tokens_total"] += ttot
                if is_today:
                    today["tokens_total"] += ttot

        totals["sessions"] = len(session_ids)
        return {
            "totals": totals,
            "today": today,
            "by_tool": dict(sorted(by_tool.items())),
            "events": len(events),
            "first_at": events[0].get("ts") if events else None,
            "last_at": events[-1].get("ts") if events else None,
            "tokens_measured": tokens_measured,
        }

    def export_csv(self, now: datetime | None = None) -> str:
        rep = self.report(now=now)
        lines = ["section,key,value"]
        for key, value in rep["totals"].items():
            lines.append(f"totals,{key},{value}")
        for key, value in rep["today"].items():
            lines.append(f"today,{key},{value}")
        for tool, stats in rep["by_tool"].items():
            for key, value in stats.items():
                lines.append(f"tool:{tool},{key},{value}")
        return "\n".join(lines) + "\n"
