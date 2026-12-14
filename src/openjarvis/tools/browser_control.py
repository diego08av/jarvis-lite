"""Surgical DOM browser control and autonomous multi-step Web Agent via Playwright."""

from __future__ import annotations

import atexit
import concurrent.futures
import ctypes
import json
import logging
import os
import queue
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.security.ssrf import check_ssrf
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

_DEFAULT_CDP_URL = os.environ.get("JARVIS_BROWSER_CDP_URL", "http://127.0.0.1:9222").strip()
_WORKER_TIMEOUT_SECONDS = 40.0
_STOP_TASK = object()
_VK_ESCAPE = 0x1B

_BROWSER_AGENT_LOCK = threading.Lock()
_BROWSER_CANCEL_EVENT = threading.Event()
_BROWSER_AGENT_STATE: Dict[str, Any] = {
    "running": False,
    "goal": "",
    "step": 0,
    "max_steps": 0,
    "status": "idle",
    "last_thought": "",
    "url": "",
    "started_at": 0.0,
    "updated_at": 0.0,
}

_RISKY_BROWSER_RE = re.compile(
    r"\b(finalizar\s+compra|confirmar\s+compra|confirmar\s+pagamento|"
    r"efetuar\s+pagamento|fechar\s+pedido|pagar|checkout|submit\s+order|"
    r"place\s+order|excluir|apagar|deletar|remover\s+conta|transferir|pix)\b",
    re.IGNORECASE,
)

_INSPECT_DOM_JS = r"""
() => {
  const prev = document.querySelectorAll('[data-jarvis-id]');
  for (const el of prev) el.removeAttribute('data-jarvis-id');

  const isVisible = (el) => {
    const rect = el.getBoundingClientRect();
    if (rect.width < 4 || rect.height < 4) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      return false;
    }
    return true;
  };

  const candidates = document.querySelectorAll(
    'a, button, input, textarea, select, [role="button"], [role="link"], [role="tab"], ' +
    '[role="option"], [role="combobox"], [role="textbox"], [contenteditable="true"], label[for]'
  );
  const elements = [];
  let idx = 1;
  for (const el of candidates) {
    if (elements.length >= 65) break;
    if (!isVisible(el)) continue;
    const id = 'j' + idx;
    idx += 1;
    el.setAttribute('data-jarvis-id', id);
    const tag = (el.tagName || '').toLowerCase();
    const labelEl = el.id ? document.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null;
    const labelText = labelEl ? (labelEl.innerText || '').trim() : '';
    const text = (
      el.innerText ||
      el.value ||
      el.getAttribute('aria-label') ||
      labelText ||
      el.getAttribute('placeholder') ||
      el.getAttribute('title') ||
      ''
    ).replace(/\s+/g, ' ').trim().slice(0, 85);

    const item = {
      id,
      tag,
      type: (el.getAttribute('type') || '').toLowerCase(),
      role: (el.getAttribute('role') || '').toLowerCase(),
      text,
      placeholder: (el.getAttribute('placeholder') || '').slice(0, 50),
      href: tag === 'a' ? (el.getAttribute('href') || '').slice(0, 120) : '',
      disabled: Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true'),
      selected: Boolean(
        el.checked ||
        el.getAttribute('aria-selected') === 'true' ||
        el.getAttribute('aria-pressed') === 'true'
      ),
    };
    if (tag === 'select' && el.options) {
      item.options = Array.from(el.options).slice(0, 8).map((o) => ({
        value: String(o.value || '').slice(0, 40),
        text: String(o.text || '').replace(/\s+/g, ' ').trim().slice(0, 45),
      }));
    }
    elements.push(item);
  }

  const images = [];
  for (const img of document.querySelectorAll('img')) {
    if (images.length >= 12) break;
    const rect = img.getBoundingClientRect();
    const src = img.currentSrc || img.getAttribute('src') || '';
    if (!src || rect.width < 40 || rect.height < 40) continue;
    images.push({
      src,
      alt: (img.getAttribute('alt') || img.getAttribute('title') || '').replace(/\s+/g, ' ').trim().slice(0, 70),
      width: Math.round(rect.width),
      height: Math.round(rect.height),
    });
  }

  let hasVisualMap = false;
  for (const vis of document.querySelectorAll('canvas, svg')) {
    const r = vis.getBoundingClientRect();
    if (r.width >= 180 && r.height >= 140) {
      hasVisualMap = true;
      break;
    }
  }

  const rawBody = (document.body ? (document.body.innerText || '') : '');
  const bodyText = rawBody.replace(/[ \t]+/g, ' ').replace(/\n{3,}/g, '\n\n').trim().slice(0, 3800);

  let captchaDetected = Boolean(
    document.querySelector('.g-recaptcha, .h-captcha, .cf-turnstile, iframe[title*="recaptcha" i], iframe[title*="captcha" i]')
  );
  if (!captchaDetected) {
    for (const frame of document.querySelectorAll('iframe')) {
      const fsrc = (frame.getAttribute('src') || '').toLowerCase();
      if (/(recaptcha|hcaptcha|turnstile|arkoselabs|captcha)/i.test(fsrc)) {
        const r = frame.getBoundingClientRect();
        if (r.width > 10 && r.height > 10) {
          captchaDetected = true;
          break;
        }
      }
    }
  }
  if (!captchaDetected) {
    const low = rawBody.slice(0, 2200).toLowerCase();
    if (
      /verif(?:y|ique)\s+(?:that\s+|que\s+)?(?:you\s+are|voc[eê]\s+[eé])\s+human|confirme\s+que\s+voc[eê]\s+[eé]\s+human|não sou um robô|nao sou um robo|i'?m not a robot|g-recaptcha|cf-turnstile|checking your browser before accessing|please stand by, while we are checking your browser|complete o captcha|resolva o captcha/i.test(low)
    ) {
      captchaDetected = true;
    }
  }

  return {
    title: document.title || '',
    url: window.location.href || '',
    elements,
    images,
    body_text: bodyText,
    has_visual_map: hasVisualMap,
    captcha_detected: captchaDetected,
    scroll: {
      y: Math.round(window.scrollY || 0),
      height: Math.round(document.documentElement ? document.documentElement.scrollHeight : 0),
      viewport: Math.round(window.innerHeight || 0),
    },
  };
}
"""

_FIND_IMAGE_JS = r"""
(query) => {
  const q = (query || '').trim().toLowerCase();
  const imgs = [];
  for (const img of document.querySelectorAll('img')) {
    const src = img.currentSrc || img.getAttribute('src') || '';
    if (!src || !/^https?:\/\//i.test(src)) continue;
    const rect = img.getBoundingClientRect();
    const area = Math.round(rect.width * rect.height);
    if (area < 900) continue;
    const alt = (img.getAttribute('alt') || img.getAttribute('title') || '').trim();
    const hay = (alt + ' ' + src).toLowerCase();
    let score = area;
    if (q) {
      score = hay.includes(q) ? (area + 10000000) : 0;
    }
    if (score > 0) imgs.push({ src, alt, score });
  }
  imgs.sort((a, b) => b.score - a.score);
  return imgs.length ? imgs[0] : null;
}
"""


def _env_truthy(name: str) -> bool:
    return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


def _is_escape_pressed() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(_VK_ESCAPE) & 0x8000)
    except Exception:
        return False


def _is_browser_cancelled() -> bool:
    return _BROWSER_CANCEL_EVENT.is_set() or _is_escape_pressed()


def _interruptible_browser_sleep(seconds: float) -> bool:
    deadline = time.monotonic() + max(0.0, float(seconds))
    while time.monotonic() < deadline:
        if _is_browser_cancelled():
            return True
        time.sleep(min(0.1, max(0.01, deadline - time.monotonic())))
    return _is_browser_cancelled()


def get_browser_agent_status() -> Dict[str, Any]:
    with _BROWSER_AGENT_LOCK:
        return dict(_BROWSER_AGENT_STATE)


def is_browser_agent_running() -> bool:
    with _BROWSER_AGENT_LOCK:
        return bool(_BROWSER_AGENT_STATE.get("running"))


def _update_browser_agent_state(**updates: Any) -> Dict[str, Any]:
    with _BROWSER_AGENT_LOCK:
        _BROWSER_AGENT_STATE.update(updates)
        _BROWSER_AGENT_STATE["updated_at"] = time.time()
        return dict(_BROWSER_AGENT_STATE)


def _broadcast_browser_step(
    *,
    step: int,
    max_steps: int,
    goal: str,
    status: str,
    thought: str,
    url: str = "",
) -> None:
    try:
        from openjarvis.server.desktop_routes import (
            broadcast_hotkey_event,
            broadcast_overlay_event,
        )

        broadcast_hotkey_event(
            {
                "event": "browser_agent_step",
                "step": step,
                "max_steps": max_steps,
                "goal": goal,
                "status": status,
                "thought": thought,
                "url": url,
            }
        )
        if status in ("running", "continue"):
            broadcast_overlay_event({"action": "buddy_state", "state": "thinking"})
            broadcast_overlay_event(
                {
                    "action": "buddy_caption",
                    "text": f"Web {step}/{max_steps}: {thought[:54]}",
                    "done": False,
                }
            )
        elif status in (
            "done",
            "cancelled",
            "need_confirmation",
            "need_user_input",
            "blocked",
            "max_steps_reached",
        ):
            broadcast_overlay_event({"action": "buddy_state", "state": "idle"})
    except Exception:
        pass


def cancel_browser_agent() -> Dict[str, Any]:
    """Signal the active autonomous browser agent loop to stop cleanly."""
    _BROWSER_CANCEL_EVENT.set()
    with _BROWSER_AGENT_LOCK:
        was_running = bool(_BROWSER_AGENT_STATE.get("running"))
        if was_running:
            _BROWSER_AGENT_STATE["status"] = "cancelling"
            _BROWSER_AGENT_STATE["updated_at"] = time.time()
        snap = dict(_BROWSER_AGENT_STATE)
    _broadcast_browser_step(
        step=int(snap.get("step") or 0),
        max_steps=int(snap.get("max_steps") or 0),
        goal=str(snap.get("goal") or ""),
        status="cancelled" if was_running else "idle",
        thought="Navegador autônomo interrompido pelo usuário.",
        url=str(snap.get("url") or ""),
    )
    return {"ok": True, "was_running": was_running, "state": snap}


def _validate_navigation_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("Informe a URL para abrir no navegador.")

    low = url.lower()
    if low.startswith("data:"):
        if not _env_truthy("JARVIS_BROWSER_ALLOW_DATA_URL"):
            raise PermissionError("URLs data: bloqueadas fora do modo de teste.")
        return url

    if low.startswith("file:") or low.startswith("javascript:") or low.startswith("vbscript:"):
        raise PermissionError(f"Esquema de URL bloqueado por segurança: {url!r}.")

    parsed = urlparse(url)
    if not parsed.scheme:
        url = f"https://{url}"

    ssrf_err = check_ssrf(url)
    if ssrf_err:
        raise PermissionError(ssrf_err)
    return url


class _PlaywrightWorker:
    """Dedicated single-thread owner for sync Playwright Browser/Context/Page handles."""

    def __init__(self) -> None:
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=32)
        self._thread: Optional[threading.Thread] = None
        self._start_lock = threading.Lock()
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._owns_browser = False
        self._mode_label = ""

    def _ensure_thread(self) -> None:
        with self._start_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._loop,
                name="jarvis-playwright-worker",
                daemon=True,
            )
            self._thread.start()

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is _STOP_TASK:
                self._teardown_on_worker()
                break
            fn, fut = item
            try:
                res = fn()
                if not fut.done():
                    fut.set_result(res)
            except Exception as exc:
                if not fut.done():
                    fut.set_exception(exc)

    def submit(self, fn: Callable[[], Any], timeout: float = _WORKER_TIMEOUT_SECONDS) -> Any:
        self._ensure_thread()
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._queue.put((fn, fut), timeout=5.0)
        return fut.result(timeout=timeout)

    def shutdown(self) -> None:
        thread = self._thread
        if thread is None or not thread.is_alive():
            return
        try:
            self._queue.put_nowait(_STOP_TASK)
            thread.join(timeout=4.0)
        except Exception:
            pass
        with self._start_lock:
            self._thread = None

    def _teardown_on_worker(self) -> None:
        try:
            if self._owns_browser and self._browser is not None:
                self._browser.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None
        self._owns_browser = False
        self._mode_label = ""

    def _page_alive(self) -> bool:
        try:
            return (
                self._browser is not None
                and self._browser.is_connected()
                and self._context is not None
                and self._page is not None
                and not self._page.is_closed()
            )
        except Exception:
            return False

    def _ensure_page_on_worker(self):
        if self._page_alive():
            return self._page

        if self._browser is not None and not self._browser.is_connected():
            self._teardown_on_worker()

        if self._pw is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()

        if self._browser is None:
            headless = _env_truthy("JARVIS_BROWSER_HEADLESS")
            if headless:
                try:
                    self._browser = self._pw.chromium.launch(headless=True)
                    self._mode_label = "headless_chromium"
                except Exception:
                    self._browser = self._pw.chromium.launch(
                        channel="msedge", headless=True
                    )
                    self._mode_label = "headless_msedge"
                self._owns_browser = True
            else:
                cdp_url = _DEFAULT_CDP_URL
                if cdp_url:
                    try:
                        self._browser = self._pw.chromium.connect_over_cdp(
                            cdp_url, timeout=1500
                        )
                        self._owns_browser = False
                        self._mode_label = f"cdp({cdp_url})"
                    except Exception:
                        self._browser = None
                if self._browser is None:
                    try:
                        self._browser = self._pw.chromium.launch(
                            channel="msedge", headless=False
                        )
                        self._mode_label = "msedge"
                    except Exception:
                        self._browser = self._pw.chromium.launch(headless=False)
                        self._mode_label = "chromium"
                    self._owns_browser = True

        contexts = list(getattr(self._browser, "contexts", []) or [])
        if contexts:
            self._context = contexts[0]
        else:
            self._context = self._browser.new_context(
                viewport={"width": 1366, "height": 840}
            )

        pages = [p for p in (self._context.pages or []) if not p.is_closed()]
        if pages:
            self._page = pages[-1]
        else:
            self._page = self._context.new_page()
        return self._page

    def _open_url_on_worker(self, url: str) -> Dict[str, Any]:
        safe_url = _validate_navigation_url(url)
        page = self._ensure_page_on_worker()
        page.goto(safe_url, wait_until="domcontentloaded", timeout=22000)
        try:
            page.wait_for_timeout(350)
        except Exception:
            pass
        return {
            "url": page.url,
            "title": page.title(),
            "mode": self._mode_label,
        }

    def _inspect_page_on_worker(self) -> Dict[str, Any]:
        page = self._ensure_page_on_worker()
        data = page.evaluate(_INSPECT_DOM_JS)
        data["mode"] = self._mode_label
        data["tabs_count"] = len([p for p in self._context.pages if not p.is_closed()])
        return data

    def _capture_observation_on_worker(self) -> Dict[str, Any]:
        page = self._ensure_page_on_worker()
        data = self._inspect_page_on_worker()
        jpeg_bytes = b""
        try:
            jpeg_bytes = bytes(page.screenshot(type="jpeg", quality=72, timeout=8000) or b"")
        except Exception as exc:
            logger.debug("Viewport screenshot skipped: %s", exc)
        data["jpeg_bytes"] = jpeg_bytes
        return data

    def _locate_target_on_worker(
        self,
        page: Any,
        *,
        element_id: str = "",
        selector: str = "",
        text: str = "",
    ):
        eid = (element_id or "").strip()
        if eid:
            return page.locator(f'[data-jarvis-id="{eid}"]').first
        sel = (selector or "").strip()
        if sel:
            return page.locator(sel).first
        txt = (text or "").strip()
        if txt:
            loc = page.get_by_text(txt, exact=False).first
            if loc.count() == 0:
                loc = page.get_by_placeholder(txt, exact=False).first
            if loc.count() == 0:
                loc = page.get_by_label(txt, exact=False).first
            return loc
        raise ValueError("Informe 'element_id', 'selector' ou 'text' do elemento alvo.")

    def _click_on_worker(
        self,
        *,
        element_id: str = "",
        selector: str = "",
        text: str = "",
    ) -> Dict[str, Any]:
        page = self._ensure_page_on_worker()
        before_count = len(self._context.pages)
        loc = self._locate_target_on_worker(
            page, element_id=element_id, selector=selector, text=text
        )
        loc.scroll_into_view_if_needed(timeout=4000)
        loc.click(timeout=8000)
        try:
            page.wait_for_timeout(350)
        except Exception:
            pass
        pages = [p for p in self._context.pages if not p.is_closed()]
        if len(pages) > before_count and pages:
            self._page = pages[-1]
            page = self._page
        return {"url": page.url, "title": page.title()}

    def _fill_on_worker(
        self,
        *,
        value: str,
        element_id: str = "",
        selector: str = "",
        text: str = "",
        press_enter: bool = False,
    ) -> Dict[str, Any]:
        page = self._ensure_page_on_worker()
        loc = self._locate_target_on_worker(
            page, element_id=element_id, selector=selector, text=text
        )
        loc.scroll_into_view_if_needed(timeout=4000)
        loc.fill(value, timeout=8000)
        if press_enter:
            loc.press("Enter", timeout=4000)
            try:
                page.wait_for_timeout(450)
            except Exception:
                pass
        return {"url": page.url, "title": page.title(), "filled": value}

    def _select_option_on_worker(
        self,
        *,
        value: str,
        element_id: str = "",
        selector: str = "",
        text: str = "",
    ) -> Dict[str, Any]:
        page = self._ensure_page_on_worker()
        loc = self._locate_target_on_worker(
            page, element_id=element_id, selector=selector, text=text
        )
        loc.scroll_into_view_if_needed(timeout=4000)
        try:
            loc.select_option(label=value, timeout=6000)
        except Exception:
            loc.select_option(value=value, timeout=6000)
        try:
            page.wait_for_timeout(250)
        except Exception:
            pass
        return {"url": page.url, "title": page.title(), "selected": value}

    def _press_key_on_worker(
        self,
        *,
        key: str,
        element_id: str = "",
        selector: str = "",
        text: str = "",
    ) -> Dict[str, Any]:
        page = self._ensure_page_on_worker()
        clean_key = (key or "Enter").strip() or "Enter"
        if element_id or selector or text:
            loc = self._locate_target_on_worker(
                page, element_id=element_id, selector=selector, text=text
            )
            loc.press(clean_key, timeout=6000)
        else:
            page.keyboard.press(clean_key)
        try:
            page.wait_for_timeout(250)
        except Exception:
            pass
        return {"url": page.url, "title": page.title(), "key": clean_key}

    def _list_tabs_on_worker(self) -> List[Dict[str, Any]]:
        self._ensure_page_on_worker()
        tabs: List[Dict[str, Any]] = []
        for idx, p in enumerate(self._context.pages):
            if p.is_closed():
                continue
            tabs.append(
                {
                    "index": idx,
                    "active": p is self._page,
                    "title": p.title(),
                    "url": p.url,
                }
            )
        return tabs

    def _switch_tab_on_worker(
        self,
        *,
        tab_index: Optional[int] = None,
        query: str = "",
    ) -> Dict[str, Any]:
        self._ensure_page_on_worker()
        pages = [p for p in self._context.pages if not p.is_closed()]
        if not pages:
            raise RuntimeError("Nenhuma aba aberta no navegador.")
        target = None
        if tab_index is not None and 0 <= int(tab_index) < len(pages):
            target = pages[int(tab_index)]
        elif query:
            q = query.strip().lower()
            for p in pages:
                if q in (p.title() or "").lower() or q in (p.url or "").lower():
                    target = p
                    break
        if target is None:
            raise ValueError("Aba solicitada não encontrada.")
        self._page = target
        try:
            target.bring_to_front()
        except Exception:
            pass
        return {"url": target.url, "title": target.title()}

    def _close_tab_on_worker(self, *, tab_index: Optional[int] = None) -> Dict[str, Any]:
        self._ensure_page_on_worker()
        pages = [p for p in self._context.pages if not p.is_closed()]
        if not pages:
            return {"closed": False, "remaining": 0}
        target = self._page
        if tab_index is not None and 0 <= int(tab_index) < len(pages):
            target = pages[int(tab_index)]
        closed_title = target.title()
        target.close()
        remaining = [p for p in self._context.pages if not p.is_closed()]
        self._page = remaining[-1] if remaining else None
        return {
            "closed": True,
            "closed_title": closed_title,
            "remaining": len(remaining),
            "active_url": self._page.url if self._page else "",
        }

    def _scroll_on_worker(self, direction: str = "down") -> Dict[str, Any]:
        page = self._ensure_page_on_worker()
        d = (direction or "down").strip().lower()
        if d == "top":
            page.evaluate("window.scrollTo({top: 0, behavior: 'smooth'})")
        elif d == "bottom":
            page.evaluate("window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'})")
        elif d == "up":
            page.evaluate("window.scrollBy({top: -620, behavior: 'smooth'})")
        else:
            page.evaluate("window.scrollBy({top: 620, behavior: 'smooth'})")
        return {"scrolled": d, "url": page.url}

    def _back_on_worker(self) -> Dict[str, Any]:
        page = self._ensure_page_on_worker()
        page.go_back(wait_until="domcontentloaded", timeout=10000)
        return {"url": page.url, "title": page.title()}

    def _find_image_src_on_worker(self, query: str = "") -> Optional[Dict[str, Any]]:
        page = self._ensure_page_on_worker()
        return page.evaluate(_FIND_IMAGE_JS, query or "")


_WORKER = _PlaywrightWorker()


def shutdown_browser_worker() -> None:
    """Close Playwright worker cleanly on server shutdown."""
    _WORKER.shutdown()


atexit.register(shutdown_browser_worker)


def _strip_json_fences(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def _format_elements_for_planner(elements: List[Dict[str, Any]]) -> str:
    lines: List[str] = []
    for el in elements[:65]:
        flags: List[str] = []
        if el.get("disabled"):
            flags.append("DESABILITADO")
        if el.get("selected"):
            flags.append("SELECIONADO")
        lbl = (
            el.get("text")
            or el.get("placeholder")
            or el.get("href")
            or el.get("type")
            or el.get("tag")
        )
        line = f"[{el.get('id')}] <{el.get('tag')}> {lbl}"
        if flags:
            line += f" ({', '.join(flags)})"
        opts = el.get("options")
        if isinstance(opts, list) and opts:
            opts_str = ", ".join(str(o.get("text") or o.get("value")) for o in opts[:6])
            line += f" | opções: [{opts_str}]"
        lines.append(line)
    return "\n".join(lines) if lines else "(nenhum elemento interativo visível)"


def _plan_browser_step(
    obs: Dict[str, Any],
    goal: str,
    history: List[Dict[str, Any]],
    facts_found: List[str],
    step: int,
    max_steps: int,
    *,
    anti_loop_hint: str = "",
) -> Dict[str, Any]:
    """Multimodal goal-driven planner (screenshot + DOM + history) choosing the next coherent browser step."""
    from google.genai import types
    from openjarvis.tools.background_research import (
        _create_genai_client,
        _generate_content_with_fallback,
    )

    local_clock = ""
    try:
        from openjarvis.tools.windows_control import _local_time_info

        lt = _local_time_info()
        local_clock = f"{lt['clock']} de {lt['date_br']} ({lt['weekday_pt']})"
    except Exception:
        pass

    city_hint = ""
    try:
        from openjarvis.tools.briefing_and_reminders import _resolve_briefing_city

        city_hint = _resolve_briefing_city()
    except Exception:
        city_hint = "São Paulo"

    lessons_lines: List[str] = []
    try:
        from openjarvis.tools.jarvis_brain import load_lessons

        for l in load_lessons():
            if l.get("enabled", True) and l.get("rule"):
                lessons_lines.append(f"- {l.get('topic', '')}: {l.get('rule', '')}")
    except Exception:
        pass
    lessons_block = "\n".join(lessons_lines[-6:]) if lessons_lines else "(nenhuma)"

    hist_lines: List[str] = []
    for item in history[-7:]:
        hist_lines.append(
            f"- Passo {item.get('step')}: {item.get('action')} {item.get('args')} "
            f"-> ok={item.get('success')} | url={item.get('url', '')} | {str(item.get('result') or '')[:120]}"
        )
    hist_block = "\n".join(hist_lines) if hist_lines else "(nenhum passo anterior)"
    facts_block = "\n".join(f"- {f}" for f in facts_found[-12:]) if facts_found else "(nenhum fato coletado ainda)"
    dom_block = _format_elements_for_planner(obs.get("elements") or [])
    body_text = str(obs.get("body_text") or "").strip()[:3200] or "(texto visível vazio)"
    scroll_info = obs.get("scroll") or {}

    prompt = (
        "Você é o Agente Web Autônomo do J.A.R.V.I.S. navegando com coerência passo a passo.\n"
        f"OBJETIVO COMPLETO DO USUÁRIO: {goal}\n"
        f"HORÁRIO LOCAL DO USUÁRIO: {local_clock or 'local'} | CIDADE PROVÁVEL: {city_hint}\n"
        f"PASSO ATUAL: {step} de {max_steps}\n"
        f"LIÇÕES APRENDIDAS RELEVANTES:\n{lessons_block}\n\n"
        f"HISTÓRICO RECENTE:\n{hist_block}\n\n"
        f"FATOS JÁ COLETADOS:\n{facts_block}\n"
        + (f"\nALERTA ANTI-LOOP: {anti_loop_hint}\n" if anti_loop_hint else "")
        + "\nESTADO ATUAL DA PÁGINA:\n"
        f"- Título: {obs.get('title') or '(sem título)'}\n"
        f"- URL: {obs.get('url') or 'about:blank'}\n"
        f"- Scroll: y={scroll_info.get('y', 0)} / total={scroll_info.get('height', 0)} (tela={scroll_info.get('viewport', 0)})\n"
        f"- Mapa visual (canvas/svg grande): {bool(obs.get('has_visual_map'))}\n"
        f"ELEMENTOS INTERATIVOS (use o ID exato 'j1', 'j2'...):\n{dom_block}\n\n"
        f"TEXTO VISÍVEL NA PÁGINA:\n{body_text}\n\n"
        "DECIDA APENAS O PRÓXIMO PASSO EM JSON PURO:\n"
        "{\n"
        '  "status": "continue" | "done" | "need_user_input" | "need_confirmation" | "blocked",\n'
        '  "thought": "raciocínio curto em PT-BR",\n'
        '  "action": "open_url" | "click" | "fill" | "select_option" | "press_key" | "scroll" | "wait" | "back" | "switch_tab" | "none",\n'
        '  "args": { ... },\n'
        '  "facts_found": ["novos fatos concretos observados agora (ex: assentos livres D5, D6)"],\n'
        '  "final_answer": "resposta completa e natural em PT-BR se status=done",\n'
        '  "question_for_user": "pergunta objetiva se status=need_user_input",\n'
        '  "risky": false\n'
        "}\n"
        "REGRAS DE COERÊNCIA E SEGURANÇA:\n"
        "- Se URL for 'about:blank', navegue com open_url direto ao site pedido ou busque no Google (https://www.google.com/search?q=...) pelo filme/cinema/produto.\n"
        "- Feche banners de cookies ('Aceitar', 'Entendi', 'Fechar') ou modais de cidade (use cidade provável se aplicável) automaticamente.\n"
        "- Prefira 'element_id' (ex: {'element_id': 'j4'}) em click/fill/select_option; em fill inclua 'value' e 'press_enter' se for barra de busca.\n"
        "- Para cinema/assentos: entre no filme -> escolha cinema/sessão coerente -> entre na escolha de assentos -> leia atentamente o mapa visual/botões (cores, 'Livre', 'Disponível', 'Ocupado') e informe os assentos na 'final_answer' SEM finalizar compra!\n"
        "- SEGURANÇA: nunca finalize pagamentos, compras, login confidencial nem exclua dados sem aprovação. Marque status='need_confirmation' e risky=true se chegar a pagamento/checkout.\n"
        "- Se faltar uma escolha indispensável (ex.: login ou sessão muito ambígua), use status='need_user_input'.\n"
        "- Assim que você tiver a resposta completa do objetivo visível, retorne status='done', action='none' e escreva a 'final_answer' clara."
    )

    contents: List[Any] = []
    jpeg_bytes = obs.get("jpeg_bytes") or b""
    if isinstance(jpeg_bytes, (bytes, bytearray)) and len(jpeg_bytes) > 0:
        contents.append(types.Part.from_bytes(data=bytes(jpeg_bytes), mime_type="image/jpeg"))
    contents.append(prompt)

    client = _create_genai_client()
    resp, _used_model = _generate_content_with_fallback(
        client,
        contents=contents,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.1,
        ),
        preferred_model="gemini-3.5-flash-lite",
    )
    raw = _strip_json_fences(getattr(resp, "text", None) or "")
    if not raw:
        raise RuntimeError("Planejador web retornou resposta vazia.")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Resposta do planejador web não é JSON objeto.")
    return parsed


def _is_risky_browser_plan(plan: Dict[str, Any]) -> bool:
    if bool(plan.get("risky", False)):
        return True
    if str(plan.get("status") or "").strip().lower() == "need_confirmation":
        return True
    args = plan.get("args") if isinstance(plan.get("args"), dict) else {}
    combined = " ".join(
        [
            str(plan.get("thought") or ""),
            str(plan.get("action") or ""),
            str(args.get("text") or ""),
            str(args.get("value") or ""),
            str(args.get("selector") or ""),
        ]
    )
    return bool(_RISKY_BROWSER_RE.search(combined))


def _execute_browser_step_action(plan: Dict[str, Any]) -> tuple[bool, str]:
    action = str(plan.get("action") or "none").strip().lower()
    args = plan.get("args") if isinstance(plan.get("args"), dict) else {}

    if action == "none":
        return True, "Sem ação adicional."
    if action == "wait":
        try:
            secs = max(0.2, min(5.0, float(args.get("seconds", 1.2))))
        except (TypeError, ValueError):
            secs = 1.2
        if _interruptible_browser_sleep(secs):
            return False, "Interrompido durante espera."
        return True, f"Aguardou {secs:.1f}s."
    if action == "open_url":
        url = str(args.get("url") or "").strip()
        res = _WORKER.submit(lambda: _WORKER._open_url_on_worker(url))
        return True, f"Abriu {res['title']} ({res['url']})"
    if action == "click":
        eid = str(args.get("element_id") or "").strip()
        sel = str(args.get("selector") or "").strip()
        txt = str(args.get("text") or "").strip()
        res = _WORKER.submit(
            lambda: _WORKER._click_on_worker(element_id=eid, selector=sel, text=txt)
        )
        return True, f"Clicou -> {res['title']} ({res['url']})"
    if action == "fill":
        val = str(args.get("value") if args.get("value") is not None else "")
        eid = str(args.get("element_id") or "").strip()
        sel = str(args.get("selector") or "").strip()
        txt = str(args.get("text") or "").strip()
        enter = bool(args.get("press_enter", False))
        res = _WORKER.submit(
            lambda: _WORKER._fill_on_worker(
                value=val,
                element_id=eid,
                selector=sel,
                text=txt,
                press_enter=enter,
            )
        )
        return True, f"Preencheu {val!r} em {res['title']}"
    if action == "select_option":
        val = str(args.get("value") if args.get("value") is not None else "")
        eid = str(args.get("element_id") or "").strip()
        sel = str(args.get("selector") or "").strip()
        txt = str(args.get("text") or "").strip()
        res = _WORKER.submit(
            lambda: _WORKER._select_option_on_worker(
                value=val, element_id=eid, selector=sel, text=txt
            )
        )
        return True, f"Selecionou {val!r}"
    if action == "press_key":
        key = str(args.get("key") or args.get("target") or "Enter").strip()
        eid = str(args.get("element_id") or "").strip()
        sel = str(args.get("selector") or "").strip()
        txt = str(args.get("text") or "").strip()
        _WORKER.submit(
            lambda: _WORKER._press_key_on_worker(
                key=key, element_id=eid, selector=sel, text=txt
            )
        )
        return True, f"Teclou {key}"
    if action == "scroll":
        direction = str(args.get("direction") or "down").strip()
        _WORKER.submit(lambda: _WORKER._scroll_on_worker(direction))
        return True, f"Rolou ({direction})"
    if action == "back":
        res = _WORKER.submit(_WORKER._back_on_worker)
        return True, f"Voltou para {res['url']}"
    if action == "switch_tab":
        t_idx = args.get("tab_index")
        q = str(args.get("text") or args.get("url") or "").strip()
        res = _WORKER.submit(
            lambda: _WORKER._switch_tab_on_worker(
                tab_index=int(t_idx) if t_idx is not None else None, query=q
            )
        )
        return True, f"Trocou aba -> {res['title']}"

    return False, f"Ação desconhecida pelo agente web: {action!r}."


def _run_browser_task(
    goal: str,
    *,
    start_url: str = "",
    max_steps: int = 12,
) -> ToolResult:
    """Run an autonomous multi-step browser goal end-to-end with anti-CAPTCHA & safety gates."""
    clean_goal = (goal or "").strip()
    if not clean_goal:
        return ToolResult(
            tool_name="browser_control",
            content="Informe 'goal' com o objetivo completo no navegador.",
            success=False,
        )

    try:
        capped_steps = max(1, min(18, int(max_steps or 12)))
    except (TypeError, ValueError):
        capped_steps = 12

    with _BROWSER_AGENT_LOCK:
        if _BROWSER_AGENT_STATE.get("running"):
            return ToolResult(
                tool_name="browser_control",
                content="Já existe uma navegação autônoma em andamento. Pressione Esc ou cancele antes.",
                success=False,
                metadata={"status": "busy"},
            )
        _BROWSER_CANCEL_EVENT.clear()
        _BROWSER_AGENT_STATE.update(
            {
                "running": True,
                "goal": clean_goal,
                "step": 0,
                "max_steps": capped_steps,
                "status": "running",
                "last_thought": "Iniciando navegador autônomo...",
                "url": start_url,
                "started_at": time.time(),
                "updated_at": time.time(),
            }
        )

    history: List[Dict[str, Any]] = []
    facts_found: List[str] = []
    steps_executed = 0
    last_sig = ""
    repeat_sig_count = 0
    anti_loop_hint = ""
    current_url = ""

    try:
        if start_url.strip():
            open_res = _WORKER.submit(lambda: _WORKER._open_url_on_worker(start_url.strip()))
            current_url = str(open_res.get("url") or "")
            _update_browser_agent_state(url=current_url)

        for step in range(1, capped_steps + 1):
            if _is_browser_cancelled():
                _update_browser_agent_state(status="cancelled")
                _broadcast_browser_step(
                    step=step - 1,
                    max_steps=capped_steps,
                    goal=clean_goal,
                    status="cancelled",
                    thought="Navegação interrompida pelo usuário.",
                    url=current_url,
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Navegação autônoma interrompida após {steps_executed} passo(s).",
                    success=True,
                    metadata={
                        "status": "cancelled",
                        "steps_executed": steps_executed,
                        "facts_found": facts_found,
                        "history": history,
                        "url": current_url,
                    },
                )

            _update_browser_agent_state(step=step, status="running")
            obs = _WORKER.submit(_WORKER._capture_observation_on_worker)
            current_url = str(obs.get("url") or current_url)
            _update_browser_agent_state(url=current_url)

            # Strict Anti-CAPTCHA / Anti-bot Gate: NEVER solve or bypass!
            if obs.get("captcha_detected"):
                msg = (
                    "O site exibiu uma verificação humana (CAPTCHA / anti-robô). "
                    "Parei por segurança — complete a verificação na janela do navegador e me avise para continuar."
                )
                _broadcast_browser_step(
                    step=step,
                    max_steps=capped_steps,
                    goal=clean_goal,
                    status="need_user_input",
                    thought="CAPTCHA detectado — aguardando usuário.",
                    url=current_url,
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=msg,
                    success=True,
                    metadata={
                        "status": "need_user_input",
                        "reason": "captcha",
                        "steps_executed": steps_executed,
                        "facts_found": facts_found,
                        "history": history,
                        "url": current_url,
                    },
                )

            plan = _plan_browser_step(
                obs,
                clean_goal,
                history,
                facts_found,
                step,
                capped_steps,
                anti_loop_hint=anti_loop_hint,
            )
            anti_loop_hint = ""

            new_facts = plan.get("facts_found") or []
            if isinstance(new_facts, list):
                for item in new_facts:
                    txt = str(item or "").strip()
                    if txt and txt not in facts_found:
                        facts_found.append(txt)

            plan_status = str(plan.get("status") or "continue").strip().lower()
            thought = str(plan.get("thought") or "").strip() or "Executando etapa web"
            action = str(plan.get("action") or "none").strip().lower()
            _update_browser_agent_state(last_thought=thought)

            if plan_status == "done":
                answer = (
                    str(plan.get("final_answer") or "").strip()
                    or thought
                    or (" ; ".join(facts_found) if facts_found else "Tarefa web concluída.")
                )
                _broadcast_browser_step(
                    step=step,
                    max_steps=capped_steps,
                    goal=clean_goal,
                    status="done",
                    thought=thought,
                    url=current_url,
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=answer,
                    success=True,
                    metadata={
                        "status": "done",
                        "steps_executed": steps_executed,
                        "facts_found": facts_found,
                        "history": history,
                        "url": current_url,
                        "title": obs.get("title", ""),
                    },
                )

            if plan_status == "need_user_input":
                question = str(plan.get("question_for_user") or thought).strip()
                _broadcast_browser_step(
                    step=step,
                    max_steps=capped_steps,
                    goal=clean_goal,
                    status="need_user_input",
                    thought=question,
                    url=current_url,
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=question,
                    success=True,
                    metadata={
                        "status": "need_user_input",
                        "steps_executed": steps_executed,
                        "facts_found": facts_found,
                        "history": history,
                        "url": current_url,
                    },
                )

            if plan_status == "blocked":
                _broadcast_browser_step(
                    step=step,
                    max_steps=capped_steps,
                    goal=clean_goal,
                    status="blocked",
                    thought=thought,
                    url=current_url,
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Não consegui avançar no site: {thought}",
                    success=False,
                    metadata={
                        "status": "blocked",
                        "steps_executed": steps_executed,
                        "facts_found": facts_found,
                        "history": history,
                        "url": current_url,
                    },
                )

            if _is_risky_browser_plan(plan):
                _broadcast_browser_step(
                    step=step,
                    max_steps=capped_steps,
                    goal=clean_goal,
                    status="need_confirmation",
                    thought=thought,
                    url=current_url,
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=(
                        "SEGURANÇA — AÇÃO WEB PAUSADA PARA CONFIRMAÇÃO:\n"
                        f"Etapa detectada como sensível: {thought} (ação={action}). "
                        "Aguardando sua confirmação antes de prosseguir."
                    ),
                    success=True,
                    metadata={
                        "status": "need_confirmation",
                        "needs_confirmation": True,
                        "pending_action": plan,
                        "steps_executed": steps_executed,
                        "facts_found": facts_found,
                        "history": history,
                        "url": current_url,
                    },
                )

            _broadcast_browser_step(
                step=step,
                max_steps=capped_steps,
                goal=clean_goal,
                status="running",
                thought=thought,
                url=current_url,
            )

            sig = f"{current_url}|{action}|{json.dumps(plan.get('args') or {}, sort_keys=True, ensure_ascii=False)}"
            if sig == last_sig:
                repeat_sig_count += 1
            else:
                last_sig = sig
                repeat_sig_count = 0

            try:
                ok, action_msg = _execute_browser_step_action(plan)
            except Exception as step_exc:
                ok, action_msg = False, f"Erro ao executar {action}: {step_exc}"

            steps_executed += 1
            history.append(
                {
                    "step": step,
                    "action": action,
                    "args": plan.get("args") or {},
                    "thought": thought,
                    "success": ok,
                    "url": current_url,
                    "result": action_msg,
                }
            )

            if not ok:
                anti_loop_hint = (
                    f"O passo anterior ({action}) falhou com '{action_msg}'. "
                    "Escolha outro element_id, texto visível ou role a página."
                )
            elif repeat_sig_count >= 1:
                anti_loop_hint = (
                    "Você repetiu a mesma ação na mesma URL sem mudar de página. "
                    "Tente clicar em outro elemento, usar scroll ou verificar se já pode responder."
                )

            if _interruptible_browser_sleep(0.45):
                _broadcast_browser_step(
                    step=step,
                    max_steps=capped_steps,
                    goal=clean_goal,
                    status="cancelled",
                    thought="Navegação interrompida após etapa.",
                    url=current_url,
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Navegação interrompida (Esc) após {steps_executed} passo(s).",
                    success=True,
                    metadata={
                        "status": "cancelled",
                        "steps_executed": steps_executed,
                        "facts_found": facts_found,
                        "history": history,
                        "url": current_url,
                    },
                )

        _broadcast_browser_step(
            step=capped_steps,
            max_steps=capped_steps,
            goal=clean_goal,
            status="max_steps_reached",
            thought="Limite de passos atingido.",
            url=current_url,
        )
        partial = (
            " ".join(facts_found)
            if facts_found
            else (history[-1]["thought"] if history else "")
        )
        return ToolResult(
            tool_name="browser_control",
            content=(
                f"Alcancei o limite de {capped_steps} passos sem finalizar completamente. "
                f"O que observei até aqui ({current_url}): {partial}"
            ),
            success=False,
            metadata={
                "status": "max_steps_reached",
                "steps_executed": steps_executed,
                "facts_found": facts_found,
                "history": history,
                "url": current_url,
            },
        )
    except Exception as exc:
        logger.warning("Autonomous browser run_task failed: %s", exc)
        return ToolResult(
            tool_name="browser_control",
            content=f"Erro na navegação autônoma após {steps_executed} passo(s): {exc}",
            success=False,
            metadata={
                "status": "error",
                "steps_executed": steps_executed,
                "facts_found": facts_found,
                "history": history,
                "url": current_url,
            },
        )
    finally:
        _update_browser_agent_state(running=False, status="idle")


@ToolRegistry.register("browser_control")
class BrowserControlTool(BaseTool):
    """Surgical Playwright browser automation plus autonomous goal-driven multi-step Web Agent."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="browser_control",
            description=(
                "Controle cirúrgico E Agente Web Autônomo (Playwright no Edge/Chrome). "
                "PARA QUALQUER OBJETIVO DE MÚLTIPLOS PASSOS NO NAVEGADOR (ex.: abrir site, pesquisar filme, "
                "escolher sessão, ver assentos livres, comparar produto, consultar horários), "
                "CHAME action='run_task' com goal='<objetivo completo>' (e url opcional) — ele vê a página, "
                "clica, preenche, rola e conclui sozinho até trazer a resposta. "
                "Também aceita ações pontuais: 'open_url', 'inspect_page', 'click', 'fill', "
                "'select_option', 'press_key', 'list_tabs', 'switch_tab', 'close_tab', 'download_image', "
                "'scroll', 'back', 'close_browser'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "run_task",
                            "open_url",
                            "inspect_page",
                            "click",
                            "fill",
                            "select_option",
                            "press_key",
                            "list_tabs",
                            "switch_tab",
                            "close_tab",
                            "download_image",
                            "scroll",
                            "back",
                            "close_browser",
                        ],
                        "description": "Use 'run_task' para objetivos completos em sites, ou ação pontual.",
                    },
                    "goal": {
                        "type": "string",
                        "description": "Objetivo completo em linguagem natural para action='run_task'.",
                    },
                    "max_steps": {
                        "type": "integer",
                        "description": "Limite de passos no modo run_task (1 a 18, padrão 12).",
                        "default": 12,
                    },
                    "url": {
                        "type": "string",
                        "description": "URL inicial opcional (run_task, open_url) ou link de imagem (download_image).",
                    },
                    "element_id": {
                        "type": "string",
                        "description": "ID retornado por inspect_page (ex: 'j3').",
                    },
                    "selector": {
                        "type": "string",
                        "description": "Seletor CSS opcional.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Texto visível / placeholder / aria-label para clicar, preencher ou buscar imagem.",
                    },
                    "value": {
                        "type": "string",
                        "description": "Valor para preencher ('fill') ou selecionar ('select_option').",
                    },
                    "key": {
                        "type": "string",
                        "description": "Tecla para action='press_key' (ex: 'Enter', 'Escape', 'Tab').",
                    },
                    "press_enter": {
                        "type": "boolean",
                        "description": "Se true, pressiona Enter após preencher (padrão false).",
                        "default": False,
                    },
                    "tab_index": {
                        "type": "integer",
                        "description": "Índice da aba em list_tabs para switch_tab/close_tab.",
                    },
                    "direction": {
                        "type": "string",
                        "enum": ["down", "up", "top", "bottom"],
                        "description": "Direção para scroll.",
                    },
                    "filename": {
                        "type": "string",
                        "description": "Nome opcional do arquivo ao baixar imagem.",
                    },
                },
                "required": ["action"],
            },
            category="browser",
            latency_estimate=1.5,
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "inspect_page").strip().lower()
        try:
            if action == "run_task":
                goal = str(params.get("goal") or params.get("task") or "").strip()
                url = str(params.get("url") or "").strip()
                max_steps = params.get("max_steps", 12)
                return _run_browser_task(goal, start_url=url, max_steps=max_steps)

            if action == "open_url":
                url = str(params.get("url") or "").strip()
                res = _WORKER.submit(lambda: _WORKER._open_url_on_worker(url))
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Página aberta: {res['title']} ({res['url']}). Chame inspect_page para ver os botões/campos.",
                    success=True,
                    metadata=res,
                )

            if action == "inspect_page":
                data = _WORKER.submit(_WORKER._inspect_page_on_worker)
                elems = data.get("elements") or []
                imgs = data.get("images") or []
                lines = [
                    f"Página: {data.get('title') or '(sem título)'} | URL: {data.get('url')} | Abas: {data.get('tabs_count', 1)}",
                    _format_elements_for_planner(elems),
                ]
                if data.get("body_text"):
                    lines.append(f"Resumo do texto visível:\n{str(data['body_text'])[:900]}")
                if imgs:
                    lines.append(
                        f"Imagens visíveis ({len(imgs)}): "
                        + ", ".join(
                            (im.get("alt") or Path(urlparse(im["src"]).path).name or "imagem")
                            for im in imgs[:6]
                        )
                    )
                return ToolResult(
                    tool_name="browser_control",
                    content="\n".join(lines),
                    success=True,
                    metadata=data,
                )

            if action == "click":
                eid = str(params.get("element_id") or "").strip()
                sel = str(params.get("selector") or "").strip()
                txt = str(params.get("text") or "").strip()
                res = _WORKER.submit(
                    lambda: _WORKER._click_on_worker(element_id=eid, selector=sel, text=txt)
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Clique cirúrgico executado. Página atual: {res['title']} ({res['url']}).",
                    success=True,
                    metadata=res,
                )

            if action == "fill":
                value = str(params.get("value") if params.get("value") is not None else "")
                eid = str(params.get("element_id") or "").strip()
                sel = str(params.get("selector") or "").strip()
                txt = str(params.get("text") or "").strip()
                enter = bool(params.get("press_enter", False))
                res = _WORKER.submit(
                    lambda: _WORKER._fill_on_worker(
                        value=value,
                        element_id=eid,
                        selector=sel,
                        text=txt,
                        press_enter=enter,
                    )
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Campo preenchido com sucesso em {res['title']}.",
                    success=True,
                    metadata=res,
                )

            if action == "select_option":
                value = str(params.get("value") if params.get("value") is not None else "")
                eid = str(params.get("element_id") or "").strip()
                sel = str(params.get("selector") or "").strip()
                txt = str(params.get("text") or "").strip()
                res = _WORKER.submit(
                    lambda: _WORKER._select_option_on_worker(
                        value=value, element_id=eid, selector=sel, text=txt
                    )
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Opção '{res['selected']}' selecionada em {res['title']}.",
                    success=True,
                    metadata=res,
                )

            if action == "press_key":
                key = str(params.get("key") or params.get("target") or "Enter").strip()
                eid = str(params.get("element_id") or "").strip()
                sel = str(params.get("selector") or "").strip()
                txt = str(params.get("text") or "").strip()
                res = _WORKER.submit(
                    lambda: _WORKER._press_key_on_worker(
                        key=key, element_id=eid, selector=sel, text=txt
                    )
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Tecla {res['key']} pressionada no navegador.",
                    success=True,
                    metadata=res,
                )

            if action == "list_tabs":
                tabs = _WORKER.submit(_WORKER._list_tabs_on_worker)
                lines = [f"Abas abertas ({len(tabs)}):"]
                for t in tabs:
                    mark = "*" if t["active"] else " "
                    lines.append(f"{mark} [{t['index']}] {t['title']} ({t['url']})")
                return ToolResult(
                    tool_name="browser_control",
                    content="\n".join(lines),
                    success=True,
                    metadata={"tabs": tabs},
                )

            if action == "switch_tab":
                t_idx = params.get("tab_index")
                q = str(params.get("text") or params.get("url") or "").strip()
                res = _WORKER.submit(
                    lambda: _WORKER._switch_tab_on_worker(
                        tab_index=int(t_idx) if t_idx is not None else None,
                        query=q,
                    )
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Aba ativa alterada para: {res['title']} ({res['url']}).",
                    success=True,
                    metadata=res,
                )

            if action == "close_tab":
                t_idx = params.get("tab_index")
                res = _WORKER.submit(
                    lambda: _WORKER._close_tab_on_worker(
                        tab_index=int(t_idx) if t_idx is not None else None
                    )
                )
                return ToolResult(
                    tool_name="browser_control",
                    content=(
                        f"Aba fechada ({res.get('closed_title', '')}). Restam {res.get('remaining', 0)} aba(s)."
                        if res.get("closed")
                        else "Nenhuma aba para fechar."
                    ),
                    success=bool(res.get("closed")),
                    metadata=res,
                )

            if action == "download_image":
                img_url = str(params.get("url") or "").strip()
                query = str(params.get("text") or params.get("query") or "").strip()
                filename = str(params.get("filename") or "").strip()
                if not img_url:
                    found = _WORKER.submit(lambda: _WORKER._find_image_src_on_worker(query))
                    if not found or not found.get("src"):
                        return ToolResult(
                            tool_name="browser_control",
                            content="Não encontrei uma imagem HTTP válida na página atual para baixar.",
                            success=False,
                        )
                    img_url = str(found["src"])

                ssrf_err = check_ssrf(img_url)
                if ssrf_err:
                    return ToolResult(
                        tool_name="browser_control",
                        content=f"Download bloqueado por segurança: {ssrf_err}",
                        success=False,
                    )
                from openjarvis.tools.windows_control import _download_file

                saved_path = _download_file(img_url, filename=filename)
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Imagem salva diretamente em Downloads: {saved_path}",
                    success=True,
                    metadata={"path": saved_path, "url": img_url},
                )

            if action == "scroll":
                direction = str(params.get("direction") or "down").strip()
                res = _WORKER.submit(lambda: _WORKER._scroll_on_worker(direction))
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Página rolada ({direction}).",
                    success=True,
                    metadata=res,
                )

            if action == "back":
                res = _WORKER.submit(_WORKER._back_on_worker)
                return ToolResult(
                    tool_name="browser_control",
                    content=f"Voltou para: {res['title']} ({res['url']}).",
                    success=True,
                    metadata=res,
                )

            if action == "close_browser":
                _WORKER.submit(_WORKER._teardown_on_worker)
                return ToolResult(
                    tool_name="browser_control",
                    content="Sessão cirúrgica do navegador encerrada.",
                    success=True,
                    metadata={"closed": True},
                )

            return ToolResult(
                tool_name="browser_control",
                content=f"Ação inválida em browser_control: {action!r}.",
                success=False,
            )
        except Exception as exc:
            logger.warning("BrowserControlTool(%s) failed: %s", action, exc)
            return ToolResult(
                tool_name="browser_control",
                content=f"Erro em browser_control ({action}): {exc}",
                success=False,
            )


__all__ = [
    "BrowserControlTool",
    "shutdown_browser_worker",
    "cancel_browser_agent",
    "get_browser_agent_status",
    "is_browser_agent_running",
]
