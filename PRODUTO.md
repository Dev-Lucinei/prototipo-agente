# Tamakoshi — produto

## Proposta de valor

Tamakoshi é um **agente de IA operacional com casa própria** (identidade,
memória, sessões e workspace persistentes) que executa tarefas reais via
ferramentas auditadas, com política de permissão A/B/C, aprovação explícita
para ações sensíveis, isolamento por cliente (tenant), cotas e BYOK.

Em uma frase: **um runtime de agente vendável por assinatura, que roda na sua
infraestrutura ou na nossa, sem colocar segredo do cliente no nosso repositório
e sem permitir que um cliente veja ou altere o workspace de outro.**

O que dói hoje no mercado de "agentes":

- protótipos inseguros que dão shell livre ao modelo e vazam contexto/segredos;
- SaaS fechado onde o cliente não controla a chave do provedor nem o dado;
- ausência de trilha de auditoria confiável para cobrar e para prestar contas;
- ferramentas que fingem execução (mock) em vez de mostrar evidência real.

O Tamakoshi resolve com: loop de ferramentas estrito (protocolo JSON único),
confinamento lógico de workspace, aprovação com fingerprint do alvo, auditoria
append-only por tenant, medição de uso/cotas por tenant e BYOK por cliente.

## ICP (perfil de cliente ideal)

1. **Pequenas e médias empresas de tecnologia / agências** que querem um
   agente operacional para seus próprios repositórios e tarefas internas, com
   10–200 usuários e exigência de isolamento e auditoria.
2. **Times de plataforma/DevEx** que já usam OpenCode/LLM e precisam de uma
   camada de governança (política, aprovação, cotas, auditoria, BYOK) por time
   ou por cliente.
3. **Consultorias e integradores** que entregam automação com IA para vários
   clientes e precisam de multi-tenant real, medição de uso por cliente e
   trilha de auditoria exportável para o contrato.

Fora do ICP inicial: consumidor final não técnico, execução em escala de
milhares de tenants simultâneos, ou ambientes que exigem sandbox de kernel
(o confinamento aqui é lógico — ver `docs/SEGURANCA.md`).

## 3 casos de uso concretos

### 1. Assistente de engenharia por cliente (multi-tenant)

Uma consultoria atende 5 clientes com o mesmo servidor Tamakoshi. Cada cliente
tem sua própria `api_key`, sua casa isolada (`tenants/<id>/workspace`,
sessões, memória e auditoria) e sua cota. O cliente A pede "liste os arquivos
e rode os testes"; o cliente B não consegue ler nem escrever no workspace de A
(mesmo com `../` ou caminho absoluto), nem aprovar aprovações pendentes de A.
Uso de ferramentas, requisições de chat e tempo ficam medidos por tenant para
faturamento.

Fluxo real: `POST /api/chat` ou `POST /api/tools/call` com
`Authorization: Bearer <chave-do-tenant>`.

### 2. Agente com BYOK para empresa regulada

Um cliente exige que a chave do provedor de LLM fique na conta dele. O
operador configura `byok` no JSON de tenants apenas como **referência**
(`{"provider": "openai", "api_key_env": "ACME_OPENAI_KEY", "model": "..."}`);
a chave é resolvida em memória no runtime do tenant, injetada somente no
subprocesso do cérebro e nunca aparece em log, auditoria, status ou
repositório. O cliente controla provedor/modelo e paga o provedor diretamente;
o operador cobra pelo runtime/governança.

### 3. Governança e cobrança com cotas e auditoria

Um time interno define cota diária de chamadas de ferramenta e de requisições
de chat por tenant. Ao esgotar a cota, a resposta é tipada
(`error_code: quota_exceeded`, HTTP 429, `details` com quota/limite/usado),
com mensagem clara, **sem executar a ferramenta e sem alterar workspace ou
transcrição**. O admin exporta a auditoria do tenant
(`GET /api/audit/export`, JSONL append-only com hash chain) para conciliação e
prestação de contas.

## Diferencial competitivo

| Diferencial | Por que importa |
|---|---|
| Isolamento real por tenant em disco + API key por cliente | Consultorias e times conseguem vender para vários clientes no mesmo runtime sem vazamento cruzado (testado). |
| Política A/B/C + aprovação com fingerprint | Ações de escrita/execução destrutivas não rodam sem aprovação explícita; se o alvo mudar entre aprovar e executar, a aprovação é invalidada. |
| Auditoria append-only por tenant com hash chain e export | Trilha de responsabilidade para contrato, incidentes e cobrança; sem conteúdo sensível nem segredo. |
| Medição de uso + cotas tipadas | Cobrança por consumo e contenção de custo sem efeito colateral quando bloqueado. |
| BYOK sem segredo em repo/log | Cliente mantém a chave do provedor; operador não vira cofre de segredo em texto claro. |
| Cérebro plugável (OpenCode real; mock determinístico só para teste/demo) | Não há "mock fingindo conclusão": o mock é declarado e o benchmark usa cérebro real com evidência de ferramentas. |
| Empacotamento simples (python stdlib, Docker, instalador um comando) | Implantação rápida em VPS/on-prem, sem dependência de framework pesado. |

## Instalação e operação (visão geral)

- Local, one-liner a partir do checkout:
  `bash scripts/install.sh --dir "$HOME/tamakoshi"`
  (detalhes e evidência em `docs/INSTALACAO.md`)
- Docker/Compose: `Dockerfile` + `docker-compose.yml` com serviços `init`,
  `daemon` (heartbeat), `app` (web/API) e volume `tamakoshi_state`.
  **Honestidade:** neste ambiente de desenvolvimento o Docker não está
  instalado, então `docker build`/`docker compose up` não foram executados
  aqui; foram validados YAML/sintaxe e o fluxo local equivalente. Veja
  `docs/INSTALACAO.md`.
- Exposição segura: loopback por padrão; reverse proxy TLS ou túnel; detalhes
  e cenários de ataque em `docs/SEGURANCA.md`.
- Benchmark real (2 rodadas): `python3 scripts/bench_autossuficiencia.py 2`
  (retomada: `python3 scripts/bench_autossuficiencia.py 2 --resume`). Só rode
  com cota real disponível; se o provedor retornar `free-limit`, o script para
  sem ciclos e registra o bloqueio (ver `docs/BENCHMARK.md`). Tentativa real em
  2026-12-18 parou no cenário A com `Free usage limit reached`, sem rodar os
  demais nem a rodada 2.

## Configuração por ambiente

Copie `.env.example` para `.env` (ignorado pelo git) e ajuste:

| Variável | Uso |
|---|---|
| `TAMAKOSHI_HOME` | casa do agente (estado/workspace/sessões) |
| `TAMAKOSHI_TENANTS_FILE` | JSON de tenants; habilita auth multi-tenant |
| `TAMAKOSHI_TEMPLATE_HOME` | template para semear casa de tenant |
| `TAMAKOSHI_ALLOW_NON_LOOPBACK` | libera bind não-loopback (exige auth) |
| `OPENCODE_BIN` | binário do OpenCode |
| `OPENCODE_MODEL` / `OPENCODE_MODELS` | modelo ou rotação de modelos |
| `OPENCODE_AGENT` | agente OpenCode |
| `OPENCODE_SERVER_URL` | servidor OpenCode já em execução |
| `OPENCODE_STANDALONE` / `OPENCODE_AUTO` | flags do `opencode run` |

## Git remoto / CI (bloqueado por autenticação nesta máquina)

Nenhum login/push foi tentado. Tudo o que é local está pronto:
`.github/workflows/ci.yml` (lint + suíte em Python 3.11/3.12 + validação
compose/build Docker) e instruções exatas em `docs/GIT-CI.md`.

## Documentos relacionados

- `README.md` — referência técnica e quickstart testado.
- `docs/INSTALACAO.md` — instalação local/Docker, env e evidências.
- `docs/SEGURANCA.md` — modelo de exposição, ameaças e testes.
- `docs/API.md` — endpoints multi-tenant, auth, uso, cotas e auditoria.
- `docs/CUSTOS.md` — cenários e fórmulas de custo estimado + BYOK.
- `docs/GIT-CI.md` — criação do repo privado, push e proteção da main.
- `docs/BENCHMARK.md` — comando exato, checkpoint e bloqueio de cota.
- `FASE-11.md` … `FASE-16.md` — evidências TDD por entrega (tenancy,
  segurança, auditoria, uso, cotas, BYOK).
- `docs/INSTALACAO.md` — instalação local em diretório limpo e Docker/CI.
- `scripts/demo_multi_tenant.py` — demo real via HTTP (auth, isolamento,
  aprovação, cotas 429, uso e auditoria com saída verdadeira).
