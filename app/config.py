"""ShadowINT configuration — everything env-overridable, phone-first defaults."""
import os
from pathlib import Path

APP_NAME = "ShadowINT"
APP_VERSION = "0.1.0"

HOME_DIR = Path(os.environ.get("SHADOWINT_HOME", str(Path.home() / "shadowint")))
DATA_DIR = Path(os.environ.get("SHADOWINT_DATA", str(HOME_DIR / "data")))
DB_PATH = DATA_DIR / "shadowint.db"
IMAGES_DIR = DATA_DIR / "images"
FP_PATH = DATA_DIR / "prnu_fingerprint.npy"

HOST = os.environ.get("SHADOWINT_HOST", "0.0.0.0")
PORT = int(os.environ.get("SHADOWINT_PORT", "8000"))
CONCURRENCY = int(os.environ.get("SHADOWINT_CONCURRENCY", "4"))  # parallel scans cap
NODE_CAP = int(os.environ.get("SHADOWINT_NODE_CAP", "1500"))
HTTP_TIMEOUT = 14.0
UA = "ShadowINT/0.1 (+local-osint; Termux)"

SPIDERFOOT = os.environ.get("SHADOWINT_SPIDERFOOT", "http://127.0.0.1:5050")


def ensure_dirs() -> None:
    for d in (DATA_DIR, IMAGES_DIR):
        d.mkdir(parents=True, exist_ok=True)
