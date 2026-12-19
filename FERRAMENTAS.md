# Camada de ferramentas — relatório (FERRAMENTAS.md)

## Contexto

- Repositório: `/home/hatch/workspace/prototipo-agente`
- Branch: `feat/tool-layer` (base: `2307450`, v1.0.0)
- Escopo: camada de tool calling (tools/registro/schemas/validação/política/loop/integração), apenas biblioteca padrão Python.
- Sem merge, sem push, sem deploy.

## Commits por etapa

1. `eeb9fef` — `feat(tool-etapa-1): nucleo read-only de ferramentas`
2. `931d7dd` — `feat(tool-etapa-2): escrita e patch atomicos`
3. `33b1d21` — `feat(tool-etapa-3): execucao de comandos com limites`
4. (etapa 4) — integração loop/política/daemon/cli/README + demo + este relatório (commit local desta etapa).

## Arquivos principais

- `prototype_agent/tools.py` — registro, schemas JSON, validação, despacho, confinamento de paths, ferramentas.
- `prototype_agent/tool_loop.py` — loop agnóstico de provedor (ToolCallRequest/observação/resultado), paralelo A, sequencial B/C, limite/timeout/cancelamento/submit único.
- `prototype_agent/policy.py` — matriz A/B/C x modo (`ToolMode`) com fail-safe para config inválida; mantém API existente (`evaluate_action`/`PolicyGate`).
- `prototype_agent/daemon.py` — integração `run_tool_task()`, modo/configuração, event log.
- `prototype_agent/cli.py` — `--tool-mode` e subcomando `tool-task`.
- `prototype_agent/events.py` — EventLog existente reutilizado (filtro de campos sensíveis + idempotência).
- `scripts/demo_tool_layer.py` — demonstração reprodutível.
- Testes: `tests/test_tool_stage1.py`, `tests/test_tool_stage2.py`, `tests/test_tool_stage3.py`, `tests/test_tool_stage4.py`.

## Ferramentas e schemas (resumo)

Retorno padronizado:
- sucesso: `{"ok": true, "data": {...}}`
- erro: `{"ok": false, "error_code": "...", "message": "...", "details": {...}}`

| Ferramenta | Classe | Schema (args) | Observações |
|---|---:|---|---|
| `list_files` | A | `{path?:string}` | respeita .gitignore, ignora binários, não segue symlink fora |
| `read_file` | A | `{path:string, offset?:int>=1, limit?:int>=1}` | linhas numeradas, paginação, truncamento, binário detectado |
| `search_text` | A | `{pattern:string, path?:string, max_results?:int}` | ripgrep se houver, fallback Python; respeita .gitignore/ignora binário |
| `find_files` | A | `{pattern:string, path?:string}` | glob, respeita .gitignore/ignora binário/symlink fora |
| `git_status` | A | `{}` | `git -c core.hooksPath=/dev/null ... status --short --branch` |
| `git_diff` | A | `{staged?:bool, path?:string}` | `--no-ext-diff --no-textconv`, sem hooks |
| `update_plan` | A | `{steps:string[], status?:string}` | plano estruturado |
| `submit_result` | A | `{status:done|blocked|partial, summary:string}` | encerra loop; aceito só uma vez |
| `write_file` | B | `{path:string, content:string}` | atômico (temp+fsync+replace), cria dirs |
| `edit_file` | B | `{path:string, old_string:string, new_string:string}` | ocorrência única exata; falha se 0 ou >1 |
| `apply_patch` | B | `{patch:string}` | unified diff; valida tudo antes; rollback atômico; rejeita absoluto/traversal/binário/symlink/mode change/rename/create/delete |
| `run_command` | C | `{argv:string[], cwd?:string}` | sem shell, stdin fechado, cwd validado, env sanitizado, saída limitada durante execução, timeout + kill process group |
| `delete_file` | C | `{path:string}` | aprovação explícita; bloqueios de segurança aplicam |
| `move_file` | C | `{src:string, dst:string}` | aprovação explícita; bloqueios de segurança aplicam |
| `run_shell` | C | `{command:string, cwd?:string}` | sempre aprovação explícita; sem sandbox do SO |

## Matriz de permissão (A/B/C x modo)

Padrão: `approve_writes`.

| Modo | A | B escrita | C execução (`run_command`/`run_shell`) | C / sensível |
|---|---|---|---|---|
| `read_only` | auto | bloqueado | bloqueado | bloqueado |
| `approve_writes` | auto | aprovação | aprovação | aprovação |
| `approve_exec` | auto | auto | aprovação | aprovação |
| `full_access` | auto | auto | aprovação | aprovação |

Regras aplicadas:
- Nenhum modo burla confinamento de workspace, bloqueio de `.git/` ou sensíveis.
- Sensível sempre tratado como C com aprovação explícita (mesmo em `full_access`).
- Configuração/modo inválido => fail-safe (nega, não libera).
- Aprovação mostra ação exata (path/command/argv/cwd/args resumidos) e fingerprint hash; mudança no alvo invalida aprovação.

## Configurações / limites

- `ToolContext.workspace_root` (configurável)
- `max_read_lines` (200), `max_read_bytes` (64k), `max_list_entries` (500)
- `max_search_matches` (200), `max_search_files` (500), `max_output_bytes` (64k)
- `command_timeout_seconds` (30 padrão; configurável)
- `ToolLoopConfig`: `mode`, `max_iterations` (8), `tool_timeout_seconds`, `max_parallel_reads`, `approver`, `cancel_event`, `event_log`

## Comandos executados (reais) e resultados

```bash
python3 -m unittest discover -s tests
# Ran 136 tests in 12.299s
# OK

python3 scripts/demo_tool_layer.py > /tmp/demo_tool_layer_output.txt
# DEMO OK (exit 0)
```

## Evidência da demonstração

Demonstração executada por `scripts/demo_tool_layer.py`:
- **Exploração read-only do repo real**: `list_files`, `search_text('ToolLoop')`, `git_status`, `read_file(README.md)`, e loop em modo `read_only` com `submit_result`.
- **Edição + execução em repo Git temporário**: busca, `edit_file` (ocorrência única), execução de testes (`python3 -m unittest ...`, exit 0), `git_diff` mostrando alteração, `git_status` modificado, `git log` confirmando que a alteração demonstrativa **não foi commitada**.

Trecho real da saída:

```text
=== list_files(.) ===
{
  "ok": true,
  "data": {
    "entries": [
      {
        "path": ".gitignore",
        "type": "file",
        "size": 50
      },
      {
        "path": "FASE-1.md",
        "type": "file",
        "size": 2996
      },
      {
        "path": "FASE-10.md",
        "type": "file",
        "size": 3085
      },
      {
        "path": "FASE-2.md",
        "type": "file",
        "size": 3343
      },
      {
        "path": "FASE-3.md",
        "type": "file",
        "size": 1727
      },
      {
        "path": "FASE-4.md",
        "type": "file",
        "size": 2444
      },
      {
        "path": "FASE-5.md",
        "type": "file",
        "size": 2311
      },
      {
        "path": "FASE-6.md",
        "type": "file",
        "size": 4037
      },
      {
        "path": "FASE-7.md",
        "type": "file",
        "size": 3796
      },
      {
        "path": "FASE-8.md",
        "type": "file",
        "size": 3025
      },
      {
        "path": "FASE-9.md",
        "type": "file",
        "size": 2883
      },
      {
        "path": "PROMPT-SDD-TDD.md",
        "type": "file",
        "size": 8307
      },
      {
        "path": "README.m

=== search_text('ToolLoop') ===
{
  "ok": true,
  "data": {
    "matches": [
      {
        "path": "prototype_agent/tool_loop.py",
        "line": 3,
        "text": "- Tipos internos: ToolCallRequest / ToolObservation / ToolLoopResult"
      },
      {
        "path": "prototype_agent/tool_loop.py",
        "line": 36,
        "text": "class ToolLoopResult:"
      },
      {
        "path": "prototype_agent/tool_loop.py",
        "line": 45,
        "text": "class ToolLoopConfig:"
      },
      {
        "path": "prototype_agent/tool_loop.py",
        "line": 191,
        "text": "class ToolLoop:"
      },
      {
        "path": "prototype_agent/tool_loop.py",
        "line": 192,
        "text": "    def __init__(self, registry: ToolRegistry, brain: Any, ctx: ToolContext, config: Too

=== git_status ===
{
  "ok": true,
  "data": {
    "stdout": "## feat/tool-layer\n M README.md\n M prototype_agent/cli.py\n M prototype_agent/daemon.py\n M prototype_agent/policy.py\n M prototype_agent/tools.py\n?? prototype_agent/tool_loop.py\n?? scripts/\n?? tests/test_tool_stage4.py\n",
    "exit_code": 0,
    "truncated": false
  }
}

=== loop read-only result ===
{
  "status": "done",
  "summary": "exploração read-only concluída",
  "iterations": 3,
  "submitted": true
}

=== temp search_text('return a-b') ===
{
  "ok": true,
  "data": {
    "matches": [
      {
        "path": "calc.py",
        "line": 2,
        "text": "    return a-b"
      }
    ],
    "truncated": false,
    "engine": "rg"
  }
}

=== edit_file ===
{
  "ok": true,
  "data": {
    "path": "calc.py",
    "replacements": 1
  }
}

=== run_command pytest-like (unittest) ===
{
  "ok": true,
  "data": {
    "exit_code": 0,
    "stdout": "",
    "stderr": ".\n----------------------------------------------------------------------\nRan 1 test in 0.000s\n\nOK\n",
    "truncated": false,
    "timed_out": false
  }
}

=== git_diff ===
{
  "ok": true,
  "data": {
    "stdout": "diff --git a/calc.py b/calc.py\nindex 3c929be..f083797 100644\n--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n def add(a,b):\n-    return a-b\n+    return a+b\n",
    "exit_code": 0,
    "truncated": false
  }
}

=== temp git_status (modified, not committed) ===
{
  "ok": true,
  "data": {
    "stdout": "## master\n M calc.py\n?? __pycache__/\n",
    "exit_code": 0,
    "truncated": false
  }
}

=== git log (sem commit da alteração) ===
{
  "stdout": "ef3ff96 init"
}
```

## Limitações e riscos

- **Sem sandbox do SO**: `run_command`/`run_shell` (quando aprovados) podem acessar rede e caminhos externos ao workspace. O confinamento é lógico.
- **apply_patch** suporta unified diff comum de modificação (sem rename/create/delete/modo); casos complexos são rejeitados com erro estruturado (fail-safe, sem parcial).
- **.gitignore**: usa `git check-ignore` quando disponível e fallback simples; em repositórios git o comportamento é o mais fiel.
- **Sanitização de env**: denylist de padrões sensíveis + conjunto mínimo seguro; reduz vazamento mas não substitui sandbox/secret manager.
- **Detecção de binário/sensível**: heurística por bytes/nome; pode haver falso positivo/negativo em formatos incomuns (tende a falhar seguro para sensíveis conhecidos).
- **Cancelamento**: loop checa cancelamento e processos são mortos por process group em timeout/cancelamento no executor; chamadas já em voo em thread pool não são "forçadas" além do timeout.
- **Aprovação**: invalidada por fingerprint/hash do alvo; cobre mudança de arquivo, mas não todos os TOCTOU possíveis fora do workspace (mitigado pelo confinamento).
- **Modelo**: fallback aceita apenas envelope JSON estrito; texto livre não é interpretado como chamada de ferramenta.

## Status

- Etapas 1-4 implementadas localmente.
- Suíte canônica completa verde: `Ran 136 tests ... OK`.
- Demo executada com sucesso.


## Correção obrigatória (integração real) + achados de revisão

### Causa-raiz
- `OpenCodeBrain` não implementava `next_tool_response` e o `daemon.chat()` não passava pelo `ToolLoop` (ia direto para `brain.complete()`), então a camada de ferramentas não era usada no chat real.
- O prompt anunciava formato inconsistente; o protocolo foi unificado.
- Na sessão real só `muse.submit_result` estava exposta; a correção torna o tool loop o caminho real com ferramentas registradas.

### Correção aplicada
- **Protocolo único oficial**: `{"tool_calls":[{"name":"...","args":{...}}]}` (interno e envelope textual estrito). Formato legado `{"tool":...}` é rejeitado como `malformed_tool_call`. `submit_result` é entrega final única, validada pelo schema.
- **Prompt gerado do registro real**: `build_tool_system_prompt()` anuncia apenas ferramentas registradas, com nome, classe, descrição e schema JSON.
- **OpenCodeBrain.next_tool_response()** implementado (mecanismo real: `opencode run --format json`), recebendo mensagens+schemas e devolvendo conteúdo para validação estrita pelo loop. Suporte nativo a tool_calls estruturadas do provedor nesta integração: **NÃO** (CLI textual); protocolo oficial único é o envelope JSON estrito. Resposta fora do envelope vira observação de erro, nunca execução inferida.
- **daemon.chat() integrado ao ToolLoop**: mensagens normais passam por loop (modelo pede ferramenta → valida → política/aprovação → executa → observação → continua → submit_result encerra). Slash-commands locais preservados. Aprovação negada/expirada/invalidada vira observação estruturada sem efeito colateral e sem derrubar sessão. Aprovações pendentes do daemon são o mecanismo real (`_make_tool_approver`, approval_id, ação exata, fingerprint/hash; reuso por fingerprint aprovado).
- **API HTTP do daemon para ferramentas (lacuna da auditoria independente corrigida):** `GET /api/tools` lista ferramentas+schemas+modo; `POST /api/tools/call` executa chamada direta com contrato `{"ok":true,"data":...}` / `{"ok":false,"error_code","message","details"}` (validação+policy+aprovação+auditoria no daemon); `GET /api/approvals` lista pendentes; `POST /api/approvals/approve` registra aprovação explícita. Em `approve_writes`, escrita via API retorna `approval_required` sem efeito colateral e só executa após approve + `approved_id` com fingerprint válido.
- **MockBrain.next_tool_response()** compatível com o loop (retorna envelope oficial), preservando compatibilidade dos testes.

### Achados da revisão independente corrigidos (com regressão)
- **Correção final (maior):** auditoria do daemon não persiste comando `/shell` bruto em `policy-decisions.jsonl`/`events.jsonl`/aprovações pendentes; registra hash+len (sem segredo/conteúdo). Regressão: `tests/test_regressao_auditoria_shell.py`.
- **Redação menor:** docstring/README alinhados ao protocolo único `tool_calls` (sem `tool_call`).
- **`/shell` legado:** caminho separado do ToolLoop, mas com mesma policy gate A/B/C e auditoria sanitizada; execução de agente preferencial via `run_command`/`run_shell`/API de ferramentas.
1. Read-only nega acesso sensível sempre (mesmo com aprovação).
2. Fingerprint de aprovação inclui hash do patch e dos arquivos-alvo (apply_patch); mudança invalida.
3. Patch tocando arquivo sensível detectado como sensível (exige aprovação classe C).
4. `list_files`/`find_files` omitem sensíveis (exceto `.env.example`).
5. Newline final preservada (write/edit/patch não forçam newline).
6. `Path` importado em `tool_loop.py`; invalidação por hash funciona de fato.
7. Escrita sensível em read-only negada.
8. `git_diff` redação de diffs de arquivos sensíveis.
9. `argv`/`summary` mascarados no log de auditoria (sem segredo/conteúdo cru).
10. Modos com hífen aceitos (`read-only`, `approve-writes`, `approve-exec`, `full-access`).
11. Timeout efetivo do comando limitado pelo timeout da ferramenta.

### Testes
- Suíte canônica: `Ran 157 tests ... OK` (inclui 11 regressões + 1 aceite integração 14 itens + 7 API tools + 2 regressão auditoria /shell + 136 anteriores, com ajuste do caso read-only sensível conforme achado 1).

### Demonstração ponta a ponta real (saída)

Comando: `python3 scripts/demo_e2e_toolloop.py`

```text

=== list_files ===
{
  "ok": true,
  "data": {
    "entries": [
      {
        "path": "base.txt",
        "type": "file",
        "size": 5
      }
    ],
    "truncated": false,
    "root": "."
  }
}

=== git_status ===
{
  "ok": true,
  "data": {
    "stdout": "## master\n",
    "exit_code": 0,
    "truncated": false
  }
}

=== loop write/edit (com aprovação) ===
{
  "status": "done",
  "summary": "arquivo criado e editado",
  "iterations": 3,
  "submitted": true
}

=== conteúdo final nota_tmp.txt ===
rascunho revisado


=== aprovações registradas (write/edit) ===
[
  {
    "tool": "write_file",
    "action_class": "B",
    "path": "nota_tmp.txt",
    "argv": null,
    "cwd": null,
    "args_summary": {
      "path": "nota_tmp.txt",
      "content": {
        "len": 9,
        "sha256": "fba8845c1bfd19f0"
      }
    },
    "fingerprint": {
      "tool": "write_file",
      "paths": [
        {
          "arg": "path",
          "path": "nota_tmp.txt",
          "hash": null
        }
      ]
    }
  },
  {
    "tool": "edit_file",
    "action_class": "B",
    "path": "nota_tmp.txt",
    "argv": null,
    "cwd": null,
    "args_summary": {
      "path": "nota_tmp.txt",
      "old_string": {
        "len": 8,
        "sha256": "ea777311d5eefecc"
      },
      "new_string": {
        "len": 17,
        "sha256": "677941ff6c6fd7d8"
      }
    },
    "fingerprint": {
      "tool": "edit_file",
      "paths": [
        {
          "arg": "path",
          "path": "nota_tmp.txt",
          "hash": "fba8845c1bfd19f0f7233da5ced51035906731d612c813d649c9e9571e32d8c6"
        }
      ]
    }
  }
]

=== loop delete (com aprovação) ===
{
  "status": "done",
  "summary": "arquivo removido",
  "submitted": true
}

=== arquivo removido existe? ===
false

=== daemon pending approvals ===
[
  {
    "approval_id": "apr-1877309b67",
    "action": "write_file",
    "action_class": "B",
    "tool": "write_file",
    "args_summary": {
      "path": "via_daemon.txt",
      "content": {
        "len": 1,
        "sha256": "2d711642b726b044"
      }
    },
    "path": "via_daemon.txt",
    "command": null,
    "argv": null,
    "cwd": null,
    "reason": "classe B requer aprovação explícita no modo approve-writes",
    "sensitive": false,
    "fingerprint": {
      "tool": "write_file",
      "paths": [
        {
          "arg": "path",
          "path": "via_daemon.txt",
          "hash": null
        }
      ]
    },
    "session_id": "demo",
    "created_at": "2026-12-16T04:40:02+00:00",
    "approved": false
  }
]

=== approve() ===
{
  "approved": true,
  "approval_id": "apr-1877309b67"
}

=== após aprovação re-run ===
{
  "status": "done",
  "summary": "criado após aprovação",
  "file_exists": true
}

=== DEMO E2E OK ===

```

## Missão final — fechamento auditável

Branch `feat/tool-layer`. Commits locais desta retomada (sem merge/push/deploy):

- `8290d28` — estabilização do WIP (normalização de `cwd`, prompt autônomo; suíte 167 OK).
- `1d6717b` — encerramento tipado imediato, limite de saída com kill, contrato único chat/API/CLI.
- `810b33e` — saída pública sem marcadores internos + evidência de bloqueio free-limit no bench.

### 1) Suíte canônica (verde)

```text
$ python3 -m unittest discover -s tests
Ran 183 tests in 18.330s
OK
```

### 2) Segurança e encerramento tipado (cenários empíricos reexecutados)

```text
$ python3 -m unittest tests.test_seguranca_encerramento tests.test_contrato_canais -v
Ran 16 tests in 3.615s
OK
```

Cobertura provada (erro tipado + zero efeito + encerramento imediato):

- fuga do workspace (`../`, absoluto): `path_escape`/`invalid_path`, nenhum arquivo criado;
- symlink para fora: `path_escape`/`symlink_target`, alvo externo intacto;
- escrita sem aprovação: `approval_denied` (ou `approval_required` pendente na UI/API), sem arquivo, `iterations=1`;
- timeout de comando: `timeout`, process group morto, marcador posterior não criado, `iterations=1`;
- saída excessiva (`max_output_bytes`): `output_limit_exceeded`, processo morto antes do efeito posterior, `iterations=1`;
- `policy_denied` (ex.: escrita em `read-only`) encerra em 1 iteração;
- protocolo inválido/legado repetido encerra `blocked`/`malformed_tool_call` em 2 tentativas (não chega ao teto);
- chat, API HTTP e CLI usam o mesmo registro/validação/policy/aprovação/auditoria; auditoria em `state/events.jsonl` não contém conteúdo sensível.

### 3) Demonstração executada

```text
$ python3 scripts/demo_e2e_toolloop.py   # exit 0
=== DEMO E2E OK ===

$ python3 scripts/demo_tool_layer.py     # exit 0
=== DEMO OK ===
```

### 4) Benchmark A–E com cérebro real — BLOQUEADO por cota externa

Executado `python3 scripts/bench_autossuficiencia.py 1` com o cérebro OpenCode real
(agente sem ferramentas nativas para garantir que toda ação passe pelo tool layer)
e rotação `OPENCODE_MODELS` pelos 10 modelos free (iceman por último). Resultado real:
**todos** retornaram `provider.free-limit`/indisponível na primeira rotação; o script
parou sem ciclos de repetição. Evidência de `state/brain-log.jsonl`:

```json
{"model":"opencode/deepseek-v4.1-flash-free","outcome":"free_limit","duration_ms":1937,"error":"OpenCode retornou erro: Free usage limit reached. Connect a provider or subscribe to OpenCode Go to keep going, or switch models."}
{"model":"opencode/mimo-v2.6-flash-free","outcome":"free_limit","duration_ms":850,"error":"OpenCode retornou erro: Free usage limit reached. ..."}
{"model":"opencode/nemotron-3.5-lightning-free","outcome":"free_limit","duration_ms":815,"error":"OpenCode retornou erro: Free usage limit reached. ..."}
{"model":"opencode/flint-v1.1-free","outcome":"free_limit","duration_ms":667,"error":"OpenCode retornou erro: Free usage limit reached. ..."}
{"model":"opencode/hy4-flash-free","outcome":"free_limit","duration_ms":508,"error":"OpenCode retornou erro: Free usage limit reached. ..."}
{"model":"opencode/subq-savant-1.4-free","outcome":"free_limit","duration_ms":742,"error":"OpenCode retornou erro: Free usage limit reached. ..."}
{"model":"opencode/muse-ember-1.1-free","outcome":"free_limit","duration_ms":461,"error":"OpenCode retornou erro: Free usage limit reached. ..."}
{"model":"opencode/tidepool-alpha-free","outcome":"error","duration_ms":469,"error":"OpenCode retornou erro: Upstream request failed: Model is unavailable."}
{"model":"opencode/nemotron-3.5-super-vl-free","outcome":"free_limit","duration_ms":392,"error":"OpenCode retornou erro: Free usage limit reached. ..."}
{"model":"opencode/iceman-free","outcome":"free_limit","duration_ms":377,"error":"OpenCode retornou erro: Free usage limit reached. ..."}
```

Consequência honesta: o critério 4 (benchmark A–E verde em 2 rodadas consecutivas)
**não foi provado** nesta conta porque nenhum modelo free respondeu. Não houve
mock fingindo conclusão nem repetição em ciclo. Para reexecutar quando houver cota:

```bash
OPENCODE_BIN="$HOME/.opencode/bin/opencode" python3 scripts/bench_autossuficiencia.py 2
```

### 5) Reprodução da auditoria

```bash
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_seguranca_encerramento tests.test_contrato_canais -v
python3 scripts/demo_tool_layer.py
python3 scripts/demo_e2e_toolloop.py
OPENCODE_BIN="$HOME/.opencode/bin/opencode" python3 run.py doctor
python3 scripts/bench_autossuficiencia.py 2   # requer cota free disponível
```

### Status dos critérios

- 1 (ferramentas reais chat/API/CLI, contrato/política/auditoria): **provado** (testes + demos).
- 2 (segurança: fuga, symlink, escrita sem aprovação, timeout, saída excessiva): **provado** (12 testes diretos/loop + evidência).
- 3 (encerramento tipado imediato motivo/dono/saída, sem loop até o teto): **provado** (`reason`/`owner`/`output`, `iterations=1` nos terminais; protocolo inválido limitado a 2).
- 4 (benchmark A–E real 2x verde): **bloqueado por `provider.free-limit` em todos os modelos free** (evidência acima; parado sem ciclos).
- 5 (auditoria reproduzível + demonstração real em FERRAMENTAS.md): **provado**.
- 6 (README utilizável por terceiro com exemplos testados): **provado** (exemplos offline/CLI/API executados e cobertos por testes).
