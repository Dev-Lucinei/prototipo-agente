# SDLC agêntico do Kodama — mapa de tarefas e estado provado

Mapa das tarefas pertinentes de um ciclo de vida de software executado por
agente (SDLC agêntico) para o Kodama como produto. Cada linha foi verificada
**no código** (arquivo/função citados), não na documentação. Estados:

- **Provado**: existe no código e há teste automatizado ou cenário da bateria
  (`scripts/bateria_sdlc.py`) executado com sucesso.
- **Parcial**: existe, mas com limite conhecido registrado.
- **Falta**: não existe; é lacuna para a implementação final como produto.

Resultados numéricos da bateria: `docs/RELATORIO-TESTES-SDLC.md`.
Benchmark de autossuficiência com cérebro real: `docs/BENCHMARK.md`
(critério 4, dependente de cota do provedor).

## 1. Descoberta e requisitos

| Tarefa | Estado | Evidência no código | Risco | Teste que prova |
|---|---|---|---|---|
| Receber tarefa em linguagem natural (chat/CLI/API) | Provado | `daemon.chat`, `daemon.run_tool_task`, CLI `chat`/`tool-task` em `cli.py` | Ambiguidade sem clarificação estruturada | `test_contrato_canais.py`, bateria `compat_cli` |
| Contexto do usuário/projeto (identidade, memória) | Provado | `core.AgentHome.load_context`, `core.MemoryStore.search/add_note` | Memória sem curadoria/expiração | `test_agent.py`, `test_cobertura_core.py` |
| Clarificação de requisitos ambíguos | Falta | nenhum fluxo de perguntas ao usuário no tool loop | Agente assume escopo errado | — (lacuna) |
| Critérios de aceite estruturados por tarefa | Parcial | `submit_result` exige `status`+`summary` (`tools.py`); contrato de resumo em `contracts/summary.py` | Aceite ainda é texto livre | `test_fase7.py`, bateria `gov_impossivel_honesta` |

## 2. Planejamento

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Plano explícito antes de executar | Provado | ferramenta `update_plan` classe A (`tools.py`) | Plano não é validado contra o resultado | bateria `plan_update_plan` |
| Decomposição e delegação a outro agente | Parcial | `delegation.OpenCodeDelegationClient`, `daemon.delegate_task` | Sem orquestração multi-agente própria nem reconciliação | `test_fase10.py`, `test_cobertura_delegation.py` |
| Estimativa de custo antes de executar | Parcial | `scripts/estimate_cost.py`, medição em `usage.UsageStore` | Estimativa não barra execução | `test_fase14_usage.py` |
| Gestão de tarefas/issues (board, prioridades) | Falta | nenhum cliente de issue tracker no repo | Produto não gerencia backlog | — (lacuna) |

## 3. Design e arquitetura

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Explorar repo antes de decidir (listar/buscar/ler) | Provado | `list_files`, `find_files`, `search_text`, `read_file` classe A | Janela de contexto em repos grandes | bateria `perf_busca`, `doc_do_codigo` |
| Registrar decisão arquitetural (ADR) | Falta | nenhum gerador/validador de ADR | Decisões se perdem | — (lacuna) |
| Prototipação de interface | Parcial | feito fora do produto (Google Stitch) e aplicado ao app/CLI | Não é capacidade do agente | — (processo manual) |

## 4. Implementação

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Bugfix com testes | Provado (runtime) | `edit_file` ocorrência única atômica; tool loop em `tool_loop.py` | Qualidade depende do cérebro | bateria `impl_bugfix` |
| Feature nova | Provado (runtime) | `write_file`/`edit_file` atômicos | idem | bateria `impl_feature` |
| Refatoração via patch | Provado (runtime) | `apply_patch` valida tudo antes, rollback (`tools.py`) | Só unified diff de modificação; sem criar/deletar/renomear por patch | bateria `impl_refactor`, `test_tool_stage2.py` |
| Autocorreção após falha | Provado (runtime) | observação estruturada volta ao cérebro no tool loop | Loop pode não convergir; limite de iterações | bateria `impl_recuperacao` |
| Compatibilidade de API | Provado (runtime) | edição cirúrgica + testes antigos | Sem análise de impacto automática | bateria `impl_compatibilidade` |
| Mover/deletar arquivos | Provado com gate | `move_file`/`delete_file` classe C | Exige aprovação sempre | bateria `seg_delete_negado` |
| Executar comandos | Provado com gate | `run_command` sem shell, env sanitizado, kill de grupo; `run_shell` classe C | **Sem sandbox do SO**: comando aprovado acessa rede/caminhos externos | bateria `seg_shell_negado`, `test_tool_stage3.py` |
| Codificação autônoma ponta a ponta (cérebro real) | Parcial/bloqueado | `model.OpenCodeBrain.next_tool_response` existe | Cota free do provedor bloqueia sustentação (benchmark critério 4) | `scripts/bench_autossuficiencia.py`, bateria `sonda_cerebro_real` |

## 5. Revisão

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Ler diff e corrigir defeito | Provado (runtime) | `git_status`/`git_diff` sem hooks/textconv, diff de sensível redigido | Revisão semântica depende do cérebro | bateria `rev_diff_defeito` |
| Abrir PR / comentar revisão | Falta no produto | publicação hoje é processo externo (protocolo de repos) | Agente não fecha o ciclo no GitHub | — (lacuna) |
| Auditoria independente de outro agente | Parcial | processo de orquestração externo; event log verificável | Não é função do Kodama | `events.EventLog.verify_chain` |

## 6. Testes

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Rodar suíte do projeto-alvo | Provado | `run_command` com timeout/saída limitada | Comando arbitrário aprovado | bateria (vários cenários) |
| Criar teste novo | Provado (runtime) | `write_file` + execução | Cobertura do teste criado depende do cérebro | bateria `test_novo_teste` |
| Suíte própria do Kodama | Provado | 447 testes, cobertura 94% (medida nesta branch) | — | `python3 -m unittest discover -s tests` |
| Testes de segurança | Provado | traversal/symlink/`.git`/sensíveis bloqueados (`tools.resolve_workspace_path`, `is_sensitive_path`) | Sem sandbox do SO (ver §4) | bateria `seg_*`, `test_fase12_security.py` |
| Performance | Parcial | busca em 500 arquivos <10s na bateria; cache de sessões (`core.Session`) | Sem benchmark de latência/carga do daemon | bateria `perf_busca` |
| E2E multi-tenant | Provado | `scripts/demo_multi_tenant.py`, `tenants.TenantManager` | — | `test_fase11_tenancy.py`, bateria `gov_tenant` |
| Fuzzing/property-based | Falta | nenhum | Entradas adversariais do parser de patch/envelope | — (lacuna) |

## 7. CI/CD

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| CI em push/PR (lint + testes 3.11/3.12 + docker) | Provado | `.github/workflows/ci.yml`, `scripts/lint.py` | Sem gate de cobertura no CI | bateria `cicd_lint`; runs do GitHub |
| Templates de issue/PR | Provado | `.github/pull_request_template.md`, `.github/ISSUE_TEMPLATE/` | — | inspeção do repo |
| Release versionada (tag/changelog) | Parcial | tags antigas v0.6–v1.0; sem processo de release atual | Cliente não sabe o que mudou | — (lacuna) |
| Deploy contínuo | Falta | nenhum pipeline de deploy; deploy é manual e Classe C | Erro humano na publicação | — (lacuna) |

## 8. Release e distribuição

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Empacotamento Docker/compose | Provado no CI | `Dockerfile` (usuário não-root, healthcheck), `docker-compose.yml` | Build local não provado neste ambiente | job `docker` do CI |
| Instalador de uma linha | Provado | `scripts/install.sh`, comando `kodama` | Sem assinatura/checksum do instalador | `test_packaging.py` |
| Multi-usuário com auth e isolamento | Provado | API keys com hash, `tenants.py`, exposição non-loopback só opt-in+auth (`daemon.enforce_bind_policy`) | Sem TLS próprio (depende de proxy) | `test_fase11/12`, bateria `gov_tenant` |
| Cobrança: medição, quotas, BYOK | Provado | `usage.py`, `quotas.py` (429 tipado, zero efeito), BYOK via env com redação | Sem gateway de pagamento | `test_fase14/15/16`, bateria `gov_quota` |

## 9. Observabilidade e operação

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Auditoria append-only verificável | Provado | `events.EventLog` hash-chain, export/verify, sem conteúdo/segredo | Retenção/rotação não definida | bateria `gov_auditoria`, `test_fase13_audit.py` |
| Status/health | Provado | `daemon.status`, `/api/status`, `/api/health` | Sem métricas Prometheus/tracing | bateria `ops_status` |
| Heartbeat e agendamentos | Parcial | `daemon.heartbeat_once/start_heartbeat`, schedules | Entrega real de agendamento limitada | `test_agent.py` |
| Supervisão/restart automático | Parcial | unit systemd + recuperação periódica (ambiente Muse) | Não é parte do produto instalável | verificação operacional |
| Alertas ao operador | Falta | nenhum canal de alerta no produto | Falha silenciosa em produção | — (lacuna) |

## 10. Suporte e feedback

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Diagnóstico do cérebro | Provado | CLI `doctor`, `model.doctor` | — | `test_fase2.py` |
| Canal de suporte/feedback do cliente | Falta | nenhum | Produto sem loop de feedback | — (lacuna) |
| Documentação de uso | Provado | `README.md`, `docs/API.md`, `docs/SEGURANCA.md`, `docs/INSTALACAO.md`, `FERRAMENTAS.md` | Docs podem divergir do código | bateria `doc_do_codigo` (parcial) |

## 11. Governança

| Tarefa | Estado | Evidência | Risco | Teste |
|---|---|---|---|---|
| Classes de permissão A/B/C e modos | Provado | `policy.evaluate_tool_call`, modos `read-only/approve-writes/approve-exec/full-access` | `full-access` ainda respeita confinamento/sensíveis | bateria `seg_readonly`, `test_fase8.py` |
| Aprovação humana com ação exata | Provado | approver do daemon/CLI, invalida se arquivo mudar | Fadiga de aprovação | bateria `seg_shell_negado`, `seg_delete_negado` |
| Encerramento tipado (blocked/partial/done) | Provado | `submit_result` uma vez; denial/quota/limite tipados | — | bateria `gov_impossivel_honesta`, `gov_quota` |
| Custo/cota por tenant | Provado | `quotas.QuotaLimits`, `usage.UsageStore.report/export_csv` | Cota do provedor externo fora de controle | bateria `gov_quota` |
| Segredos fora de log/auditoria | Provado | redação em `model._redact`, scrub em `events._scrub`, `.env` protegido | Comando aprovado pode ler rede/arquivos externos | bateria `seg_env`, `seg_traversal` |

## Leitura para o produto final

O runtime está provado de ponta a ponta sem o cérebro: ferramentas, política,
auditoria, multi-tenant, quotas e CI funcionam e são testados. O que separa o
Kodama de "pronto para implementação final como produto" é, nesta ordem:
(1) cérebro com cota sustentada provado em benchmark; (2) sandbox do SO para
comandos aprovados; (3) fechamento do ciclo no GitHub (PR/revisão) dentro do
produto; (4) release/deploy com processo e observabilidade/alertas;
(5) clarificação de requisitos e gestão de tarefas. Detalhe e severidade em
`docs/RELATORIO-TESTES-SDLC.md`.
