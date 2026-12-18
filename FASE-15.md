# Fase 15 — Cotas configuráveis por tenant e bloqueio tipado

## Requisitos (Fase 3, item 8)

- cotas configuráveis por tenant (dia/total/tokens/tempo);
- bloqueio tipado `quota_exceeded` com HTTP 429 e mensagem clara;
- zero efeito colateral (sem executar ferramenta, criar aprovação/sessão ou
  registrar uso);
- isolamento entre tenants;
- testes.

## Implementação

- `prototype_agent/quotas.py`: `QuotaLimits` (`tool_calls_per_day`,
  `tool_calls_total`, `chat_requests_per_day`, `tokens_total`,
  `duration_ms_per_day`), validação estrita falha-fechada, `QuotaExceeded`
  com `to_dict()/from_dict()`, mensagem com quota/limite/usado/janela/reset
  UTC para cotas diárias.
- `prototype_agent/tenants.py`: `quotas` validado na config e aplicado ao
  `AgentDaemon` do tenant.
- `prototype_agent/daemon.py`/`tool_loop.py`: checagem antes de chat,
  `call_tool`, `run_tool_task` e de cada chamada no tool loop; HTTP 429 em
  `/api/chat` e `/api/tools/call`; bloqueio no meio do loop encerra sem
  escrever; uso bloqueado não é registrado.
- CLI `chat` imprime erro de cota com código de saída 2.

## Testes

Arquivo: `tests/test_fase15_quotas.py` (11 testes).

```text
$ python3 -m unittest tests.test_fase15_quotas -v
test_from_dict_validates_keys_types_and_values ... ok
test_quota_exceeded_payload_is_typed_and_clear ... ok
test_tenant_config_rejects_invalid_quotas ... ok
test_tool_quota_blocks_typed_with_zero_side_effect ... ok
test_daily_tool_quota_reports_window_and_reset ... ok
test_tokens_quota_blocks_and_does_not_record_new_events ... ok
test_chat_quota_blocks_before_session_or_usage ... ok
test_tool_quota_inside_tool_loop_stops_before_write ... ok
test_run_tool_task_blocked_typed_without_side_effect ... ok
test_http_quota_returns_429_typed_and_isolated_per_tenant ... ok
test_quota_mid_tool_loop_returns_429_via_http_chat ... ok
Ran 11 tests ... OK
```

Evidência real (trecho de `python3 scripts/demo_multi_tenant.py`):

```text
alpha excede cota de ferramentas: HTTP 429 {"details": {"limit": 3, "quota": "tool_calls_total", "tenant": "alpha", "used": 3, "window": "total"}, "error_code": "quota_exceeded", "message": "Quota 'tool_calls_total' esgotada para o tenant 'alpha': usado 3 de 3 (janela: total). Nenhuma ação foi executada.", "ok": false}
alpha chat 2 (cota diária): HTTP 429 {"details": {"limit": 1, "quota": "chat_requests_per_day", "reset_at": "2026-12-19T00:00:00+00:00", ...}, "error_code": "quota_exceeded", ...}
```

Commit: `feat(cotas): cotas configuraveis por tenant com bloqueio 429 tipado e zero efeito colateral`.
