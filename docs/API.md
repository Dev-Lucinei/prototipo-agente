# API HTTP

Base local: `http://127.0.0.1:8765`. Em modo single-tenant (sem
`TAMAKOSHI_TENANTS_FILE`) não há auth; em modo multi-tenant todos os endpoints
`/api/*` (exceto `/api/health`) exigem a chave do tenant:

```bash
curl -H "Authorization: Bearer $TAMAKOSHI_DEMO_KEY" http://127.0.0.1:8765/api/status
# ou
curl -H "X-API-Key: $TAMAKOSHI_DEMO_KEY" http://127.0.0.1:8765/api/status
```

## Endpoints

| Método | Rota | Auth | Descrição |
|---|---|---|---|
| GET | `/api/health` | não | liveness: `{"ok":true,"service":"tamakoshi"}` |
| GET | `/api/status` | sim | estado do agente/tenant (`agent`, `brain`, `tenant`, `home`, `tool_mode`, `tools`) |
| GET | `/api/whoami` | sim | identidade do tenant autenticado (`tenant`, `brain`, `tool_mode`) |
| GET | `/api/tools` | sim | lista de ferramentas registradas, classes e schemas |
| POST | `/api/tools/call` | sim | chama ferramenta (`name`, `args`, `session_id`, `approved_id`) |
| GET | `/api/approvals` | sim | aprovações pendentes do tenant |
| POST | `/api/approvals/approve` | sim | aprova `approval_id` do tenant |
| POST | `/api/chat` | sim | mensagem no chat/sessão (`message`, `session_id`) |
| GET | `/api/audit/export` | sim | exporta auditoria do tenant em JSONL (`?format=json` para JSON) |
| GET | `/api/audit/verify` | sim | verifica hash chain da auditoria do tenant |
| GET | `/api/usage` | sim | relatório de uso do tenant (ferramentas, requisições, sessões, tokens, tempo) |
| GET | `/api/usage/report` | sim | mesmo relatório em JSON; `?format=csv` exporta CSV |

Respostas de ferramenta seguem o contrato:

- sucesso: `{"ok": true, "data": {...}}`
- erro: `{"ok": false, "error_code": "...", "message": "...", "details": {...}}`

Erros HTTP de transporte/auth: `401 unauthorized`, `400 invalid_json` /
`invalid_content_length`, `413 payload_too_large`, `429 quota_exceeded`,
`503 tenant_unavailable`.

## Uso e cotas

- `GET /api/usage` → relatório do tenant autenticado: `totals`
  (`tool_calls`, `tool_errors`, `chat_requests`, `sessions`, `duration_ms`,
  `tokens_input`, `tokens_output`, `tokens_total`), `today`, `by_tool`,
  `tokens_measured`, `events`.
- `GET /api/usage/report` → mesmo relatório (JSON); `?format=csv` baixa
  `usage-<tenant>.csv`.
- Cotas configuráveis por tenant no JSON (`quotas`):
  `tool_calls_per_day`, `tool_calls_total`, `chat_requests_per_day`,
  `tokens_total`, `duration_ms_per_day`.
- Ao esgotar, `POST /api/chat` e `POST /api/tools/call` retornam HTTP **429**
  com envelope tipado:

```json
{
  "ok": false,
  "error_code": "quota_exceeded",
  "message": "Quota 'tool_calls_total' esgotada para o tenant 'alpha': usado 1 de 1 (janela: total). Nenhuma ação foi executada.",
  "details": {"tenant": "alpha", "quota": "tool_calls_total", "limit": 1, "used": 1, "window": "total"}
}
```

Cotas diárias incluem `details.reset_at` (próxima meia-noite UTC) e a
mensagem informa a renovação. A checagem ocorre antes de executar a ferramenta,
criar aprovação/sessão ou registrar uso; no tool loop interno a ação bloqueada
interrompe o loop sem efeito colateral.

## BYOK

- `byok` por tenant: `{"provider": "openai", "api_key_env": "MINHA_CHAVE",
  "model": "..."}`. `provider` ∈ `openai`, `anthropic`, `openrouter`,
  `google`, `groq`, `deepseek`, `xai`, `mistral`, `azure`.
- A chave é lida da variável de ambiente indicada em `api_key_env` e passada
  só ao subprocesso do cérebro (ex.: `openai` → `OPENAI_API_KEY`). Segredo
  literal em `byok.api_key` é rejeitado; erros/logs redigem o valor para
  `[REDACTED]`. Detalhes e custos estimados em `docs/CUSTOS.md`.

## Exemplos

```bash
# identidade do tenant
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8765/api/whoami

# chamada read-only
curl -s -X POST http://127.0.0.1:8765/api/tools/call \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"name":"list_files","args":{"path":"."}}'

# escrita exige aprovação (retorna error_code approval_required + approval_id)
curl -s -X POST http://127.0.0.1:8765/api/tools/call \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"name":"write_file","args":{"path":"nota.txt","content":"ok"}}'

# exportar auditoria do próprio tenant
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8765/api/audit/export

# verificar integridade
curl -s -H "Authorization: Bearer $KEY" http://127.0.0.1:8765/api/audit/verify
```

(Demais detalhes de autenticação, uso, cotas e BYOK nas seções acima.)
