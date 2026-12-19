#!/data/data/com.termux/files/usr/bin/bash
# ShadowINT dependency doctor — runs at EVERY start.
#   TIER0 core (web stack)   : repair → still missing → fail (app cannot run)
#   TIER1 lab (numpy/pillow) : repair → still missing → image LAB off, app runs
#   TIER2 extras (maigret…)  : repair → still missing → built-in backup stays active
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY="$(command -v python3 || command -v python || true)"
[ -n "$PY" ] || { echo "  [FATAL] python not found — run: pkg install python"; exit 1; }

mkdir -p "$ROOT/data"
LOG="$ROOT/data/install.log"
: > "$LOG"
PIP="$PY -m pip"
if ! $PY -m pip --version >/dev/null 2>&1; then
  command -v pkg >/dev/null 2>&1 && pkg install -y python-pip >>"$LOG" 2>&1
fi

have() { $PY -c "import $1" 2>/dev/null; }
pipfix() { timeout 600 $PIP install --no-input "$1" >>"$LOG" 2>&1 || true; }

# ---------- TIER0: core ----------
CORE_PAIRS="starlette:starlette uvicorn:uvicorn websockets:websockets aiosqlite:aiosqlite httpx:httpx dns:dnspython multipart:python-multipart"
core_missing=""
for pair in $CORE_PAIRS; do
  have "${pair%%:*}" || core_missing="$core_missing ${pair##*:}"
done
if [ -n "$core_missing" ]; then
  echo "  [fix] core missing:$core_missing → installing (log: data/install.log)"
  pipfix -r "$ROOT/requirements.txt"
  # pinpoint retry
  for pair in $CORE_PAIRS; do
    mod="${pair%%:*}"; pkg="${pair##*:}"
    have "$mod" || { echo "  [fix] retry $pkg"; pipfix "$pkg"; }
  done
fi
core_missing=""
for pair in $CORE_PAIRS; do
  have "${pair%%:*}" || core_missing="$core_missing ${pair##*:}"
done

# ---------- TIER1: image lab ----------
lab_state="ok"
if ! have numpy || ! have PIL; then
  echo "  [fix] numpy/pillow missing → pkg install"
  command -v pkg >/dev/null 2>&1 && pkg install -y python-numpy python-pillow >>"$LOG" 2>&1
  if ! have numpy || ! have PIL; then
    echo "  [fix] pkg failed → pip build (slow, one time)"
    pipfix numpy; pipfix pillow
  fi
  if have numpy && have PIL; then lab_state="ok (repaired)"
  else lab_state="MISSING → image LAB disabled (backup: pkg install python-numpy python-pillow)"; fi
fi

# ---------- TIER2: extras ----------
extra_state=""
for pair in maigret:maigret holehe:holehe; do
  mod="${pair%%:*}"; pkg="${pair##*:}"
  if have "$mod"; then extra_state="$extra_state $mod=ok"
  else
    echo "  [fix] $pkg missing → attempting install"
    timeout 420 $PIP install --no-input "$pkg" >>"$LOG" 2>&1 || true
    if have "$mod"; then extra_state="$extra_state $pkg=ok(repaired)"
    else extra_state="$extra_state $pkg=MISSING→backup active"; fi
  fi
done

# ---------- report ----------
if [ -n "$core_missing" ]; then
  echo "[ShadowINT] deps: CORE FAIL:$core_missing"
  echo "  last log lines:"
  tail -n 12 "$LOG" 2>/dev/null | sed 's/^/    /'
  exit 1
fi
echo "[ShadowINT] deps: core=ok · lab=$lab_state · extras:$extra_state"
exit 0
