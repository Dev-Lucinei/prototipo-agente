# Git remoto, branch e CI

Estado nesta máquina: **sem remote configurado e `gh` sem login**. Nada de
login/push foi executado (bloqueio esperado). Quando a usuária autenticar,
siga os comandos abaixo.

## 1. Autenticar o GitHub CLI

```bash
gh auth login
gh auth status
```

## 2. Criar o repositório privado e conectar o remote

A partir da raiz do projeto (`prototipo-agente`):

```bash
gh repo create tamakoshi --private --source=. --remote=origin
git push -u origin feat/tool-layer
```

Se preferir criar pelo navegador, crie o repo privado vazio e rode:

```bash
git remote add origin git@github.com:<SEU_USUARIO>/tamakoshi.git
git push -u origin feat/tool-layer
```

## 3. Criar a branch main e proteger

Após revisão/aceite da usuária (merge feito só por ela):

```bash
git checkout -b main
git push -u origin main
gh api -X PUT repos/<SEU_USUARIO>/tamakoshi/branches/main/protection \
  -F required_status_checks.strict=true \
  -F required_status_checks.contexts[]="test (3.11)" \
  -F required_status_checks.contexts[]="test (3.12)" \
  -F required_status_checks.contexts[]="docker" \
  -F enforce_admins=true \
  -F required_pull_request_reviews.required_approving_review_count=1 \
  -F restrictions=null
```

Alternativa pela UI: Settings → Branches → Add branch protection rule →
`main` → exigir Pull Request + checks `test (3.11)`, `test (3.12)` e `docker`.

## 4. CI pronto no repositório

`.github/workflows/ci.yml` roda em push/PR:

- **test** (Python 3.11 e 3.12): `python3 scripts/lint.py` e
  `python3 -m unittest discover -s tests -v`.
- **docker**: `docker compose -f docker-compose.yml config -q` e
  `docker build -t tamakoshi:ci .`.

## 5. Instalação remota (depois do push)

O instalador de uma linha via `curl` usa o tarball do repo privado (o `curl`
precisa de token/autenticação para repo privado). Exemplo com `gh`:

```bash
curl -fsSL https://raw.githubusercontent.com/<SEU_USUARIO>/tamakoshi/main/scripts/install.sh \
  | TAMAKOSHI_TARBALL_URL=https://github.com/<SEU_USUARIO>/tamakoshi/archive/refs/heads/main.tar.gz \
    bash -s -- --dir "$HOME/tamakoshi"
```

Para repo privado, baixe com `gh repo clone` e rode o instalador local:

```bash
gh repo clone <SEU_USUARIO>/tamakoshi
cd tamakoshi && bash scripts/install.sh --dir "$HOME/tamakoshi"
```
