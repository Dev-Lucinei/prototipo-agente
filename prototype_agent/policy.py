"""Policy gate de autonomia A/B/C (enforcement no daemon).

A = leitura/consulta segura (automática).
B = escrita local reversível / execução limitada (automática, auditada).
C = ação sensível/destrutiva/externa ou fora da allowlist (exige aprovação explícita).

A decisão é registrada em log estruturado pelo daemon; este módulo não faz I/O.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass
from enum import Enum

from .executor import ALLOWED_COMMANDS


class ActionClass(str, Enum):
    A = "A"
    B = "B"
    C = "C"


@dataclass
class PolicyDecision:
    action: str
    action_class: ActionClass
    allowed: bool
    requires_approval: bool
    reason: str
    command: str | None = None
    detail: str | None = None

    def to_record(self) -> dict:
        return {
            "action": self.action,
            "action_class": self.action_class.value,
            "allowed": self.allowed,
            "requires_approval": self.requires_approval,
            "reason": self.reason,
            "command": self.command,
            "detail": self.detail,
        }


def _classify_shell(command: str | None) -> PolicyDecision:
    raw = (command or "").strip()
    if not raw:
        return PolicyDecision(
            action="shell", action_class=ActionClass.C, allowed=False,
            requires_approval=True, reason="comando vazio requer aprovação explícita",
            command=raw)
    try:
        parts = shlex.split(raw)
    except ValueError:
        return PolicyDecision(
            action="shell", action_class=ActionClass.C, allowed=False,
            requires_approval=True, reason="comando inválido requer aprovação explícita",
            command=raw)
    if not parts:
        return PolicyDecision(
            action="shell", action_class=ActionClass.C, allowed=False,
            requires_approval=True, reason="comando vazio requer aprovação explícita",
            command=raw)
    name = parts[0]
    if name in ALLOWED_COMMANDS:
        # ainda sujeito às outras verificações do executor (paths, etc.)
        return PolicyDecision(
            action="shell", action_class=ActionClass.B, allowed=True,
            requires_approval=False,
            reason=f"comando '{name}' na allowlist (execução local limitada)",
            command=raw)
    return PolicyDecision(
        action="shell", action_class=ActionClass.C, allowed=False,
        requires_approval=True,
        reason=f"comando '{name}' fora da allowlist exige aprovação explícita",
        command=raw)


def evaluate_action(action: str, command: str | None = None,
                    detail: str | None = None, approved: bool = False) -> PolicyDecision:
    """Classifica e avalia uma ação. C só é permitida com approved=True."""
    action = (action or "").strip().lower()

    if action in {"chat", "status", "memoria", "memory_search", "brain_audit"}:
        return PolicyDecision(action=action, action_class=ActionClass.A, allowed=True,
                              requires_approval=False, reason="leitura/consulta segura",
                              command=command, detail=detail)

    if action in {"lembrar", "remember"}:
        return PolicyDecision(action=action, action_class=ActionClass.B, allowed=True,
                              requires_approval=False,
                              reason="escrita local reversível (memória)",
                              command=command, detail=detail)

    if action in {"delegation", "subagent"}:
        decision = PolicyDecision(
            action=action, action_class=ActionClass.B, allowed=True,
            requires_approval=False,
            reason="delegação local a subagente (auditada, com contrato)",
            command=command, detail=detail)
        if approved:
            return decision
        return decision

    if action == "shell":
        decision = _classify_shell(command)
        if decision.action_class == ActionClass.C and approved:
            return PolicyDecision(
                action="shell", action_class=ActionClass.C, allowed=True,
                requires_approval=False,
                reason=f"aprovação explícita concedida para ação classe C: {decision.reason}",
                command=decision.command, detail=detail)
        return decision

    # Conservador: ação desconhecida/externa é classe C.
    decision = PolicyDecision(
        action=action or "unknown", action_class=ActionClass.C, allowed=False,
        requires_approval=True,
        reason="ação desconhecida/externa exige aprovação explícita",
        command=command, detail=detail)
    if approved:
        return PolicyDecision(
            action=decision.action, action_class=ActionClass.C, allowed=True,
            requires_approval=False,
            reason="aprovação explícita concedida para ação classe C",
            command=command, detail=detail)
    return decision


class PolicyGate:
    """Wrapper simples para avaliação de política."""

    def evaluate(self, action: str, command: str | None = None,
                 detail: str | None = None, approved: bool = False) -> PolicyDecision:
        return evaluate_action(action, command=command, detail=detail, approved=approved)
