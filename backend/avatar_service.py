"""Per-user isolated HeyGen LiveAvatar (Lite Mode) session manager for @heygen/liveavatar-web-sdk."""
from __future__ import annotations

import asyncio
import base64
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

import httpx

from backend.audio_service import (
    fetch_audio_bytes,
    mp3_to_pcm_24k,
    normalize_pcm_s16le,
    pcm_to_chunks,
)
from backend.config import (
    LIVEAVATAR_API_BASE,
    LIVEAVATAR_API_KEY,
    LIVEAVATAR_AVATAR_ID,
    SESSION_TTL_SECONDS,
)


@dataclass
class AvatarSession:
    session_id: str
    avatar_id: str
    liveavatar_session_id: str
    session_token: str
    created_at: float = field(default_factory=time.time)
    last_active: float = field(default_factory=time.time)
    last_audio_chunks: list[str] = field(default_factory=list)
    last_response_text: str = ""
    closed: bool = False


class LiveAvatarService:
    """Manages isolated LiveAvatar Lite Mode session tokens and audio chunks per user."""

    def __init__(self):
        self._sessions: dict[str, AvatarSession] = {}
        self._cleanup_task: Optional[asyncio.Task] = None

    def start_cleanup_loop(self) -> None:
        if self._cleanup_task is None or self._cleanup_task.done():
            self._cleanup_task = asyncio.create_task(self._cleanup_expired_loop())

    async def _cleanup_expired_loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            now = time.time()
            expired = [
                sid
                for sid, sess in list(self._sessions.items())
                if now - sess.last_active > SESSION_TTL_SECONDS
            ]
            for sid in expired:
                await self.stop_session(sid)

    def get_session(self, session_id: str) -> Optional[AvatarSession]:
        sess = self._sessions.get(session_id)
        if sess and not sess.closed:
            sess.last_active = time.time()
            return sess
        return None

    async def create_session_token(self, avatar_id: Optional[str] = None) -> AvatarSession:
        """Authenticate with LiveAvatar server-side and create a LITE Mode session_token."""
        api_key = LIVEAVATAR_API_KEY
        chosen_avatar = (avatar_id or LIVEAVATAR_AVATAR_ID).strip()

        if not api_key:
            raise RuntimeError(
                "LIVEAVATAR_API_KEY is not configured. Add your LiveAvatar API key to .env."
            )
        if not chosen_avatar:
            raise RuntimeError(
                "LIVEAVATAR_AVATAR_ID is not configured. Add your approved Santa avatar ID to .env."
            )

        async with httpx.AsyncClient(timeout=20.0) as client:
            tok_resp = await client.post(
                f"{LIVEAVATAR_API_BASE}/sessions/token",
                headers={
                    "X-API-KEY": api_key,
                    "Content-Type": "application/json",
                },
                json={
                    "mode": "LITE",
                    "avatar_id": chosen_avatar,
                },
            )
            if tok_resp.status_code >= 400:
                raise RuntimeError(
                    f"LiveAvatar token error ({tok_resp.status_code}): {tok_resp.text}"
                )
            tok_json = tok_resp.json()
            tok_data = tok_json.get("data") if isinstance(tok_json.get("data"), dict) else tok_json
            session_token = tok_data.get("session_token") or tok_data.get("token")
            liveavatar_sid = tok_data.get("session_id") or str(uuid.uuid4())
            if not session_token:
                raise RuntimeError("LiveAvatar /sessions/token did not return a session_token.")

        local_sid = str(uuid.uuid4())
        sess = AvatarSession(
            session_id=local_sid,
            avatar_id=chosen_avatar,
            liveavatar_session_id=liveavatar_sid,
            session_token=session_token,
        )
        self._sessions[local_sid] = sess
        return sess

    def encode_pcm_chunks(self, session_id: str, pcm_bytes: bytes) -> list[str]:
        """Normalize 24 kHz mono 16-bit PCM into ordered base64 chunks for repeatAudio()."""
        sess = self.get_session(session_id)
        if not sess:
            raise RuntimeError("Avatar session is not active.")
        clean = normalize_pcm_s16le(pcm_bytes)
        if not clean:
            return []
        chunks = [base64.b64encode(c).decode("ascii") for c in pcm_to_chunks(clean)]
        sess.last_audio_chunks = chunks
        return chunks

    async def mp3_url_to_chunks(self, session_id: str, mp3_url: str) -> list[str]:
        """Download MP3 from a validated URL, convert to 24 kHz PCM, and return base64 chunks."""
        mp3_bytes = await fetch_audio_bytes(mp3_url)
        pcm_bytes = await asyncio.to_thread(mp3_to_pcm_24k, mp3_bytes)
        return self.encode_pcm_chunks(session_id, pcm_bytes)

    def get_replay_chunks(self, session_id: str) -> list[str]:
        sess = self.get_session(session_id)
        if not sess:
            raise RuntimeError("Avatar session is not active.")
        if not sess.last_audio_chunks:
            raise RuntimeError("No previous audio in this session to replay.")
        return list(sess.last_audio_chunks)

    async def stop_session(self, session_id: str) -> None:
        sess = self._sessions.pop(session_id, None)
        if not sess:
            return
        sess.closed = True
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(
                    f"{LIVEAVATAR_API_BASE}/sessions/stop",
                    headers={"Authorization": f"Bearer {sess.session_token}"},
                )
        except Exception:
            pass
