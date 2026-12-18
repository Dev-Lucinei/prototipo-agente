# Fase 12 — Modelo seguro de exposição e cenários de ataque

## Requisitos (Fase 2, item 5)

- loopback (`127.0.0.1`) como padrão;
- bind externo só com opt-in explícito **e** autenticação multi-tenant;
- documentar reverse proxy TLS/túnel;
- cenários de ataque documentados e testados.

## Implementação

- `enforce_bind_policy` / `SecurityError` em `prototype_agent/daemon.py`:
  hosts não-loopback (`0.0.0.0`, `::`, IP externo) são recusados por padrão;
  `TAMAKOSHI_ALLOW_NON_LOOPBACK=1`/`--allow-non-loopback` só libera com
  `tenant_manager` (auth) habilitado.
- Endurecimento HTTP: limite de corpo (`413 payload_too_large`), JSON estrito
  (`400 invalid_json`), headers `Cache-Control: no-store` e
  `X-Content-Type-Options: nosniff`, log de request silenciado, headers de
  proxy (`X-Forwarded-*`, `Forwarded`) ignorados na autenticação, chave em
  query string ignorada.
- Documentação: `docs/SEGURANCA.md` (modelo + tabela de ataques/mitigações).

## Testes

Arquivo: `tests/test_fase12_security.py` (9 testes).

```text
$ python3 -m unittest tests.test_fase12_security -v
test_all_private_endpoints_require_auth_and_have_no_side_effect ... ok
test_error_responses_are_identical_for_unknown_tenant_vs_wrong_key ... ok
test_loopback_allowed_by_default ... ok
test_make_server_refuses_non_loopback_without_opt_in ... ok
test_non_loopback_requires_explicit_opt_in_and_auth ... ok
test_oversized_and_malformed_payloads_rejected_without_effect ... ok
test_security_headers_and_no_key_echo ... ok
test_spoofed_proxy_headers_and_query_key_do_not_bypass_auth ... ok
test_symlink_in_tenant_workspace_cannot_read_other_tenant ... ok
Ran 9 tests ... OK
```

Evidência real (trecho de `python3 scripts/demo_multi_tenant.py`):

```text
status sem chave: HTTP 401 {"error_code": "unauthorized", ...}
beta tenta ler workspace de alpha: HTTP 200 {"error_code": "path_escape", ...}
```

Limite honesto: confinamento lógico de workspace, não sandbox de kernel (ver
`docs/SEGURANCA.md`).

Commit: incluído em `feat(seguranca): ...` (junto com Fase 11/13).
