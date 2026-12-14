"""Edge TTS backend — free, ultra-lightweight neural voices (zero local CPU/GPU load)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from typing import List

from openjarvis.core.registry import TTSRegistry
from openjarvis.speech.tts import TTSBackend, TTSResult

logger = logging.getLogger(__name__)

_DEFAULT_VOICE_ID = "pt-BR-AntonioNeural"
_COMMON_VOICES = [
    "pt-BR-AntonioNeural",
    "pt-BR-FranciscaNeural",
    "pt-BR-FabioNeural",
    "pt-BR-ThalitaMultilingualNeural",
    "en-GB-RyanNeural",
    "en-US-AndrewNeural",
]


def _speed_to_rate(speed: float) -> str:
    pct = int(round((float(speed) - 1.0) * 100))
    pct = max(-50, min(100, pct))
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


async def _synthesize_async(text: str, voice: str, rate: str) -> bytes:
    import edge_tts

    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    chunks: List[bytes] = []
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio" and chunk.get("data"):
            chunks.append(chunk["data"])
    return b"".join(chunks)


def _run_coro_sync(coro) -> bytes:
    try:
        asyncio.get_running_loop()
        # Already inside an event loop (e.g. FastAPI): run in a dedicated worker thread.
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result(timeout=30)
    except RuntimeError:
        return asyncio.run(coro)


@TTSRegistry.register("edge_tts")
class EdgeTTSBackend(TTSBackend):
    """Microsoft Edge neural TTS backend — smooth, natural, near-zero CPU usage."""

    backend_id = "edge_tts"

    def health(self) -> bool:
        try:
            import edge_tts  # noqa: F401

            return True
        except ImportError:
            return False

    def available_voices(self) -> List[str]:
        return list(_COMMON_VOICES)

    def synthesize(
        self,
        text: str,
        *,
        voice_id: str = "",
        speed: float = 1.0,
        output_format: str = "mp3",
    ) -> TTSResult:
        clean = (text or "").strip()
        if not clean:
            return TTSResult(audio=b"", format="mp3", voice_id=voice_id or _DEFAULT_VOICE_ID)

        voice = voice_id or _DEFAULT_VOICE_ID
        rate = _speed_to_rate(speed)
        audio_bytes = _run_coro_sync(_synthesize_async(clean, voice, rate))
        return TTSResult(
            audio=audio_bytes,
            format="mp3",
            voice_id=voice,
            sample_rate=24000,
        )


__all__ = ["EdgeTTSBackend"]
