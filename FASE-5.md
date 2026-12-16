# Fase 5 — Observabilidade e auditoria do cérebro

## Requisitos considerados

Fontes: `README.md` (próximo passo documentado: "Observabilidade:
logs estruturados do daemon e do cérebro") e o pedido da usuária de
orquestrar os agentes free e só auditar. Sem registro por tentativa,
não há como auditar qual modelo falhou, travou ou respondeu — nem
medir a rotação da Fase 4.

Requisito da fase: cada tentativa do cérebro fica registrada com
modelo, desfecho e duração, sem vazar conteúdo da conversa, e um
resumo de auditoria conta tentativas por modelo e desfecho.

## Testes criados antes da implementação

Arquivo: `tests/test_fase5.py` (4 testes novos), com binário falso
que simula limite free, travamento e sucesso por modelo:

- rotação registra `error` depois `success`, com modelo, sessão,
  timestamp e duração — e o log não contém mensagem nem contexto;
- timeout é registrado como `timeout`;
- `audit_summary()` conta por desfecho e por modelo;
- sem log, o resumo é vazio (sem erro).

Evidência TDD (vermelho): os 4 testes novos falharam (log inexistente,
`audit_summary` inexistente); os 22 anteriores seguiram verdes.

## Implementação mínima

- `prototype_agent/model.py`: `_log_attempt()` grava JSONL em
  `home/state/brain-log.jsonl` (`ts`, `session_key`, `model`,
  `outcome` em `success|error|timeout`, `duration_ms`, erro truncado
  em 200 caracteres); falha ao gravar o log nunca derruba a conversa.
  `audit_summary()` lê o log e resume tentativas por desfecho/modelo.
- `README.md`: auditoria documentada; observabilidade sai dos
  próximos passos.

## Resultado da suíte canônica

Comando: `python3 -m unittest discover -s tests -v`
Diretório: `/home/hatch/workspace/prototipo-agente`
Resultado: **100% verde — 26 testes, 0 falhas, 0 erros.**

## Plano de commit/fase

Git **não está configurado** neste projeto. Nenhum `git commit` foi
executado. Plano registrado neste documento como evidência:

- Commit proposto: `feat(fase-5): registrar tentativas do cérebro para auditoria`
- Versionamento proposto: SemVer `v0.6.0` ao adotar git.

## Bloqueio restante

Inalterado: sem login/API key, os modelos free seguem sujeitos a
limite e fila. Agora, quando a credencial entrar, cada delegação aos
agentes free já nasce auditável pelo log.
