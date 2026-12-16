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
| `run_command` | B | `{argv:string[], cwd?:string}` | sem shell, stdin fechado, cwd validado, env sanitizado, saída limitada durante execução, timeout + kill process group |
| `delete_file` | C | `{path:string}` | aprovação explícita; bloqueios de segurança aplicam |
| `move_file` | C | `{src:string, dst:string}` | aprovação explícita; bloqueios de segurança aplicam |
| `run_shell` | C | `{command:string, cwd?:string}` | sempre aprovação explícita; sem sandbox do SO |

## Matriz de permissão (A/B/C x modo)

Padrão: `approve_writes`.

| Modo | A | B escrita | B execução (`run_command`) | C / sensível |
|---|---|---|---|---|
| `read_only` | auto | bloqueado | bloqueado | bloqueado |
| `approve_writes` | auto | aprovação | aprovação | aprovação |
| `approve_exec` | auto | auto | aprovação | aprovação |
| `full_access` | auto | auto | auto | aprovação |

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
