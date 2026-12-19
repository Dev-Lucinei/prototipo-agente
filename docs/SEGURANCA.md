# Segurança e modelo de exposição

## Modelo de exposição segura

1. **Loopback por padrão:** `make_server`/`serve` escutam em `127.0.0.1`.
   `enforce_bind_policy` recusa qualquer host não-loopback (`0.0.0.0`, `::`,
   IP externo) por padrão com `SecurityError`.
2. **Bind externo só com opt-in EXPLÍCITO + auth multi-tenant:** é preciso
   `KODAMA_ALLOW_NON_LOOPBACK=1` (ou `--allow-non-loopback`) **e**
   `KODAMA_TENANTS_FILE` carregado com chaves por tenant. Sem auth, bind
   externo é sempre recusado.
3. **Exposição pública recomendada:** manter o Kodama em loopback (ou na
   rede interna do container, com porta publicada só em `127.0.0.1:8765`) e
   colocar na frente:
   - **reverse proxy TLS** (Caddy/nginx) terminando HTTPS e encaminhando para
     `127.0.0.1:8765`; ou
   - **túnel** (Cloudflare Tunnel, `ssh -L`/`-R`) sem abrir porta de entrada.

Exemplo Caddy (TLS automático, proxy só para loopback):

```caddyfile
agente.seudominio.com {
    reverse_proxy 127.0.0.1:8765
}
```

Exemplo túnel SSH local:

```bash
ssh -N -L 8765:127.0.0.1:8765 usuario@servidor
# acesse http://127.0.0.1:8765 apenas na sua máquina
```

O servidor **não confia** em `X-Forwarded-For`, `X-Real-IP`, `Forwarded` ou
`X-Forwarded-User` para autenticação; a identidade vem exclusivamente da API
key enviada no header (`Authorization: Bearer <chave>` ou `X-API-Key`).
Headers de proxy são ignorados para decisão de acesso.

### Cuidados de transporte e resposta

- Corpo máximo padrão: **1 MiB** (`max_body_bytes`); excedente retorna
  `413 payload_too_large` sem executar nada.
- JSON inválido/não-objeto retorna `400 invalid_json`.
- Headers de resposta: `Cache-Control: no-store` e
  `X-Content-Type-Options: nosniff`.
- Log padrão de request é silenciado (não registra headers/chaves).
- `/api/health` é público e retorna somente `{"ok": true, "service": "kodama"}`.
- Todos os endpoints `/api/*` restantes exigem API key válida; sem key ou key
  errada retornam o mesmo `401 unauthorized` genérico (sem revelar se o tenant
  existe) e não provisionam/alteram workspace.
- API key nunca é aceita em query string (`?api_key=...` continua 401).

## Autenticação e isolamento por tenant

- Chaves são configuradas **apenas por referência**: `api_key_env` (variável de
  ambiente) ou `api_key_sha256` (hash SHA-256). Campo `api_key` em claro no
  JSON é rejeitado na carga (falha fechada).
- A comparação é feita em tempo constante sobre o SHA-256 da chave; chaves
  duplicadas entre tenants são rejeitadas.
- `tenant_id` é validado por regex (`[a-z0-9][a-z0-9_-]{0,63}`) e cada raiz é
  confinada a `<base>/tenants/<id>`.
- Cada tenant tem casa própria: `workspace/`, `agents/` (sessões),
  `memory/`, `state/` (eventos, auditoria, uso) e `config/`.
- Aprovações pendentes vivem no daemon do tenant; outro tenant não aprova nem
  consome aprovação alheia (`reason: not_found`).
- O confinamento de caminho das ferramentas vale sobre o workspace do tenant:
  `..`, caminho absoluto e symlink para fora são bloqueados.
  **Limite honesto:** o confinamento é lógico (workspace + política), não um
  sandbox de kernel; um comando aprovado em `run_command`/`run_shell` pode
  acessar rede/caminhos externos conforme `docs/SEGURANCA.md` e `README.md`.

## Cenários de ataque documentados e testados

Arquivos: `tests/test_fase11_tenancy.py`, `tests/test_fase12_security.py`,
`tests/test_fase13_audit.py`.

| Cenário de ataque | Mitigação implementada | Teste |
|---|---|---|
| Acesso sem chave a status/tools/approvals/audit/chat/ferramentas | 401 genérico antes de qualquer efeito; tenant não é provisionado | `test_all_private_endpoints_require_auth_and_have_no_side_effect` |
| Chave errada / tentativa de enumerar tenant | mesma resposta 401 para qualquer chave inválida; sem `alpha`/tenant no corpo | `test_error_responses_are_identical_for_unknown_tenant_vs_wrong_key` |
| Spoof de `X-Forwarded-For`/`Forwarded`/`X-Forwarded-User` | headers ignorados na autenticação; só API key decide | `test_spoofed_proxy_headers_and_query_key_do_not_bypass_auth` |
| Chave em query string | query ignorada; 401 | `test_spoofed_proxy_headers_and_query_key_do_not_bypass_auth` |
| Cliente B lê/escreve workspace de A via `../` ou caminho absoluto | resolução confinada ao workspace do tenant; `path_escape`/`invalid_path`; arquivo de A intacto | `test_workspaces_are_isolated_and_cross_paths_blocked` |
| Cliente A cria symlink para workspace de B | symlink para fora do workspace bloqueado na resolução | `test_symlink_in_tenant_workspace_cannot_read_other_tenant` |
| Cliente B tenta aprovar aprovação pendente de A | aprovações são por daemon do tenant; `not_found`; sem escrita | `test_workspaces_are_isolated_and_cross_paths_blocked` |
| Memória/sessão de A visível para B | casas separadas; busca em B não encontra nota de A | `test_sessions_and_memory_are_isolated` |
| Corpo gigante / JSON inválido | 413/400 tipado antes de executar; sem sessão/criação de arquivo | `test_oversized_and_malformed_payloads_rejected_without_effect` |
| Bind externo acidental (`0.0.0.0`) | `SecurityError` sem opt-in e sem auth | `test_non_loopback_requires_explicit_opt_in_and_auth`, `test_make_server_refuses_non_loopback_without_opt_in` |
| Vazamento de chave em logs/estado/status | chave nunca persistida; `describe_tenants`/status não expõem hash/chave; varredura de arquivos testada | `test_api_key_never_appears_in_state_or_logs`, `test_security_headers_and_no_key_echo` |
| Segredo em comando `/shell` ou memória aparece em auditoria | sanitização de comando/args/conteúdo; evento só com hash/tamanho | `test_audit_scrubs_secrets_keys_and_shell_commands` |
| Adulteração do log de auditoria | hash chain por evento; `verify` detecta `hash_mismatch`/`prev_hash_mismatch` | `test_hash_chain_detects_tamper_and_preserves_legacy_prefix`, `test_tamper_is_detected_by_verify_endpoint` |
| Remoção/truncamento do log auditado | API append-only, sem endpoint de delete; teste de prefixo preservado | `test_append_only_prefix_and_no_removal_api`, `test_export_is_append_only_per_tenant_and_verified` |
| Tenant ID malicioso no config (`../evil`) | regex + confinamento em `tenants_dir` | `test_rejects_tenant_id_path_traversal` |

## BYOK sem segredo em log/repo

- `byok.api_key_env` referencia uma variável de ambiente; campo literal
  `byok.api_key` no JSON é rejeitado na carga (falha fechada).
- O valor é resolvido em memória no runtime do tenant e injetado apenas no
  ambiente do subprocesso do cérebro. Não é gravado em arquivos da casa/tenant,
  `status`, `describe_tenants`, logs de tentativa ou eventos de auditoria.
- Mensagens de erro do provedor passam por redação (`[REDACTED]`) antes de
  virar exceção, log ou evento; o processo do cérebro recebe a chave apenas
  pela variável esperada do provedor.
- Testes: `tests/test_fase16_byok.py` (`test_byok_secret_injected_only_into_subprocess_and_never_persisted`,
  `test_provider_failure_redacts_secret_from_exception_and_logs`,
  `test_rejects_literal_secret_unknown_provider_missing_env_and_bad_model`,
  `test_missing_secret_at_runtime_fails_closed_without_leaking`).

### Segredos em comando, memória ou BYOK

- `/shell`/args/conteúdo são sanitizados na auditoria (hash/tamanho, nunca
  conteúdo bruto); a varredura de arquivos confirma que chaves de API não são
  persistidas. Testes: `test_audit_scrubs_secrets_keys_and_shell_commands`,
  `test_api_key_never_appears_in_state_or_logs`.
- Chave BYOK vem de `byok.api_key_env`, é injetada só no subprocesso e
  redigida em erros/logs; testes em `tests/test_fase16_byok.py`.

## Auditoria por tenant (append-only, exportável)

- Log: `<casa-do-tenant>/state/events.jsonl`, um JSON por linha, aberto sempre
  em modo append; idempotência por `event_id`; cada evento novo inclui
  `prev_hash` e `hash` (SHA-256 do evento canônico sem o campo `hash`).
- `GET /api/audit/export` (default JSONL, `Content-Disposition:
  attachment; filename="audit-<tenant>.jsonl"`) exporta somente eventos do
  tenant autenticado; `?format=json` devolve `events` + `chain`.
- `GET /api/audit/verify` verifica a cadeia do tenant e reporta
  `valid/error/index`.
- Campos sensíveis (`content`, `prompt`, `message`, `note`, `text`, `messages`,
  `system`, `stdout`, `stderr`, `raw`) são filtrados; comandos/args são
  resumidos com hash/tamanho, nunca conteúdo bruto nem segredo.
- Eventos legados sem `hash` no início do arquivo são aceitos como prefixo não
  encadeado; a partir do primeiro evento com hash a cadeia é validada.

## Fase 3 — execução e confinamento (decisões)

- **`run_command` é classe C** (decisão registrada): argv livre equivale a
  shell (`python3 -c`, `sh -c`); uma allowlist estrita quebraria comandos
  comuns de teste/build. Classe C mantém todos viáveis, sempre com
  aprovação explícita da ação exata, inclusive em `full_access`.
- **Env mínimo allowlist** (`env_safety.minimal_env`) para cérebro, git e
  comandos: segredos de outros tenants, `GIT_DIR`/`GIT_WORK_TREE` e
  variáveis desconhecidas não entram; BYOK entra só via override do
  próprio tenant. Git roda sem config global/sistema e sem fsmonitor/hooks.
- **`.git` em qualquer nível** é sensível (leitura e escrita classe C);
  escrita em `.github/workflows/` é classe C. Denylist ampliada
  (`.envrc`, `*.env`, `auth.json`, `*.tfstate`, `*.tfvars`, `kubeconfig`,
  `*token*`, hardlink `st_nlink > 1`).
- **Symlink age no link aprovado**, nunca silenciosamente no alvo:
  escrita/edição/patch/move através de link são recusados; delete remove
  só o link.
- **`session_id` validado** (`[A-Za-z0-9][A-Za-z0-9_-]{0,63}`) antes de
  virar caminho; erro tipado em português, sem vazar path.
- **Loopback single-tenant protegido**: Host loopback obrigatório
  (anti DNS-rebinding), Origin externa recusada (anti-CSRF) e token local
  opcional via `KODAMA_LOCAL_TOKEN` (Bearer ou `X-Kodama-Token`).
  Multi-tenant segue com API key por tenant.
- **Lacuna honesta — sem sandbox do SO**: comando aprovado ainda pode
  acessar rede e caminhos externos, e processo que chama `setsid` escapa
  do kill de grupo. Sandbox real (container/seccomp) é fase estrutural
  posterior, decisão de produto.
