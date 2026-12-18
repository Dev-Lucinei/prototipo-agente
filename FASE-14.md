# Fase 14 — Medição de uso por tenant

## Requisitos (Fase 3, item 7)

- medir chamadas de ferramenta, sessões, tempo e tokens (quando disponíveis)
  por tenant;
- endpoint de uso e relatório (JSON/CSV);
- cérebro mock não inventa tokens (`tokens_measured=false`);
- testes de agregação, isolamento e auth.

## Implementação

- `prototype_agent/usage.py`: `UsageStore` JSONL append-only por tenant
  (`state/usage.jsonl`), `report()` com `totals`, `today` (UTC),
  `by_tool`, `sessions`, `events`, `first_at/last_at`, `tokens_measured`;
  `export_csv()`.
- `prototype_agent/model.py`: `parse_opencode_usage` extrai tokens
  input/output/total dos eventos JSON do OpenCode apenas quando presentes;
  `OpenCodeBrain` registra via `usage_recorder`.
- `prototype_agent/daemon.py`/`tool_loop.py`: instrumentação de chat, tool
  calls (direto e tool loop) com `duration_ms`, `session_id`, `error_code`.
- Endpoints: `GET /api/usage` e `GET /api/usage/report` (`?format=csv`).

## Testes

Arquivo: `tests/test_fase14_usage.py` (7 testes).

```text
$ python3 -m unittest tests.test_fase14_usage -v
test_usage_endpoint_report_csv_and_per_tenant_isolation ... ok
test_usage_requires_auth ... ok
test_mock_brain_tokens_not_measured ... ok
test_opencode_tokens_recorded_when_available ... ok
test_tool_task_records_tool_calls_and_request ... ok
test_aggregates_tools_sessions_tokens_time_and_day ... ok
test_token_usage_parsing_only_when_reported ... ok
Ran 7 tests ... OK
```

Evidência real (trecho de `python3 scripts/demo_multi_tenant.py`):

```text
alpha uso: HTTP 200 {"tokens_measured": false, "totals": {"chat_requests": 1, ..., "tool_calls": 3, "tool_errors": 1}}
beta uso (isolado): HTTP 200 {"totals": {..., "tool_calls": 1, "tool_errors": 1}}
```

Commit: `feat(uso): medicao por tenant de ferramentas, sessoes, tokens e tempo com endpoints e relatorio`.
