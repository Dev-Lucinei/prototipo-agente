# Fase 10 — Delegação real a subagente OpenCode (API local)

## Requisitos considerados

Fontes consultadas (precedência conforme `home/AGENTS.md`): instruções do
sistema/desenvolvedor, `PROMPT-SDD-TDD.md`, `README.md`,
`~/workspace/analises/ANALISE-OPENCODE-ORCHESTRATOR.md` (seções 5, 8 Fase D) e
pedido explícito da fase. Contexto operacional consultado: `home/AGENTS.md`,
`home/IDENTITY.md`, `home/SOUL.md`, `home/USER.md`, `home/MEMORY.md`.

Requisitos da fase:
- delegação real a subagente OpenCode via API do servidor local
  (`POST /api/session` e `POST /api/session/{id}/prompt`);
- contrato da Fase 7, gate da Fase 8, eventos da Fase 9;
- timeout e auditoria;
- testes com servidor falso; não depender de rede nos testes.

## SDD

Fluxo:
1. Policy gate avalia ação `delegation` (classe B por padrão, auditada; C exige
   aprovação explícita). Bloqueio registra decisão e evento e não chama servidor.
2. Cliente HTTP stdlib cria sessão (`POST /api/session`) e envia prompt
   (`POST /api/session/{id}/prompt`) com timeout configurável.
3. Resposta textual é validada pelo contrato de resumo (Fase 7). `done != accepted`.
4. Evento unificado registra `delegation` (started/blocked) e `subagent_result`
   (accepted/rejected, sem conteúdo sensível).

## Testes criados/alterados antes da implementação

Arquivo novo: `tests/test_fase10.py` (8 testes).

Cobertura:
- cliente cria sessão e envia prompt nos endpoints corretos;
- resumo válido aceito (`done` com evidência);
- resumo inválido/incompleto rejeitado;
- `accepted` rejeitado (regra `done != accepted`);
- timeout retorna erro estruturado;
- integração daemon: gate consultado, eventos `delegation`/`subagent_result` registrados;
- integração daemon: resumo inválido rejeitado e auditado;
- integração daemon: bloqueio por policy C não chama servidor.

Evidência TDD (vermelho): antes da implementação,
`python3 -m unittest tests.test_fase10 -v` falhou com
`ModuleNotFoundError: No module named 'prototype_agent.delegation'`.

## Implementação mínima

- `prototype_agent/delegation.py`: `OpenCodeDelegationClient` (stdlib
  `urllib.request`), `DelegationResult`, validação pelo contrato de resumo,
  timeout/erros estruturados.
- `prototype_agent/daemon.py`: `delegate_task()` com policy gate, auditoria e
  eventos.
- `prototype_agent/policy.py`: classificação explícita de `delegation/subagent`
  como classe B (auditada), mantendo possibilidade de bloqueio C por policy.

## Resultado da suíte canônica

Comando executado:
`python3 -m unittest discover -s tests -v`

Diretório de execução:
`/home/hatch/workspace/prototipo-agente`

Status final: **100% verde — 78 testes, 0 falhas, 0 erros** (Ran 78 tests, OK).
Regressão completa reexecutada após a implementação e antes do commit.

## Plano de commit/fase

Git está configurado no workspace. Commit da fase:
`feat(fase-10): delegacao real a subagente OpenCode via API local`

Versionamento SemVer da fase: `v1.0.0` (marco de capacidade completa do ciclo
contrato + gate + eventos + delegação real).
