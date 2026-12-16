# Fase 4 — Rotação de modelos free sob limite e timeout

## Requisitos considerados

Fontes: `README.md`, `home/AGENTS.md` e arquivos de contexto, na
precedência de `home/AGENTS.md`. Evidência nova do ambiente em
2026-12-15 à noite:

- Sessão criada pela usuária na interface web do OpenCode
  (`ses_d83502108ffeG6Dxjmhcwsumju`, modelo `subq-savant-1.4-free`,
  pedido “Analise o projeto”) falhou com `provider.free-limit`
  (HTTP 429, `retryAfterMs` de 4.321.000 ms, cerca de 72 minutos).
- Reenvio na mesma sessão com `big-pickle` estourou 240s sem saída.
- Nova sessão web com `iceman-free` ficou ocupada com zero tokens.
- `doctor`: OpenCode v2.5.1 instalado, 10 modelos free, sem
  autenticação (`ready: false`).

Requisito da fase: quando um modelo free atinge limite ou trava, o
cérebro tenta o próximo modelo configurado em vez de falhar a
conversa inteira.

## Testes criados antes da implementação

Arquivo: `tests/test_fase4.py` (3 testes novos), com binário falso
que simula limite free, travamento e sucesso por modelo.

Evidência TDD (vermelho): os 3 testes falharam porque
`OpenCodeBrain` ainda não aceitava `models`; os 19 anteriores
seguiram verdes.

## Implementação mínima

- `prototype_agent/model.py`: parâmetro `models` e variável
  `OPENCODE_MODELS` (lista separada por vírgula, tentada em ordem);
  `OPENCODE_MODEL` continua valendo como modelo único; erro, exit
  não-zero e timeout passam ao próximo modelo; se todos falharem,
  o último erro é propagado; o mapeamento de sessão só é gravado
  em sucesso.
- `README.md`: variável `OPENCODE_MODELS` documentada.

## Resultado da suíte canônica

Comando: `python3 -m unittest discover -s tests -v`
Diretório: `/home/hatch/workspace/prototipo-agente`
Resultado: **100% verde — 22 testes, 0 falhas, 0 erros.**
Regressão reexecutada ao final da fase, mesmo resultado.

## Plano de commit/fase

Git **não está configurado** neste projeto. Nenhum `git commit` foi
executado. Plano registrado neste documento como evidência:

- Commit proposto: `feat(fase-4): rotacionar modelos free sob limite e timeout`
- Versionamento proposto: SemVer `v0.5.0` ao adotar git.

## Bloqueio restante

A rotação mitiga limite por modelo, mas não substitui autenticação:
sem login/API key, os modelos free seguem sujeitos a limite e fila.
Delegar tarefas pesadas aos agentes free continua dependendo de
credencial da usuária no OpenCode.
