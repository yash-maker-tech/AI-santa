"""Configuration loader for Santa AI LiveAvatar backend."""
from __future__ import annotations

import json
import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")
load_dotenv(Path(__file__).resolve().parent / ".env")


def _load_api_keys_json() -> dict:
    p = ROOT_DIR / "config" / "api_keys.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


_CFG_JSON = _load_api_keys_json()

LIVEAVATAR_API_KEY: str = os.getenv("LIVEAVATAR_API_KEY", "").strip()
LIVEAVATAR_AVATAR_ID: str = os.getenv("LIVEAVATAR_AVATAR_ID", "").strip()
LIVEAVATAR_API_BASE: str = os.getenv("LIVEAVATAR_API_BASE", "https://api.liveavatar.com/v1").rstrip("/")

GEMINI_API_KEY: str = (
    os.getenv("GEMINI_API_KEY", "").strip()
    or str(_CFG_JSON.get("gemini_api_key", "")).strip()
)
ASSISTANT_NAME: str = str(_CFG_JSON.get("assistant_name", "SANTA")).strip() or "SANTA"
VOICE_NAME: str = str(_CFG_JSON.get("voice_name", "Fenrir")).strip() or "Fenrir"

ALLOWED_AUDIO_HOSTS: set[str] = {
    h.strip().lower()
    for h in os.getenv("ALLOWED_AUDIO_HOSTS", "").split(",")
    if h.strip()
}

BACKEND_HOST: str = os.getenv("BACKEND_HOST", "127.0.0.1")
BACKEND_PORT: int = int(os.getenv("BACKEND_PORT", "8001"))
SESSION_TTL_SECONDS: int = int(os.getenv("SESSION_TTL_SECONDS", "900"))

# LiveAvatar Lite Mode audio requirements: 24 kHz, mono, signed 16-bit little-endian PCM
TARGET_SAMPLE_RATE: int = 24000
TARGET_CHANNELS: int = 1
TARGET_SAMPLE_WIDTH: int = 2  # bytes (16-bit)
# ~0.5s chunks (24000 * 2 * 0.5 = 24000 bytes) — well under LiveAvatar's 1MB WS limit
PCM_CHUNK_BYTES: int = 24000
