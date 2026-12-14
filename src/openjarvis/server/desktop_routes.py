"""Desktop vision, overlay SSE, global hotkey SSE, and dictation typing routes."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
import time
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from openjarvis.tools.desktop_vision import (
    capture_screen_png,
    get_monitors,
    select_monitor,
    set_active_circle_region,
)

logger = logging.getLogger(__name__)

desktop_router = APIRouter(prefix="/v1/desktop", tags=["desktop"])

# ---------------------------------------------------------------------------
# Bounded SSE subscriber registries (QueueFull-safe, matching clap_routes.py)
# ---------------------------------------------------------------------------

_hotkey_subscribers: List[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
_overlay_subscribers: List[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = []
_native_audio_subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue]] = set()
_live_mirror_snapshot: Dict[str, Any] = {
    "state": "idle",
    "open_call": False,
    "mic_muted": False,
}
_sub_lock = threading.Lock()

_last_overlay_event: Optional[Dict[str, Any]] = None
_last_hotkey_event: Optional[Dict[str, Any]] = None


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


def _broadcast(
    subscribers: List[tuple[asyncio.AbstractEventLoop, asyncio.Queue]],
    payload: Dict[str, Any],
) -> int:
    data = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
    with _sub_lock:
        targets = list(subscribers)
    delivered = 0
    for loop, q in targets:
        try:
            loop.call_soon_threadsafe(_safe_put_nowait, q, data)
            delivered += 1
        except Exception:
            pass
    return delivered


def broadcast_hotkey_event(payload: Dict[str, Any]) -> int:
    """Broadcast a global hotkey event to connected Stark HUD SSE clients."""
    global _last_hotkey_event
    event = dict(payload)
    event.setdefault("ts", time.time())
    with _sub_lock:
        _last_hotkey_event = event
    return _broadcast(_hotkey_subscribers, event)


def broadcast_overlay_event(payload: Dict[str, Any]) -> int:
    """Broadcast a HUD draw/clear event to connected desktop overlay helper clients."""
    global _last_overlay_event
    event = dict(payload)
    event.setdefault("ts", time.time())
    with _sub_lock:
        _last_overlay_event = event
    return _broadcast(_overlay_subscribers, event)


def get_last_overlay_event() -> Optional[Dict[str, Any]]:
    """Return a copy of the most recent overlay event (primarily for diagnostics/tests)."""
    with _sub_lock:
        return dict(_last_overlay_event) if _last_overlay_event is not None else None


def _helper_status_payload() -> Dict[str, Any]:
    """Snapshot native desktop helper audio ownership and live call state."""
    with _sub_lock:
        native_active = len(_native_audio_subscribers) > 0
        snap = dict(_live_mirror_snapshot)
    return {
        "event": "helper_status",
        "native_audio_active": native_active,
        "state": str(snap.get("state") or "idle"),
        "open_call": bool(snap.get("open_call", False)),
        "mic_muted": bool(snap.get("mic_muted", False)),
    }


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class HotkeyEventRequest(BaseModel):
    event: Literal["ptt_down", "ptt_up"]
    mode: Literal["talk", "dictate"] = "talk"
    handled_natively: bool = False


class OverlayEventRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    action: Literal["draw", "diagram", "clear", "buddy_state", "buddy_toggle"] = "draw"
    monitor: Optional[Any] = None
    duration: Optional[float] = None
    append: bool = False
    shapes: List[Dict[str, Any]] = Field(default_factory=list)
    diagram: Optional[Dict[str, Any]] = None
    state: Optional[str] = None
    visible: Optional[bool] = None


class DesktopTypeRequest(BaseModel):
    text: str
    press_enter: bool = False
    app: str = ""


class CircleAreaRequest(BaseModel):
    rect: Dict[str, Any]
    image_b64: Optional[str] = None


_VALID_LIVE_CONTROLS: frozenset[str] = frozenset(
    {
        "ptt_down",
        "ptt_up",
        "toggle_open_call",
        "start_open_call",
        "stop_open_call",
        "hands_free_action",
        "send_text",
        "capture_screen",
        "set_mute_output",
        "flush",
    }
)


class LiveControlRequest(BaseModel):
    action: str
    text: Optional[str] = None
    monitor: Optional[str] = None
    muted: Optional[bool] = None
    vision: Optional[bool] = None


class LiveMirrorRequest(BaseModel):
    type: str
    state: Optional[str] = None
    who: Optional[str] = None
    text: Optional[str] = None
    done: Optional[bool] = None
    name: Optional[str] = None
    args: Optional[Dict[str, Any]] = None
    result: Optional[str] = None
    monitor: Optional[Dict[str, Any]] = None
    open_call: Optional[bool] = None
    mic_muted: Optional[bool] = None
    message: Optional[str] = None
    reason: Optional[str] = None
    title: Optional[str] = None
    summary: Optional[str] = None
    saved_path: Optional[str] = None
    status: Optional[str] = None


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@desktop_router.get("/status")
async def desktop_status():
    with _sub_lock:
        overlay_count = len(_overlay_subscribers)
        hud_count = len(_hotkey_subscribers)
        native_count = len(_native_audio_subscribers)
        snap = dict(_live_mirror_snapshot)
    return {
        "monitors": await asyncio.to_thread(get_monitors),
        "overlay_clients": overlay_count,
        "hud_clients": hud_count,
        "native_audio_active": native_count > 0,
        "native_audio_clients": native_count,
        "open_call": bool(snap.get("open_call", False)),
        "live_state": str(snap.get("state") or "idle"),
    }


@desktop_router.get("/screenshot")
async def desktop_screenshot(
    monitor: str = Query(default="cursor"),
    max_width: int = Query(default=1280, ge=320, le=3840),
):
    png_bytes, meta = await asyncio.to_thread(capture_screen_png, monitor, max_width)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "X-Monitor-Index": str(meta["index"]),
            "X-Monitor-Left": str(meta["left"]),
            "X-Monitor-Top": str(meta["top"]),
            "X-Monitor-Width": str(meta["width"]),
            "X-Monitor-Height": str(meta["height"]),
            "Cache-Control": "no-store",
        },
    )


@desktop_router.get("/events")
async def desktop_hotkey_events():
    """SSE stream of global Windows hotkey events consumed by StarkHudPage.tsx."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=128)
    entry = (loop, q)
    with _sub_lock:
        _hotkey_subscribers.append(entry)

    async def event_stream():
        try:
            yield ": connected\n\n"
            yield f"data: {json.dumps(_helper_status_payload(), ensure_ascii=False)}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            with _sub_lock:
                if entry in _hotkey_subscribers:
                    _hotkey_subscribers.remove(entry)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@desktop_router.get("/overlay-events")
async def desktop_overlay_events(native_audio: bool = Query(default=False)):
    """SSE stream of HUD draw/clear commands consumed by jarvis_desktop_helper.py."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    entry = (loop, q)
    became_active = False
    with _sub_lock:
        _overlay_subscribers.append(entry)
        if native_audio:
            was_active = len(_native_audio_subscribers) > 0
            _native_audio_subscribers.add(entry)
            became_active = not was_active

    if became_active:
        broadcast_hotkey_event(_helper_status_payload())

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
            became_inactive = False
            with _sub_lock:
                if entry in _overlay_subscribers:
                    _overlay_subscribers.remove(entry)
                if entry in _native_audio_subscribers:
                    _native_audio_subscribers.remove(entry)
                    if not _native_audio_subscribers:
                        _live_mirror_snapshot.update(
                            {"state": "idle", "open_call": False, "mic_muted": False}
                        )
                        became_inactive = True
            if became_inactive:
                broadcast_hotkey_event(_helper_status_payload())

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@desktop_router.post("/hotkey")
async def desktop_hotkey(body: HotkeyEventRequest):
    payload = {
        "event": body.event,
        "mode": body.mode,
        "handled_natively": bool(body.handled_natively),
        "ts": time.time(),
    }
    delivered = broadcast_hotkey_event(payload)
    return {
        "ok": True,
        "event": body.event,
        "mode": body.mode,
        "handled_natively": bool(body.handled_natively),
        "hud_clients": delivered,
    }


@desktop_router.post("/overlay")
async def desktop_overlay(body: OverlayEventRequest):
    extra: Dict[str, Any] = dict(body.model_extra or {})

    if body.action == "clear":
        payload = {**extra, "action": "clear", "ts": time.time()}
        delivered = broadcast_overlay_event(payload)
        return {"ok": True, "action": "clear", "overlay_clients": delivered}

    if body.action == "buddy_state":
        state_val = str(body.state or "idle").strip().lower() or "idle"
        payload = {**extra, "action": "buddy_state", "state": state_val, "ts": time.time()}
        delivered = broadcast_overlay_event(payload)
        return {
            "ok": True,
            "action": "buddy_state",
            "state": state_val,
            "overlay_clients": delivered,
        }

    if body.action == "buddy_toggle":
        visible_val = True if body.visible is None else bool(body.visible)
        payload = {**extra, "action": "buddy_toggle", "visible": visible_val, "ts": time.time()}
        delivered = broadcast_overlay_event(payload)
        return {
            "ok": True,
            "action": "buddy_toggle",
            "visible": visible_val,
            "overlay_clients": delivered,
        }

    mon_dict: Dict[str, Any]
    if isinstance(body.monitor, dict) and all(
        k in body.monitor for k in ("left", "top", "width", "height")
    ):
        mon_dict = {
            "index": int(body.monitor.get("index", 0)),
            "left": int(body.monitor["left"]),
            "top": int(body.monitor["top"]),
            "width": int(body.monitor["width"]),
            "height": int(body.monitor["height"]),
        }
    else:
        sel = str(body.monitor or "last")
        resolved = await asyncio.to_thread(select_monitor, sel)
        mon_dict = {
            "index": int(resolved["index"]),
            "left": int(resolved["left"]),
            "top": int(resolved["top"]),
            "width": int(resolved["width"]),
            "height": int(resolved["height"]),
        }

    default_dur = 30.0 if (body.action == "diagram" or body.diagram is not None) else 12.0
    raw_dur = default_dur if body.duration is None else float(body.duration)
    dur_val = 0.0 if raw_dur <= 0.0 else max(0.5, min(120.0, raw_dur))

    payload: Dict[str, Any] = {
        **extra,
        "action": body.action,
        "append": bool(body.append),
        "monitor": mon_dict,
        "duration": dur_val,
        "shapes": body.shapes,
        "ts": time.time(),
    }
    if body.diagram is not None:
        payload["diagram"] = body.diagram
    if body.state is not None:
        payload["state"] = body.state
    if body.visible is not None:
        payload["visible"] = body.visible

    delivered = broadcast_overlay_event(payload)
    return {"ok": True, "action": body.action, "overlay_clients": delivered}


@desktop_router.post("/type")
async def desktop_type(body: DesktopTypeRequest):
    from openjarvis.tools.windows_control import _type_text

    message = await asyncio.to_thread(
        _type_text,
        body.text,
        body.app,
        body.press_enter,
    )
    return {"ok": True, "message": message}


@desktop_router.post("/circle")
async def desktop_circle(body: CircleAreaRequest):
    crop_png: Optional[bytes] = None
    if body.image_b64:
        try:
            crop_png = base64.b64decode(body.image_b64)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid image_b64: {exc}") from exc
    saved = await asyncio.to_thread(set_active_circle_region, body.rect, crop_png)
    return {"ok": True, "rect": saved}


@desktop_router.post("/live-control")
async def desktop_live_control(body: LiveControlRequest):
    """Forward a Live action from the App HUD to the unified native desktop helper."""
    control = (body.action or "").strip().lower()
    if control not in _VALID_LIVE_CONTROLS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported live control action: {body.action!r}",
        )
    payload: Dict[str, Any] = {
        "action": "live_control",
        "control": control,
    }
    if body.text is not None:
        payload["text"] = body.text
    if body.monitor is not None:
        payload["monitor"] = body.monitor
    if body.muted is not None:
        payload["muted"] = bool(body.muted)
    if body.vision is not None:
        payload["vision"] = bool(body.vision)

    delivered = broadcast_overlay_event(payload)
    with _sub_lock:
        native_active = len(_native_audio_subscribers) > 0
    return {
        "ok": True,
        "control": control,
        "delivered": delivered,
        "native_audio_active": native_active,
    }


class QuickErrorRequest(BaseModel):
    topic: str = "correcao_rapida"
    mistake: str
    rule: str
    category: str = "tela"


class ReminderCreateRequest(BaseModel):
    message: str = ""
    in_minutes: Optional[float] = None
    time_str: str = ""
    repeat: str = ""
    kind: str = "reminder"
    pomodoro: bool = False


@desktop_router.get("/briefing")
async def desktop_briefing(
    city: str = Query(default=""),
    use_llm: bool = Query(default=True),
):
    """Build or refresh the intelligent PT-BR daily briefing for the HUD or ?autowelcome=1."""
    from openjarvis.tools.briefing_and_reminders import build_daily_briefing

    data = await asyncio.to_thread(
        build_daily_briefing,
        city=city,
        use_llm=use_llm,
    )
    return {"ok": True, **data}


class ErrorReviewConfigRequest(BaseModel):
    enabled: Optional[bool] = None
    interval_minutes: Optional[int] = None


@desktop_router.get("/activity")
async def desktop_activity():
    """Return live dashboard data for the HUD Activity drawer (tasks, reminders, errors, agents, error review)."""
    from openjarvis.tools.background_research import get_background_tasks
    from openjarvis.tools.briefing_and_reminders import list_active_reminders
    from openjarvis.tools.browser_control import get_browser_agent_status
    from openjarvis.tools.error_reviewer import get_error_review_status
    from openjarvis.tools.jarvis_brain import load_personality
    from openjarvis.tools.screen_agent import get_screen_agent_status
    from openjarvis.tools.second_brain import list_error_log_entries

    tasks = await asyncio.to_thread(get_background_tasks)
    reminders = await asyncio.to_thread(list_active_reminders, include_recent_fired=True)
    errors = await asyncio.to_thread(list_error_log_entries, limit=12)
    agent_state = get_screen_agent_status()
    browser_state = get_browser_agent_status()
    error_review = await asyncio.to_thread(get_error_review_status)
    personality = await asyncio.to_thread(load_personality)
    return {
        "ok": True,
        "background_tasks": tasks[:15],
        "reminders": reminders,
        "errors": errors,
        "screen_agent": agent_state,
        "browser_agent": browser_state,
        "error_review": error_review,
        "personality": personality,
    }


@desktop_router.post("/quick-error")
async def desktop_quick_error(body: QuickErrorRequest):
    """Persist a fast user correction from the HUD directly into Jarvis Brain + Obsidian error log."""
    mistake = (body.mistake or "").strip()
    rule = (body.rule or "").strip()
    if not mistake or not rule:
        raise HTTPException(
            status_code=400,
            detail="Informe o que o Jarvis errou e qual regra ele deve seguir.",
        )
    topic = (body.topic or body.category or "correcao_rapida").strip() or "correcao_rapida"
    from openjarvis.tools.jarvis_brain import add_lesson

    lesson = await asyncio.to_thread(
        add_lesson,
        topic=topic,
        rule=rule,
        mistake=mistake,
        enabled=True,
        sync_obsidian=True,
        source="hud_quick_error",
    )
    return {"ok": True, "lesson": lesson}


@desktop_router.post("/reminders")
async def desktop_create_reminder(body: ReminderCreateRequest):
    """Create a proactive reminder or Pomodoro timer from the HUD."""
    from openjarvis.tools.briefing_and_reminders import (
        create_reminder,
        start_reminder_scheduler,
    )

    try:
        if body.pomodoro:
            mins = body.in_minutes if body.in_minutes is not None else 25.0
            msg = (body.message or "").strip() or (
                f"Pomodoro de {int(mins) if float(mins).is_integer() else mins} min concluído! Hora da pausa."
            )
            rec = await asyncio.to_thread(
                create_reminder,
                msg,
                in_minutes=mins,
                kind="pomodoro",
            )
        else:
            rec = await asyncio.to_thread(
                create_reminder,
                body.message,
                in_minutes=body.in_minutes,
                time_str=body.time_str,
                repeat=body.repeat,
                kind=body.kind or "reminder",
            )
        start_reminder_scheduler()
        return {"ok": True, "reminder": rec}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@desktop_router.delete("/reminders/{reminder_id}")
async def desktop_cancel_reminder(reminder_id: str):
    """Cancel an active pending reminder by id."""
    from openjarvis.tools.briefing_and_reminders import cancel_reminder

    cancelled = await asyncio.to_thread(cancel_reminder, reminder_id=reminder_id)
    if cancelled is None:
        raise HTTPException(status_code=404, detail="Lembrete pendente não encontrado.")
    return {"ok": True, "cancelled": cancelled}


@desktop_router.post("/screen-agent/cancel")
async def desktop_cancel_screen_agent():
    """Stop any running multi-step screen agent immediately."""
    from openjarvis.tools.screen_agent import cancel_screen_agent

    return await asyncio.to_thread(cancel_screen_agent)


@desktop_router.post("/browser-agent/cancel")
async def desktop_cancel_browser_agent():
    """Stop any running autonomous browser agent immediately."""
    from openjarvis.tools.browser_control import cancel_browser_agent

    return await asyncio.to_thread(cancel_browser_agent)


@desktop_router.get("/error-review")
async def desktop_error_review_status():
    """Return continuous error review config and latest improvement report."""
    from openjarvis.tools.error_reviewer import get_error_review_status

    status = await asyncio.to_thread(get_error_review_status)
    return {"ok": True, **status}


@desktop_router.post("/error-review/run")
async def desktop_error_review_run(use_llm: bool = Query(default=True)):
    """Trigger an immediate error log review, Brain lesson distillation, and Obsidian backlog update."""
    from openjarvis.tools.error_reviewer import run_error_review

    return await asyncio.to_thread(run_error_review, force=True, use_llm=use_llm)


@desktop_router.patch("/error-review/config")
async def desktop_error_review_config(body: ErrorReviewConfigRequest):
    """Update continuous error review toggle or interval."""
    from openjarvis.tools.error_reviewer import (
        save_error_review_config,
        start_error_review_scheduler,
    )

    patch = body.model_dump(exclude_none=True)
    cfg = await asyncio.to_thread(save_error_review_config, patch)
    if cfg.get("enabled"):
        start_error_review_scheduler()
    return {"ok": True, **cfg}


@desktop_router.post("/live-mirror")
async def desktop_live_mirror(body: LiveMirrorRequest):
    """Mirror live voice state, captions, tools, and events from native helper to App HUD."""
    raw = body.model_dump(exclude_none=True)
    with _sub_lock:
        if body.state is not None:
            _live_mirror_snapshot["state"] = str(body.state)
        if body.open_call is not None:
            _live_mirror_snapshot["open_call"] = bool(body.open_call)
        if body.mic_muted is not None:
            _live_mirror_snapshot["mic_muted"] = bool(body.mic_muted)
    payload = {"event": "live_mirror", **raw}
    delivered = broadcast_hotkey_event(payload)
    return {"ok": True, "delivered": delivered}


__all__ = [
    "desktop_router",
    "broadcast_overlay_event",
    "broadcast_hotkey_event",
    "get_last_overlay_event",
]
