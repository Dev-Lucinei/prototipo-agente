"""Cotas configuráveis por tenant com bloqueio tipado e zero efeito colateral."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any


class QuotaConfigError(ValueError):
    """Configuração de cota inválida (falha fechada)."""


class QuotaExceeded(RuntimeError):
    error_code = "quota_exceeded"

    def __init__(self, tenant_id: str, quota: str, limit: int, used: int,
                 window: str, message: str | None = None,
                 reset_at: str | None = None) -> None:
        self.tenant_id = tenant_id
        self.quota = quota
        self.limit = limit
        self.used = used
        self.window = window
        self.reset_at = reset_at
        if message is None:
            extras = []
            if window == "day" and reset_at:
                extras.append(f"renova em {reset_at}")
            extras.append("nenhuma ação foi executada")
            inner = "; ".join(extras)
            message = (
                f"Quota '{quota}' esgotada para o tenant '{tenant_id}': "
                f"usado {used} de {limit} (janela: {window}). "
                + (inner[:1].upper() + inner[1:] if inner else "") + ".")
        super().__init__(message)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "QuotaExceeded":
        details = payload.get("details") or {}
        return cls(
            str(details.get("tenant", "tenant")),
            str(details.get("quota", "quota")),
            int(details.get("limit", 0)),
            int(details.get("used", 0)),
            str(details.get("window", "total")),
            message=payload.get("message"),
            reset_at=details.get("reset_at"),
        )

    def to_dict(self) -> dict[str, Any]:
        details: dict[str, Any] = {
            "tenant": self.tenant_id,
            "quota": self.quota,
            "limit": self.limit,
            "used": self.used,
            "window": self.window,
        }
        if self.reset_at:
            details["reset_at"] = self.reset_at
        return {
            "ok": False,
            "error_code": "quota_exceeded",
            "message": str(self),
            "details": details,
        }


QUOTA_KEYS = {
    "tool_calls_per_day",
    "tool_calls_total",
    "chat_requests_per_day",
    "tokens_total",
    "duration_ms_per_day",
}


def _next_utc_midnight(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now = now.astimezone(timezone.utc)
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return nxt.isoformat()


@dataclass(frozen=True)
class QuotaLimits:
    tool_calls_per_day: int | None = None
    tool_calls_total: int | None = None
    chat_requests_per_day: int | None = None
    tokens_total: int | None = None
    duration_ms_per_day: int | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None, tenant_id: str = "tenant") -> "QuotaLimits":
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise QuotaConfigError(f"tenant {tenant_id}: quotas deve ser objeto")
        unknown = set(raw) - QUOTA_KEYS
        if unknown:
            raise QuotaConfigError(
                f"tenant {tenant_id}: quotas desconhecidas: {sorted(unknown)}")
        values: dict[str, int | None] = {}
        for key in QUOTA_KEYS:
            value = raw.get(key)
            if value is None:
                values[key] = None
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise QuotaConfigError(
                    f"tenant {tenant_id}: quota {key} deve ser inteiro >= 0")
            values[key] = value
        return cls(**values)

    def to_dict(self) -> dict[str, int]:
        return {key: getattr(self, key) for key in sorted(QUOTA_KEYS)
                if getattr(self, key) is not None}

    def check(self, report: dict[str, Any], kind: str, tenant_id: str = "tenant",
              now: datetime | None = None) -> QuotaExceeded | None:
        """Retorna QuotaExceeded se a quota estourar para `kind`, senão None.

        kind: 'tool_call' ou 'chat_request'.
        """
        checks: list[tuple[str, int | None, int, str]] = []
        totals = report.get("totals", {})
        today = report.get("today", {})
        if kind == "tool_call":
            checks.append(("tool_calls_per_day", self.tool_calls_per_day,
                           int(today.get("tool_calls", 0)), "day"))
            checks.append(("tool_calls_total", self.tool_calls_total,
                           int(totals.get("tool_calls", 0)), "total"))
        elif kind == "chat_request":
            checks.append(("chat_requests_per_day", self.chat_requests_per_day,
                           int(today.get("chat_requests", 0)), "day"))
        else:
            raise ValueError(f"tipo de quota desconhecido: {kind}")
        # cotas globais de consumo também barram novas operações
        checks.append(("tokens_total", self.tokens_total,
                       int(totals.get("tokens_total", 0)), "total"))
        checks.append(("duration_ms_per_day", self.duration_ms_per_day,
                       int(today.get("duration_ms", 0)), "day"))
        for name, limit, used, window in checks:
            if limit is not None and used >= limit:
                reset_at = _next_utc_midnight(now) if window == "day" else None
                return QuotaExceeded(tenant_id, name, limit, used, window, reset_at=reset_at)
        return None
