# Fase 13 — Auditoria por tenant append-only, exportável e verificável

## Requisitos (Fase 2, item 6)

- auditoria append-only por tenant;
- exportável;
- cadeia de integridade verificável;
- sem conteúdo sensível/segredos;
- testes de isolamento e detecção de adulteração.

## Implementação

- `prototype_agent/events.py`: `EventLog` JSONL append-only com idempotência
  por `event_id`, hash chain (`prev_hash`/`hash` SHA-256) e `verify_chain()`
  (aceita prefixo legado sem hash, detecta `hash_mismatch`/`prev_hash_mismatch`);
  `export_jsonl()`.
- `prototype_agent/daemon.py`: `GET /api/audit/export` (JSONL por padrão,
  `?format=json` com `events` + `chain`) e `GET /api/audit/verify`, sempre
  restritos ao tenant autenticado.

## Testes

Arquivo: `tests/test_fase13_audit.py` (5 testes).

```text
$ python3 -m unittest tests.test_fase13_audit -v
test_hash_chain_detects_tamper_and_preserves_legacy_prefix ... ok
test_append_only_prefix_and_no_removal_api ... ok
test_export_is_append_only_per_tenant_and_verified ... ok
test_tamper_is_detected_by_verify_endpoint ... ok
test_audit_scrubs_secrets_keys_and_shell_commands ... ok
Ran 5 tests ... OK
```

Evidência real (trecho de `python3 scripts/demo_multi_tenant.py`):

```text
alpha auditoria verify: HTTP 200 {"data": {"error": null, "events": 6, "hashed": 6, "index": null, "valid": true}, "ok": true}
alpha auditoria export: HTTP 200 {"chain": {"error": null, "events": 6, "hashed": 6, "index": null, "valid": true}, "events": 6, "tenant": "alpha"}
```

Commit: incluído em `feat(seguranca): ...`.
