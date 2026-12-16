# Fase 6 — Retenção e limpeza de sessões antigas

## Requisitos considerados

Fontes consultadas (precedência conforme `home/AGENTS.md`): instruções do
sistema/desenvolvedor, `PROMPT-SDD-TDD.md`, `README.md` (próximo passo
"Retenção e limpeza de sessões antigas em `home/agents/`") e pedido explícito
da fase. Contexto operacional consultado: `home/AGENTS.md`, `home/IDENTITY.md`,
`home/SOUL.md`, `home/USER.md`, `home/MEMORY.md` (sem conflito com o escopo).

Requisitos da fase (conforme pedido):
- política configurável por idade e/ou quantidade;
- nunca apagar a sessão ativa;
- dry-run por padrão ou comando explícito de limpeza;
- testes antes da implementação;
- suíte canônica 100% verde ao final;
- relatório `FASE-6.md` e `README.md` atualizado;
- não inicializar git.

Lacuna/decisão registrada (sem inventar requisito fora das fontes): "sessão
ativa" foi tratada de forma conservadora — o daemon protege sessões carregadas
em memória (`self._sessions`) e a CLI protege o `--session` informado (padrão
`default`). Sem política informada (`max_age_days` e `max_count` ausentes),
nenhuma sessão é candidata (evita remoção acidental).

## Testes criados/alterados antes da implementação

Arquivo novo: `tests/test_fase6.py` (10 testes).

Cobertura:
- `list_session_dirs` lista sessões persistidas com metadados;
- dry-run é o padrão e não apaga nada;
- `apply=True` remove apenas candidatas;
- sessão ativa nunca é apagada (proteção explícita);
- política por quantidade mantém as N mais recentes;
- política combinada por idade e/ou quantidade (união dos critérios);
- sem política configurada, nada é removido;
- integração com `AgentDaemon.cleanup_sessions` protege sessões carregadas;
- CLI `cleanup` é dry-run por padrão, `--apply` executa e `--session` protege a sessão nomeada.

Evidência TDD (vermelho): antes da implementação, a execução de
`python3 -m unittest tests.test_fase6 -v` falhou com
`ImportError: cannot import name 'cleanup_sessions' from 'prototype_agent.core'`
(1 erro de import). Após a implementação, os 10 testes passaram.

## Implementação mínima

- `prototype_agent/core.py`: `list_session_dirs()` e `cleanup_sessions()` com
  política por `max_age_days` e/ou `max_count`, proteção de sessões ativas,
  dry-run por padrão (`apply=False`) e remoção real só com `apply=True`.
  Critério de idade usa `updated_at` do `sessions.json` (fallback para
  `created_at`/mtime); sem data conhecida, a sessão não é removida por idade
  (conservador).
- `prototype_agent/daemon.py`: método `cleanup_sessions()` que delega ao core
  e sempre protege as sessões carregadas em memória.
- `prototype_agent/cli.py`: subcomando `cleanup` (`--max-age-days`,
  `--max-count`, `--apply`, `--session`) com saída JSON; dry-run por padrão.
- `README.md`: comando de limpeza documentado, item adicionado em "O que já
  funciona" e próximo passo de retenção removido da lista.

## Resultado da suíte canônica

Comando executado:
`python3 -m unittest discover -s tests -v`

Diretório de execução:
`/home/hatch/workspace/prototipo-agente`

Status final: **100% verde — 36 testes, 0 falhas, 0 erros** (Ran 36 tests, OK).
Regressão completa reexecutada após a implementação e após ajustes de
documentação.

## Plano de commit/fase

No início da execução não havia evidência de repositório git no workspace
(o prompt do ambiente indicava "Is directory a git repo: no" e o `ls -la`
inicial não mostrou `.git`). Durante a execução, passou a existir um diretório
`.git` no workspace (não inicializado por comando desta fase). Em conformidade
com o requisito "Não inicialize git", **nenhum `git init`, `git add` ou
`git commit` foi executado** por esta fase.

Plano registrado (evidência, quando o versionamento for adotado):
- Commit proposto: `feat(fase-6): retencao e limpeza de sessoes antigas`
- Versionamento SemVer proposto: `v0.7.0` (incremento de funcionalidade,
  compatível com a série 0.x do protótipo).
