---
name: Decisão (gate)
about: Decisão com opções, critérios e prazo (regra global Dev-Lucinei/planejamento#34) — só o mantenedor decide
title: "[decisao] Escopo curto: ação ou objeto"
labels: ["decisao", "gate:aguardando-decisao"]
assignees: ""
---

<!-- Título: [tipo] Escopo: ação, máx. 80 caracteres, sem ponto final/emoji. Descrição autossuficiente: leitor externo decide sem abrir chat. -->
<!-- Tipos válidos do board (prefixo do título = Type): decisao, tarefa, proposta, investigacao, revisao, estudo. Ideia futura/aguardando adoção: Status Draft na Central (título limpo, sem [draft] nem aviso no corpo), sem label gate:aguardando-decisao salvo decisão nomeada, fora de fila de execução.
     Título bom: [tarefa] Curso_Python: corrigir 9 defeitos do python-avancado
     Título ruim: [TAMAKOSHI] coisas para fazer depois (autor não é tipo; ação vaga; sem escopo) -->
<!-- Codinomes: [TAMAKOSHI] [REMOTO] [LOCAL] [LUCINEI] [MUSE] — assinar título/corpo/comentários. -->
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

## Contexto
<!-- 2-5 linhas: objeto em uma frase, estado atual insuficiente, gatilho de agora. -->

## Pergunta
<!-- Uma pergunta binária ou de escolha, uma frase. -->

## Opções
<!-- EXEMPLO preenchido (apagar ao usar): Opção A — Fila de contratos primeiro / Ação: [REMOTO] consome contratos já aprovados ao ficar ocioso / Consequência: despacho manual cai; gate preservado porque só contrato aprovado entra / Custo: 1 sessão de implementação + auditoria / Risco: baixo — fila vazia não executa nada. Consequência de não decidir: despacho manual continua, ~3 cobranças de estado por tarefa longa. Prazo: 2026-12-25. -->
#### Opção A — <nome curto>
- **Ação:**
- **Consequência:**
- **Custo:**
- **Risco:** alto/médio/baixo + risco em uma frase

#### Opção B — <nome curto>
- **Ação:**
- **Consequência:**
- **Custo:**
- **Risco:** alto/médio/baixo + risco em uma frase

## Recomendação de quem abriu
<!-- Qual opção, e por quê, com evidência. Recomendação não é decisão do mantenedor. -->

## Critérios de decisão
- [ ] Critério verificável 1
- [ ] Critério verificável 2

## Consequência de não decidir
<!-- Quantificada: dias de bloqueio e desde quando, o que está parado, risco de retrabalho com arquivo/módulo nomeado. -->

## Prazo
<!-- Data ISO ou: sem prazo definido — motivo: <razão> -->

## Rastreabilidade
- Issue/PR/branch/commit-base: org/repo#número

## Decisão (preencher ao decidir)
- Decidido por: · Data: · Escolha: · Justificativa:
