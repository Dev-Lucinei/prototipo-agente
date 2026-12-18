# Fase 16 — BYOK por cliente e custos estimados

## Requisitos (Fase 3, item 9)

- provedor/chave por cliente via BYOK sem segredo em log/repo;
- chave aplicada apenas ao tenant/cérebro correto;
- erros/logs redigidos;
- custos estimados por cenário documentados sem inventar preço de provedor;
- testes.

## Implementação

- `prototype_agent/tenants.py`: `ByokConfig` + `parse_byok_config`
  (`provider`, `api_key_env`, `model`), provedores suportados mapeados para a
  variável de ambiente do provedor (ex.: `openai` → `OPENAI_API_KEY`);
  rejeita `byok.api_key` literal, provedor desconhecido, env ausente/modelo
  inválido; `TenantManager._default_brain` resolve o segredo só em memória e
  injeta em `OpenCodeBrain(..., env_overrides=...)`; `describe_tenants` expõe
  apenas provider/model.
- `prototype_agent/model.py`: `OpenCodeBrain` aceita `env_overrides` e usa no
  `subprocess.run(env=...)`; `_redact` substitui valores secretos por
  `[REDACTED]` em exceções, `brain-log.jsonl` e eventos.
- `docs/CUSTOS.md` + `scripts/estimate_cost.py`: cenários e fórmulas
  explicitamente marcados como **estimativa**, sem preço embutido; o script
  aplica apenas os preços fornecidos pelo operador.
- `deploy/tenants.example.json` / `.env.example` atualizados com exemplo.

## Testes

Arquivo: `tests/test_fase16_byok.py` (7 testes).

```text
$ python3 -m unittest tests.test_fase16_byok -v
test_byok_secret_injected_only_into_subprocess_and_never_persisted ... ok
test_provider_failure_redacts_secret_from_exception_and_logs ... ok
test_missing_secret_at_runtime_fails_closed_without_leaking ... ok
test_rejects_literal_secret_unknown_provider_missing_env_and_bad_model ... ok
test_valid_byok_metadata_is_safe_and_secret_not_exposed ... ok
test_costs_doc_marks_estimates_and_does_not_embed_provider_prices ... ok
test_estimate_script_marks_estimate_and_uses_operator_prices_only ... ok
Ran 7 tests ... OK
```

Evidência do script de estimativa (preços fictícios apenas para aritmética):

```text
$ python3 scripts/estimate_cost.py --tokens-in 120000 --tokens-out 30000 \
    --price-in 2 --price-out 8 --currency USD
{"estimate": true, "note": "Estimativa com preços fornecidos pelo operador; não é preço oficial do provedor.", ..., "total": 0.48}
```

Commit: `feat(byok): chave por tenant via env com redacao de segredo e custos estimados documentados`.
