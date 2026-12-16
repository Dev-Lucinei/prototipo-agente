# Fase 2 — Compatibilidade real com OpenCode v2.5.1 e diagnóstico do cérebro

## Requisitos considerados

Fontes: `README.md`, `home/AGENTS.md` e arquivos de contexto
(`home/IDENTITY.md`, `home/SOUL.md`, `home/USER.md`, `home/MEMORY.md`),
na precedência de `home/AGENTS.md`. Evidência nova do ambiente:
OpenCode v2.5.1 instalado em `/home/hatch/.opencode/bin/opencode`;
`opencode run --help` mostra `--server` (não `--attach`);
`opencode models` lista modelos free; `opencode auth list` retorna
“No authenticated integrations”.

Requisitos da fase:

- Encontrar o binário em `~/.opencode/bin/opencode` quando não está no PATH.
- Usar `--server` para conectar a um `opencode serve` existente,
  mantendo `OPENCODE_ATTACH_URL` como alias aceito.
- Transformar evento de erro do OpenCode em erro claro do cérebro.
- Comando `doctor` para diagnosticar instalação, versão, modelos free
  e autenticação antes de delegar trabalho aos agentes free.

Lacuna/bloqueio declarado: sem autenticação no OpenCode neste ambiente,
os modelos free não responderam nos testes reais — `iceman-free` estourou
180s, `deepseek-v4.1-flash-free` estourou 90s e `muse-ember-1.1-free`
estourou 60s, todos sem saída. Delegar tarefas pesadas aos agentes free
depende de login do usuário no OpenCode; nenhuma credencial foi pedida
nem usada nesta fase.

## Testes criados antes da implementação

Arquivo: `tests/test_fase2.py` (4 testes novos).

- Fallback do binário para `~/.opencode/bin/opencode`.
- Flag `--server` no comando, sem `--attach`.
- Evento de erro JSON vira `BrainUnavailable` com a mensagem.
- `doctor` reporta instalação, versão, modelos free, autenticação e
  prontidão usando binário falso.

Evidência TDD (vermelho): a suíte falhou com erro de importação —
`doctor` e `resolve_opencode_binary` ainda não existiam — com os
13 testes anteriores verdes.

## Implementação mínima

- `prototype_agent/model.py`: `resolve_opencode_binary()`, `doctor()`,
  `parse_opencode_error()`, flag `--server` e
  `OPENCODE_SERVER_URL` com alias `OPENCODE_ATTACH_URL`.
- `prototype_agent/cli.py`: subcomando `doctor`.
- `README.md`: flag e variável atualizadas, uso do `doctor` documentado.

## Capacidades testadas

- Suíte canônica completa, incluindo continuidade de sessão, API HTTP,
  executor restrito, heartbeat, memória e compactação.
- Diagnóstico real: `python3 run.py doctor` reportou binário instalado,
  versão `opencode v2.5.1`, 10 modelos free listados naquele momento,
  `authenticated: false`, `ready: false`.
- Medição local rápida do daemon com cérebro mock: 1.000 status em
  0,034s; 100 buscas de memória via chat em 0,461s; 100 chats mock em
  0,508s. O gargalo do sistema é o cérebro OpenCode, não o daemon.

## Resultado da suíte canônica

Comando: `python3 -m unittest discover -s tests -v`
Diretório: `/home/hatch/workspace/prototipo-agente`
Resultado: **100% verde — 17 testes, 0 falhas, 0 erros.**
Regressão reexecutada ao final da fase, mesmo resultado.

## Plano de commit/fase

Git **não está configurado** neste projeto. Nenhum `git commit` foi
executado. Plano registrado neste documento como evidência:

- Commit proposto: `feat(fase-2): compatibilizar cérebro com OpenCode v2.5.1 e adicionar doctor`
- Versionamento proposto: SemVer `v0.3.0` ao adotar git.
