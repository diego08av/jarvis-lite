"""Autonomous multi-step Screen Agent (Ver -> Agir -> Conferir) with Esc emergency stop and safety gates."""

from __future__ import annotations

import ctypes
import json
import logging
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

_AGENT_LOCK = threading.Lock()
_AGENT_CANCEL_EVENT = threading.Event()
_AGENT_STATE: Dict[str, Any] = {
    "running": False,
    "goal": "",
    "step": 0,
    "max_steps": 0,
    "status": "idle",
    "last_thought": "",
    "started_at": 0.0,
    "updated_at": 0.0,
}

_VK_ESCAPE = 0x1B
_DESTRUCTIVE_RE = re.compile(
    r"\b(apagar|excluir|deletar|pagar|comprar|finalizar\s+compra|enviar\s+e-?mail|"
    r"confirmar\s+compra|delete|formatar|format|transferir|pix|remover\s+conta)\b",
    re.IGNORECASE,
)


def _is_escape_pressed() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.user32.GetAsyncKeyState(_VK_ESCAPE) & 0x8000)
    except Exception:
        return False


def _is_cancelled() -> bool:
    return _AGENT_CANCEL_EVENT.is_set() or _is_escape_pressed()


def _interruptible_sleep(seconds: float) -> bool:
    """Sleep in 0.1s increments; return True immediately if Esc or cancel was triggered."""
    deadline = time.monotonic() + max(0.0, float(seconds))
    while time.monotonic() < deadline:
        if _is_cancelled():
            return True
        time.sleep(min(0.1, max(0.01, deadline - time.monotonic())))
    return _is_cancelled()


def cancel_screen_agent() -> Dict[str, Any]:
    """Signal the active screen agent loop to stop cleanly."""
    _AGENT_CANCEL_EVENT.set()
    with _AGENT_LOCK:
        was_running = bool(_AGENT_STATE.get("running"))
        if was_running:
            _AGENT_STATE["status"] = "cancelling"
            _AGENT_STATE["updated_at"] = time.time()
        snap = dict(_AGENT_STATE)
    _broadcast_agent_step(
        step=int(snap.get("step") or 0),
        max_steps=int(snap.get("max_steps") or 0),
        goal=str(snap.get("goal") or ""),
        status="cancelled" if was_running else "idle",
        thought="Agente interrompido pelo usuário.",
    )
    return {"ok": True, "was_running": was_running, "state": snap}


def is_screen_agent_running() -> bool:
    with _AGENT_LOCK:
        return bool(_AGENT_STATE.get("running"))


def get_screen_agent_status() -> Dict[str, Any]:
    with _AGENT_LOCK:
        return dict(_AGENT_STATE)


def _update_agent_state(**updates: Any) -> Dict[str, Any]:
    with _AGENT_LOCK:
        _AGENT_STATE.update(updates)
        _AGENT_STATE["updated_at"] = time.time()
        return dict(_AGENT_STATE)


def _broadcast_agent_step(
    *,
    step: int,
    max_steps: int,
    goal: str,
    status: str,
    thought: str,
) -> None:
    try:
        from openjarvis.server.desktop_routes import (
            broadcast_hotkey_event,
            broadcast_overlay_event,
        )

        broadcast_hotkey_event(
            {
                "event": "screen_agent_step",
                "step": step,
                "max_steps": max_steps,
                "goal": goal,
                "status": status,
                "thought": thought,
            }
        )
        if status in ("running", "continue"):
            broadcast_overlay_event({"action": "buddy_state", "state": "thinking"})
            broadcast_overlay_event(
                {
                    "action": "buddy_caption",
                    "text": f"Agente {step}/{max_steps}: {thought[:52]}",
                    "done": False,
                }
            )
        elif status in ("done", "cancelled", "need_confirmation", "blocked", "max_steps_reached"):
            broadcast_overlay_event({"action": "buddy_state", "state": "idle"})
    except Exception:
        pass


def _strip_json_fences(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def _plan_next_step(
    png_bytes: bytes,
    goal: str,
    history: List[Dict[str, Any]],
    step: int,
    max_steps: int,
) -> Dict[str, Any]:
    """Use Gemini 3.5 Flash Vision to choose the next UI action or finish cleanly."""
    from google.genai import types
    from openjarvis.tools.background_research import (
        _create_genai_client,
        _generate_content_with_fallback,
    )

    history_lines = []
    for item in history[-6:]:
        history_lines.append(
            f"- Passo {item.get('step')}: {item.get('action')} {item.get('args')} -> "
            f"ok={item.get('success')} | {str(item.get('result') or '')[:120]}"
        )
    history_text = "\n".join(history_lines) if history_lines else "(nenhum passo anterior)"

    prompt = (
        "Você é o módulo executor visual (Ver -> Agir -> Conferir) do J.A.R.V.I.S. no Windows.\n"
        f"OBJETIVO DO USUÁRIO: {goal}\n"
        f"PASSO ATUAL: {step} de {max_steps}\n"
        f"HISTÓRICO RECENTE:\n{history_text}\n\n"
        "Olhe a captura de tela atual e decida EXATAMENTE UM próximo passo em JSON puro:\n"
        "{\n"
        '  "status": "continue" | "done" | "need_confirmation" | "blocked",\n'
        '  "thought": "explicação curta em PT-BR do que você vê e vai fazer (ou concluiu)",\n'
        '  "action": "click" | "type_text" | "press_key" | "scroll" | "open_app" | "wait" | "none",\n'
        '  "args": { ... },\n'
        '  "risky": false\n'
        "}\n"
        "REGRAS DOS ARGS:\n"
        "- action='click': {'target_text': 'texto exato do botão/menu', 'label': 'descrição visual clara', 'app': 'opcional'}\n"
        "- action='type_text': {'target': 'texto a digitar', 'press_enter': true/false, 'app': 'opcional'}\n"
        "- action='press_key': {'target': 'enter|escape|tab|ctrl+l|...', 'app': 'opcional'}\n"
        "- action='scroll': {'target': 'down|up'}\n"
        "- action='open_app': {'target': 'nome do app'}\n"
        "- action='wait': {'seconds': 1.5}\n"
        "- SEGURANÇA: se o próximo passo envolver apagar arquivo, excluir, enviar e-mail, pagar, "
        "comprar ou ação irreversível, marque status='need_confirmation' e risky=true sem executar!\n"
        "- Se o objetivo já aparece claramente concluído na tela atual, retorne status='done' e action='none'."
    )

    client = _create_genai_client()
    resp, _used_model = _generate_content_with_fallback(
        client,
        contents=[
            types.Part.from_bytes(data=png_bytes, mime_type="image/png"),
            prompt,
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.1,
        ),
        preferred_model="gemini-3.5-flash",
    )
    raw_text = _strip_json_fences(getattr(resp, "text", None) or "")
    if not raw_text:
        raise RuntimeError("Planejador visual retornou resposta vazia.")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise ValueError("Resposta do planejador não é um objeto JSON.")
    return parsed


def _is_destructive_plan(plan: Dict[str, Any]) -> bool:
    if bool(plan.get("risky", False)):
        return True
    if str(plan.get("status") or "").strip().lower() == "need_confirmation":
        return True
    args = plan.get("args") if isinstance(plan.get("args"), dict) else {}
    combined = " ".join(
        [
            str(plan.get("thought") or ""),
            str(plan.get("action") or ""),
            str(args.get("target") or ""),
            str(args.get("target_text") or ""),
            str(args.get("label") or ""),
        ]
    )
    return bool(_DESTRUCTIVE_RE.search(combined))


def _execute_planned_action(
    plan: Dict[str, Any],
    *,
    monitor: Any,
    app_hint: str,
) -> tuple[bool, str]:
    action = str(plan.get("action") or "none").strip().lower()
    args = plan.get("args") if isinstance(plan.get("args"), dict) else {}

    if action == "none":
        return True, "Nenhuma ação adicional necessária."

    if action == "wait":
        try:
            secs = max(0.2, min(4.0, float(args.get("seconds", 1.2))))
        except (TypeError, ValueError):
            secs = 1.2
        aborted = _interruptible_sleep(secs)
        if aborted:
            return False, "Interrompido durante espera."
        return True, f"Aguardou {secs:.1f}s."

    if action == "click":
        from openjarvis.tools.desktop_vision import ClickScreenTool

        target_text = str(args.get("target_text") or "").strip()
        label = str(args.get("label") or target_text or "elemento alvo").strip()
        app_name = str(args.get("app") or app_hint or "").strip()
        res = ClickScreenTool().execute(
            target_text=target_text,
            label=label,
            app=app_name,
            monitor=args.get("monitor", monitor),
            risky=False,
        )
        return bool(res.success), str(res.content or "")

    from openjarvis.tools.windows_control import WindowsControlTool

    wc = WindowsControlTool()
    app_name = str(args.get("app") or app_hint or "").strip()

    if action == "type_text":
        res = wc.execute(
            action="type_text",
            target=str(args.get("target") or ""),
            app=app_name,
            press_enter=bool(args.get("press_enter", False)),
        )
        return bool(res.success), str(res.content or "")

    if action == "press_key":
        res = wc.execute(
            action="press_key",
            target=str(args.get("target") or "enter"),
            app=app_name,
        )
        return bool(res.success), str(res.content or "")

    if action == "scroll":
        res = wc.execute(
            action="scroll",
            target=str(args.get("target") or "down"),
        )
        return bool(res.success), str(res.content or "")

    if action == "open_app":
        res = wc.execute(
            action="open_app",
            target=str(args.get("target") or ""),
        )
        return bool(res.success), str(res.content or "")

    return False, f"Ação não reconhecida pelo agente: {action!r}."


@ToolRegistry.register("screen_agent")
class ScreenAgentTool(BaseTool):
    """Autonomous multi-step Ver -> Agir -> Conferir desktop agent with Esc cancel and safety halt."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="screen_agent",
            description=(
                "Executa uma sequência autônoma de múltiplos passos na tela do Windows "
                "(Ver -> Agir -> Conferir) para completar fluxos complexos em aplicativos "
                "(ex: abrir ajustes, preencher um formulário, navegar em menus). "
                "Para imediatamente se o usuário apertar Esc, clicar em parar ou se houver ação arriscada. "
                "IMPORTANTE: para websites normais, prefira browser_control quando disponível."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "goal": {
                        "type": "string",
                        "description": "Objetivo final claro na interface do computador.",
                    },
                    "max_steps": {
                        "type": "integer",
                        "description": "Limite de passos (1 a 10, padrão 6).",
                        "default": 6,
                    },
                    "monitor": {
                        "type": "string",
                        "description": "Monitor alvo opcional ('cursor', 'primary', 'secondary').",
                    },
                    "app": {
                        "type": "string",
                        "description": "Nome do aplicativo alvo opcional (ex: 'spotify', 'antigravity', 'configurações').",
                    },
                },
                "required": ["goal"],
            },
            category="desktop",
            latency_estimate=4.0,
        )

    def execute(self, **params: Any) -> ToolResult:
        goal = str(params.get("goal") or "").strip()
        if not goal:
            return ToolResult(
                tool_name="screen_agent",
                content="Informe 'goal' com o objetivo da automação de tela.",
                success=False,
            )

        with _AGENT_LOCK:
            if _AGENT_STATE.get("running"):
                return ToolResult(
                    tool_name="screen_agent",
                    content="Já existe uma automação de tela rodando. Pressione Esc ou cancele antes.",
                    success=False,
                    metadata={"status": "busy"},
                )
            _AGENT_CANCEL_EVENT.clear()
            try:
                max_steps = max(1, min(10, int(params.get("max_steps") or 6)))
            except (TypeError, ValueError):
                max_steps = 6
            _AGENT_STATE.update(
                {
                    "running": True,
                    "goal": goal,
                    "step": 0,
                    "max_steps": max_steps,
                    "status": "running",
                    "last_thought": "Iniciando observação da tela...",
                    "started_at": time.time(),
                    "updated_at": time.time(),
                }
            )

        app_hint = str(params.get("app") or "").strip()
        monitor_arg: Any = params.get("monitor") or "cursor"
        history: List[Dict[str, Any]] = []
        steps_executed = 0

        try:
            from openjarvis.tools.desktop_vision import (
                _resolve_monitor_for_app,
                capture_screen_png,
            )

            if not params.get("monitor") and app_hint:
                resolved_mon = _resolve_monitor_for_app(app_hint)
                if resolved_mon is not None:
                    target_mon, _matched_win = resolved_mon
                    monitor_arg = str(target_mon["index"])

            for step in range(1, max_steps + 1):
                if _is_cancelled():
                    _update_agent_state(status="cancelled", last_thought="Cancelado pelo usuário.")
                    _broadcast_agent_step(
                        step=step - 1,
                        max_steps=max_steps,
                        goal=goal,
                        status="cancelled",
                        thought="Automação interrompida (Esc).",
                    )
                    return ToolResult(
                        tool_name="screen_agent",
                        content=f"Agente de tela cancelado pelo usuário após {steps_executed} passo(s).",
                        success=True,
                        metadata={
                            "status": "cancelled",
                            "steps_executed": steps_executed,
                            "history": history,
                        },
                    )

                _update_agent_state(step=step, status="running")
                png_bytes, _meta = capture_screen_png(monitor=monitor_arg)
                plan = _plan_next_step(png_bytes, goal, history, step, max_steps)

                plan_status = str(plan.get("status") or "continue").strip().lower()
                thought = str(plan.get("thought") or "").strip() or "Executando próximo passo"
                action = str(plan.get("action") or "none").strip().lower()
                _update_agent_state(last_thought=thought)

                if plan_status == "done":
                    _broadcast_agent_step(
                        step=step,
                        max_steps=max_steps,
                        goal=goal,
                        status="done",
                        thought=thought,
                    )
                    return ToolResult(
                        tool_name="screen_agent",
                        content=f"Objetivo concluído na tela ({steps_executed} ação(ões)): {thought}",
                        success=True,
                        metadata={
                            "status": "done",
                            "steps_executed": steps_executed,
                            "thought": thought,
                            "history": history,
                        },
                    )

                if plan_status == "blocked":
                    _broadcast_agent_step(
                        step=step,
                        max_steps=max_steps,
                        goal=goal,
                        status="blocked",
                        thought=thought,
                    )
                    return ToolResult(
                        tool_name="screen_agent",
                        content=f"Não foi possível continuar na tela no passo {step}: {thought}",
                        success=False,
                        metadata={
                            "status": "blocked",
                            "steps_executed": steps_executed,
                            "thought": thought,
                            "history": history,
                        },
                    )

                if _is_destructive_plan(plan):
                    _broadcast_agent_step(
                        step=step,
                        max_steps=max_steps,
                        goal=goal,
                        status="need_confirmation",
                        thought=thought,
                    )
                    return ToolResult(
                        tool_name="screen_agent",
                        content=(
                            "SEGURANÇA — AGENTE PAUSADO PARA CONFIRMAÇÃO:\n"
                            f"Próxima ação detectada como sensível: {thought} (ação={action}). "
                            "Peça confirmação explícita do usuário antes de executar."
                        ),
                        success=True,
                        metadata={
                            "status": "need_confirmation",
                            "needs_confirmation": True,
                            "pending_action": plan,
                            "steps_executed": steps_executed,
                            "history": history,
                        },
                    )

                _broadcast_agent_step(
                    step=step,
                    max_steps=max_steps,
                    goal=goal,
                    status="running",
                    thought=thought,
                )

                ok, action_msg = _execute_planned_action(
                    plan, monitor=monitor_arg, app_hint=app_hint
                )
                steps_executed += 1
                history.append(
                    {
                        "step": step,
                        "action": action,
                        "args": plan.get("args") or {},
                        "thought": thought,
                        "success": ok,
                        "result": action_msg,
                    }
                )

                if _interruptible_sleep(0.5):
                    _broadcast_agent_step(
                        step=step,
                        max_steps=max_steps,
                        goal=goal,
                        status="cancelled",
                        thought="Cancelado após execução do passo.",
                    )
                    return ToolResult(
                        tool_name="screen_agent",
                        content=f"Agente cancelado (Esc) após {steps_executed} passo(s).",
                        success=True,
                        metadata={
                            "status": "cancelled",
                            "steps_executed": steps_executed,
                            "history": history,
                        },
                    )

            _broadcast_agent_step(
                step=max_steps,
                max_steps=max_steps,
                goal=goal,
                status="max_steps_reached",
                thought="Limite de passos atingido.",
            )
            last_note = history[-1]["thought"] if history else ""
            return ToolResult(
                tool_name="screen_agent",
                content=(
                    f"Atingi o limite de {max_steps} passos sem confirmar a conclusão total "
                    f"(último passo: {last_note})."
                ),
                success=False,
                metadata={
                    "status": "max_steps_reached",
                    "steps_executed": steps_executed,
                    "history": history,
                },
            )
        except Exception as exc:
            logger.warning("ScreenAgentTool failed: %s", exc)
            return ToolResult(
                tool_name="screen_agent",
                content=f"Erro no agente de tela após {steps_executed} passo(s): {exc}",
                success=False,
                metadata={"status": "error", "steps_executed": steps_executed, "history": history},
            )
        finally:
            _update_agent_state(running=False, status="idle")


__all__ = [
    "ScreenAgentTool",
    "cancel_screen_agent",
    "get_screen_agent_status",
    "is_screen_agent_running",
]
