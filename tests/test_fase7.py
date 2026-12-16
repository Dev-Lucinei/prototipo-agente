import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from prototype_agent.contracts.summary import (
    ACCEPTED_STATUSES,
    SUMMARY_HEADING,
    parse_summary,
    validate_summary,
)


def _valid_done():
    return """
## Resumo do Subagente
- objetivo: investigar bug
- acao executada: leu logs e reproduziu
- resultado/artefato: tests/test_x.py
- evidencia: cmd: python3 -m unittest discover -s tests -v => OK
- status: done
""".strip()


class SummaryContractTests(unittest.TestCase):
    def test_accepts_valid_done_summary(self):
        result = validate_summary(_valid_done())
        self.assertTrue(result.ok, result.errors)
        self.assertEqual(result.fields["status"], "done")

    def test_rejects_missing_heading(self):
        result = validate_summary("- objetivo: x\n- status: done\n")
        self.assertFalse(result.ok)
        self.assertTrue(any("Resumo do Subagente" in e for e in result.errors))

    def test_rejects_missing_required_fields(self):
        text = """
## Resumo do Subagente
- objetivo: investigar bug
- status: done
""".strip()
        result = validate_summary(text)
        self.assertFalse(result.ok)
        joined = "\n".join(result.errors)
        for field in ("acao executada", "resultado/artefato", "evidencia"):
            self.assertIn(field, joined)

    def test_rejects_invalid_status(self):
        text = _valid_done().replace("status: done", "status: completed")
        result = validate_summary(text)
        self.assertFalse(result.ok)
        self.assertTrue(any("status" in e for e in result.errors))

    def test_done_requires_verifiable_evidence(self):
        text = _valid_done().replace(
            "evidencia: cmd: python3 -m unittest discover -s tests -v => OK",
            "evidencia: [LACUNA]",
        )
        result = validate_summary(text)
        self.assertFalse(result.ok)
        self.assertTrue(any("evidenc" in e.lower() or "R3" in e for e in result.errors))

    def test_blocked_requires_blockers_and_next_action(self):
        text = """
## Resumo do Subagente
- objetivo: corrigir
- acao executada: tentou corrigir
- resultado/artefato: nenhum
- evidencia: cmd: pytest => falhou
- status: blocked
""".strip()
        result = validate_summary(text)
        self.assertFalse(result.ok)
        joined = "\n".join(result.errors).lower()
        self.assertIn("bloqueios", joined)
        self.assertIn("proxima", joined)

    def test_blocked_valid_when_blockers_and_next_action_present(self):
        text = """
## Resumo do Subagente
- objetivo: corrigir
- acao executada: tentou corrigir
- resultado/artefato: nenhum
- evidencia: cmd: pytest => falhou
- status: blocked
- bloqueios/riscos: depende de credencial
- proxima acao recomendada: pedir credencial ao operador
""".strip()
        result = validate_summary(text)
        self.assertTrue(result.ok, result.errors)

    def test_done_not_accepted_semantic_rule(self):
        # O contrato distingue done (execução técnica) de accepted/aprovado (PO).
        # "accepted" não é um status válido do subagente.
        self.assertEqual(ACCEPTED_STATUSES, {"done", "blocked", "partial"})
        text = _valid_done().replace("status: done", "status: accepted")
        result = validate_summary(text)
        self.assertFalse(result.ok)

    def test_truncamento_aplicado_requires_r8_r10_fields(self):
        text = _valid_done() + "\n- truncamento: aplicado"
        result = validate_summary(text)
        self.assertFalse(result.ok)
        joined = "\n".join(result.errors)
        self.assertIn("contexto_classe", joined)
        self.assertIn("budget_estimado", joined)
        self.assertIn("evidencia_critica_preservada", joined)
        self.assertIn("itens_omitidos_resumo", joined)

    def test_truncamento_aplicado_rejects_p0_p2_omission(self):
        text = """
## Resumo do Subagente
- objetivo: x
- acao executada: y
- resultado/artefato: z
- evidencia: cmd: echo ok
- status: done
- contexto_classe: C2
- budget_estimado: input<=1000 output<=200
- truncamento: aplicado
- evidencia_critica_preservada: nao
- itens_omitidos_resumo: [P1] omiti contexto
""".strip()
        result = validate_summary(text)
        self.assertFalse(result.ok)
        joined = "\n".join(result.errors)
        self.assertTrue(any("P0-P2" in e or "P0/P1/P2" in e for e in result.errors), joined)

    def test_externa_nao_validada_cannot_sustain_done(self):
        text = _valid_done() + "\n- fonte: externa_nao_validada"
        result = validate_summary(text)
        self.assertFalse(result.ok)
        self.assertTrue(any("externa_nao_validada" in e for e in result.errors))

    def test_externa_nao_validada_done_ok_when_confirmada_localmente(self):
        text = (
            _valid_done()
            + "\n- fonte: externa_nao_validada; confirmada_localmente cmd: python3 -m unittest discover -s tests -v"
        )
        result = validate_summary(text)
        self.assertTrue(result.ok, result.errors)

    def test_parse_summary_returns_empty_when_heading_missing(self):
        self.assertEqual(parse_summary("sem resumo"), {})

    def test_parse_summary_extracts_fields(self):
        fields = parse_summary(_valid_done())
        self.assertEqual(fields["objetivo"], "investigar bug")
        self.assertEqual(fields["status"], "done")
        self.assertIn("evidencia", fields)


if __name__ == "__main__":
    unittest.main()
