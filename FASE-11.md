# Fase 11 — Autenticação por API key e isolamento multi-tenant

## Requisitos (Fase 2, item 4)

- autenticação por API key por cliente/tenant;
- casas isoladas por tenant (workspace, sessões, memória, estado);
- chaves nunca em claro no config/repo/log/estado;
- testes cruzados (cliente A não lê/altera B);
- CLI para gerar hash de chave (`hash-key`) e listar tenants sem segredos.

## Implementação

- `prototype_agent/tenants.py`: `TenantConfig`, `TenantManager`, validação de
  `tenant_id` (`[a-z0-9][a-z0-9_-]{0,63}`, confinado a `<base>/tenants/<id>`),
  `api_key_env`/`api_key_sha256` (rejeita `api_key` literal e chaves duplicadas),
  comparação em tempo constante via SHA-256, provisionamento de casa isolada.
- `prototype_agent/daemon.py`: `AgentDaemon(..., tenant_id=...)`; servidor
  multi-tenant `make_server(daemon=None, tenant_manager=...)` com `GET
  /api/health` público e todo o resto exigindo `Authorization: Bearer` ou
  `X-API-Key` (401 genérico); `GET /api/whoami`.
- `prototype_agent/cli.py`: `serve --tenants-file`, `tenants`, `hash-key`.

## Testes

Arquivo: `tests/test_fase11_tenancy.py` (8 testes).

```text
$ python3 -m unittest tests.test_fase11_tenancy -v
test_api_key_never_appears_in_state_or_logs ... ok
test_auth_required_and_whoami_per_tenant ... ok
test_hash_key_cli_reads_stdin ... ok
test_sessions_and_memory_are_isolated ... ok
test_workspaces_are_isolated_and_cross_paths_blocked ... ok
test_authenticate_uses_hash_and_is_case_sensitive ... ok
test_rejects_plaintext_api_key_and_missing_env_and_duplicates ... ok
test_rejects_tenant_id_path_traversal ... ok
Ran 8 tests ... OK
```

Evidência real do fluxo HTTP multi-tenant: `python3 scripts/demo_multi_tenant.py`
(ver `docs/API.md` e `FASE-12.md`).

Commit: `feat(seguranca): auth por API key, isolamento por tenant, exposicao segura e auditoria append-only`.
