#!/data/data/com.termux/files/usr/bin/bash
# ShadowINT one-time bootstrap.
#   1. copies the project to ~/shadowint (so the command works from anywhere)
#   2. registers `shadowstart:PORT` in ~/.bashrc
# After this, just open a session and type:  shadowstart:8000
set -e
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$HOME/shadowint"

if [ "$SRC" != "$DEST" ]; then
  echo "[ShadowINT] copying to $DEST (keeps existing data)..."
  mkdir -p "$DEST"
  cp -r "$SRC/." "$DEST/"
else
  echo "[ShadowINT] already at $DEST"
fi

RC="$HOME/.bashrc"
touch "$RC"
if grep -q "# >>> shadowint >>>" "$RC" 2>/dev/null; then
  sed -i '\|# >>> shadowint >>>|,\|# <<< shadowint <<<|d' "$RC"
fi
cat >> "$RC" <<'EOF'

# >>> shadowint >>>
shadowstart() {
  local p="${1:-8000}"
  if ! [[ "$p" =~ ^[0-9]{1,5}$ ]] || [ "$p" -gt 65535 ]; then
    echo "[ShadowINT] invalid port '$p' — usage: shadowstart:8000"; return 1
  fi
  bash "$HOME/shadowint/setup/start.sh" "$p"
}
command_not_found_handle() {
  case "$1" in
    shadowstart:*)
      local p="${1#shadowstart:}"
      if ! [[ "$p" =~ ^[0-9]{1,5}$ ]] || [ "$p" -gt 65535 ]; then
        echo "[ShadowINT] invalid port '$p' — usage: shadowstart:8000"; return 1
      fi
      bash "$HOME/shadowint/setup/start.sh" "$p" ;;
    *)
      echo "bash: $1: command not found" >&2; return 127 ;;
  esac
}
# <<< shadowint <<<
EOF

echo "[ShadowINT] installed."
echo "  → open a NEW Termux session (or run: source ~/.bashrc)"
echo "  → then type:  shadowstart:8000"
echo "    first run installs every tool (a few minutes); later runs start instantly."
