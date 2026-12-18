# Custos e BYOK

> **Natureza deste documento:** cenários e fórmulas são **estimativas** para
> planejamento. O Tamakoshi **não embute preços de provedor**; qualquer valor
> em moeda deve ser preenchido pelo operador com a tabela vigente do contrato
> do provedor. Nada aqui é cotação oficial nem promessa de preço.

## 1. O que o Tamakoshi mede de verdade

A medição fica em `<casa-do-tenant>/state/usage.jsonl` (append-only) e é
exposta por `GET /api/usage` e `GET /api/usage/report` (JSON ou `?format=csv`).

Campos medidos por tenant:

- `totals.tool_calls`, `totals.tool_errors`, `totals.chat_requests`;
- `totals.sessions`, `totals.duration_ms`, `today` (janela diária UTC);
- `by_tool` (chamadas/erros/tempo por ferramenta);
- `totals.tokens_input`, `tokens_output`, `tokens_total` **somente quando o
  cérebro reporta uso de tokens** em seus eventos JSON;
- `tokens_measured`: `true` se houve ao menos um evento de tokens; `false`
  significa "não medido" (ex.: cérebro `mock`, ou provedor/evento sem usage).
  **Não invente tokens quando `tokens_measured=false`.**

## 2. Cenários de custo (estimativas)

As premissas de tokens abaixo são **estimativas ilustrativas de ordem de
grandeza**, não medições. Meça com `/api/usage` antes de fechar contrato; os
números reais variam por modelo, tamanho de contexto e número de iterações.

`P_in` = preço do provedor por 1 milhão de tokens de entrada (moeda do
contrato); `P_out` = preço por 1 milhão de tokens de saída.

| Cenário | Premissa de uso (estimativa) | Fórmula de custo de modelo | Observações |
|---|---|---|---|
| Consulta simples (`/status`, pergunta curta) | ~1 requisição de chat; tokens não garantidos em todos os provedores | `tokens_in/1e6 * P_in + tokens_out/1e6 * P_out` | Se `tokens_measured=false`, não há base de cobrança por token; cobre-se por requisição/assinatura. |
| Tarefa de edição em 1 arquivo com verificação | 2–4 chamadas de ferramenta; ~1–3 iterações de modelo | mesma fórmula, somando tokens de todas as iterações do tenant | O tool loop registra cada ferramenta em `by_tool`; tokens vêm do cérebro quando reportados. |
| Suíte de testes/correção com múltiplas idas e voltas | 8–18 chamadas de ferramenta; várias iterações | mesma fórmula por tenant/dia | Use `max_iterations`/cotas `tool_calls_per_day` para limitar cauda. |
| Cota esgotada (`quota_exceeded`) | custo adicional **zero** no bloqueio | — | Não executa ferramenta nem chama o cérebro; sem registro de uso novo. |
| Rejeição por política/aprovação pendente | nenhum token de provedor no bloqueio direto | — | A chamada de ferramenta bloqueada não executa efeito; consulte `event_log`/`usage`. |

### Exemplo de cálculo com preços do operador

Sem embutir preço de provedor, o operador pode rodar:

```bash
python3 scripts/estimate_cost.py \
  --tokens-in 120000 --tokens-out 30000 \
  --price-in <P_in_do_seu_provedor> --price-out <P_out_do_seu_provedor> \
  --currency USD
```

O script imprime `estimate: true` e aplica apenas a fórmula acima. Para usar
tokens reais, copie `totals.tokens_input`/`totals.tokens_output` de
`GET /api/usage` (ou do CSV) e substitua na chamada. Exemplo com preços
fictícios `P_in=2`, `P_out=8` (apenas para mostrar a aritmética):
`120000/1e6*2 + 30000/1e6*8 = 0,48` na moeda informada.

### Custos de infraestrutura (fora do provedor de LLM)

O runtime é Python stdlib + estado em disco por tenant. Para estimar
infraestrutura, use os preços unitários do seu provedor de nuvem/servidor e os
volumes observados:

- CPU/RAM: processos do daemon + subprocesso OpenCode por requisição ativa;
- disco: `state/events.jsonl`, `state/usage.jsonl`, `agents/` e
  `memory/` por tenant — cresce com uso; monitore e faça `cleanup` de sessões;
- rede: chamadas do provedor de LLM (BYOK) ou tráfego do proxy TLS/túnel.

Esses valores dependem do ambiente e não são inventados aqui; meça com as
ferramentas pós-execução do ambiente onde o Tamakoshi roda.

## 3. BYOK por cliente (sem segredo em log/repo)

Cada tenant pode ter seu próprio provedor/chave no JSON de tenants:

```json
{
  "tenants": {
    "acme": {
      "api_key_env": "ACME_TAMAKOSHI_KEY",
      "brain": {"type": "opencode"},
      "byok": {
        "provider": "openai",
        "api_key_env": "ACME_OPENAI_API_KEY",
        "model": "gpt-exemplo"
      },
      "quotas": {"tool_calls_per_day": 200, "tokens_total": 200000}
    }
  }
}
```

Regras implementadas (testadas em `tests/test_fase16_byok.py`):

- `byok.provider` é obrigatório e restrito aos provedores mapeados em
  `prototype_agent/tenants.py`: `openai`, `anthropic`, `openrouter`, `google`,
  `groq`, `deepseek`, `xai`, `mistral`, `azure`.
- `byok.api_key_env` é o **nome** da variável de ambiente que contém a chave;
  o valor precisa existir na carga da configuração (falha fechada se ausente).
- Campo literal `byok.api_key` é rejeitado; nunca commite a chave no JSON.
- O runtime resolve o segredo em memória e injeta **somente no subprocesso do
  cérebro** na variável de ambiente esperada pelo provedor (ex.: `openai` →
  `OPENAI_API_KEY`).
- O segredo não é persistido em casa/tenant, `status`, `describe_tenants`,
  logs ou eventos; se o provedor ecoar a credencial em erro, a mensagem é
  redigida para `[REDACTED]` antes de exceção/log/auditoria.
- Em BYOK o cliente paga o provedor diretamente; o custo de modelo na fatura
  do operador é zero (cobre-se runtime/governança), sem prejuízo das cotas de
  uso do tenant.

## 4. Como estimar a fatura de um tenant

1. `GET /api/usage` (com a chave do tenant) → `totals` e `by_tool`;
2. se `tokens_measured=true`, aplicar `P_in`/`P_out` do contrato do provedor
   (ou do cliente, em BYOK, onde o custo é dele);
3. se `tokens_measured=false`, cobrar por assinatura/requisição usando
   `tool_calls`, `chat_requests` e `sessions`;
4. guardar o CSV (`/api/usage/report?format=csv`) junto à auditoria
   (`/api/audit/export`) como evidência mensal.

Lembrete: os cenários deste documento são **estimativas**; não há preço de
provedor embutido no código nem neste repositório.
