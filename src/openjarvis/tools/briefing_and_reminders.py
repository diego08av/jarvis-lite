"""Proactive reminders scheduler, Pomodoro timers, and Intelligent Daily Briefing for J.A.R.V.I.S."""

from __future__ import annotations

import atexit
import concurrent.futures
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.jarvis_brain import get_brain_dir, load_personality

logger = logging.getLogger(__name__)

_REMINDERS_FILENAME = "reminders.json"
_REMINDERS_LOCK = threading.RLock()
_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STOP = threading.Event()
_SCHEDULER_THREAD: Optional[threading.Thread] = None

_MAX_REMINDERS_STORED = 80
_DEFAULT_POMODORO_MINUTES = 25

_WEEKDAYS_PT: tuple[str, ...] = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)
_MONTHS_PT: tuple[str, ...] = (
    "",
    "janeiro",
    "fevereiro",
    "março",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)


def _local_now() -> datetime:
    """Return current timezone-aware local datetime."""
    return datetime.now().astimezone()


def _now_local_iso(dt: Optional[datetime] = None) -> str:
    target = dt if dt is not None else _local_now()
    if target.tzinfo is None:
        target = target.replace(tzinfo=_local_now().tzinfo)
    return target.isoformat(timespec="seconds")


def _get_reminders_path() -> Path:
    return get_brain_dir() / _REMINDERS_FILENAME


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.{uuid.uuid4().hex[:6]}.tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


def load_reminders() -> List[Dict[str, Any]]:
    """Load all persisted reminders safely from the brain directory."""
    with _REMINDERS_LOCK:
        path = _get_reminders_path()
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Falha ao ler reminders.json: %s", exc)
            return []
        if not isinstance(data, list):
            return []
        cleaned: List[Dict[str, Any]] = []
        for item in data:
            if isinstance(item, dict) and item.get("id") and item.get("message"):
                cleaned.append(dict(item))
        return cleaned


def save_reminders(items: List[Dict[str, Any]]) -> None:
    """Persist reminders list atomically, pruning old fired/cancelled items."""
    with _REMINDERS_LOCK:
        pending = [i for i in items if i.get("status") == "pending"]
        history = [i for i in items if i.get("status") != "pending"]
        pending.sort(key=lambda i: float(i.get("due_ts") or 0.0))
        history.sort(key=lambda i: float(i.get("due_ts") or 0.0), reverse=True)
        keep_history = max(0, _MAX_REMINDERS_STORED - len(pending))
        merged = pending + history[:keep_history]
        _atomic_write_json(_get_reminders_path(), merged)


def _normalize_repeat(repeat: str) -> str:
    clean = (repeat or "").strip().lower()
    if clean in ("daily", "diario", "diário", "todos os dias", "todo dia"):
        return "daily"
    if clean in ("weekdays", "dias uteis", "dias úteis", "semana"):
        return "weekdays"
    return ""


def _parse_relative_minutes(raw: str) -> Optional[float]:
    clean = (raw or "").strip().lower()
    if not clean:
        return None
    m_min = re.search(
        r"(?:daqui\s+a\s+|em\s+)?(\d+(?:[.,]\d+)?)\s*(?:m|min|minuto|minutos)\b",
        clean,
    )
    if m_min:
        return float(m_min.group(1).replace(",", "."))
    m_hr = re.search(
        r"(?:daqui\s+a\s+|em\s+)?(\d+(?:[.,]\d+)?)\s*(?:h|hr|hora|horas)\b",
        clean,
    )
    # Match "em 2 horas" / "daqui a 1 hora", NOT clock times like "18h" or "às 18h"
    if m_hr and ("em " in clean or "daqui" in clean or "hora" in clean):
        return float(m_hr.group(1).replace(",", ".")) * 60.0
    m_sec = re.search(
        r"(?:daqui\s+a\s+|em\s+)?(\d+)\s*(?:s|seg|segundo|segundos)\b",
        clean,
    )
    if m_sec:
        return max(0.05, float(m_sec.group(1)) / 60.0)
    return None


def _parse_due_datetime(
    *,
    in_minutes: Optional[float] = None,
    time_str: str = "",
    now: Optional[datetime] = None,
) -> datetime:
    """Resolve local target datetime from relative minutes or clock/ISO string."""
    ref = now if now is not None else _local_now()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=_local_now().tzinfo)

    if in_minutes is not None:
        try:
            mins = float(in_minutes)
        except (TypeError, ValueError) as exc:
            raise ValueError("Parametro 'in_minutes' deve ser um numero positivo.") from exc
        if mins <= 0 or mins > 7 * 24 * 60:
            raise ValueError("Informe um prazo entre 0.05 minuto e 7 dias.")
        return ref + timedelta(minutes=mins)

    raw = (time_str or "").strip()
    if not raw:
        raise ValueError("Informe 'in_minutes' ou 'time_str' (ex: '18:30' ou '18h').")

    rel_mins = _parse_relative_minutes(raw)
    if rel_mins is not None:
        if rel_mins <= 0 or rel_mins > 7 * 24 * 60:
            raise ValueError("Prazo relativo fora do intervalo permitido.")
        return ref + timedelta(minutes=rel_mins)

    # ISO datetime / YYYY-MM-DD HH:MM
    iso_candidate = raw.replace("Z", "+00:00")
    if re.match(r"^\d{4}-\d{2}-\d{2}", iso_candidate):
        try:
            parsed = datetime.fromisoformat(iso_candidate)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=ref.tzinfo)
            else:
                parsed = parsed.astimezone(ref.tzinfo)
            return parsed
        except ValueError:
            pass

    lower = raw.lower()
    tomorrow = any(tok in lower for tok in ("amanhã", "amanha", "tomorrow"))
    cleaned = re.sub(r"\b(às|as|amanhã|amanha|tomorrow|hoje|today)\b", " ", lower).strip()
    m_clock = re.search(r"(\d{1,2})\s*(?:h|:)\s*(\d{2})?", cleaned)
    if not m_clock:
        m_clock = re.fullmatch(r"(\d{1,2})h?", cleaned)
    if not m_clock:
        raise ValueError(
            f"Nao consegui entender o horario {time_str!r}. Use '18:30', '18h' ou in_minutes=25."
        )

    hour = int(m_clock.group(1))
    minute = int(m_clock.group(2)) if m_clock.lastindex and m_clock.group(2) else 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Horario invalido: {hour:02d}:{minute:02d}.")

    target = ref.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if tomorrow:
        target += timedelta(days=1)
    elif target <= ref + timedelta(seconds=15):
        target += timedelta(days=1)
    return target


def _next_recurring_due(prev_due: datetime, repeat: str) -> datetime:
    if prev_due.tzinfo is None:
        prev_due = prev_due.replace(tzinfo=_local_now().tzinfo)
    nxt = prev_due + timedelta(days=1)
    if repeat == "weekdays":
        while nxt.weekday() >= 5:
            nxt += timedelta(days=1)
    return nxt


def create_reminder(
    message: str,
    *,
    in_minutes: Optional[float] = None,
    time_str: str = "",
    repeat: str = "",
    kind: str = "reminder",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Create and persist a reminder in reminders.json."""
    clean_msg = re.sub(r"\s+", " ", (message or "").strip())
    if not clean_msg:
        raise ValueError("Informe a mensagem do lembrete.")

    clean_kind = (kind or "reminder").strip().lower()
    if clean_kind not in ("reminder", "pomodoro", "alarm"):
        clean_kind = "reminder"

    norm_repeat = _normalize_repeat(repeat)
    due_dt = _parse_due_datetime(in_minutes=in_minutes, time_str=time_str, now=now)
    record: Dict[str, Any] = {
        "id": uuid.uuid4().hex[:8],
        "message": clean_msg[:220],
        "kind": clean_kind,
        "repeat": norm_repeat,
        "due_ts": float(due_dt.timestamp()),
        "due_iso": _now_local_iso(due_dt),
        "due_clock": due_dt.strftime("%H:%M"),
        "status": "pending",
        "created_at": _now_local_iso(now),
        "fired_at": "",
    }
    with _REMINDERS_LOCK:
        items = load_reminders()
        items.append(record)
        save_reminders(items)
    return dict(record)


def list_active_reminders(*, include_recent_fired: bool = False) -> List[Dict[str, Any]]:
    """Return pending reminders sorted soonest first, optionally plus recent fired ones."""
    items = load_reminders()
    pending = [i for i in items if i.get("status") == "pending"]
    pending.sort(key=lambda i: float(i.get("due_ts") or 0.0))
    if not include_recent_fired:
        return pending
    fired = [i for i in items if i.get("status") == "fired"]
    fired.sort(key=lambda i: float(i.get("due_ts") or 0.0), reverse=True)
    return pending + fired[:5]


def cancel_reminder(
    *,
    reminder_id: str = "",
    message_query: str = "",
) -> Optional[Dict[str, Any]]:
    """Cancel a pending reminder by id, 'last', or case-insensitive substring."""
    rid = (reminder_id or "").strip().lower()
    query = (message_query or "").strip().lower()
    with _REMINDERS_LOCK:
        items = load_reminders()
        pending = [i for i in items if i.get("status") == "pending"]
        pending.sort(key=lambda i: float(i.get("due_ts") or 0.0))
        if not pending:
            return None

        target: Optional[Dict[str, Any]] = None
        if rid == "last":
            target = pending[-1]
        elif rid:
            for item in pending:
                if str(item.get("id") or "").strip().lower() == rid:
                    target = item
                    break
        if target is None and query:
            for item in pending:
                if query in str(item.get("message") or "").lower():
                    target = item
                    break
        if target is None and not rid and not query:
            target = pending[0]
        if target is None:
            return None

        target["status"] = "cancelled"
        save_reminders(items)
        return dict(target)


def _fire_reminder_notifications(item: Dict[str, Any]) -> None:
    """Dispatch SSE toast, Buddy Orb state/caption, and Live session speech prompt."""
    msg = str(item.get("message") or "").strip()
    rid = str(item.get("id") or "")
    kind = str(item.get("kind") or "reminder")
    prefix = "Pomodoro" if kind == "pomodoro" else ("Alarme" if kind == "alarm" else "Lembrete")
    spoken = f"{prefix}: {msg}"

    try:
        from openjarvis.server.desktop_routes import (
            broadcast_hotkey_event,
            broadcast_overlay_event,
        )

        broadcast_hotkey_event(
            {
                "event": "reminder_fired",
                "id": rid,
                "kind": kind,
                "message": msg,
                "due_iso": item.get("due_iso", ""),
                "fired_at": item.get("fired_at", ""),
            }
        )
        broadcast_overlay_event({"action": "buddy_state", "state": "speaking"})
        broadcast_overlay_event(
            {"action": "buddy_caption", "text": spoken[:76], "done": True}
        )
    except Exception as exc:
        logger.debug("Reminder overlay/hotkey broadcast skipped: %s", exc)

    try:
        from openjarvis.tools.background_research import _dispatch_live_notifications

        _dispatch_live_notifications(
            {
                "kind": "reminder",
                "task_id": f"rem-{rid}",
                "reminder_id": rid,
                "reminder_kind": kind,
                "status": "completed",
                "title": spoken,
                "message": msg,
                "summary": spoken,
            }
        )
    except Exception as exc:
        logger.debug("Reminder live notification skipped: %s", exc)


def _check_due_reminders_once(*, now_ts: Optional[float] = None, dispatch: bool = True) -> List[Dict[str, Any]]:
    """Check due reminders once; return fired records (deterministically testable)."""
    current_ts = float(now_ts if now_ts is not None else time.time())
    fired_events: List[Dict[str, Any]] = []

    with _REMINDERS_LOCK:
        items = load_reminders()
        if not items:
            return []
        changed = False
        now_dt = datetime.fromtimestamp(current_ts).astimezone()
        now_iso = _now_local_iso(now_dt)

        for item in items:
            if item.get("status") != "pending":
                continue
            due_ts = float(item.get("due_ts") or 0.0)
            if due_ts <= 0.0 or due_ts > current_ts:
                continue

            changed = True
            snapshot = dict(item)
            snapshot["fired_at"] = now_iso
            fired_events.append(snapshot)

            repeat = _normalize_repeat(str(item.get("repeat") or ""))
            if repeat:
                prev_dt = datetime.fromtimestamp(due_ts).astimezone()
                next_dt = _next_recurring_due(prev_dt, repeat)
                while next_dt.timestamp() <= current_ts:
                    next_dt = _next_recurring_due(next_dt, repeat)
                item["due_ts"] = float(next_dt.timestamp())
                item["due_iso"] = _now_local_iso(next_dt)
                item["due_clock"] = next_dt.strftime("%H:%M")
                item["last_fired_at"] = now_iso
            else:
                item["status"] = "fired"
                item["fired_at"] = now_iso

        if changed:
            save_reminders(items)

    if dispatch:
        for ev in fired_events:
            _fire_reminder_notifications(ev)
    return fired_events


def _reminder_scheduler_loop() -> None:
    logger.info("Jarvis proactive reminder scheduler started.")
    while not _SCHEDULER_STOP.is_set():
        try:
            _check_due_reminders_once(dispatch=True)
        except Exception as exc:
            logger.debug("Reminder scheduler tick error: %s", exc)
        _SCHEDULER_STOP.wait(2.0)
    logger.info("Jarvis proactive reminder scheduler stopped.")


def start_reminder_scheduler() -> bool:
    """Start the background daemon thread that checks due reminders every 2s."""
    global _SCHEDULER_THREAD
    with _SCHEDULER_LOCK:
        if _SCHEDULER_THREAD is not None and _SCHEDULER_THREAD.is_alive():
            return False
        _SCHEDULER_STOP.clear()
        _SCHEDULER_THREAD = threading.Thread(
            target=_reminder_scheduler_loop,
            name="jarvis-reminders",
            daemon=True,
        )
        _SCHEDULER_THREAD.start()
        return True


def stop_reminder_scheduler() -> None:
    """Stop the reminder scheduler thread gracefully."""
    global _SCHEDULER_THREAD
    with _SCHEDULER_LOCK:
        _SCHEDULER_STOP.set()
        thread = _SCHEDULER_THREAD
        _SCHEDULER_THREAD = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.5)


atexit.register(stop_reminder_scheduler)


def _format_local_context() -> Dict[str, str]:
    now = _local_now()
    hour = now.hour
    if 5 <= hour < 12:
        greeting = "Bom dia"
    elif 12 <= hour < 18:
        greeting = "Boa tarde"
    else:
        greeting = "Boa noite"
    weekday = _WEEKDAYS_PT[now.weekday()]
    month_name = _MONTHS_PT[now.month]
    return {
        "greeting": greeting,
        "clock": now.strftime("%H:%M"),
        "date_iso": now.strftime("%Y-%m-%d"),
        "date_pt": f"{weekday}, {now.day} de {month_name} de {now.year}",
        "tz": str(now.tzinfo or "local"),
    }


def _resolve_briefing_city(explicit_city: str = "") -> str:
    clean = (explicit_city or "").strip()
    if clean:
        return clean
    env_city = (os.environ.get("JARVIS_DEFAULT_CITY") or "").strip()
    if env_city:
        return env_city
    try:
        from openjarvis.tools.weather import WeatherTool

        w_city = str(getattr(WeatherTool(), "_default_location", "") or "").strip()
        if w_city:
            return w_city
    except Exception:
        pass
    try:
        from openjarvis.tools.user_profile_manage import UserProfileManageTool

        res = UserProfileManageTool().execute(action="read")
        text = str(getattr(res, "content", "") or "")
        m = re.search(
            r"(?:cidade|city|localiza[cç][aã]o|mora em)\s*[:=-]\s*([^\n,;]+)",
            text,
            flags=re.IGNORECASE,
        )
        if m:
            candidate = m.group(1).strip()
            if candidate:
                return candidate
    except Exception:
        pass
    return "São Paulo"


def _fetch_weather_section(city: str) -> Dict[str, Any]:
    resolved_city = _resolve_briefing_city(city)
    try:
        from openjarvis.tools.weather import WeatherTool

        res = WeatherTool().execute(
            location=resolved_city,
            units="metric",
            language="pt_br",
        )
        if res.success and res.content:
            return {"ok": True, "city": resolved_city, "summary": str(res.content).strip()}
        return {
            "ok": False,
            "city": resolved_city,
            "summary": str(res.content or "Clima indisponível no momento."),
        }
    except Exception as exc:
        return {"ok": False, "city": resolved_city, "summary": f"Clima indisponível: {exc}"}


def _fetch_calendar_section() -> Dict[str, Any]:
    try:
        from openjarvis.tools.google_workspace import GoogleCalendarTool

        res = GoogleCalendarTool().execute(action="today")
        text = str(getattr(res, "content", "") or "").strip()
        return {"ok": bool(res.success), "summary": text}
    except Exception as exc:
        return {"ok": False, "summary": f"Agenda indisponível: {exc}"}


def _fetch_gmail_section() -> Dict[str, Any]:
    try:
        from openjarvis.tools.google_workspace import GmailTool

        res = GmailTool().execute(action="unread", limit=5)
        text = str(getattr(res, "content", "") or "").strip()
        if not res.success and (
            "senha" in text.lower()
            or "app password" in text.lower()
            or "authentication" in text.lower()
            or "não configurado" in text.lower()
        ):
            return {
                "ok": False,
                "needs_setup": True,
                "summary": "Gmail ainda precisa de Senha de App de 16 dígitos em Conexões.",
            }
        return {"ok": bool(res.success), "summary": text}
    except Exception as exc:
        return {"ok": False, "summary": f"Gmail indisponível: {exc}"}


def _fetch_obsidian_section() -> Dict[str, Any]:
    try:
        from openjarvis.tools.second_brain import list_error_log_entries

        entries = list_error_log_entries(limit=10)
        active = [e for e in entries if str(e.get("status") or "").lower() == "ativo"]
        return {
            "ok": True,
            "active_errors": len(active),
            "total_recent": len(entries),
            "latest_active": active[0] if active else None,
        }
    except Exception as exc:
        return {"ok": False, "active_errors": 0, "error": str(exc)}


def _deterministic_briefing_summary(
    *,
    greeting: str,
    user_title: str,
    clock: str,
    date_pt: str,
    sections: Dict[str, Any],
) -> str:
    parts: List[str] = [
        f"{greeting}, {user_title}. Agora são {clock} de {date_pt}."
    ]
    w = sections.get("weather") or {}
    if w.get("ok") and w.get("summary"):
        raw_w = str(w["summary"]).strip()
        formatted_w = ""
        if raw_w.startswith("{"):
            try:
                wd = json.loads(raw_w)
                cur = wd.get("current") or {}
                loc = (wd.get("location") or {}).get("name") or w.get("city") or ""
                temp = cur.get("temperature")
                feels = cur.get("feels_like")
                desc = str(cur.get("description") or "").strip().lower()
                unit = str(cur.get("units") or "°C")
                w_bits: List[str] = []
                if loc:
                    w_bits.append(f"Em {loc}")
                if isinstance(temp, (int, float)):
                    temp_txt = f"{round(float(temp))}{unit}"
                    if isinstance(feels, (int, float)) and abs(float(feels) - float(temp)) >= 1.5:
                        temp_txt += f" (sensação de {round(float(feels))}{unit})"
                    w_bits.append(f"faz {temp_txt}" if w_bits else f"Temperatura de {temp_txt}")
                if desc:
                    w_bits.append(f"com {desc}")
                if w_bits:
                    formatted_w = ", ".join(w_bits) + "."
            except Exception:
                formatted_w = ""
        if not formatted_w:
            first_line = raw_w.splitlines()[0].strip()
            formatted_w = first_line[:160] + ("." if not first_line.endswith(".") else "")
        parts.append(formatted_w)

    cal = sections.get("calendar") or {}
    if cal.get("ok") and cal.get("summary"):
        cal_line = " ".join(str(cal["summary"]).splitlines()[:3]).strip()
        parts.append(cal_line[:180])

    gm = sections.get("gmail") or {}
    if gm.get("ok") and gm.get("summary"):
        gm_line = " ".join(str(gm["summary"]).splitlines()[:2]).strip()
        parts.append(gm_line[:160])
    elif gm.get("needs_setup"):
        parts.append("O Gmail ainda aguarda Senha de App ou OAuth em Conexões.")

    rems = sections.get("reminders") or {}
    count = int(rems.get("count") or 0)
    if count > 0:
        first_rem = (rems.get("items") or [{}])[0]
        parts.append(
            f"Você tem {count} lembrete(s) ativo(s), começando por '{first_rem.get('message', '')}' às {first_rem.get('due_clock', '')}."
        )
    else:
        parts.append("Nenhum lembrete pendente no momento.")

    obs = sections.get("obsidian") or {}
    active_err = int(obs.get("active_errors") or 0)
    if active_err > 0:
        parts.append(f"No Obsidian há {active_err} erro(s) marcado(s) como ativo(s) para revisar.")
    return " ".join(p for p in parts if p).strip()


def build_daily_briefing(
    *,
    city: str = "",
    include_weather: bool = True,
    include_calendar: bool = True,
    include_gmail: bool = True,
    include_obsidian: bool = True,
    use_llm: bool = True,
) -> Dict[str, Any]:
    """Collect local time, weather, calendar, Gmail, reminders, and Obsidian into a morning briefing."""
    time_ctx = _format_local_context()
    personality = load_personality()
    user_title = str(personality.get("user_title") or "senhor").strip() or "senhor"

    conn_state: Dict[str, bool] = {}
    try:
        from openjarvis.tools.google_workspace import load_connections_state

        conn_state = load_connections_state()
    except Exception:
        conn_state = {}

    do_weather = bool(include_weather and conn_state.get("weather", True))
    do_calendar = bool(include_calendar and conn_state.get("google_calendar", True))
    do_gmail = bool(include_gmail and conn_state.get("gmail", True))
    do_obsidian = bool(include_obsidian and conn_state.get("second_brain", True))

    sections: Dict[str, Any] = {
        "weather": {"ok": False, "summary": "Desativado"},
        "calendar": {"ok": False, "summary": "Desativada"},
        "gmail": {"ok": False, "summary": "Desativado"},
        "reminders": {"ok": True, "count": 0, "items": []},
        "obsidian": {"ok": False, "active_errors": 0},
    }

    pending_rems = list_active_reminders()
    sections["reminders"] = {
        "ok": True,
        "count": len(pending_rems),
        "items": pending_rems[:5],
    }

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures: Dict[str, concurrent.futures.Future[Dict[str, Any]]] = {}
        if do_weather:
            futures["weather"] = pool.submit(_fetch_weather_section, city)
        if do_calendar:
            futures["calendar"] = pool.submit(_fetch_calendar_section)
        if do_gmail:
            futures["gmail"] = pool.submit(_fetch_gmail_section)
        if do_obsidian:
            futures["obsidian"] = pool.submit(_fetch_obsidian_section)

        done, _not_done = concurrent.futures.wait(futures.values(), timeout=7.5)
        for key, fut in futures.items():
            if fut in done:
                try:
                    sections[key] = fut.result()
                except Exception as exc:
                    sections[key] = {"ok": False, "summary": f"Falha: {exc}"}
            else:
                sections[key] = {"ok": False, "summary": "Tempo limite atingido."}

    fallback_summary = _deterministic_briefing_summary(
        greeting=time_ctx["greeting"],
        user_title=user_title,
        clock=time_ctx["clock"],
        date_pt=time_ctx["date_pt"],
        sections=sections,
    )
    summary_text = fallback_summary
    used_model = "deterministic"

    if use_llm:
        try:
            from google.genai import types
            from openjarvis.tools.background_research import (
                _create_genai_client,
                _generate_content_with_fallback,
            )

            facts_block = json.dumps(
                {
                    "hora_local": time_ctx["clock"],
                    "data": time_ctx["date_pt"],
                    "saudacao": time_ctx["greeting"],
                    "chamar_usuario_de": user_title,
                    "clima": sections["weather"],
                    "agenda": sections["calendar"],
                    "gmail": sections["gmail"],
                    "lembretes_ativos": [
                        {"mensagem": r.get("message"), "horario": r.get("due_clock")}
                        for r in pending_rems[:5]
                    ],
                    "erros_ativos_obsidian": sections["obsidian"].get("active_errors", 0),
                },
                ensure_ascii=False,
            )
            prompt = (
                "Você é o J.A.R.V.I.S. fazendo um briefing rápido e inteligente em voz alta.\n"
                "Com base SOMENTE nos dados reais abaixo (não invente números, eventos ou e-mails), "
                "escreva de 3 a 5 frases naturais e calorosas em português do Brasil (PT-BR), "
                "sem markdown, sem asteriscos e sem listas. Se Gmail ou Agenda não estiverem "
                "configurados ou derem erro, mencione brevemente em uma frase.\n"
                f"DADOS REAIS:\n{facts_block}"
            )
            client = _create_genai_client()
            resp, used_model = _generate_content_with_fallback(
                client,
                contents=prompt,
                config=types.GenerateContentConfig(temperature=0.35),
            )
            generated = (getattr(resp, "text", None) or "").strip()
            if generated:
                generated = re.sub(r"[*_`#]+", "", generated).strip()
                summary_text = generated
        except Exception as exc:
            logger.debug("Briefing LLM synthesis fallback to deterministic: %s", exc)

    return {
        "greeting": time_ctx["greeting"],
        "clock": time_ctx["clock"],
        "date_pt": time_ctx["date_pt"],
        "date_iso": time_ctx["date_iso"],
        "tz": time_ctx["tz"],
        "summary": summary_text,
        "sections": sections,
        "model": used_model,
    }


@ToolRegistry.register("reminders")
class RemindersTool(BaseTool):
    """Create, list, cancel, or start Pomodoro timers with proactive spoken alerts."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="reminders",
            description=(
                "Gerencia lembretes proativos, alarmes por horário e timers Pomodoro. "
                "Quando o horário chega, o Jarvis desperta e avisa por voz e na HUD. "
                "Ações: 'create', 'pomodoro', 'list', 'cancel'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["create", "pomodoro", "list", "cancel"],
                        "description": "Operação nos lembretes.",
                    },
                    "message": {
                        "type": "string",
                        "description": "Texto do lembrete (ex: 'Tomar água', 'Reunião').",
                    },
                    "in_minutes": {
                        "type": "number",
                        "description": "Minutos até disparar (ex: 25, 10, 0.5). Opcional se time_str for dado.",
                    },
                    "time_str": {
                        "type": "string",
                        "description": "Horário local (ex: '18:30', '18h', 'amanhã 9h', 'em 15 minutos').",
                    },
                    "repeat": {
                        "type": "string",
                        "enum": ["daily", "weekdays"],
                        "description": "Repetição opcional ('daily' ou 'weekdays').",
                    },
                    "reminder_id": {
                        "type": "string",
                        "description": "ID do lembrete (para cancel) ou 'last'.",
                    },
                },
                "required": ["action"],
            },
            category="productivity",
            latency_estimate=0.2,
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "list").strip().lower()
        if action == "list":
            active = list_active_reminders(include_recent_fired=False)
            if not active:
                return ToolResult(
                    tool_name="reminders",
                    content="Nenhum lembrete pendente no momento.",
                    success=True,
                    metadata={"count": 0, "reminders": []},
                )
            lines = [f"Lembretes ativos ({len(active)}):"]
            for idx, r in enumerate(active, 1):
                rep = f" [{r['repeat']}]" if r.get("repeat") else ""
                lines.append(
                    f"{idx}. [{r['id']}] às {r.get('due_clock', '?')} — {r.get('message', '')}{rep}"
                )
            return ToolResult(
                tool_name="reminders",
                content="\n".join(lines),
                success=True,
                metadata={"count": len(active), "reminders": active},
            )

        if action == "cancel":
            rid = str(params.get("reminder_id") or "").strip()
            query = str(params.get("message") or "").strip()
            cancelled = cancel_reminder(reminder_id=rid, message_query=query)
            if cancelled is None:
                return ToolResult(
                    tool_name="reminders",
                    content="Não encontrei lembrete pendente correspondente para cancelar.",
                    success=False,
                )
            return ToolResult(
                tool_name="reminders",
                content=(
                    f"Lembrete cancelado: '{cancelled.get('message')}' "
                    f"(id {cancelled.get('id')})."
                ),
                success=True,
                metadata={"cancelled": cancelled},
            )

        if action == "pomodoro":
            mins = params.get("in_minutes")
            if mins is None:
                mins = params.get("minutes", _DEFAULT_POMODORO_MINUTES)
            try:
                mins_val = float(mins)
            except (TypeError, ValueError):
                mins_val = float(_DEFAULT_POMODORO_MINUTES)
            msg = str(params.get("message") or "").strip() or (
                f"Pomodoro de {int(mins_val) if mins_val.is_integer() else mins_val} minutos concluído! Hora da pausa."
            )
            try:
                rec = create_reminder(msg, in_minutes=mins_val, kind="pomodoro")
                start_reminder_scheduler()
                return ToolResult(
                    tool_name="reminders",
                    content=(
                        f"Pomodoro iniciado para {mins_val:g} min (aviso às {rec['due_clock']})."
                    ),
                    success=True,
                    metadata={"reminder": rec},
                )
            except ValueError as exc:
                return ToolResult(tool_name="reminders", content=str(exc), success=False)

        if action == "create":
            msg = str(params.get("message") or "").strip()
            in_minutes = params.get("in_minutes", params.get("minutes"))
            time_str = str(params.get("time_str") or params.get("when") or "").strip()
            repeat = str(params.get("repeat") or "").strip()
            try:
                rec = create_reminder(
                    msg,
                    in_minutes=in_minutes,
                    time_str=time_str,
                    repeat=repeat,
                    kind="reminder",
                )
                start_reminder_scheduler()
                rep_note = f" (repetição: {rec['repeat']})" if rec.get("repeat") else ""
                return ToolResult(
                    tool_name="reminders",
                    content=(
                        f"Lembrete criado [{rec['id']}]: '{rec['message']}' para às {rec['due_clock']}{rep_note}."
                    ),
                    success=True,
                    metadata={"reminder": rec},
                )
            except ValueError as exc:
                return ToolResult(tool_name="reminders", content=str(exc), success=False)

        return ToolResult(
            tool_name="reminders",
            content=f"Ação desconhecida em reminders: {action!r}.",
            success=False,
        )


@ToolRegistry.register("daily_briefing")
class DailyBriefingTool(BaseTool):
    """Generate a natural PT-BR daily briefing combining time, weather, calendar, Gmail, reminders, and Obsidian."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="daily_briefing",
            description=(
                "Gera o briefing diário inteligente do usuário reunindo horário local, clima, "
                "Google Agenda de hoje, e-mails não lidos no Gmail, lembretes ativos e erros "
                "no Obsidian em um resumo falado natural em português do Brasil."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "city": {
                        "type": "string",
                        "description": "Cidade opcional para o clima (ex: 'São Paulo', 'Curitiba').",
                    },
                    "include_emails": {
                        "type": "boolean",
                        "description": "Incluir resumo do Gmail (padrão true).",
                        "default": True,
                    },
                    "include_calendar": {
                        "type": "boolean",
                        "description": "Incluir compromissos da agenda de hoje (padrão true).",
                        "default": True,
                    },
                },
            },
            category="productivity",
            latency_estimate=1.8,
        )

    def execute(self, **params: Any) -> ToolResult:
        city = str(params.get("city") or "").strip()
        inc_emails = bool(params.get("include_emails", True))
        inc_cal = bool(params.get("include_calendar", True))
        try:
            data = build_daily_briefing(
                city=city,
                include_gmail=inc_emails,
                include_calendar=inc_cal,
                include_weather=True,
                include_obsidian=True,
                use_llm=True,
            )
            return ToolResult(
                tool_name="daily_briefing",
                content=str(data.get("summary") or ""),
                success=True,
                metadata=data,
            )
        except Exception as exc:
            logger.warning("DailyBriefingTool failed: %s", exc)
            return ToolResult(
                tool_name="daily_briefing",
                content=f"Falha ao montar briefing diário: {exc}",
                success=False,
            )


__all__ = [
    "RemindersTool",
    "DailyBriefingTool",
    "load_reminders",
    "save_reminders",
    "create_reminder",
    "list_active_reminders",
    "cancel_reminder",
    "start_reminder_scheduler",
    "stop_reminder_scheduler",
    "build_daily_briefing",
]
