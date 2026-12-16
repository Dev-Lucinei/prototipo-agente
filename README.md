# Protótipo de agente pessoal — cérebro OpenCode

Protótipo inicial construído a partir da investigação da arquitetura de um
agente pessoal hatch/Muse (Tamakoshi). A divisão é a mesma encontrada lá:

- **Cérebro: OpenCode.** Quem pensa e executa o loop de agente é o OpenCode,
  chamado de forma não interativa com `opencode run --format json`.
- **Daemon coordenador:** este código. Mantém a casa do agente, carrega
  identidade/persona/memória, persiste sessões, oferece canais (CLI e HTTP)
  e roda heartbeat/agendamentos.
- **Executor isolado:** comandos locais só por lista permitida, sem shell,
  com timeout e diretório restrito — equivalente simplificado ao hatch-execd.

## Arquitetura

```
Usuário (CLI / chat web)
        │
Daemon coordenador (prototype_agent/daemon.py)
        ├── Contexto: AGENTS > IDENTITY > SOUL > USER > MEMORY > síntese
        ├── Memória: MEMORY.md + memory/AAAA-MM-DD.md, people/, groups/, topics/
        ├── Sessões: agents/agent-<id>/sessions/*.jsonl + metadados + compactação
        ├── Executor: lista permitida, sem shell, timeout, cwd restrito
        └── Heartbeat/agendamentos: state/heartbeat.json, config/schedules.json
        │
Cérebro: OpenCode (prototype_agent/model.py)
        opencode run --format json [--model provider/model] [--agent nome]
                     [--server URL] [--session <id>] <prompt>
```

A continuidade de conversa é mantida mapeando a sessão do protótipo para o
`sessionID` devolvido pelo OpenCode em `home/state/opencode-sessions.json` e
reutilizando `--session <id>` nas mensagens seguintes. Na primeira mensagem,
o daemon injeta o contexto completo; nas seguintes, envia só a mensagem nova.

## Requisitos

- Python 3.11+ (somente biblioteca padrão)
- OpenCode instalado e configurado com um provedor/modelo

## Uso

```bash
cd prototipo-agente

# estado do agente
python3 run.py status

# diagnóstico do cérebro OpenCode (instalação, modelos free, autenticação)
python3 run.py doctor

# retenção de sessões: dry-run por padrão, --apply remove de fato
python3 run.py cleanup --max-age-days 30 --max-count 50
python3 run.py cleanup --max-age-days 30 --max-count 50 --apply

# uma mensagem pelo terminal (cérebro: OpenCode)
python3 run.py chat "olá, quem é você?"

# chat web + API local em http://127.0.0.1:8765
python3 run.py serve

# habilitar /shell com comandos permitidos (echo, date, pwd, ls, whoami)
python3 run.py --allow-shell serve

# limpeza de sessões antigas (dry-run por padrão; --apply para executar)
python3 run.py cleanup --max-age-days 30 --max-count 50
python3 run.py cleanup --max-age-days 30 --max-count 50 --apply
```

Comandos internos do chat: `/lembrar <texto>`, `/memoria <termo>`,
`/shell <comando>` e `/status`. Todo o resto vai para o OpenCode.

## Configuração do cérebro

Variáveis de ambiente:

| Variável | Uso |
|---|---|
| `OPENCODE_BIN` | caminho do binário (padrão: `opencode` no PATH) |
| `OPENCODE_MODEL` | modelo no formato `provider/model` |
| `OPENCODE_MODELS` | lista de modelos separados por vírgula, tentados em ordem quando um atinge limite free ou trava |
| `OPENCODE_AGENT` | agente do OpenCode a usar |
| `OPENCODE_SERVER_URL` | conectar a um `opencode serve` já rodando (`OPENCODE_ATTACH_URL` ainda é aceito) |
| `OPENCODE_STANDALONE=1` | passar `--standalone` ao `opencode run` |
| `OPENCODE_AUTO=1` | passar `--auto` (permissões automáticas; use com cuidado) |

Exemplo apontando para a instalação típica:

```bash
OPENCODE_BIN=~/.opencode/bin/opencode python3 run.py serve
```

## Testes

```bash
python3 -m unittest discover -s tests -v
```

Os testes usam um cérebro mock; o modo normal é sempre OpenCode
(`--brain mock` existe só para teste/demonstração offline).

## O que já funciona

- Identidade, persona, usuário, protocolos e memória carregados de arquivos,
  com precedência explícita documentada em `home/AGENTS.md`.
- Memória diária com escrita e busca; pessoas, grupos e tópicos como pastas.
- Sessões persistentes em JSONL com metadados, compactação de contexto e
  marca de flush de memória; cache incremental evita reler a transcrição
  inteira a cada mensagem (ver `FASE-3.md`).
- Cérebro OpenCode com continuidade de sessão e parse dos eventos JSON.
- Executor local restrito, heartbeat e agendamentos simples.
- Auditoria do cérebro: cada tentativa (modelo, desfecho, duração) é
  registrada em `home/state/brain-log.jsonl`, sem conteúdo da conversa;
  `audit_summary()` resume tentativas por modelo e desfecho (ver `FASE-5.md`).
- Retenção/limpeza de sessões antigas (`cleanup`): política configurável por
  idade e/ou quantidade, nunca apaga sessão ativa, dry-run por padrão e
  `--apply` para executar (ver `FASE-6.md`).
- Contrato de resumo de subagente (subset R1-R11 checkável): validação
  estruturada de campos/evidência/status, com regra `done != accepted`; base
  para delegação real (ver `FASE-7.md`).
- Policy gate de autonomia A/B/C com enforcement no daemon (A/B automáticas, C
  exige aprovação explícita), decisões auditadas em
  `state/policy-decisions.jsonl` sem conteúdo sensível (ver `FASE-8.md`).
- Event log unificado JSONL (`state/events.jsonl`) para cérebro/gates/cleanup/
  delegação, com idempotência por `event_id`, resumo consultável e filtro de
  conteúdo sensível (ver `FASE-9.md`).
- Delegação real a subagente OpenCode via API local (`POST /api/session`,
  `POST /api/session/{id}/prompt`), com gate de política, validação de resumo,
  timeout e auditoria (ver `FASE-10.md`).
- Chat web e API HTTP locais (`GET /api/status`, `POST /api/chat`).

## Próximos passos sugeridos

1. Canal WhatsApp ligado à mesma sessão e memória.
2. Conectores (e-mail, calendário, navegador) com aprovação por ação.
3. Empacotar a célula (container) separando imagem do runtime e volume da casa.
4. Integrar delegação ao fluxo de chat/CLI com seleção automática de subagente.
