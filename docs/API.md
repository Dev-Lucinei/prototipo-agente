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
`invalid_content_length`, `413 payload_too_large`, `503 tenant_unavailable`.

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

(Endpoints de uso/cotas e BYOK são adicionados na Fase 3 — ver seção abaixo
quando presente.)
