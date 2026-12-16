# Fase 8 — Policy gate de autonomia A/B/C

## Requisitos considerados

Fontes consultadas (precedência conforme `home/AGENTS.md`): instruções do
sistema/desenvolvedor, `PROMPT-SDD-TDD.md`, `README.md`,
`~/workspace/analises/ANALISE-OPENCODE-ORCHESTRATOR.md` (seções 5, 8 Fase B) e
pedido explícito da fase. Contexto operacional consultado: `home/AGENTS.md`,
`home/IDENTITY.md`, `home/SOUL.md`, `home/USER.md`, `home/MEMORY.md`.

Requisitos da fase:
- policy gate de autonomia A/B/C com enforcement no daemon/executor, não só documental;
- classe C exige aprovação explícita;
- registrar decisão.

## SDD

Classificação mínima (conservadora):
- **A (automática):** leitura/consulta segura (`chat`, `status`, `/memoria`).
- **B (automática, auditada):** escrita local reversível (`/lembrar`) e execução
  local limitada (`/shell` com comando na allowlist).
- **C (bloqueada sem aprovação explícita):** comando `/shell` fora da allowlist,
  comando inválido/vazio, ou ação desconhecida/externa.

Enforcement em camadas: o daemon avalia a política antes de despachar; classe C
é bloqueada, gera `approval_id` pendente e só prossegue após `approve()` explícito
(registrado). O executor mantém enforcement próprio de allowlist/paths (defesa
em profundidade).

Auditoria: `state/policy-decisions.jsonl` (JSONL, append-only), sem conteúdo
sensível da conversa/memória (nota de `/lembrar` não é registrada).

## Testes criados/alterados antes da implementação

Arquivo novo: `tests/test_fase8.py` (11 testes).

Cobertura:
- classificação A/B/C (`evaluate_action`);
- shell allowlisted = B; shell fora da allowlist = C; ação externa desconhecida = C;
- daemon bloqueia C, registra decisão e exige aprovação explícita;
- daemon permite A/B e registra decisão;
- fluxo de aprovação explícita (pending -> approve -> allowed_by_approval com `approval_id`);
- log não contém conteúdo sensível de `/lembrar`;
- `approve()` de id desconhecido retorna falso.

Evidência TDD (vermelho): antes da implementação,
`python3 -m unittest tests.test_fase8 -v` falhou com
`ModuleNotFoundError: No module named 'prototype_agent.policy'`.

## Implementação mínima

- `prototype_agent/policy.py`: `ActionClass`, `PolicyDecision`,
  `evaluate_action()`, `PolicyGate`.
- `prototype_agent/daemon.py`: avaliação de política em `_dispatch()`, registro em
  `state/policy-decisions.jsonl`, `pending_approvals()`, `approve()`, parâmetro
  opcional `approved_id` em `chat()` (compatível).

## Resultado da suíte canônica

Comando executado:
`python3 -m unittest discover -s tests -v`

Diretório de execução:
`/home/hatch/workspace/prototipo-agente`

Status final: **100% verde — 61 testes, 0 falhas, 0 erros** (Ran 61 tests, OK).
Regressão completa reexecutada após a implementação e antes do commit.

## Plano de commit/fase

Git está configurado no workspace. Commit da fase:
`feat(fase-8): policy gate de autonomia A/B/C com enforcement`

Versionamento SemVer da fase: `v0.8.0`.
