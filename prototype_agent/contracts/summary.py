"""Validador do contrato de resumo de subagente (subset R1-R11 checkável).

Adaptado de `scripts/validate-subagent-summary.py` do projeto
opencode-orchestrator (MIT License, Copyright (c) 2026 Lucinei), com ajustes
de API para uso como biblioteca no protótipo Tamakoshi.

Regra semântica explícita: `done` != `accepted`/`approved`.
`done` significa execução técnica concluída com evidência verificável;
aceite/aprovação é ato externo (PO/usuário) e NÃO é status de subagente.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

SUMMARY_HEADING = "## Resumo do Subagente"
ACCEPTED_STATUSES = {"done", "blocked", "partial"}
REQUIRED_FIELDS = ("objetivo", "acao executada", "resultado/artefato", "evidencia", "status")
CONTEXT_CLASSES = {"C0", "C1", "C2", "C3", "C4", "C5", "C6"}
TRUNCAMENTO_VALUES = {"none", "aplicado", "[LACUNA]"}
ECP_VALUES = {"sim", "nao", "[N/A]", "[LACUNA]"}

_REQ_ALIASES = {
    "objetivo": ["objetivo"],
    "acao executada": ["acao executada"],
    "resultado/artefato": ["resultado/artefato", "resultado artefato"],
    "evidencia": ["evidencia"],
    "status": ["status"],
}


@dataclass
class SummaryValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    fields: dict[str, str] = field(default_factory=dict)

    @property
    def status(self) -> str | None:
        return self.fields.get("status")


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", text.replace("_", " ").strip().lower())


def _norm_value(value: str) -> str:
    value = value.strip()
    if value.upper() in {"[LACUNA]", "[N/A]"}:
        return value.upper()
    if _norm(value) in {"[n/a]", "n/a", "na"}:
        return "[N/A]"
    return _norm(value)


def parse_summary(text: str) -> dict[str, str]:
    """Extrai campos `- chave: valor` do bloco '## Resumo do Subagente'."""
    match = re.search(r"^## Resumo do Subagente\s*$", text, re.M)
    if not match:
        return {}
    block = text[match.end():]
    next_heading = re.search(r"^## ", block, re.M)
    if next_heading:
        block = block[:next_heading.start()]
    fields: dict[str, str] = {}
    for line in block.splitlines():
        item = re.match(r"^\s*-\s*([^:]+):\s*(.*)$", line)
        if item:
            fields[_norm(item.group(1))] = item.group(2).strip()
    return fields


def _get(fields: dict[str, str], *keys: str) -> str:
    for key in keys:
        value = fields.get(key)
        if value is not None:
            return value
    return ""


def _has(fields: dict[str, str], *keys: str) -> bool:
    return any(key in fields for key in keys)


def validate_summary(text: str) -> SummaryValidationResult:
    """Valida um resumo de subagente e retorna resultado estruturado."""
    fields = parse_summary(text)
    errors: list[str] = []
    if not fields:
        return SummaryValidationResult(
            ok=False,
            errors=["R0: missing '## Resumo do Subagente' heading"],
            fields=fields,
        )

    for name, aliases in _REQ_ALIASES.items():
        if not _get(fields, *aliases):
            errors.append(f"R1-R4: missing required field '{name}'")

    status = _get(fields, "status")
    if status not in ACCEPTED_STATUSES:
        errors.append(
            f"R1: status '{status}' not in {sorted(ACCEPTED_STATUSES)}; "
            "done != accepted/approved")

    evidence = _get(fields, "evidencia")
    if status == "done" and (not evidence or evidence == "[LACUNA]"):
        errors.append("R3: done requires verifiable evidence (not empty, not [LACUNA])")

    blockers = _get(fields, "bloqueios/riscos", "bloqueios riscos")
    next_action = _get(fields, "proxima acao recomendada", "proxima acao")
    if status in {"blocked", "partial"} and (not blockers or not next_action):
        errors.append("R4: blocked/partial require bloqueios/riscos and proxima acao recomendada")

    context_class = _get(fields, "contexto classe", "contexto_classe")
    if context_class and context_class not in CONTEXT_CLASSES and context_class != "[LACUNA]":
        errors.append(
            f"R8: contexto_classe '{context_class}' must be in {sorted(CONTEXT_CLASSES)} or [LACUNA]")

    trunc_raw = _get(fields, "truncamento")
    trunc = _norm_value(trunc_raw) if trunc_raw else "none"
    if trunc in {"none", "nenhum", "nao", "no"}:
        trunc = "none"
    if trunc_raw and trunc not in TRUNCAMENTO_VALUES:
        errors.append(f"R8: truncamento '{trunc_raw}' must be one of {sorted(TRUNCAMENTO_VALUES)}")

    ecp_raw = _get(fields, "evidencia critica preservada", "evidencia_critica_preservada")
    ecp_norm = _norm_value(ecp_raw) if ecp_raw else ""
    if ecp_raw and ecp_norm not in ECP_VALUES:
        errors.append(
            f"R8: evidencia_critica_preservada '{ecp_raw}' must be in {sorted(ECP_VALUES)}")

    omitted = _get(fields, "itens omitidos resumo", "itens_omitidos_resumo")
    budget = _get(fields, "budget estimado", "budget_estimado")
    budget_key_present = _has(fields, "budget estimado", "budget_estimado")
    if budget_key_present and not budget:
        errors.append("R10: budget_estimado present but empty; use [PREMISSA] or [LACUNA]")

    if trunc == "aplicado":
        if not context_class:
            errors.append("R8/A-014: truncamento=aplicado requires contexto_classe")
        if not budget:
            errors.append("R10/A-014: truncamento=aplicado requires budget_estimado")
        if not ecp_raw:
            errors.append("R8/A-014: truncamento=aplicado requires evidencia_critica_preservada")
        if not omitted or omitted == "[]":
            errors.append("R9: truncamento=aplicado requires itens_omitidos_resumo")
        if ecp_norm == "nao":
            errors.append(
                "R9/A-014: evidencia_critica_preservada=nao incompatible with truncamento=aplicado (P0-P2 must not be silently truncated)")
        if omitted and re.search(r"\bP[012]\b", omitted):
            errors.append(
                "R9/A-014: itens_omitidos_resumo indicates P0/P1/P2 omission; P0-P2 must not be truncated silently")

    if trunc == "[LACUNA]" and status == "done":
        errors.append("R9: truncamento=[LACUNA] incompatible with status=done without explicit justification")

    summary_text = "\n".join(str(v) for v in fields.values())
    has_externa_nv = bool(re.search(r"externa_nao_validada", summary_text, re.I))
    has_confirmada = bool(re.search(r"confirmada_localmente|validad[ao](?:_|\s+)localmente", summary_text, re.I))
    if has_externa_nv and status == "done" and not has_confirmada:
        errors.append(
            "A-015: evidencia externa marcada como externa_nao_validada nao pode sustentar status=done sem confirmada_localmente/validacao local registrada")

    return SummaryValidationResult(ok=not errors, errors=errors, fields=fields)
