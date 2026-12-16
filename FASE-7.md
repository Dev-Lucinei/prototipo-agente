# Fase 7 — Contrato e validador de resumo de subagente

## Requisitos considerados

Fontes consultadas (precedência conforme `home/AGENTS.md`): instruções do
sistema/desenvolvedor, `PROMPT-SDD-TDD.md`, `README.md` (próximo passo
"Subagentes de verdade"), `~/workspace/analises/ANALISE-OPENCODE-ORCHESTRATOR.md`
(seções 4, 5, 8 Fase A) e pedido explícito da fase. Contexto operacional
consultado: `home/AGENTS.md`, `home/IDENTITY.md`, `home/SOUL.md`,
`home/USER.md`, `home/MEMORY.md` (sem conflito com o escopo).

Requisitos da fase (conforme pedido):
- contrato e validador de resumo de subagente;
- regra `done != accepted` (execução técnica concluída != aceite/aprovação);
- resumo estruturado validável (campos obrigatórios, evidência, estado);
- rejeição de resumo inválido/incompleto.

## SDD (especificação antes do código)

Contrato mínimo adotado (subset checkável R1-R11, inspirado no
`opencode-orchestrator`): heading `## Resumo do Subagente`; campos obrigatórios
`objetivo`, `acao executada`, `resultado/artefato`, `evidencia`, `status`;
`status` ∈ {`done`, `blocked`, `partial`}. `done` exige evidência verificável
(não vazia, não `[LACUNA]`). `blocked`/`partial` exigem `bloqueios/riscos` e
`proxima acao recomendada`. `accepted`/`approved` não são status de subagente.
Regras condicionais portadas (valor alto, baixo risco): R8/R9/R10/A-014
(truncamento aplicado exige metadados consistentes e não pode omitir P0-P2
silenciosamente) e A-015 (evidência `externa_nao_validada` não sustenta `done`
sem confirmação/validação local).

## Testes criados/alterados antes da implementação

Arquivo novo: `tests/test_fase7.py` (14 testes).

Cobertura:
- aceita resumo `done` válido;
- rejeita ausência do heading;
- rejeita campos obrigatórios ausentes;
- rejeita status inválido (inclui `completed`);
- `done` exige evidência verificável (rejeita `[LACUNA]`);
- `blocked` exige bloqueios/riscos e próxima ação; aceita quando presentes;
- regra semântica `done != accepted` (`ACCEPTED_STATUSES` e rejeição de `accepted`);
- `truncamento: aplicado` exige campos R8-R10;
- `truncamento: aplicado` rejeita omissão P0-P2 / `evidencia_critica_preservada=nao`;
- `externa_nao_validada` não sustenta `done` sem confirmação local; aceita com confirmação local;
- parser retorna vazio sem heading e extrai campos.

Evidência TDD (vermelho): antes da implementação,
`python3 -m unittest tests.test_fase7 -v` falhou com
`ModuleNotFoundError: No module named 'prototype_agent.contracts'` (1 erro de
import). Após a implementação, ajuste pontual no teste de evidência (assert mais
robusto, mesma intenção) e os 14 testes passaram.

## Implementação mínima

- `prototype_agent/contracts/__init__.py`: pacote de contratos.
- `prototype_agent/contracts/summary.py`: `parse_summary()`,
  `validate_summary()`, `SummaryValidationResult`, constantes
  (`ACCEPTED_STATUSES`, `SUMMARY_HEADING`, `REQUIRED_FIELDS`). Validação
  estruturada (ok/erros/campos) reutilizável pelo daemon.

Atribuição/licença: lógica de validação adaptada de
`~/workspace/analises/opencode-orchestrator/scripts/validate-subagent-summary.py`
(MIT License, Copyright (c) 2026 Lucinei). O arquivo de origem não foi
modificado.

## Resultado da suíte canônica

Comando executado:
`python3 -m unittest discover -s tests -v`

Diretório de execução:
`/home/hatch/workspace/prototipo-agente`

Status final: **100% verde — 50 testes, 0 falhas, 0 erros** (Ran 50 tests, OK).
Regressão completa reexecutada após a implementação.

## Plano de commit/fase

Git está configurado no workspace. Commit da fase:
`feat(fase-7): contrato e validador de resumo de subagente`

Versionamento SemVer da fase: `v0.7.0` (incremento de funcionalidade, série 0.x).
