"""FastAPI backend connecting the existing Santa AI agent to LiveAvatar Lite Mode."""
from __future__ import annotations

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.avatar_service import LiveAvatarService
from backend.config import (
    ASSISTANT_NAME,
    GEMINI_API_KEY,
    LIVEAVATAR_API_KEY,
    LIVEAVATAR_AVATAR_ID,
    ROOT_DIR as PROJECT_ROOT,
    VOICE_NAME,
)
from core.action_loader import discover_actions
from memory.memory_manager import format_memory_for_prompt, load_memory

LIVE_MODEL = "models/gemini-3.1-flash-live-preview"

# Per-session conversation history and frontend WebSocket subscribers (isolated per user)
_session_histories: dict[str, list[dict[str, str]]] = {}
_session_ws_clients: dict[str, set[WebSocket]] = {}
_action_registry = discover_actions(PROJECT_ROOT / "actions")


def _load_santa_system_instruction() -> str:
    prompt_path = PROJECT_ROOT / "core" / "prompt.txt"
    raw = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else ""
    mem_str = format_memory_for_prompt(load_memory())
    decls = _action_registry.get_tool_declarations()
    cap_lines = [f"- {d['name']}: {d.get('description', '')}" for d in decls if isinstance(d, dict)]
    rendered = (
        raw.replace("{assistant_name}", ASSISTANT_NAME)
        .replace("{platform}", "Web")
        .replace("{capabilities}", "\n".join(cap_lines) or "Standard Santa conversation & wishes.")
        .replace("{limits}", "Report tool or connection errors honestly; never fabricate external actions.")
    )
    identity = (
        f"[IDENTITY]\nYour name is {ASSISTANT_NAME}. Always refer to yourself as {ASSISTANT_NAME}.\n"
        'ADDRESS: Never call the user by any personal name or title like "sir" or "Mr.". '
        'Address them warmly as "my friend".\n\n'
    )
    return "\n".join([identity, mem_str, rendered]).strip()


async def _broadcast_state(session_id: str, state: str, extra: dict) -> None:
    clients = _session_ws_clients.get(session_id)
    if not clients:
        return
    payload = {"type": "state", "state": state, **extra}
    dead: list[WebSocket] = []
    for ws in list(clients):
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        clients.discard(ws)


avatar_service = LiveAvatarService()


async def generate_santa_response_and_pcm(
    session_id: str,
    user_message: str,
) -> tuple[str, bytes]:
    """Run the existing Santa AI (Gemini Live + existing prompt/memory/tools) and return (text, 24kHz PCM)."""
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is missing in config/api_keys.json or .env.")

    history = _session_histories.setdefault(session_id, [])
    history.append({"role": "user", "text": user_message})
    # Keep recent turns bounded
    recent = history[-12:]
    context_lines = [
        f"{'User' if t['role'] == 'user' else 'Santa'}: {t['text']}" for t in recent[:-1]
    ]
    full_prompt = (
        ("Conversation so far:\n" + "\n".join(context_lines) + "\n\nUser: " + user_message)
        if context_lines
        else user_message
    )

    client = genai.Client(api_key=GEMINI_API_KEY, http_options={"api_version": "v1alpha"})
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        output_audio_transcription={},
        system_instruction=_load_santa_system_instruction(),
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE_NAME)
            )
        ),
        tools=[{"function_declarations": _action_registry.get_tool_declarations()}],
    )

    pcm_chunks: list[bytes] = []
    text_parts: list[str] = []

    async with client.aio.live.connect(model=LIVE_MODEL, config=cfg) as session:
        await session.send_client_content(
            turns={"role": "user", "parts": [{"text": full_prompt}]},
            turn_complete=True,
        )
        async for response in session.receive():
            # Handle tool calls using existing action_registry
            if response.tool_call:
                fn_responses = []
                for fc in response.tool_call.function_calls:
                    result = await _action_registry.execute(fc.name, dict(fc.args or {}))
                    fn_responses.append(
                        types.FunctionResponse(
                            id=fc.id,
                            name=fc.name,
                            response={"result": str(result)},
                        )
                    )
                await session.send_tool_response(function_responses=fn_responses)
                continue

            sc = response.server_content
            if sc is None:
                continue
            if sc.output_transcription and sc.output_transcription.text:
                text_parts.append(sc.output_transcription.text)
            if sc.model_turn:
                for part in sc.model_turn.parts:
                    if part.inline_data and part.inline_data.data:
                        pcm_chunks.append(bytes(part.inline_data.data))
                    elif part.text:
                        text_parts.append(part.text)
            if sc.turn_complete:
                break

    reply_text = "".join(text_parts).strip() or "Ho ho ho! Merry Christmas, my friend!"
    history.append({"role": "assistant", "text": reply_text})
    return reply_text, b"".join(pcm_chunks)


@asynccontextmanager
async def lifespan(_: FastAPI):
    avatar_service.start_cleanup_loop()
    yield
    for sid in list(avatar_service._sessions.keys()):
        await avatar_service.stop_session(sid)


app = FastAPI(title="Santa AI LiveAvatar Backend", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class StartSessionRequest(BaseModel):
    avatar_id: Optional[str] = None


class ChatRequest(BaseModel):
    session_id: str = Field(..., min_length=1)
    message: str = Field(..., min_length=1, max_length=4000)


class SessionOnlyRequest(BaseModel):
    session_id: str = Field(..., min_length=1)


class SpeakMp3Request(BaseModel):
    session_id: str = Field(..., min_length=1)
    mp3_url: str = Field(..., min_length=8)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "assistant": ASSISTANT_NAME,
        "voice": VOICE_NAME,
        "gemini_configured": bool(GEMINI_API_KEY),
        "liveavatar_configured": bool(LIVEAVATAR_API_KEY and LIVEAVATAR_AVATAR_ID),
        "active_sessions": len(avatar_service._sessions),
    }


@app.post("/api/session/start")
async def start_session(req: StartSessionRequest | None = None) -> dict[str, Any]:
    try:
        sess = await avatar_service.create_session_token(
            avatar_id=(req.avatar_id if req else None)
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "session_id": sess.session_id,
        "liveavatar_session_id": sess.liveavatar_session_id,
        "session_token": sess.session_token,
    }


@app.post("/api/session/stop")
async def stop_session(req: SessionOnlyRequest) -> dict[str, Any]:
    await avatar_service.stop_session(req.session_id)
    _session_histories.pop(req.session_id, None)
    _session_ws_clients.pop(req.session_id, None)
    return {"ok": True}


@app.post("/api/chat")
async def chat(req: ChatRequest) -> dict[str, Any]:
    msg = req.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    sess = avatar_service.get_session(req.session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="Avatar session not found or expired.")

    await _broadcast_state(req.session_id, "THINKING", {})
    try:
        reply_text, pcm_bytes = await generate_santa_response_and_pcm(req.session_id, msg)
        sess.last_response_text = reply_text
        audio_chunks = (
            avatar_service.encode_pcm_chunks(req.session_id, pcm_bytes) if pcm_bytes else []
        )
        return {
            "ok": True,
            "reply": reply_text,
            "has_audio": bool(audio_chunks),
            "audio_chunks": audio_chunks,
        }
    except Exception as exc:
        await _broadcast_state(req.session_id, "ERROR", {"detail": str(exc)})
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/stop-speaking")
async def stop_speaking(req: SessionOnlyRequest) -> dict[str, Any]:
    await _broadcast_state(req.session_id, "IDLE", {})
    return {"ok": True}


@app.post("/api/replay")
async def replay(req: SessionOnlyRequest) -> dict[str, Any]:
    try:
        chunks = avatar_service.get_replay_chunks(req.session_id)
        return {"ok": True, "audio_chunks": chunks}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/speak-mp3")
async def speak_mp3(req: SpeakMp3Request) -> dict[str, Any]:
    """Optional MP3 URL endpoint: validates URL, converts MP3 -> 24 kHz PCM chunks."""
    try:
        chunks = await avatar_service.mp3_url_to_chunks(req.session_id, req.mp3_url)
        return {"ok": True, "audio_chunks": chunks}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.websocket("/ws/{session_id}")
async def session_ws(ws: WebSocket, session_id: str) -> None:
    await ws.accept()
    _session_ws_clients.setdefault(session_id, set()).add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        clients = _session_ws_clients.get(session_id)
        if clients:
            clients.discard(ws)


# Serve built React frontend if present
_FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"
if _FRONTEND_DIST.exists():
    app.mount("/", StaticFiles(directory=str(_FRONTEND_DIST), html=True), name="frontend")
