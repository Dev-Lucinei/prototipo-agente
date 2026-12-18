#!/usr/bin/env bash
# Instalação do Tamakoshi em um diretório isolado (sem root, sem pip, stdlib only).
#
# Uso local (a partir do checkout):
#   bash scripts/install.sh --dir "$HOME/tamakoshi"
#
# Uso remoto (depois de publicar o repositório privado no GitHub):
#   curl -fsSL https://raw.githubusercontent.com/SEU_USUARIO/tamakoshi/main/scripts/install.sh \
#     | TAMAKOSHI_TARBALL_URL=https://github.com/SEU_USUARIO/tamakoshi/archive/refs/heads/main.tar.gz \
#       bash -s -- --dir "$HOME/tamakoshi"
set -euo pipefail

TARGET="${TAMAKOSHI_INSTALL_DIR:-$HOME/.tamakoshi}"
SOURCE="${TAMAKOSHI_SOURCE:-}"

usage() {
  cat <<'EOF'
Instala o Tamakoshi em um diretório isolado.

Opções:
  --dir <diretório>     destino da instalação (padrão: ~/.tamakoshi)
  --source <diretório>  checkout local do projeto (ou use TAMAKOSHI_SOURCE)
  -h, --help            mostra esta ajuda

Variáveis:
  TAMAKOSHI_TARBALL_URL  URL .tar.gz do projeto quando o script é executado
                         via curl (sem checkout local)
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dir)
      [ "$#" -ge 2 ] || { echo "erro: --dir exige um valor" >&2; exit 2; }
      TARGET="$2"; shift 2 ;;
    --source)
      [ "$#" -ge 2 ] || { echo "erro: --source exige um valor" >&2; exit 2; }
      SOURCE="$2"; shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    *)
      echo "erro: opção desconhecida: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if ! command -v python3 >/dev/null 2>&1; then
  echo "erro: python3 (>= 3.11) é obrigatório" >&2
  exit 1
fi
python3 - <<'PY'
import sys
if sys.version_info < (3, 11):
    raise SystemExit("erro: Python >= 3.11 é obrigatório (encontrado %s)" % sys.version.split()[0])
PY

TMP_DOWNLOAD=""
cleanup() { if [ -n "$TMP_DOWNLOAD" ]; then rm -rf "$TMP_DOWNLOAD"; fi; }
trap cleanup EXIT

if [ -z "$SOURCE" ]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
  if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/../run.py" ]; then
    SOURCE="$(cd "$SCRIPT_DIR/.." && pwd)"
  elif [ -n "${TAMAKOSHI_TARBALL_URL:-}" ]; then
    TMP_DOWNLOAD="$(mktemp -d)"
    echo "Baixando $TAMAKOSHI_TARBALL_URL ..."
    curl -fsSL "$TAMAKOSHI_TARBALL_URL" -o "$TMP_DOWNLOAD/project.tar.gz"
    tar -xzf "$TMP_DOWNLOAD/project.tar.gz" -C "$TMP_DOWNLOAD"
    SOURCE="$(find "$TMP_DOWNLOAD" -maxdepth 2 -type f -name run.py -printf '%h\n' | head -n 1)"
  else
    echo "erro: não encontrei o checkout local. Rode a partir do repositório ou defina --source/TAMAKOSHI_TARBALL_URL." >&2
    exit 1
  fi
fi

SOURCE="$(cd "$SOURCE" && pwd)"
if [ ! -f "$SOURCE/run.py" ] || [ ! -d "$SOURCE/prototype_agent" ]; then
  echo "erro: --source não parece ser o projeto Tamakoshi: $SOURCE" >&2
  exit 1
fi

mkdir -p "$TARGET/app" "$TARGET/bin" "$TARGET/home"

# Copia apenas o runtime e o template, sem estado/cache de uma instalação anterior.
tar -C "$SOURCE" \
  --exclude='__pycache__' --exclude='*.pyc' --exclude='.git' \
  --exclude='home/state' --exclude='home/agents' --exclude='home/workspace' \
  --exclude='home/memory' \
  -cf - prototype_agent run.py scripts home | tar -C "$TARGET/app" -xf -

cat > "$TARGET/bin/tamakoshi" <<EOF
#!/usr/bin/env bash
set -euo pipefail
exec python3 "$TARGET/app/run.py" --home "\${TAMAKOSHI_HOME:-$TARGET/home}" "\$@"
EOF
chmod +x "$TARGET/bin/tamakoshi"

# Inicializa a casa do agente a partir do template (idempotente, não sobrescreve).
python3 "$TARGET/app/run.py" --home "$TARGET/home" init --template "$TARGET/app/home" >/dev/null

# Verificação real de instalação (offline, cérebro mock só para checagem).
"$TARGET/bin/tamakoshi" --brain mock status >/dev/null

echo "Instalação OK: $TARGET"
echo "Binário: $TARGET/bin/tamakoshi"
echo "Home:    $TARGET/home"
echo "Adicione ao PATH se quiser: export PATH=\"$TARGET/bin:\$PATH\""
