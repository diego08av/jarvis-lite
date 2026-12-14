"""Gemini speech-to-text backend — fast, high-accuracy multilingual STT."""

from __future__ import annotations

import logging
import os
from typing import List, Optional

from openjarvis.core.registry import SpeechRegistry
from openjarvis.speech._stubs import SpeechBackend, TranscriptionResult

logger = logging.getLogger(__name__)

_MIME_TYPES = {
    "webm": "audio/webm",
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "m4a": "audio/mp4",
    "flac": "audio/flac",
}


def _load_gemini_key() -> str:
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    if key.strip():
        return key.strip()
    for rel in ("~/.openjarvis/.env", "~/.openjarvis/cloud-keys.env"):
        path = os.path.expanduser(rel)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip()
                    if line.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY=")):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            return val
        except OSError:
            continue
    return ""


@SpeechRegistry.register("gemini")
class GeminiSTTBackend(SpeechBackend):
    """Speech-to-text powered by Google Gemini audio understanding."""

    backend_id = "gemini"
    supports_hotwords = True

    def __init__(self, *, api_key: str = "", model: str = "") -> None:
        self._api_key = (api_key or _load_gemini_key()).strip()
        self._model = model or os.environ.get(
            "GEMINI_STT_MODEL", "gemini-3.5-flash-lite"
        )
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google import genai

            key = self._api_key or _load_gemini_key()
            if not key:
                raise RuntimeError("GEMINI_API_KEY not configured")
            self._api_key = key
            self._client = genai.Client(api_key=key)
        return self._client

    def health(self) -> bool:
        try:
            from google import genai  # noqa: F401
        except ImportError:
            return False
        if not self._api_key:
            self._api_key = _load_gemini_key()
        return bool(self._api_key)

    def supported_formats(self) -> List[str]:
        return ["webm", "wav", "mp3", "ogg", "m4a", "flac"]

    def transcribe(
        self,
        audio: bytes,
        *,
        format: str = "wav",
        language: Optional[str] = None,
        hotwords: Optional[str] = None,
    ) -> TranscriptionResult:
        if not audio:
            return TranscriptionResult(
                text="", language=language or "pt", confidence=1.0, duration_seconds=0.0
            )

        from google.genai import types as genai_types

        ext = (format or "webm").lower().lstrip(".")
        mime = _MIME_TYPES.get(ext, "audio/webm")
        prompt = (
            "Transcreva PALAVRA POR PALAVRA a fala principal do usuário em português do Brasil, "
            "preservando frases completas, pontuação natural e nomes próprios ou aplicativos "
            "(como Jarvis, Homem de Ferro, Tony Stark, Spotify, Antigravity, WhatsApp, YouTube, Matuê) "
            "sem resumir e sem cortar nenhuma parte da frase. "
            "Retorne APENAS o texto falado limpo, sem comentários, sem aspas e sem explicações. "
            "Se houver apenas silêncio, ruído de fundo, música tocando ao fundo ou som ininteligível sem fala direta clara, "
            "retorne exatamente uma string vazia."
        )
        if hotwords:
            prompt += f" Termos/apps prováveis: {hotwords}."

        client = self._get_client()
        resp = client.models.generate_content(
            model=self._model,
            contents=[
                prompt,
                genai_types.Part.from_bytes(data=audio, mime_type=mime),
            ],
            config=genai_types.GenerateContentConfig(
                temperature=0.0,
                max_output_tokens=2048,
            ),
        )
        clean_text = (getattr(resp, "text", None) or "").strip().strip('"').strip("'")
        return TranscriptionResult(
            text=clean_text,
            language=language or "pt",
            confidence=1.0,
            duration_seconds=0.0,
        )


__all__ = ["GeminiSTTBackend"]
