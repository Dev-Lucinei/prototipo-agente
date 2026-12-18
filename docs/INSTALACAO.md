# Instalação

## Instalação local (um comando)

Requisito: Python 3.11+ (somente biblioteca padrão). Nenhum `pip install`.

Copie/cole a partir da raiz do checkout:

```bash
bash scripts/install.sh --dir "$HOME/tamakoshi"
```

O instalador copia o runtime para `<dir>/app`, cria a casa em `<dir>/home`
a partir do template (sem sobrescrever), gera o binário `<dir>/bin/tamakoshi`
e valida a instalação com `tamakoshi --brain mock status`.

Evidência real desta máquina (diretório temporário limpo):

```text
$ rm -rf /tmp/tamakoshi-clean-demo && bash scripts/install.sh --dir /tmp/tamakoshi-clean-demo
Instalação OK: /tmp/tamakoshi-clean-demo
Binário: /tmp/tamakoshi-clean-demo/bin/tamakoshi
Home:    /tmp/tamakoshi-clean-demo/home
Adicione ao PATH se quiser: export PATH="/tmp/tamakoshi-clean-demo/bin:$PATH"
$ /tmp/tamakoshi-clean-demo/bin/tamakoshi --brain mock status
{
  "agent": "Tamakoshi",
  "brain": "mock",
  "home": "/tmp/tamakoshi-clean-demo/home",
  ...
}
```

Para cérebro real, instale o OpenCode e exporte `OPENCODE_BIN`/`OPENCODE_MODELS`
ou use o padrão `opencode` no PATH; valide com `tamakoshi doctor`.

## Instalação remota (após publicar o repositório)

Depois de criar o repositório privado e fazer push (ver `docs/GIT-CI.md`):

```bash
curl -fsSL https://raw.githubusercontent.com/<SEU_USUARIO>/tamakoshi/main/scripts/install.sh \
  | TAMAKOSHI_TARBALL_URL=https://github.com/<SEU_USUARIO>/tamakoshi/archive/refs/heads/main.tar.gz \
    bash -s -- --dir "$HOME/tamakoshi"
```

Repo privado exige autenticação no `curl`; nesse caso prefira `gh repo clone` e
o instalador local.

## Docker / Docker Compose

`docker-compose.yml` define:

- `init`: one-shot que cria `/data` e copia o template `/app/home`;
- `daemon`: processo de fundo (heartbeat/agendamentos) compartilhando `/data`;
- `app`: web/API em `127.0.0.1:8765` do host (porta publicada só em loopback),
  com `TAMAKOSHI_TENANTS_FILE=/etc/tamakoshi/tenants.json` e
  `TAMAKOSHI_ALLOW_NON_LOOPBACK=1` (rede interna do container);
- volume nomeado `tamakoshi_state` = o estado (`/data`).

Preparo:

```bash
cp deploy/tenants.example.json deploy/tenants.json
# edite tenant/chaves/cotas; NUNCA commite deploy/tenants.json (ignorado)
cp .env.example .env
export TAMAKOSHI_DEMO_KEY="uma-chave-longa-aleatoria"
docker compose up --build
```

Validação de saúde: `curl -s http://127.0.0.1:8765/api/health` (sem auth).

### Honestidade sobre a prova em container

Neste ambiente de desenvolvimento **Docker não está instalado** (`docker:
command not found`) e o `gh` não está autenticado. Portanto:

- **Provado aqui:** instalação local limpa em diretório temporário com o
  script (acima); sintaxe/compilacão Python e shell via
  `python3 scripts/lint.py`; YAML do compose lido por parser
  (`PyYAML`: serviços `app`, `daemon`, `init`).
- **Não provado aqui (pendente de ambiente com Docker):** `docker build`,
  `docker compose config -q` oficial e `docker compose up`. O CI
  (`.github/workflows/ci.yml`) executa esses passos quando houver runner com
  Docker; não há alegação de prova em container feita neste ambiente.

## Configuração por ambiente

Tabela completa em `PRODUTO.md` e `.env.example`. Principais:

| Variável | Padrão | Uso |
|---|---|---|
| `TAMAKOSHI_HOME` | `./home` | casa do agente |
| `TAMAKOSHI_TENANTS_FILE` | vazio | JSON de tenants (ativa auth) |
| `TAMAKOSHI_TEMPLATE_HOME` | vazio | template para casas novas |
| `TAMAKOSHI_ALLOW_NON_LOOPBACK` | `0` | libera bind fora de loopback (só com auth) |
| `OPENCODE_BIN` | PATH / `~/.opencode/bin/opencode` | binário do cérebro |
| `OPENCODE_MODEL` / `OPENCODE_MODELS` | vazio | modelo/rotação |
| `OPENCODE_AGENT` | vazio | agente OpenCode |
| `OPENCODE_SERVER_URL` | vazio | servidor OpenCode existente |

## Comandos úteis do CLI

```bash
tamakoshi status
tamakoshi doctor
tamakoshi --brain mock tool-task "WRITE_FILE path=ok.txt content=oi"
tamakoshi serve --host 127.0.0.1 --port 8765
tamakoshi serve --tenants-file deploy/tenants.json --template-home home
tamakoshi background --interval 60
tamakoshi hash-key            # lê chave do stdin e imprime sha256 (para tenants)
tamakoshi tenants --tenants-file deploy/tenants.json  # metadados sem segredos
```

## Demo real e Docker (honestidade)

A demo real multi-tenant/cotas/auditoria roda sem rede externa:

```bash
python3 scripts/demo_multi_tenant.py
```

Ela sobe o servidor real em loopback efêmero com casas temporárias e imprime
as respostas HTTP (401 sem chave, isolamento de workspace/aprovação, 429 de
cota, uso e auditoria `valid:true`). Evidência de instalação limpa e a
ressalva de que **Docker não foi executado neste ambiente** (só YAML/parser e
fluxo local equivalente) estão em `docs/INSTALACAO.md`.
