# Fase 1 — Cobertura dos requisitos documentados

## Requisitos considerados

Fontes consultadas antes de codar, nesta ordem de precedência
(`home/AGENTS.md`): segurança do sistema, `home/AGENTS.md`,
`home/IDENTITY.md`, `home/SOUL.md`, `home/USER.md`, `home/MEMORY.md`,
síntese de alinhamento e snapshots. Fonte principal de requisitos:
`README.md`.

Requisitos da fase, rastreados ao README:

- Cérebro OpenCode com continuidade de sessão: mapeamento persistido em
  `home/state/opencode-sessions.json`, `--session <id>` nas mensagens
  seguintes, contexto completo só na primeira mensagem.
- API HTTP local: `GET /api/status` e `POST /api/chat`.
- Executor restrito: lista permitida, sem shell, diretório restrito —
  incluindo negação de caminhos absolutos e `..`.
- Heartbeat e agendamentos simples via `config/schedules.json`.
- Erro claro quando o binário do OpenCode não existe.
- Síntese de alinhamento ausente não quebra o carregamento de contexto.

Lacuna declarada: `home/dreams/alignment/derived/ALIGNMENT_SYNTHESIS.md`
não existe neste snapshot. O comportamento esperado, pelo código e pela
precedência, é ignorar a síntese ausente sem erro. Nenhum requisito novo
foi inventado fora das fontes.

## Testes criados antes da implementação

Arquivo: `tests/test_fase1.py` (6 testes novos).

- Continuidade do OpenCode com binário falso: primeira chamada envia
  contexto, segunda reutiliza `--session ses_fake` e envia só a mensagem
  nova; mapeamento persistido conferido.
- Binário do OpenCode ausente levanta erro claro.
- Endpoints HTTP `/api/status` e `/api/chat` respondem corretamente.
- Executor nega `ls /etc` e `ls ../`.
- Heartbeat reporta agendamento vencido e ignora o que não venceu.
- Contexto carrega sem a síntese de alinhamento.

Evidência TDD (vermelho): ao rodar a suíte com os testes novos, houve
1 erro de importação — `make_server` ainda não existia em
`prototype_agent/daemon.py` — com os 7 testes anteriores verdes.

## Implementação mínima

- `prototype_agent/daemon.py`: extraído `make_server(daemon, host, port)`,
  que constrói e devolve o servidor HTTP sem bloqueá-lo; `serve()` passou
  a usar `make_server()` mantendo heartbeat e comportamento anteriores.
- Nenhuma outra mudança de comportamento foi necessária: os demais
  requisitos já estavam implementados e agora estão cobertos por testes.

## Resultado da suíte canônica

Comando: `python3 -m unittest discover -s tests -v`
Diretório: `/home/hatch/workspace/prototipo-agente`
Resultado: **100% verde — 13 testes, 0 falhas, 0 erros.**

Regressão da fase: suíte reexecutada ao final, mesmo resultado.

## Plano de commit/fase

Git **não está configurado** neste projeto (não é repositório git).
Nenhum `git commit` foi executado. Plano registrado neste documento
como evidência:

- Commit proposto: `feat(fase-1): cobrir continuidade do OpenCode, API HTTP e guardrails com testes`
- Versionamento proposto: SemVer `v0.2.0` ao adotar git.
