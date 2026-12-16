# Fase 9 — Event log unificado

## Requisitos considerados

Fontes consultadas (precedência conforme `home/AGENTS.md`): instruções do
sistema/desenvolvedor, `PROMPT-SDD-TDD.md`, `README.md`,
`~/workspace/analises/ANALISE-OPENCODE-ORCHESTRATOR.md` (seções 5, 8 Fase C) e
pedido explícito da fase. Contexto operacional consultado: `home/AGENTS.md`,
`home/IDENTITY.md`, `home/SOUL.md`, `home/USER.md`, `home/MEMORY.md`.

Requisitos da fase:
- event log unificado JSONL (delegações, gates, cérebro, cleanup);
- idempotência;
- resumo consultável;
- sem conteúdo sensível da conversa.

## SDD

Formato: `state/events.jsonl` (append-only), um evento por linha. Campos
mínimos: `ts`, `event_id`, `event_type` + payload seguro. Tipos previstos:
`brain_attempt`, `policy_decision`, `cleanup`, `delegation`, `subagent_result`,
`gate_decision`.

Idempotência: `append(..., event_id=...)` ignora duplicatas (retorna `None`).
Chaves sensíveis são filtradas (`content`, `prompt`, `message`, `note`, `text`,
`messages`, `system`, `stdout`, `stderr`, `raw`).

Resumo consultável: `EventLog.summary()` agrega totais por tipo e por
desfecho/decisão.

Compatibilidade: `brain-log.jsonl` e `policy-decisions.jsonl` permanecem
(compatibilidade com fases anteriores/testes); o log unificado recebe os mesmos
eventos.

## Testes criados/alterados antes da implementação

Arquivo novo: `tests/test_fase9.py` (9 testes).

Cobertura:
- append grava campos obrigatórios;
- idempotência por `event_id`;
- resumo por tipo/desfecho;
- falha de I/O não levanta exceção;
- filtro de chaves sensíveis;
- cleanup registra evento no log unificado;
- policy decision aparece no log unificado;
- brain attempt aparece no log unificado (via `OpenCodeBrain.event_log`);
- log unificado não contém conteúdo de conversa/memória.

Evidência TDD (vermelho): antes da implementação,
`python3 -m unittest tests.test_fase9 -v` falhou com
`ModuleNotFoundError: No module named 'prototype_agent.events'`.

## Implementação mínima

- `prototype_agent/events.py`: `EventLog` (`append`, `iter_events`, `summary`,
  idempotência, scrub de campos sensíveis).
- `prototype_agent/model.py`: `OpenCodeBrain` aceita `event_log` opcional e
  registra `brain_attempt` no log unificado.
- `prototype_agent/daemon.py`: cria `EventLog`, conecta ao cérebro, registra
  `policy_decision` e `cleanup`.

## Resultado da suíte canônica

Comando executado:
`python3 -m unittest discover -s tests -v`

Diretório de execução:
`/home/hatch/workspace/prototipo-agente`

Status final: **100% verde — 70 testes, 0 falhas, 0 erros** (Ran 70 tests, OK).
Regressão completa reexecutada após a implementação e antes do commit.

## Plano de commit/fase

Git está configurado no workspace. Commit da fase:
`feat(fase-9): event log unificado com idempotencia e resumo`

Versionamento SemVer da fase: `v0.9.0`.
