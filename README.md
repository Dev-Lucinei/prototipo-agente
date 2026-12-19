# Protótipo de agente pessoal — cérebro OpenCode

> **Produto (multi-tenant, cotas, BYOK e auditoria):** visão de produto em
> `PRODUTO.md`; instalação em `docs/INSTALACAO.md`; segurança e ataques em
> `docs/SEGURANCA.md`; API em `docs/API.md`; custos estimados/BYOK em
> `docs/CUSTOS.md`; benchmark em `docs/BENCHMARK.md`.
>
> Instalação local em um comando (Python 3.11+, stdlib):
> `bash scripts/install.sh --dir "$HOME/kodama"`.
> Demo real multi-tenant/cotas/auditoria: `python3 scripts/demo_multi_tenant.py`.

Protótipo inicial construído a partir da investigação da arquitetura de um
agente pessoal hatch/Muse (Kodama). A divisão é a mesma encontrada lá:

- **Cérebro: OpenCode.** Quem pensa e executa o loop de agente é o OpenCode,
  chamado de forma não interativa com `opencode run --format json`.
- **Daemon coordenador:** este código. Mantém a casa do agente, carrega
  identidade/persona/memória, persiste sessões, oferece canais (CLI e HTTP)
  e roda heartbeat/agendamentos.
- **Executor isolado:** comandos locais só por lista permitida, sem shell,
  com timeout e diretório restrito — equivalente simplificado ao hatch-execd.

## Arquitetura

```
Usuário (CLI / chat web)
        │
Daemon coordenador (prototype_agent/daemon.py)
        ├── Contexto: AGENTS > IDENTITY > SOUL > USER > MEMORY > síntese
        ├── Memória: MEMORY.md + memory/AAAA-MM-DD.md, people/, groups/, topics/
        ├── Sessões: agents/agent-<id>/sessions/*.jsonl + metadados + compactação
        ├── Executor: lista permitida, sem shell, timeout, cwd restrito
        └── Heartbeat/agendamentos: state/heartbeat.json, config/schedules.json
        │
Cérebro: OpenCode (prototype_agent/model.py)
        opencode run --format json [--model provider/model] [--agent nome]
                     [--server URL] [--session <id>] <prompt>
```

A continuidade de conversa é mantida mapeando a sessão do protótipo para o
`sessionID` devolvido pelo OpenCode em `home/state/opencode-sessions.json` e
reutilizando `--session <id>` nas mensagens seguintes. Na primeira mensagem,
o daemon injeta o contexto completo; nas seguintes, envia só a mensagem nova.

## Requisitos

- Python 3.11+ (somente biblioteca padrão)
- OpenCode instalado e configurado com um provedor/modelo
  (`opencode --version`, `opencode auth list`, `opencode models`)

## Início rápido (para terceiros, exemplos testados)

```bash
cd prototipo-agente
export OPENCODE_BIN="$HOME/.opencode/bin/opencode"   # se não estiver no PATH
export OPENCODE_MODELS="opencode/deepseek-v4.1-flash-free,opencode/mimo-v2.6-flash-free,opencode/iceman-free"

# 1) estado e diagnóstico (não gastam cota de modelo)
python3 run.py status
python3 run.py doctor

# 2) ferramentas offline determinísticas (sem chamar modelo/rede)
python3 scripts/demo_tool_layer.py
python3 scripts/demo_e2e_toolloop.py
python3 run.py --brain mock --tool-mode read-only status
python3 run.py --home /tmp/meu-agente --brain mock --tool-mode read-only \
  tool-task "WRITE_FILE path=x.txt content=ok"   # bloqueia tipado, sem efeito

# 3) tarefa real pelo tool loop (cérebro OpenCode + ferramentas reais)
python3 run.py --tool-mode full-access tool-task "liste os arquivos do workspace"
python3 run.py --tool-mode approve-writes tool-task "crie nota.txt com conteúdo ok"
# approve-writes/approve-exec param em aprovação pendente (approval_id) sem efeito
# colateral; aprove via API (GET /api/approvals, POST /api/approvals/approve)
# ou use full-access para execução autônoma local.

# 4) chat web + API local em http://127.0.0.1:8765
python3 run.py serve
# em outro terminal:
curl -s http://127.0.0.1:8765/api/status
curl -s http://127.0.0.1:8765/api/tools
curl -s -X POST http://127.0.0.1:8765/api/tools/call \
  -H 'Content-Type: application/json' \
  -d '{"name":"list_files","args":{"path":"."}}'
# escrita em approve-writes retorna {"ok":false,"error_code":"approval_required",...}:
curl -s -X POST http://127.0.0.1:8765/api/tools/call \
  -H 'Content-Type: application/json' \
  -d '{"name":"write_file","args":{"path":"a.txt","content":"x"}}'
curl -s http://127.0.0.1:8765/api/approvals
curl -s -X POST http://127.0.0.1:8765/api/approvals/approve \
  -H 'Content-Type: application/json' -d '{"approval_id":"apr-..."}'

# 5) uma mensagem pelo terminal (cérebro: OpenCode)
python3 run.py chat "olá, quem é você?"

# 6) retenção de sessões (dry-run por padrão; --apply remove de fato)
python3 run.py cleanup --max-age-days 30 --max-count 50
python3 run.py cleanup --max-age-days 30 --max-count 50 --apply
```

Comandos internos do chat: `/lembrar <texto>`, `/memoria <termo>`,
`/shell <comando>` (requer `--allow-shell`) e `/status`. Todo o resto vai
para o tool loop/OpenCode.

## Configuração do cérebro

Variáveis de ambiente:

| Variável | Uso |
|---|---|
| `OPENCODE_BIN` | caminho do binário (padrão: `opencode` no PATH) |
| `OPENCODE_MODEL` | modelo no formato `provider/model` |
| `OPENCODE_MODELS` | lista de modelos separados por vírgula, tentados em ordem em falha de transporte/hang (cota da conta aborta sem rotacionar) |
| `OPENCODE_DEADLINE` | deadline global em segundos por chamada do cérebro, incluindo rotação (padrão 300) |
| `OPENCODE_AGENT` | agente do OpenCode a usar |
| `OPENCODE_SERVER_URL` | conectar a um `opencode serve` já rodando (`OPENCODE_ATTACH_URL` ainda é aceito) |
| `OPENCODE_STANDALONE=1` | passar `--standalone` ao `opencode run` |
| `OPENCODE_AUTO=1` | passar `--auto` (permissões automáticas; use com cuidado) |

Cérebro honesto (Fase 1): o prompt vai por **stdin** (pipe fechado após a
escrita, fora da linha de comando/`ps`) — herdar stdin aberto pendurava o
`opencode run` até o timeout. Cota da conta (`provider.free-limit`) aborta
na hora com `BrainQuotaExhausted`, sem rotacionar modelos; hang vira
`BrainTimeout`. Cada chamada tem deadline global (`OPENCODE_DEADLINE`,
padrão 300s) independente do nº de modelos, timeout por tentativa de 120s
e kill do grupo de processos no timeout. Cada tentativa registra `started`
e o desfecho (`success`, `timeout`, `error`, `free_limit`) em
`home/state/brain-log.jsonl`, sem conteúdo. `doctor` só reporta `ready`
se uma sonda real de `run` responder.

Exemplo apontando para a instalação típica:

```bash
OPENCODE_BIN=~/.opencode/bin/opencode python3 run.py serve
```

## Testes e benchmark

```bash
python3 -m unittest discover -s tests -v      # suíte completa (243 testes)
python3 scripts/lint.py                      # lint stdlib (sem dependências)
python3 scripts/demo_multi_tenant.py         # demo real: HTTP multi-tenant/cotas/auditoria
python3 scripts/bench_autossuficiencia.py 2   # benchmark A-E real, 2 rodadas
python3 scripts/bench_autossuficiencia.py 2 --resume  # retoma do checkpoint
```

Os testes de unidade usam cérebro fake/mock determinístico; o modo normal é
sempre OpenCode (`--brain mock` existe só para teste/demonstração offline).
O benchmark usa o cérebro OpenCode real em repositórios temporários e exige
evidência de ferramentas na auditoria (`state/events.jsonl`). Se a cota do
provedor acabar no meio, ele para na hora (sem rodar os cenários restantes
contra a mesma parede) e grava os cenários aprovados em
`bench_checkpoint.json`; `--resume` pula os aprovados da mesma rodada, mas
só enquanto o HEAD for o mesmo — código mudou, a evidência antiga não vale.

## O que já funciona

- Identidade, persona, usuário, protocolos e memória carregados de arquivos,
  com precedência explícita documentada em `home/AGENTS.md`.
- Memória diária com escrita e busca; pessoas, grupos e tópicos como pastas.
- Sessões persistentes em JSONL com metadados, compactação de contexto e
  marca de flush de memória; cache incremental evita reler a transcrição
  inteira a cada mensagem (ver `FASE-3.md`).
- Cérebro OpenCode com continuidade de sessão e parse dos eventos JSON.
- Executor local restrito, heartbeat e agendamentos simples.
- Auditoria do cérebro: cada tentativa (modelo, desfecho, duração) é
  registrada em `home/state/brain-log.jsonl`, sem conteúdo da conversa;
  `audit_summary()` resume tentativas por modelo e desfecho (ver `FASE-5.md`).
- Retenção/limpeza de sessões antigas (`cleanup`): política configurável por
  idade e/ou quantidade, nunca apaga sessão ativa, dry-run por padrão e
  `--apply` para executar (ver `FASE-6.md`).
- Contrato de resumo de subagente (subset R1-R11 checkável): validação
  estruturada de campos/evidência/status, com regra `done != accepted`; base
  para delegação real (ver `FASE-7.md`).
- Policy gate de autonomia A/B/C com enforcement no daemon (A/B automáticas, C
  exige aprovação explícita), decisões auditadas em
  `state/policy-decisions.jsonl` sem conteúdo sensível (ver `FASE-8.md`).
- Event log unificado JSONL (`state/events.jsonl`) para cérebro/gates/cleanup/
  delegação, com idempotência por `event_id`, resumo consultável e filtro de
  conteúdo sensível (ver `FASE-9.md`).
- Delegação real a subagente OpenCode via API local (`POST /api/session`,
  `POST /api/session/{id}/prompt`), com gate de política, validação de resumo,
  timeout e auditoria (ver `FASE-10.md`).
- Chat web e API HTTP locais (`GET /api/status`, `POST /api/chat`, `GET /api/tools`, `POST /api/tools/call`, `GET /api/approvals`, `POST /api/approvals/approve`).

## Próximos passos sugeridos

1. Canal WhatsApp ligado à mesma sessão e memória.
2. Conectores (e-mail, calendário, navegador) com aprovação por ação.
3. Publicar o repositório privado/push e ativar CI/proteção da `main`
   (instruções em `docs/GIT-CI.md`; bloqueado por auth nesta máquina).
4. Rodar o benchmark real de 2 rodadas quando houver cota do provedor
   (`docs/BENCHMARK.md` registra o bloqueio `free-limit` de 2026-12-18).
5. Integrar delegação ao fluxo de chat/CLI com seleção automática de subagente.

## Multi-tenant, cotas, BYOK e auditoria (implementado)

Operação por cliente (`docs/API.md`, `docs/SEGURANCA.md`, `docs/CUSTOS.md`):

```bash
cp deploy/tenants.example.json deploy/tenants.json   # edite sem segredo literal
# chaves via api_key_env/api_key_sha256; byok.provider + byok.api_key_env
KODAMA_HOME=/tmp/kodama KODAMA_TENANTS_FILE=deploy/tenants.json \
  python3 run.py serve --host 127.0.0.1 --port 8765
# requests autenticados:
#   Authorization: Bearer <chave>  ou  X-API-Key: <chave>
#   GET /api/status /api/whoami /api/tools /api/usage /api/usage/report
#   GET /api/audit/export /api/audit/verify
#   POST /api/chat /api/tools/call /api/approvals/approve
```

- **Isolamento:** `<base>/tenants/<id>` com workspace/sessões/memória/estado
  próprios; path traversal/symlink/cruzamento entre tenants bloqueados.
- **Exposição:** loopback por padrão; bind externo exige opt-in explícito e
  auth multi-tenant; recomendação reverse proxy TLS ou túnel.
- **Uso:** `GET /api/usage` e `?format=csv` em `/api/usage/report`; tokens
  reportados só quando o cérebro fornece (`tokens_measured`).
- **Cotas:** `quotas` por tenant; bloqueio HTTP 429 `quota_exceeded` tipado,
  mensagem clara, zero efeito colateral.
- **Auditoria:** `state/events.jsonl` append-only com hash chain por tenant;
  export JSONL/JSON e verificação; segredos/conteúdo sensível filtrados.
- **BYOK:** `byok.api_key_env` resolve a chave só em memória e injeta apenas no
  subprocesso do cérebro; erro/log redigem para `[REDACTED]`; custos em
  `docs/CUSTOS.md` são estimativas sem preço de provedor embutido.
- **Fases documentadas:** `FASE-11.md` … `FASE-16.md`; empacotamento/Docker/CI
  em `docs/INSTALACAO.md` e `docs/GIT-CI.md`.

### Endpoints novos (multi-tenant)

- `GET /api/health` (público) — liveness sem dados de tenant.
- `GET /api/whoami`, `/api/audit/export`, `/api/audit/verify`,
  `/api/usage`, `/api/usage/report` (autenticados).
- Erros tipados: `401 unauthorized`, `413 payload_too_large`,
  `400 invalid_json`, `429 quota_exceeded`, `503 tenant_unavailable`.


## Camada de ferramentas (tool calling)

Módulos: `prototype_agent/tools.py` (registro/schemas/validação/handlers),
`prototype_agent/tool_loop.py` (loop agnóstico de provedor) e integração em
`daemon.py`/`policy.py`/`cli.py`.

### Ferramentas

| Ferramenta | Classe | Descrição |
|---|---:|---|
| `list_files` | A | Lista arquivos/dirs (respeita .gitignore, ignora binários, não segue symlink para fora) |
| `read_file` | A | Lê arquivo com linhas numeradas e paginação |
| `search_text` | A | Busca texto (ripgrep se houver, fallback Python) |
| `find_files` | A | Busca arquivos por glob |
| `git_status` | A | `git status --short --branch` (sem hooks) |
| `git_diff` | A | `git diff` (sem hooks, sem diff externo/textconv) |
| `update_plan` | A | Atualiza plano estruturado |
| `submit_result` | A | Encerra tarefa (done/blocked/partial), uma única vez |
| `write_file` | B | Escrita atômica (cria/overwrite) |
| `edit_file` | B | Substituição de ocorrência única exata (atômica) |
| `apply_patch` | B | Unified diff validado antes, atômico com rollback |
| `run_command` | C | Execução sem shell (argv), cwd validado, env sanitizado, saída limitada, timeout com kill do process group |
| `delete_file` | C | Remove arquivo (aprovação explícita) |
| `move_file` | C | Move/renomeia arquivo (aprovação explícita) |
| `run_shell` | C | Execução via shell (sempre aprovação explícita) |

Retorno padronizado: sucesso `{"ok": true, "data": {...}}`; erro
`{"ok": false, "error_code": "...", "message": "...", "details": {...}}`.

### Matriz de permissão (A/B/C x modo)

Modos (`--tool-mode`, padrão `approve_writes`):

| Modo | A | B escrita | C execução (`run_command`/`run_shell`) | C / sensível |
|---|---|---|---|---|
| `read_only` | auto | bloqueado | bloqueado | bloqueado (sensível sempre negado) |
| `approve_writes` (padrão) | auto | aprovação | aprovação | aprovação |
| `approve_exec` | auto | auto | aprovação | aprovação |
| `full_access` | auto | auto | aprovação | aprovação |

Regras: nenhum modo burla confinamento de workspace, bloqueio de `.git/` ou
caminhos sensíveis. Acesso a sensíveis (`.env*` exceto `.env.example/.sample/.template`,
chaves privadas, credenciais, `.ssh/`, `.aws/` etc.) exige aprovação explícita
(classe C) em qualquer modo. Configuração/modo inválido falha seguro (nega).

Aprovação mostra a ação exata e é vinculada a tenant + sessão + ferramenta +
hash de **todos** os argumentos e dos arquivos alvo: trocar argv/comando/
conteúdo, reusar o id (uso único), usar em outra sessão/tenant ou após a
expiração (`KODAMA_APPROVAL_TTL_SECONDS`, padrão 300s) invalida com zero
efeito. Rejeição é real e definitiva. "Sempre permitir" é granular (mesma
ferramenta+alvo, com expiração, nunca classe C) e não promove o modo global.
O cérebro OpenCode roda por padrão com agente sem ferramentas nativas
(`kodama_tool_brain`, `permission: {"*": "deny"}` em `opencode.json` da casa);
agente próprio explícito via `OPENCODE_AGENT` é respeitado.

### Segurança e limites

- Workspace root configurável (`ToolContext.workspace_root`); caminhos resolvidos
  e confinados (bloqueia absoluto, `..`, fuga por symlink; valida pai real para
  novos arquivos).
- Escrita em `.git/` bloqueada. Sensíveis bloqueados (exceção explícita:
  `.env.example`, `.env.sample`, `.env.template`).
- Listagem/busca respeitam `.gitignore`, ignoram binários e não seguem symlink
  para fora do workspace.
- Limites configuráveis: linhas/bytes de leitura, entradas de listagem, matches,
  bytes de saída e timeout de comando.
- Saída excessiva em `run_command`/`run_shell` (`max_output_bytes`): erro tipado
  `output_limit_exceeded`, processo/grupo encerrado imediatamente (não continua
  rodando com efeitos colaterais).
- `run_command`/`run_shell`: sem shell (argv) no primeiro; `stdin` fechado; env
  sensível sanitizado; saída limitada durante execução; mata grupo de processos
  em timeout (`timeout`), cancelamento (`cancelled`) ou excesso de saída.
- **Sem sandbox do SO**: comando aprovado pode acessar rede/caminhos externos.
  O confinamento é lógico (workspace/política), não um sandbox de kernel.

### Tool loop

- Tipos internos agnósticos de provedor (`ToolCallRequest`/observações/resultado).
- Protocolo único oficial: `{"tool_calls":[{"name":"...","args":{...}}]}`.
  O `OpenCodeBrain` não tem suporte nativo a tool_calls estruturadas nesta
  integração (`opencode run --format json` textual); usa o envelope JSON estrito
  como protocolo oficial. Resposta fora do envelope vira observação de erro
  (nunca execução inferida). Formato legado `{"tool":...}` é rejeitado.
- Encerramento tipado imediato: falhas de segurança (`path_escape`,
  `invalid_path`, `sensitive_path`, `symlink_target`, `git_write_blocked`),
  política (`policy_denied`), aprovação (`approval_denied`,
  `approval_invalidated`), `timeout`, `output_limit_exceeded` e `cancelled`
  param o loop na hora com `status=blocked/cancelled`, `reason`, `owner`
  (ferramenta) e `output` (resultado estruturado), sem repetir até o teto.
- Protocolo inválido repetido (ex.: 2 respostas fora do envelope) encerra
  `blocked` com `reason=malformed_tool_call`, `owner=brain`.
- Chat, API HTTP (`POST /api/tools/call`) e CLI (`tool-task`) usam o mesmo
  registro de ferramentas, validação, policy gate, aprovação e auditoria
  (`state/events.jsonl` + `state/policy-decisions.jsonl`).

### API HTTP das ferramentas

- `GET /api/tools` — lista ferramentas, schemas e modo.
- `POST /api/tools/call` — chamada direta (`{"name","args","session_id","approved_id"}`) com contrato `{"ok":true,"data":...}` ou `{"ok":false,"error_code","message","details":...}`; aplica validação, policy, aprovação e auditoria (sem efeito colateral quando bloqueado).
- `GET /api/approvals` — pendências.
- `POST /api/approvals/approve` — aprova (`{"approval_id","always_allow"?}`);
  404 se inexistente, 409 se rejeitada/expirada/consumida.
- `POST /api/approvals/reject` — rejeita de forma definitiva (mesmos códigos).

### /shell legado

O comando `/shell` permanece como caminho local/legado (fora do tool loop), mas
passa pela mesma policy gate A/B/C e auditoria sanitizada: comando bruto não é
persistido em `policy-decisions.jsonl`/`events.jsonl`/aprovações pendentes (só
hash/tamanho). Para execuções de agente, preferir `run_command`/`run_shell` via
tool loop ou `POST /api/tools/call`.
- Chamada malformada/desconhecida/erro recuperável vira observação estruturada
  para o modelo; erros terminais encerram imediatamente (ver acima).
- Leituras classe A podem rodar em paralelo; escritas/execuções são sequenciais.
- Limite de iterações (padrão 8): ao atingir, resultado `incomplete` (nunca `success`).
- `submit_result` encerra o loop e só pode ser aceito uma vez.

### Auditoria

Eventos em `home/state/events.jsonl` (`tool_call`, `tool_task`) com ferramenta,
duração, classe, ok/erro, aprovação e args mascarados/resumidos (hash/tamanho).
Nunca registra conteúdo de arquivo, patch, segredo ou saída completa.
Em multi-tenant cada tenant tem seu `state/events.jsonl` com hash chain
auditável (`GET /api/audit/export`, `GET /api/audit/verify`).

### CLI

```bash
# tarefa por tool loop (modo padrão approve_writes)
python3 run.py --brain mock --tool-mode read_only tool-task "liste arquivos"

# modos: read_only | approve_writes | approve_exec | full_access
python3 run.py --tool-mode approve_exec tool-task "rode testes"
```
