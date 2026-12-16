# Fase 6 — Retenção e limpeza de sessões antigas

## Requisitos considerados

Fontes: `README.md`, `home/AGENTS.md`, arquivos de contexto e a
análise do agente OpenCode na sessão “Estrutura do repositório”
(2026-12-15), que apontou transcrição sem poda/retenção como lacuna.

- Política configurável por idade (`--max-age-days`) e/ou quantidade
  (`--max-count`, mantém as mais recentes).
- Nunca apagar a sessão ativa/carregada.
- Dry-run por padrão; remoção só com `--apply` explícito.
- Sem política definida, nada é removido.

## Testes e implementação

Arquivo: `tests/test_fase6.py` (10 testes novos). A fase começou
delegada ao agente OpenCode; a auditoria encontrou um teste com
expectativa incorreta de recência no caso combinado idade+quantidade,
corrigido para `max_count=1` sem mudar o comportamento implementado.

Implementação: `cleanup_sessions()` e `list_session_dirs()` em
`prototype_agent/core.py`, método no daemon protegendo sessões
carregadas e subcomando `cleanup` na CLI.

## Versionamento

Git inicializado nesta fase a pedido da usuária, para não perder o
trabalho: commit inicial `c420795` com fases 1–5 e checkpoint WIP da
fase 6 (tag `checkpoint-2026-12-16-fase6-wip`), seguido do commit de
fechamento da fase 6 com tag `v0.6.0`. `.gitignore` exclui
`__pycache__`, estado de runtime (`home/state/`, `home/agents/`) e zips.

## Resultado da suíte canônica

Comando: `python3 -m unittest discover -s tests -v`
Diretório: `/home/hatch/workspace/prototipo-agente`
Resultado: **100% verde — 36 testes, 0 falhas, 0 erros.**
