"""Double-clap wake-word detector routes for OpenJarvis."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Any, Callable, List, Optional

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

logger = logging.getLogger(__name__)

try:
    import numpy as np
    import sounddevice as sd

    AUDIO_AVAILABLE = True
except ImportError:
    AUDIO_AVAILABLE = False


class ClapDetector:
    """Lightweight real-time double-clap detector using sounddevice + numpy."""

    def __init__(
        self,
        on_activate: Callable[[], None],
        threshold: float = 0.24,
        min_gap: float = 0.14,
        max_gap: float = 0.90,
        cooldown: float = 2.5,
        device: Optional[int] = None,
    ):
        self.on_activate = on_activate
        self.threshold = threshold
        self.min_gap = min_gap
        self.max_gap = max_gap
        self.cooldown = cooldown
        self.device = device
        self.device_name: str = ""

        self.enabled = True
        self.running = False
        self.available = AUDIO_AVAILABLE
        self.error_message: Optional[str] = None

        self._stream = None
        self._last_clap_time = 0.0
        self._last_peak_time = 0.0
        self._last_activation_time = 0.0
        self._last_level_sent = 0.0
        self._ambient_rms = 0.008
        self._lock = threading.Lock()

    @staticmethod
    def list_input_devices() -> List[dict[str, Any]]:
        if not AUDIO_AVAILABLE:
            return []
        devices: List[dict[str, Any]] = []
        seen: set[str] = set()
        try:
            all_devs = sd.query_devices()
            hostapis = sd.query_hostapis()
            for idx, dev in enumerate(all_devs):
                if dev.get("max_input_channels", 0) <= 0:
                    continue
                api_name = (
                    hostapis[dev["hostapi"]]["name"]
                    if dev["hostapi"] < len(hostapis)
                    else ""
                )
                if "MME" not in api_name and "WASAPI" not in api_name:
                    continue
                name = str(dev.get("name", f"Mic {idx}")).strip()
                low = name.lower()
                if any(
                    skip in low
                    for skip in ("mapeador", "mixagem", "stereo mix", "alto-falante")
                ):
                    continue
                if low in seen:
                    continue
                seen.add(low)
                devices.append({"id": idx, "name": name, "api": api_name})
        except Exception:
            pass
        return devices

    def _pick_best_device(self) -> Optional[int]:
        if not AUDIO_AVAILABLE:
            return None
        try:
            default_in = sd.default.device[0]
            all_devs = sd.query_devices()
            if default_in is not None and default_in >= 0:
                def_name = str(all_devs[default_in].get("name", "")).lower()
                virtual = ("droidcam", "iriun", "vb-cable", "voicemeeter", "virtual")
                if any(k in def_name for k in virtual):
                    for d in self.list_input_devices():
                        if not any(k in d["name"].lower() for k in virtual):
                            return int(d["id"])
                return int(default_in)
        except Exception:
            pass
        return None

    def set_threshold(self, value: float) -> None:
        with self._lock:
            self.threshold = max(0.04, min(0.80, float(value)))

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self.enabled = bool(enabled)

    def set_device(self, device_id: Optional[int]) -> bool:
        self.device = device_id
        self.stop()
        return self.start()

    def start(self) -> bool:
        if not AUDIO_AVAILABLE:
            self.error_message = "sounddevice/numpy not installed"
            return False
        if self.running:
            return True
        chosen = self.device if self.device is not None else self._pick_best_device()
        self.device = chosen
        try:
            dev_info = (
                sd.query_devices(chosen)
                if chosen is not None
                else sd.query_devices(kind="input")
            )
            self.device_name = str(dev_info.get("name", "Default microphone"))
            samplerate = int(dev_info.get("default_samplerate", 16000) or 16000)
            blocksize = max(256, int(samplerate * 0.032))
            self._stream = sd.InputStream(
                device=chosen,
                channels=1,
                samplerate=samplerate,
                blocksize=blocksize,
                callback=self._audio_callback,
            )
            self._stream.start()
            self.running = True
            self.error_message = None
            logger.info("Clap detector started on device: %s", self.device_name)
            return True
        except Exception as exc:
            self.error_message = str(exc)
            self.running = False
            logger.warning("Clap detector unavailable: %s", exc)
            return False

    def stop(self) -> None:
        self.running = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _audio_callback(self, indata, frames, time_info, status) -> None:
        if not self.running:
            return
        samples = indata[:, 0]
        peak = float(np.max(np.abs(samples)))
        rms = float(np.sqrt(np.mean(samples * samples)))

        now = time.monotonic()
        if now - self._last_level_sent >= 0.075:
            self._last_level_sent = now
            _broadcast_clap_event({"type": "level", "value": round(min(1.0, rms * 9.0), 3)})

        with self._lock:
            if not self.enabled:
                return
            threshold = self.threshold

        if peak < threshold * 0.7:
            self._ambient_rms = self._ambient_rms * 0.96 + rms * 0.04

        if now - self._last_activation_time < self.cooldown:
            return
        if now - self._last_peak_time < 0.11:
            return

        crest_factor = peak / (rms + 1e-6)
        if not (peak >= threshold and rms > self._ambient_rms * 2.4 and crest_factor >= 2.2):
            return

        self._last_peak_time = now
        gap = now - self._last_clap_time
        if self.min_gap <= gap <= self.max_gap:
            self._last_clap_time = 0.0
            self._last_activation_time = now
            threading.Thread(target=self.on_activate, daemon=True).start()
        else:
            self._last_clap_time = now


_subscribers: List[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
_sub_lock = threading.Lock()


def _safe_put_nowait(q: asyncio.Queue, data: str) -> None:
    try:
        if q.full():
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass
        q.put_nowait(data)
    except Exception:
        pass


def _broadcast_clap_event(payload: dict[str, Any]) -> None:
    data = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
    with _sub_lock:
        for loop, q in list(_subscribers):
            try:
                loop.call_soon_threadsafe(_safe_put_nowait, q, data)
            except Exception:
                pass


def _on_double_clap() -> None:
    logger.info("Double clap detected — notifying connected OpenJarvis GUI clients")
    _broadcast_clap_event({"type": "activated", "ts": time.time()})


clap_detector = ClapDetector(on_activate=_on_double_clap, threshold=0.24)


def start_clap_detector() -> None:
    clap_detector.start()


def stop_clap_detector() -> None:
    clap_detector.stop()


class ClapConfigRequest(BaseModel):
    enabled: Optional[bool] = None
    threshold: Optional[float] = None
    device: Optional[int] = None


clap_router = APIRouter(prefix="/v1/clap", tags=["clap"])


@clap_router.get("/status")
async def clap_status():
    return {
        "available": clap_detector.available,
        "running": clap_detector.running,
        "enabled": clap_detector.enabled,
        "threshold": clap_detector.threshold,
        "device": clap_detector.device,
        "device_name": clap_detector.device_name,
        "devices": clap_detector.list_input_devices(),
        "error": clap_detector.error_message,
    }


@clap_router.post("/config")
async def clap_config(body: ClapConfigRequest):
    if body.enabled is not None:
        clap_detector.set_enabled(body.enabled)
    if body.threshold is not None:
        clap_detector.set_threshold(body.threshold)
    if body.device is not None:
        clap_detector.set_device(body.device)
    return await clap_status()


@clap_router.post("/simulate")
async def clap_simulate():
    _on_double_clap()
    return {"ok": True}


@clap_router.get("/events")
async def clap_events():
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=32)
    entry = (loop, q)
    with _sub_lock:
        _subscribers.append(entry)

    async def event_stream():
        try:
            yield ": connected\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            with _sub_lock:
                if entry in _subscribers:
                    _subscribers.remove(entry)

    return StreamingResponse(event_stream(), media_type="text/event-stream")


class ModeSaveRequest(BaseModel):
    modes: List[dict[str, Any]]


class ModeRunRequest(BaseModel):
    mode_id: str


class QuickMediaRequest(BaseModel):
    command: str


@clap_router.get("/modes")
async def get_modes():
    from openjarvis.tools.windows_control import load_modes

    return {"modes": load_modes()}


@clap_router.post("/modes")
async def update_modes(body: ModeSaveRequest):
    from openjarvis.tools.windows_control import save_modes

    save_modes(body.modes)
    return {"modes": body.modes}


@clap_router.post("/modes/run")
async def run_mode(body: ModeRunRequest):
    from openjarvis.tools.windows_control import activate_mode

    message = activate_mode(body.mode_id)
    return {"ok": True, "message": message}


@clap_router.post("/media")
async def quick_media(body: QuickMediaRequest):
    from openjarvis.tools.windows_control import _media_control

    message = _media_control(body.command)
    return {"ok": True, "message": message}
