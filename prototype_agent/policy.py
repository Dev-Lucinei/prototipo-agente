"""Policy gate de autonomia A/B/C (enforcement no daemon).

A = leitura/consulta segura (automática).
B = escrita local reversível / execução limitada (automática, auditada).
C = ação sensível/destrutiva/externa ou fora da allowlist (exige aprovação explícita).

A decisão é registrada em log estruturado pelo daemon; este módulo não faz I/O.
"""
from __future__ import annotations

import hashlib
import json
import shlex
from dataclasses import dataclass
from enum import Enum

from .executor import ALLOWED_COMMANDS


class ActionClass(str, Enum):
    A = "A"
    B = "B"
    C = "C"


class ToolMode(str, Enum):
    READ_ONLY = "read_only"
    APPROVE_WRITES = "approve_writes"  # PADRÃO
    APPROVE_EXEC = "approve_exec"
    FULL_ACCESS = "full_access"


DEFAULT_TOOL_MODE = ToolMode.APPROVE_WRITES

# Ferramentas B consideradas "escrita" (auto em approve-exec). Execução B não.
_WRITE_B_TOOLS = {"write_file", "edit_file", "apply_patch"}
_EXEC_B_TOOLS = set()  # run_command é classe C desde a Fase 3


def _patch_paths(patch: str) -> list[str]:
    """Caminhos-alvo de um unified diff (headers ---/+++), sem a/ b/."""
    paths=set()
    for line in patch.splitlines():
        if line.startswith(('--- ','+++ ')):
            raw=line[4:].strip().split('\t')[0].strip()
            if raw and raw!='/dev/null':
                paths.add(raw[2:] if raw[:2] in ('a/','b/') else raw)
    return sorted(paths)


def approval_target(tool, args=None, *, path=None, argv=None, cwd=None) -> str:
    """Alvo canônico do [s]empre permitir: ferramenta+alvo, nunca genérico.

    Sem alvo explícito, o alvo é o hash dos argumentos exatos — grant de
    um argumento nunca cobre argumento diferente. apply_patch: alvo são
    os caminhos do diff (conteúdo pode mudar, arquivo não).
    """
    args=args or {}
    if tool in ('run_command','run_shell'):
        raw=json.dumps(
            {'argv': argv if argv is not None else args.get('argv'),
             'command': args.get('command'),
             'cwd': cwd if cwd is not None else args.get('cwd')},
            ensure_ascii=False, sort_keys=True, default=str)
        return 'argv:'+hashlib.sha256(raw.encode()).hexdigest()
    if args.get('src') or args.get('dst'):
        return f"src:{args.get('src')}|dst:{args.get('dst')}"
    target_path=path or args.get('path')
    if target_path:
        return f'path:{target_path}'
    patch=args.get('patch')
    if isinstance(patch,str) and patch.strip():
        paths=_patch_paths(patch)
        if paths:
            return 'patch-paths:'+','.join(paths)
        return 'patch:'+hashlib.sha256(patch.encode()).hexdigest()
    raw=json.dumps({'args':args,'path':path,'argv':argv,'cwd':cwd},
                   ensure_ascii=False, sort_keys=True, default=str)
    return 'args:'+hashlib.sha256(raw.encode()).hexdigest()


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


def _coerce_tool_mode(mode):
    if isinstance(mode, ToolMode):
        return mode
    if isinstance(mode, str):
        # aceitar nomes documentados com hífen ou underscore
        normalized = mode.strip().lower().replace("-", "_")
        for m in ToolMode:
            if m.value == normalized:
                return m
        try:
            return ToolMode(normalized)
        except ValueError:
            return None
    return None


def evaluate_tool_call(
    tool_name: str,
    tool_class,
    mode=DEFAULT_TOOL_MODE,
    *,
    sensitive: bool = False,
    approved: bool = False,
    command: str | None = None,
    detail: str | None = None,
) -> PolicyDecision:
    """Avalia chamada de ferramenta segundo matriz A/B/C x modo.

    Falha segura: modo inválido ou configuração desconhecida => negado.
    Sensível => sempre C com aprovação explícita (nenhum modo burla).
    """
    mode_obj = _coerce_tool_mode(mode)
    if mode_obj is None:
        return PolicyDecision(
            action=tool_name,
            action_class=ActionClass.C,
            allowed=False,
            requires_approval=False,
            reason=f"configuração inválida de modo: {mode!r} (fail-safe)",
            command=command,
            detail=detail,
        )

    # normalize class
    if isinstance(tool_class, ActionClass):
        cls = tool_class
    else:
        try:
            cls = ActionClass(str(tool_class))
        except Exception:
            return PolicyDecision(
                action=tool_name,
                action_class=ActionClass.C,
                allowed=False,
                requires_approval=False,
                reason=f"classe de ferramenta inválida: {tool_class!r} (fail-safe)",
                command=command,
                detail=detail,
            )

    # Sensitive access is always class C with explicit approval.
    # Nunca em read-only (nenhum modo burla sensíveis).
    if sensitive:
        if mode_obj == ToolMode.READ_ONLY:
            return PolicyDecision(
                action=tool_name,
                action_class=ActionClass.C,
                allowed=False,
                requires_approval=False,
                reason="modo read-only bloqueia acesso a caminho sensível",
                command=command,
                detail=detail,
            )
        if approved:
            return PolicyDecision(
                action=tool_name,
                action_class=ActionClass.C,
                allowed=True,
                requires_approval=False,
                reason="aprovação explícita concedida para acesso sensível (classe C)",
                command=command,
                detail=detail,
            )
        return PolicyDecision(
            action=tool_name,
            action_class=ActionClass.C,
            allowed=False,
            requires_approval=True,
            reason="acesso a caminho sensível exige aprovação explícita (classe C)",
            command=command,
            detail=detail,
        )

    # read-only: only A
    if mode_obj == ToolMode.READ_ONLY:
        if cls == ActionClass.A:
            return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                  requires_approval=False, reason="modo read-only: classe A automática",
                                  command=command, detail=detail)
        return PolicyDecision(action=tool_name, action_class=cls, allowed=False,
                              requires_approval=False,
                              reason=f"modo read-only bloqueia classe {cls.value}",
                              command=command, detail=detail)

    # approve-writes (default): A auto; B/C approval
    if mode_obj == ToolMode.APPROVE_WRITES:
        if cls == ActionClass.A:
            return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                  requires_approval=False, reason="classe A automática",
                                  command=command, detail=detail)
        if approved:
            return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                  requires_approval=False,
                                  reason=f"aprovação explícita concedida para classe {cls.value}",
                                  command=command, detail=detail)
        return PolicyDecision(action=tool_name, action_class=cls, allowed=False,
                              requires_approval=True,
                              reason=f"classe {cls.value} requer aprovação explícita no modo approve-writes",
                              command=command, detail=detail)

    # approve-exec: A auto; write B auto; exec B approval; C approval
    if mode_obj == ToolMode.APPROVE_EXEC:
        if cls == ActionClass.A:
            return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                  requires_approval=False, reason="classe A automática",
                                  command=command, detail=detail)
        if cls == ActionClass.B:
            is_exec = tool_name in _EXEC_B_TOOLS or (tool_name not in _WRITE_B_TOOLS and tool_name.startswith("run_"))
            if not is_exec:
                return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                      requires_approval=False,
                                      reason="modo approve-exec: escrita classe B automática",
                                      command=command, detail=detail)
            if approved:
                return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                      requires_approval=False,
                                      reason="aprovação explícita concedida para execução classe B",
                                      command=command, detail=detail)
            return PolicyDecision(action=tool_name, action_class=cls, allowed=False,
                                  requires_approval=True,
                                  reason="execução classe B requer aprovação explícita no modo approve-exec",
                                  command=command, detail=detail)
        # C
        if approved:
            return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                  requires_approval=False,
                                  reason="aprovação explícita concedida para classe C",
                                  command=command, detail=detail)
        return PolicyDecision(action=tool_name, action_class=cls, allowed=False,
                              requires_approval=True,
                              reason="classe C requer aprovação explícita",
                              command=command, detail=detail)

    # full-access: A/B auto; C approval
    if mode_obj == ToolMode.FULL_ACCESS:
        if cls in (ActionClass.A, ActionClass.B):
            return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                  requires_approval=False,
                                  reason=f"modo full-access: classe {cls.value} automática",
                                  command=command, detail=detail)
        if approved:
            return PolicyDecision(action=tool_name, action_class=cls, allowed=True,
                                  requires_approval=False,
                                  reason="aprovação explícita concedida para classe C",
                                  command=command, detail=detail)
        return PolicyDecision(action=tool_name, action_class=cls, allowed=False,
                              requires_approval=True,
                              reason="classe C requer aprovação explícita mesmo em full-access",
                              command=command, detail=detail)

    # unreachable, but fail safe
    return PolicyDecision(action=tool_name, action_class=ActionClass.C, allowed=False,
                          requires_approval=False, reason="modo não tratado (fail-safe)",
                          command=command, detail=detail)


class PolicyGate:
    """Wrapper simples para avaliação de política."""

    def evaluate(self, action: str, command: str | None = None,
                 detail: str | None = None, approved: bool = False) -> PolicyDecision:
        return evaluate_action(action, command=command, detail=detail, approved=approved)

    def evaluate_tool(self, tool_name: str, tool_class,
                      mode=DEFAULT_TOOL_MODE, *, sensitive: bool = False,
                      approved: bool = False, command: str | None = None,
                      detail: str | None = None) -> PolicyDecision:
        return evaluate_tool_call(tool_name, tool_class, mode, sensitive=sensitive,
                                  approved=approved, command=command, detail=detail)
