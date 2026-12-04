"""Audio conversion and chunking helpers for LiveAvatar Lite Mode (24 kHz mono 16-bit PCM)."""
from __future__ import annotations

import ipaddress
import shutil
import socket
import subprocess
from typing import Iterator
from urllib.parse import urlparse

import httpx
import numpy as np

from backend.config import (
    ALLOWED_AUDIO_HOSTS,
    PCM_CHUNK_BYTES,
    TARGET_CHANNELS,
    TARGET_SAMPLE_RATE,
    TARGET_SAMPLE_WIDTH,
)


def validate_audio_url(url: str) -> str:
    """Validate that an external audio URL is safe to fetch (anti-SSRF)."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("https", "http"):
        raise ValueError("Audio URL must use http or https.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Audio URL is missing a hostname.")

    if ALLOWED_AUDIO_HOSTS:
        if host not in ALLOWED_AUDIO_HOSTS:
            raise PermissionError(f"Host '{host}' is not in ALLOWED_AUDIO_HOSTS.")
        return url

    # Without an explicit allowlist, block loopback, link-local, and private IPs
    if host in ("localhost", "127.0.0.1", "::1"):
        raise PermissionError("Localhost audio URLs are blocked unless allowlisted.")
    try:
        resolved = socket.getaddrinfo(host, None)
        for item in resolved:
            ip = ipaddress.ip_address(item[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                raise PermissionError(f"Private/internal IP '{ip}' is blocked for audio downloads.")
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve audio host '{host}': {exc}") from exc

    return url


async def fetch_audio_bytes(url: str, timeout: float = 15.0) -> bytes:
    """Download audio bytes from a validated URL."""
    safe_url = validate_audio_url(url)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        resp = await client.get(safe_url)
        resp.raise_for_status()
        return resp.content


def mp3_to_pcm_24k(mp3_bytes: bytes) -> bytes:
    """Convert MP3 bytes to 24 kHz, mono, signed 16-bit little-endian PCM."""
    if not mp3_bytes:
        raise ValueError("Empty MP3 payload.")

    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel", "error",
                "-i", "pipe:0",
                "-f", "s16le",
                "-acodec", "pcm_s16le",
                "-ac", str(TARGET_CHANNELS),
                "-ar", str(TARGET_SAMPLE_RATE),
                "pipe:1",
            ],
            input=mp3_bytes,
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"FFmpeg MP3->PCM conversion failed: {err}")
        return proc.stdout

    try:
        import miniaudio  # type: ignore

        decoded = miniaudio.decode(
            mp3_bytes,
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=TARGET_CHANNELS,
            sample_rate=TARGET_SAMPLE_RATE,
        )
        return bytes(decoded.samples)
    except ImportError as exc:
        raise RuntimeError(
            "MP3 conversion requires FFmpeg on PATH or the 'miniaudio' Python package. "
            "(Direct 24 kHz PCM from Gemini Live works without MP3 conversion.)"
        ) from exc


def pcm_to_chunks(pcm_bytes: bytes, chunk_bytes: int = PCM_CHUNK_BYTES) -> Iterator[bytes]:
    """Yield ordered, sample-aligned 16-bit PCM chunks."""
    if not pcm_bytes:
        return
    # Ensure 2-byte alignment for signed 16-bit PCM
    usable = len(pcm_bytes) - (len(pcm_bytes) % TARGET_SAMPLE_WIDTH)
    step = max(TARGET_SAMPLE_WIDTH, chunk_bytes - (chunk_bytes % TARGET_SAMPLE_WIDTH))
    for i in range(0, usable, step):
        yield pcm_bytes[i : i + step]


def pcm_duration_seconds(pcm_bytes: bytes) -> float:
    """Return duration in seconds for 24 kHz mono 16-bit PCM."""
    bytes_per_sec = TARGET_SAMPLE_RATE * TARGET_CHANNELS * TARGET_SAMPLE_WIDTH
    return len(pcm_bytes) / float(bytes_per_sec)


def normalize_pcm_s16le(pcm_bytes: bytes) -> bytes:
    """Ensure PCM bytes are 2-byte aligned and non-empty."""
    if not pcm_bytes:
        return b""
    rem = len(pcm_bytes) % TARGET_SAMPLE_WIDTH
    if rem:
        pcm_bytes = pcm_bytes[:-rem]
    # Validate array shape cleanly
    _ = np.frombuffer(pcm_bytes, dtype=np.int16)
    return pcm_bytes
