"""Delegação real a subagente OpenCode via API HTTP local.

Usa apenas stdlib (urllib). Endpoints (contrato desta fase):
- POST /api/session          -> cria sessão
- POST /api/session/{id}/prompt -> envia prompt

A resposta do subagente é validada pelo contrato de resumo (Fase 7).
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .contracts.summary import validate_summary


@dataclass
class DelegationResult:
    ok: bool
    session_id: str | None = None
    status: str | None = None
    text: str = ""
    summary_ok: bool = False
    errors: list[str] = field(default_factory=list)
    error: str | None = None
    raw: dict[str, Any] | None = None


def _post_json(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"text": raw}


def _extract_session_id(payload: dict[str, Any]) -> str | None:
    for key in ("id", "sessionID", "session_id", "sessionId"):
        value = payload.get(key)
        if value:
            return str(value)
    # alguns formatos aninham
    session = payload.get("session")
    if isinstance(session, dict):
        return _extract_session_id(session)
    return None


def _extract_text(payload: dict[str, Any]) -> str:
    for key in ("text", "output", "response", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    # formato parts
    parts = payload.get("parts")
    if isinstance(parts, list):
        texts = []
        for part in parts:
            if isinstance(part, dict):
                t = part.get("text") or part.get("content")
                if isinstance(t, str) and t:
                    texts.append(t)
        if texts:
            return "\n".join(texts)
    # fallback: stringify
    if payload:
        return json.dumps(payload, ensure_ascii=False)
    return ""


class OpenCodeDelegationClient:
    def __init__(self, base_url: str, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def create_session(self, title: str | None = None) -> str:
        payload = {"title": title or "delegation"}
        data = _post_json(f"{self.base_url}/api/session", payload, self.timeout)
        session_id = _extract_session_id(data)
        if not session_id:
            raise RuntimeError(f"resposta sem session id: {data!r}")
        return session_id

    def send_prompt(self, session_id: str, prompt: str) -> dict[str, Any]:
        return _post_json(
            f"{self.base_url}/api/session/{session_id}/prompt",
            {"prompt": prompt},
            self.timeout,
        )

    def delegate(self, task: str, title: str | None = None,
                 system_context: str | None = None) -> DelegationResult:
        session_id = None
        try:
            session_id = self.create_session(title=title or "subagente")
            prompt = self._build_prompt(task, system_context)
            raw = self.send_prompt(session_id, prompt)
            text = _extract_text(raw)
            validation = validate_summary(text)
            return DelegationResult(
                ok=validation.ok,
                session_id=session_id,
                status=validation.status,
                text=text,
                summary_ok=validation.ok,
                errors=list(validation.errors),
                raw=raw,
            )
        except Exception as exc:  # noqa: BLE001 - fronteira de rede/IO
            msg = str(exc)
            if isinstance(exc, (TimeoutError, socket.timeout)):
                msg = f"timeout: {exc}"
            elif isinstance(exc, urllib.error.URLError):
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, (TimeoutError, socket.timeout)):
                    msg = f"timeout: {reason}"
                else:
                    msg = f"erro de conexão: {reason}"
            return DelegationResult(
                ok=False,
                session_id=session_id,
                status=None,
                text="",
                summary_ok=False,
                errors=[msg] if msg else ["erro desconhecido"],
                error=msg,
            )

    def _build_prompt(self, task: str, system_context: str | None = None) -> str:
        base = (
            "Você é um subagente. Execute a tarefa abaixo e responda SOMENTE com um "
            "bloco '## Resumo do Subagente' no formato exigido.\n\n"
            "Campos obrigatórios: objetivo, acao executada, resultado/artefato, "
            "evidencia, status (done|blocked|partial). "
            "Regra: done != accepted/approved. "
            "Se status=done, inclua evidência verificável. "
            "Se blocked/partial, inclua bloqueios/riscos e proxima acao recomendada.\n\n"
            f"Tarefa:\n{task}"
        )
        if system_context:
            base = f"Contexto:\n{system_context}\n\n" + base
        return base
