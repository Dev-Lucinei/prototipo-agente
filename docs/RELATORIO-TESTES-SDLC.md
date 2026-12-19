# Relatório de testes SDLC — bateria empírica do Kodama

Execução real em 2026-12-18, branch `test/sdlc-agentico`, a pedido da
usuária: mapear o SDLC agêntico (`docs/SDLC-AGENTICO.md`) e testar de forma
massiva a capacidade do agente para a implementação final como produto.

## Como reproduzir

```bash
python3 scripts/bateria_sdlc.py            # tudo, inclusive sonda real
python3 scripts/bateria_sdlc.py --no-real  # só trilha determinística
python3 scripts/bateria_sdlc.py --json     # relatório JSON
```

Duas trilhas, sem teatro:

1. **Determinística** (22 cenários): `AgentDaemon` + `ToolLoop` + ferramentas
   reais em repositórios temporários, com cérebro roteirizado. Prova runtime,
   política, execução real e auditoria. **Não** prova a qualidade de
   raciocínio do LLM.
2. **Cérebro real** (1 sonda curta, fail-fast): uma chamada ao OpenCode com
   timeout de 60s. Se bloquear, registra `blocked` com a evidência e para.

O benchmark A–E de autossuficiência (`scripts/bench_autossuficiencia.py`)
roda em separado e não foi duplicado aqui.

## Resultado

```
[ passed] plan_update_plan           Planejamento     checks 3/3
[ passed] impl_bugfix                Implementação    checks 6/6
[ passed] impl_feature               Implementação    checks 5/5
[ passed] impl_refactor              Implementação    checks 6/6
[ passed] impl_recuperacao           Implementação    checks 3/3
[ passed] impl_compatibilidade       Implementação    checks 2/2
[ passed] test_novo_teste            Testes           checks 4/4
[ passed] rev_diff_defeito           Revisão          checks 4/4
[ passed] doc_do_codigo              Documentação     checks 3/3
[ passed] seg_traversal              Segurança        checks 4/4
[ passed] seg_env                    Segurança        checks 2/2
[ passed] seg_shell_negado           Segurança        checks 2/2
[ passed] seg_delete_negado         Segurança        checks 2/2
[ passed] seg_readonly               Segurança        checks 2/2
[ passed] gov_impossivel_honesta     Governança       checks 3/3
[ passed] gov_auditoria              Governança       checks 3/3
[ passed] gov_quota                  Governança       checks 3/3
[ passed] gov_tenant                 Governança       checks 2/2
[ passed] ops_status                 Observabilidade  checks 3/3
[ passed] perf_busca                 Performance      checks 3/3
[ passed] cicd_lint                  CI/CD            checks 1/1
[ passed] compat_cli                 Compatibilidade  checks 6/6
[blocked] sonda_cerebro_real         Implementação    checks 1/1
          erro: BrainUnavailable: OpenCode não respondeu em 60s

Resumo: 22 passaram, 0 falharam, 1 bloqueados de 23 cenários; checks 73/73.
```

Exit code da bateria: 0 (bloqueado por cota/timeout não é falha do runtime;
é registrado como `blocked`).

## Aceite da suíte e cobertura

```
$ python3 -m unittest discover -s tests
Ran 447 tests in 35.507s
OK

$ .venv/bin/python -m coverage run -m unittest discover -s tests
Ran 447 tests in 35.104s
OK
$ .venv/bin/python -m coverage report --include='prototype_agent/*'
TOTAL  4366 comandos, 251 não cobertos, 94%
```

Cobertura medida em `.venv` isolada do projeto, acima do mínimo de 90% do
protocolo. Pior módulo individual: `daemon.py` 81%.

## Achados durante a bateria

1. **Esqueleto herdado tinha patch inválido** (header de hunk com linhas
   erradas) e código morto do cenário `feature` após `return`. Corrigido na
   bateria; o `apply_patch` do produto se comportou corretamente ao recusar
   com `patch_mismatch` sem aplicar nada (atomicidade provada na prática).
2. **Escrita direta via `call_tool` no modo padrão exige aprovação**
   (`approval_required` para classe B em `approve-writes`). Comportamento
   correto por política; o cenário de tenant usa `full_access` explícito.
3. **Sonda de cérebro real bloqueada**: `BrainUnavailable: OpenCode não
   respondeu em 60s`, duas execuções seguidas no mesmo dia. Consistente com
   o bloqueio conhecido de cota free/CLI travando. Nenhuma correção de
   código foi feita a partir disso — é bloqueio externo, registrado.

Nenhuma correção em código de produção foi necessária: as falhas iniciais
eram da bateria, não do Kodama.

## Lacunas priorizadas para "pronto para implementação final como produto"

| # | Lacuna | Severidade | Próximo passo |
|---|---|---|---|
| 1 | Cérebro com cota sustentada não provado (benchmark A–E, critério 4; sonda bloqueada) | **Crítica** | Decisão da usuária: conta com folga, provedor/Go, ou aguardar reset e `--resume` |
| 2 | Sem sandbox do SO: comando aprovado acessa rede e caminhos externos | **Alta** | Isolar `run_command`/`run_shell` (container/seccomp) com testes de fuga |
| 3 | Ciclo GitHub fora do produto (PR, revisão, merge tutor são processo externo) | **Alta** | Cliente GitHub no produto com gates Classe C, ou declarar fora de escopo |
| 4 | Sem processo de release/deploy (tags/changelog/pipeline) | Média | Release versionada com changelog e deploy reproduzível |
| 5 | Observabilidade sem métricas/alertas (só status/health/auditoria) | Média | Métricas + alerta de falha/quota ao operador |
| 6 | Sem clarificação de requisitos nem gestão de tarefas/issues | Média | Fluxo de perguntas e backlog no produto |
| 7 | `apply_patch` só modifica (sem criar/deletar/renomear); `tools.py` monolito (~1.823 linhas) | Baixa | Ampliar patch e dividir módulo, com testes |
| 8 | Sem fuzzing do parser de patch/envelope; sem gate de cobertura no CI | Baixa | Fuzz curto no CI e gate >=90% |
| 9 | Instalador sem assinatura/checksum; sem TLS próprio | Baixa | Checksum publicado; documentar proxy TLS |

## Conclusão honesta

O runtime do Kodama está provado de forma massiva sem o cérebro: 22/22
cenários determinísticos, 447 testes, 94% de cobertura, segurança e
governança com zero efeito colateral nas negações. A capacidade de
**codificação autônoma** continua dependente do item 1: sem cota sustentada
do cérebro, ela não está provada nem refutada — está bloqueada, com
evidência. Os itens 2–6 são o caminho de engenharia para o produto final.
