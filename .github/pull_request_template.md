<!-- Regra global de descrição: Dev-Lucinei/planejamento#34. Título [tipo] Escopo: ação, máx. 80 caracteres. -->
<!-- Codinomes: [TAMAKOSHI] [REMOTO] [LOCAL] [LUCINEI] [MUSE] — assinar título/corpo/comentários. -->
<!-- Abra como DRAFT. Só tire do draft com CI verde, threads resolvidas e veredito válido para o head atual. Merge é Classe C do mantenedor. -->
<!-- Não colar segredos, tokens, credenciais ou logs sensíveis. -->

## Para decisão
<!-- Resumo que o app Gerenciador carrega da última postagem (Lucinei, 2026-12-21): preencher os 5 campos curtos, conjunto até ~380 caracteres; detalhe fica abaixo da tag. Sem decisão pendente, escrever "nenhuma — motivo". -->
<!-- gerenciador:decisao -->
- **Contexto:** <objeto e estado em 1 frase curta>
- **Veredito:** <estado/veredito atual em 1 frase curta>
- **Decisão pendente:** <decisão nomeada do mantenedor, ou "nenhuma — motivo curto">
- **Opções:** <A: ação curta; B: ação curta — ou "nenhuma, só execução/auditoria">
- **Próximo passo:** <ação>. Dono: <nome>. Gatilho: <condição>.
<!-- /gerenciador:decisao -->

## O que e por quê
<!-- 2-5 linhas: problema e escolha feita. -->

## Como
<!-- Decisões não óbvias; o que foi deliberadamente NÃO feito. -->

## Escopo
- Inclui:
- Não inclui:
- Arquivos alterados (conferir contra a allowlist do contrato):

## Verificação
<!-- EXEMPLO preenchido (apagar ao usar):
- [x] Testes: .venv/bin/python -m pytest projects/testes -q — 502 passed, 0 failed, 33 skipped (meta-exercícios needs_verification), exit 0
- [x] Cobertura: .venv/bin/python -m pytest --cov=projects -q — 93% (4858 statements, 346 missing), mínimo 90%
- [x] Lint: python scripts/lint.py — exit 0
Repo só de docs: escrever "Testes/Cobertura: não se aplica — repo sem código executável; verificação foi releitura do diff e links conferidos", nunca deixar vazio nem só "N/A". -->
<!-- Comandos executados, exit codes, contagens E nomes de falhos/skipped. "Testes passam" sem número não é evidência. -->
- [ ] Testes: <comando> — <resultado: N passed, M failed (nomes), K skipped (nomes), exit code>
- [ ] Lint/typecheck: <comando> — <resultado>
- [ ] Cobertura: <comando> — <percentual, mínimo 90%, com evidência>
- [ ] Checks obrigatórios no head atual: verdes
- [ ] Revisado manualmente: <o que foi conferido>
- Head auditado: `<sha curto>` · Base: `main @ <sha curto>`

## Critérios de aceite
- [ ] 1.
- [ ] 2.

## Lacunas e ressalvas
<!-- O que não foi provado, não foi feito ou ficou para depois. Declarar é obrigatório; esconder é defeito. -->

## Impacto e risco
- Breaking change: sim/não
- Rollback: <como reverter em 1 passo>

## Stop de publicação
- [ ] Sem push/PR/comentário além do autorizado no contrato
- [ ] Nenhum segredo/token/log sensível em código, fixture, log ou comentário
- [ ] Proibido `--no-verify`; gates/hooks respeitados
- [ ] Quem executou não é quem audita; quem publica não audita; merge aguarda decisão Classe C do mantenedor

## Rastreabilidade
- Issue: org/repo#número
- Decisão associada: org/repo#número
- Branch: <nome>
