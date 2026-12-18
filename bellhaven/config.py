"""Settings. The token lives in .env (git-ignored), never in code."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_env()

BASE = os.environ.get("BH_BASE", "https://analyst-assessment-production.up.railway.app").rstrip("/")
TOKEN = os.environ.get("BH_TOKEN", "")
API = BASE + "/api/v1"

# The parent account every Bellhaven community should sit under.
BELLHAVEN_PARENT_NAME = "Bellhaven Senior Living (Parent Account)"

# Polite pause between website page loads, in seconds.
SCRAPE_PAUSE = 0.5

# Tag written at the start of every note this tool adds, so its changes are easy to find.
NOTE_TAG = "[bellhaven-sync]"
