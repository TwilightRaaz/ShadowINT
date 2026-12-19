#!/data/data/com.termux/files/usr/bin/bash
# ShadowINT foreground launcher — called by `shadowstart:PORT` from anywhere.
# Boot: clear screen -> ASCII banner -> credit -> staged progress lines -> server.
# Runs in THIS session; Ctrl+C stops it. No tmux, no daemon.
set -u
PORT="${1:-8000}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

case "$PORT" in
  ''|*[!0-9]*)
    echo "[ShadowINT] invalid port '$PORT' — usage: shadowstart:8000"; exit 1 ;;
esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || {
  echo "[ShadowINT] invalid port '$PORT' — usage: shadowstart:8000"; exit 1; }

# ---------- theme colors (#0D1117 UI palette) ----------
STEEL=$'\033[38;2;88;166;255m'    # #58A6FF banner/ready
LIGHT=$'\033[38;2;201;209;217m'   # #C9D1D9 progress lines
DIM=$'\033[2;139;148;158m'        # #8B949E credit
CRIM=$'\033[38;2;248;81;73m'      # #F85149 errors
RESET=$'\033[0m'

# ---------- clear entire screen (incl. scrollback) ----------
printf '\033[2J\033[3J\033[H'

# ---------- banner: user-selected art (always, no width fallback) ----------
BANNER=$(cat <<'BANNER_EOF'
.---------------------------------------------------------------------------.
|  _________.__                 .___               .___  _______ ___________|
| /   _____/|  |__  _____     __| _/ ____ __  _  __|   | \      \\__    ___/|
| \_____  \ |  |  \ \__  \   / __ | /  _ \\ \/ \/ /|   | /   |   \ |    |   |
| /        \|   Y  \ / __ \_/ /_/ |(  <_> )\     / |   |/    |    \|    |   |
|/_______  /|___|  /(____  /\____ | \____/  \/\_/  |___|\____|__  /|____|   |
|        \/      \/      \/      \/                             \/          |
'---------------------------------------------------------------------------.'
BANNER_EOF
)

# ---------- banner (steel blue) ----------
BWIDTH=0
while IFS= read -r l; do
  [ "${#l}" -gt "$BWIDTH" ] && BWIDTH="${#l}"
done <<< "$BANNER"
while IFS= read -r l; do
  printf '%s%s%s\n' "$STEEL" "$l" "$RESET"
done <<< "$BANNER"

# ---------- credit: small, bottom right of banner ----------
CREDIT="made by TwilightRaaz"
PAD=$(( BWIDTH - ${#CREDIT} ))
[ "$PAD" -lt 0 ] && PAD=0
printf '%s%*s%s%s\n' "$DIM" "$PAD" "" "$CREDIT" "$RESET"

# ---------- staged progress ----------
sleep 0.5
printf '%sInitialising Shadow.%s\n' "$LIGHT" "$RESET"
sleep 0.6
printf '%sJumpstarting Server.%s\n' "$LIGHT" "$RESET"
sleep 0.6

# port already busy? (part of jumpstarting the server)
if python3 -c 'import socket,sys
s=socket.socket(); s.settimeout(0.4)
sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1])))==0 else 1)' "$PORT" 2>/dev/null; then
  printf '%s[ShadowINT] port %s is already in use.%s\n' "$CRIM" "$PORT" "$RESET"
  printf '%s  → already running in another session? Ctrl+C there first%s\n' "$DIM" "$RESET"
  printf '%s  → or pick another:  shadowstart:%s%s\n' "$DIM" "$((PORT == 65535 ? 8000 : PORT + 1))" "$RESET"
  exit 1
fi

printf '%sCreating Environment.%s\n' "$LIGHT" "$RESET"
if ! bash "$ROOT/setup/ensure_deps.sh"; then
  printf '%s[ShadowINT] core tools missing; self-repair failed.%s\n' "$CRIM" "$RESET"
  printf '%s  → check network, run again: shadowstart:%s — details: data/install.log%s\n' "$DIM" "$PORT" "$RESET"
  exit 1
fi

sleep 0.4
printf '%sReady.%s\n' "$STEEL" "$RESET"
sleep 0.4

cd "$ROOT"
export SHADOWINT_HOME="$ROOT"
export SHADOWINT_PORT="$PORT"
printf '%s  → http://127.0.0.1:%s%s   (Ctrl+C = stop)\n' "$STEEL" "$PORT" "$RESET"
exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port "$PORT"
