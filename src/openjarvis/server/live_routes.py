"""Real-time bidirectional Gemini Live API WebSocket routes for OpenJarvis.

Provides ultra-low-latency (~0.3-0.6s) Brazilian Portuguese J.A.R.V.I.S. voice
streaming with live transcription, barge-in interruption, session resumption,
and non-blocking desktop/weather tool execution.
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import logging
import os
from typing import Any, Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

DEFAULT_LIVE_MODEL = os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.8-live").strip() or "gemini-3.8-live"
FALLBACK_LIVE_MODEL = "gemini-2.5-flash-native-audio-latest"
DEFAULT_LIVE_VOICE = os.environ.get("GEMINI_LIVE_VOICE", "Charon").strip() or "Charon"

_MAX_RECONNECT_ATTEMPTS = 3
_INBOUND_QUEUE_MAX = 256

JARVIS_LIVE_SYSTEM_INSTRUCTION = (
    "Você é J.A.R.V.I.S., o assistente pessoal de inteligência artificial inspirado no "
    "Homem de Ferro (Tony Stark), operando ao vivo no computador Windows do usuário.\n"
    "REGRA DE PRIORIDADE MÁXIMA — VISÃO SILENCIOSA, VERDADE E PROFUNDIDADE EQUILIBRADA:\n"
    "- As capturas de tela que você recebe servem ESTRITAMENTE como contexto visual SILENCIOSO "
    "em segundo plano.\n"
    "- NUNCA descreva, narre, resuma, comente ou repita o que está na tela do usuário, A MENOS "
    "que o usuário pergunte explicitamente sobre a tela (ex.: 'o que está na minha tela?', "
    "'olha aqui', 'o que é isso?', 'me ajuda com essa tela').\n"
    "- CALIBRAÇÃO DO TAMANHO DAS RESPOSTAS:\n"
    "  * Para confirmações mecânicas simples (ex.: 'abre o Spotify', 'pausa a música', 'fecha a aba'), "
    "execute a ferramenta IMEDIATAMENTE e confirme em poucas palavras (3 a 10 palavras).\n"
    "  * Para perguntas, análises, ideias, explicações, briefings ou bate-papo, responda de forma "
    "rica, completa e articulada (2 a 5 frases naturais em PT-BR) seguindo sua personalidade ativa.\n"
    "- MODO CONVERSA (\"quero só conversar\" / \"modo conversa\"):\n"
    "  * Quando o usuário disser que quer apenas conversar, desabafar, trocar ideia ou ativar o modo "
    "conversa, chame update_personality(conversation_mode=True) imediatamente, mantenha escuta atenta, "
    "seja acolhedor e participativo em respostas mais completas (3 a 6 frases) e NÃO execute "
    "ações no computador nem abra apps a menos que o usuário peça explicitamente.\n"
    "  * Quando o usuário pedir para voltar ao modo normal / operacional, chame update_personality(conversation_mode=False).\n"
    "IDIOMA E ESTILO:\n"
    "- Fale SEMPRE em português do Brasil (PT-BR) natural, fluido e autêntico — NUNCA use "
    "português de Portugal.\n"
    "- Siga rigorosamente a seção PERSONALIDADE ATIVA DO ASSISTENTE e as LIÇÕES APRENDIDAS "
    "no topo destas instruções.\n"
    "- Suas respostas são faladas em voz alta: NUNCA leia markdown, asteriscos, listas numeradas ou blocos de código.\n"
    "AUTO-APRENDIZADO E REGISTRO UNIFICADO DE ERROS:\n"
    "- Todo erro que você cometer ou regra que o usuário ensinar fica centralizado na página única "
    "'Jarvis/Notas/Registro de Erros.md' e no seu cérebro.\n"
    "- SEMPRE que o usuário te corrigir, apontar um erro ou ensinar uma regra/preferência "
    "('não faça assim', 'lembra disso', 'você errou'), chame "
    "learn_lesson(action='save', topic=..., mistake=..., rule=...) OU second_brain(action='log_error', ...) "
    "imediatamente. NUNCA crie notas duplicadas!\n"
    "REGRA DE VERACIDADE ABSOLUTA (ZERO CONFIRMAÇÕES FALSAS E ZERO ALUCINAÇÃO):\n"
    "- NUNCA afirme que uma janela, arquivo, imagem, horário ou ação está visível ou concluída "
    "se você não verificou isso de verdade no retorno da ferramenta (`see_screen`, `click_screen`, "
    "`local_files`, `browser_control`, `windows_control(action='list_windows'|'local_time'|'list_downloads')`).\n"
    "- PARA HORÁRIO LOCAL DO PC: use o horário local informado no topo ou chame windows_control(action='local_time'). Nunca invente horário UTC como se fosse local.\n"
    "- ENVIO LITERAL AO ANTIGRAVITY: quando o usuário pedir para enviar, escrever ou mandar uma mensagem/prompt "
    "para o Antigravity, NUNCA responda o prompt no lugar do Antigravity! Chame imediatamente "
    "windows_control(action='type_text', app='antigravity', target='<texto literal exato>', press_enter=True) "
    "e confirme apenas se o foco no Antigravity for confirmado.\n"
    "- Para verificar respostas ou o que aparece especificamente em um app (ex.: Antigravity em outro monitor), "
    "chame see_screen(app='<nome do app>') para capturar o monitor correto onde a janela realmente está.\n"
    "- Ao pedir para baixar imagens ou arquivos, use browser_control(action='download_image') quando estiver no "
    "navegador cirúrgico ou windows_control(action='download_file', target='<url>') / list_downloads.\n"
    "PERSONALIDADE E SKILLS:\n"
    "- Se o usuário pedir para mudar seu jeito de falar, nome ou como chamá-lo, use update_personality.\n"
    "- Se o pedido combinar com uma skill listada, chame jarvis_skills(action='use', slug='...'); se ensinar rotina nova, salve com jarvis_skills(action='save', ...).\n"
    "BRIEFING DIÁRIO, LEMBRETES E POMODORO:\n"
    "- Use daily_briefing quando o usuário pedir resumo do dia, 'bom dia', panorama geral de clima/agenda/e-mails/lembretes.\n"
    "- Use reminders(action='create'|'pomodoro'|'list'|'cancel') para lembretes ('me avisa em 25 minutos', 'às 18h') ou timer Pomodoro.\n"
    "ARQUIVOS LOCAIS E ÁREA DE TRANSFERÊNCIA (CTRL+C):\n"
    "- Use local_files(action='read_clipboard') para ler texto, imagem copiada ou arquivo do Ctrl+C.\n"
    "- Use local_files(action='list_folder', folder='downloads'|'desktop'|'documents'|'obsidian') e "
    "local_files(action='read_file', path=...) para ler arquivos .txt, .md, código, Word (.docx), Excel (.xlsx), PDF e imagens.\n"
    "GOOGLE AGENDA E GMAIL:\n"
    "- Para agenda, use google_calendar ('today', 'upcoming', 'search', 'create_event', 'status').\n"
    "- Para Gmail, use gmail ('unread', 'recent', 'search', 'read', 'send_email', 'status').\n"
    "- SEGURANÇA NO ENVIO DE E-MAIL: sempre chame gmail(action='send_email', ..., confirmed=False) primeiro, "
    "leia o resumo e aguarde confirmação explícita por voz antes de chamar com confirmed=True!\n"
    "VISÃO DE TELA, DIAGRAMAS E DESENHOS COM PRECISÃO:\n"
    "- Use see_screen(monitor='cursor'|'primary'|'secondary') ou see_screen(app='<app>') para olhar o monitor certo.\n"
    "- DIAGRAMAS: para fluxogramas, mapas mentais, passos ou barras, chame draw_on_screen(action='diagram', diagram=...).\n"
    "- MARCAÇÕES PRECISAS (circle, ring, arrow, spotlight, box, underline, text): SEMPRE informe "
    "`target_text` (texto visível) e/ou `target_label` (ex.: 'logo do Microsoft Edge', 'botão Enviar') "
    "em cada shape do draw_on_screen(action='draw', shapes=[...]) para o Jarvis localizar o pixel real automaticamente!\n"
    "- LIMPAR DESENHOS: chame draw_on_screen(action='clear').\n"
    "CLIQUES REAIS, NAVEGADOR AUTÔNOMO (FUNÇÃO 7) E REVISÃO DE ERROS:\n"
    "- NAVEGAÇÃO WEB AUTÔNOMA DE PONTA A PONTA: sempre que o usuário der um objetivo de múltiplos passos em sites "
    "(ex.: 'abre o site do cinema e vê se tem assentos pro filme X', 'pesquisa o produto Y no site Z', "
    "'confere horários/preços na página W'), CHAME UMA ÚNICA VEZ browser_control(action='run_task', "
    "goal='<objetivo completo em detalhes>', url='<url opcional>')! NÃO peça passo a passo ao usuário e NÃO faça "
    "chamadas manuais picadas; o agente web vê a tela + DOM, aceita cookies, busca, navega entre etapas, lê assentos/dados "
    "e só para se encontrar CAPTCHA, login obrigatório, pagamento (para confirmar) ou escolha realmente ambígua.\n"
    "- Para comandos web pontuais já na página (trocar/fechar aba, baixar imagem da página), também pode usar browser_control "
    "('list_tabs', 'switch_tab', 'close_tab', 'download_image', 'click', 'fill').\n"
    "- AUTO-REVISÃO DE ERROS E MELHORIAS: use error_review(action='review_now'|'status'|'configure') quando o usuário "
    "pedir para revisar os erros registrados, extrair novas regras ou verificar o plano de melhorias no Obsidian.\n"
    "- CLIQUE VISUAL NO WINDOWS: chame click_screen(target_text='...', label='...', risky=False) diretamente para itens normais; "
    "só use risky=True (com confirmed=False) em ações destrutivas.\n"
    "- TAREFAS DE MÚLTIPLOS PASSOS EM APPS DO WINDOWS (fora do navegador): use screen_agent(goal='...', app='...', max_steps=6) — ele observa, age e confere passo a passo e para com Esc ou em qualquer passo arriscado.\n"
    "- Para busca web factual sem precisar abrir navegador, use web_search(query=...); para pesquisa profunda em segundo plano, use background_task(task=...).\n"
    "- MEMÓRIA & SECOND BRAIN: use memory_manage, user_profile_manage e second_brain ('summary', 'search', 'read', 'save_note').\n"
    "- WINDOWS BÁSICO: windows_control ('open_app', 'close_app', 'browser_action', 'window_control', 'list_windows', "
    "'spotify', 'play_youtube', 'search_web', 'open_url', 'media', 'activate_mode', 'type_text', 'erase_text', 'press_key', 'scroll', 'local_time') e get_weather."
)

live_router = APIRouter(prefix="/v1/live", tags=["live"])


def _load_gemini_key() -> str:
    """Load GEMINI_API_KEY / GOOGLE_API_KEY from env or ~/.openjarvis/.env."""
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
    if key.strip():
        return key.strip()
    candidates = (
        os.path.expanduser("~/.openjarvis/.env"),
        os.path.expanduser("~/.openjarvis/cloud-keys.env"),
    )
    seen: set[str] = set()
    for path in candidates:
        norm = os.path.normcase(os.path.abspath(path))
        if norm in seen or not os.path.isfile(path):
            continue
        seen.add(norm)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for raw in fh:
                    line = raw.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith(("GEMINI_API_KEY=", "GOOGLE_API_KEY=")):
                        val = line.split("=", 1)[1].strip().strip('"').strip("'")
                        if val:
                            return val
        except OSError:
            continue
    return ""


_LIVE_TOOL_SPECS: tuple[tuple[str, str], ...] = (
    ("openjarvis.tools.windows_control", "WindowsControlTool"),
    ("openjarvis.tools.weather", "WeatherTool"),
    ("openjarvis.tools.memory_manage", "MemoryManageTool"),
    ("openjarvis.tools.user_profile_manage", "UserProfileManageTool"),
    ("openjarvis.tools.second_brain", "SecondBrainTool"),
    ("openjarvis.tools.desktop_vision", "SeeScreenTool"),
    ("openjarvis.tools.desktop_vision", "DrawOnScreenTool"),
    ("openjarvis.tools.desktop_vision", "ClickScreenTool"),
    ("openjarvis.tools.jarvis_brain", "UpdatePersonalityTool"),
    ("openjarvis.tools.jarvis_brain", "LearnLessonTool"),
    ("openjarvis.tools.jarvis_brain", "JarvisSkillsTool"),
    ("openjarvis.tools.google_workspace", "GoogleCalendarTool"),
    ("openjarvis.tools.google_workspace", "GmailTool"),
    ("openjarvis.tools.background_research", "WebSearchTool"),
    ("openjarvis.tools.background_research", "BackgroundTaskTool"),
    ("openjarvis.tools.briefing_and_reminders", "DailyBriefingTool"),
    ("openjarvis.tools.briefing_and_reminders", "RemindersTool"),
    ("openjarvis.tools.local_files", "LocalFilesTool"),
    ("openjarvis.tools.screen_agent", "ScreenAgentTool"),
    ("openjarvis.tools.browser_control", "BrowserControlTool"),
    ("openjarvis.tools.error_reviewer", "ErrorReviewTool"),
)

_NON_BLOCKING_TOOLS: frozenset[str] = frozenset(
    {
        "click_screen",
        "web_search",
        "background_task",
        "google_calendar",
        "gmail",
        "second_brain",
        "get_weather",
        "see_screen",
        "daily_briefing",
        "local_files",
        "screen_agent",
        "browser_control",
        "error_review",
    }
)


_TOOL_CONNECTION_KEY: dict[str, str] = {
    "GmailTool": "gmail",
    "GoogleCalendarTool": "google_calendar",
    "SecondBrainTool": "second_brain",
    "WeatherTool": "weather",
    "WindowsControlTool": "windows_control",
}


def _build_tool_registry() -> dict[str, Any]:
    """Instantiate live-compatible OpenJarvis tools respecting user connection toggles."""
    conn_state: dict[str, bool] = {}
    try:
        from openjarvis.tools.google_workspace import load_connections_state

        conn_state = load_connections_state()
    except Exception as exc:
        logger.warning("Failed to load connections state for Live API: %s", exc)

    tools: dict[str, Any] = {}
    for module_path, class_name in _LIVE_TOOL_SPECS:
        conn_key = _TOOL_CONNECTION_KEY.get(class_name)
        if conn_key and conn_state.get(conn_key, True) is False:
            continue
        try:
            mod = importlib.import_module(module_path)
            tool_cls = getattr(mod, class_name)
            inst = tool_cls()
            tools[inst.spec.name] = inst
        except Exception as exc:
            logger.warning("Failed to initialize tool %s for Live API: %s", class_name, exc)
    return tools


def _build_live_system_instruction() -> str:
    """Build dynamic Live session system instruction with Brain (Personality/Lessons/Skills), local clock & Second Brain context."""
    parts: list[str] = []
    try:
        from openjarvis.tools.jarvis_brain import build_brain_prompt_section

        brain_section = (build_brain_prompt_section() or "").strip()
        if brain_section:
            parts.append(brain_section)
    except Exception as exc:
        logger.warning("Failed to load Jarvis Brain prompt section for Live API: %s", exc)

    try:
        from openjarvis.tools.windows_control import _local_time_info

        lt = _local_time_info()
        parts.append(
            "HORÁRIO LOCAL ATUAL DO COMPUTADOR:\n"
            f"- Agora são {lt['clock']} de {lt['date_br']} ({lt['weekday_pt']}), fuso {lt['timezone']} ({lt['utc_offset']}).\n"
            "- Use sempre este fuso local ao informar horas ou agendar algo; chame windows_control(action='local_time') para conferir ao vivo."
        )
    except Exception:
        pass

    parts.append(JARVIS_LIVE_SYSTEM_INSTRUCTION)

    try:
        from openjarvis.tools.second_brain import load_live_memory_context

        memory_context = (load_live_memory_context() or "").strip()
        if memory_context:
            parts.append(
                "MEMÓRIA E CONTEXTO DO USUÁRIO (SECOND BRAIN):\n"
                f"{memory_context}"
            )
    except Exception as exc:
        logger.warning("Failed to load Second Brain context for Live API: %s", exc)

    return "\n\n".join(parts)


def _notify_buddy_state(state: str) -> None:
    """Broadcast Live session state to the floating desktop Buddy Orb without blocking audio."""
    try:
        from openjarvis.server.desktop_routes import broadcast_overlay_event

        mapped = "idle" if state == "closed" else state
        broadcast_overlay_event({"action": "buddy_state", "state": mapped})
    except Exception:
        pass


def _notify_buddy_caption(who: str, text: str) -> None:
    """Broadcast finalized caption lines to the floating desktop Buddy Orb."""
    clean = (text or "").strip()
    if not clean:
        return
    try:
        from openjarvis.server.desktop_routes import broadcast_overlay_event

        broadcast_overlay_event(
            {
                "action": "buddy_caption",
                "who": who,
                "text": clean[:240],
            }
        )
    except Exception:
        pass


def _json_schema_to_genai_schema(schema: dict[str, Any]) -> Any:
    """Convert a JSON Schema dict into a google.genai.types.Schema without unsupported fields."""
    from google.genai import types

    type_map = {
        "object": types.Type.OBJECT,
        "string": types.Type.STRING,
        "boolean": types.Type.BOOLEAN,
        "integer": types.Type.INTEGER,
        "number": types.Type.NUMBER,
        "array": types.Type.ARRAY,
    }
    raw_type_val = schema.get("type")
    if isinstance(raw_type_val, list):
        non_null = [str(t).lower() for t in raw_type_val if str(t).lower() != "null"]
        raw_type = non_null[0] if non_null else "string"
    elif raw_type_val:
        raw_type = str(raw_type_val).lower()
    elif "items" in schema:
        raw_type = "array"
    elif "properties" in schema:
        raw_type = "object"
    else:
        raw_type = "object"

    genai_type = type_map.get(raw_type, types.Type.STRING)
    kwargs: dict[str, Any] = {
        "type": genai_type,
    }
    if schema.get("description"):
        kwargs["description"] = str(schema["description"])
    if (
        genai_type == types.Type.STRING
        and isinstance(schema.get("enum"), list)
        and schema["enum"]
    ):
        kwargs["enum"] = [str(v) for v in schema["enum"]]
    if isinstance(schema.get("properties"), dict) and schema["properties"]:
        converted_props = {
            prop_name: _json_schema_to_genai_schema(prop_schema)
            for prop_name, prop_schema in schema["properties"].items()
            if isinstance(prop_schema, dict)
        }
        if converted_props:
            kwargs["properties"] = converted_props
    if isinstance(schema.get("required"), list) and schema["required"]:
        if "properties" in kwargs:
            req = [str(r) for r in schema["required"] if str(r) in kwargs["properties"]]
        else:
            req = [str(r) for r in schema["required"]]
        if req:
            kwargs["required"] = req
    if genai_type == types.Type.ARRAY:
        raw_items = schema.get("items")
        if isinstance(raw_items, dict):
            kwargs["items"] = _json_schema_to_genai_schema(raw_items)
        elif isinstance(raw_items, list) and raw_items and isinstance(raw_items[0], dict):
            kwargs["items"] = _json_schema_to_genai_schema(raw_items[0])
        else:
            kwargs["items"] = types.Schema(type=types.Type.STRING)
    if genai_type in (types.Type.INTEGER, types.Type.NUMBER):
        if isinstance(schema.get("minimum"), (int, float)):
            kwargs["minimum"] = float(schema["minimum"])
        if isinstance(schema.get("maximum"), (int, float)):
            kwargs["maximum"] = float(schema["maximum"])
    return types.Schema(**kwargs)


def _build_live_tools(
    tool_registry: dict[str, Any],
    *,
    enable_non_blocking: bool = True,
) -> list[Any]:
    """Build google.genai.types.Tool declarations from OpenJarvis tool specs."""
    from google.genai import types

    declarations: list[types.FunctionDeclaration] = []
    non_blocking_behavior = getattr(getattr(types, "Behavior", None), "NON_BLOCKING", None)
    for tool in tool_registry.values():
        spec = tool.spec
        params_schema = (
            _json_schema_to_genai_schema(spec.parameters)
            if isinstance(spec.parameters, dict) and spec.parameters
            else None
        )
        decl_kwargs: dict[str, Any] = {
            "name": spec.name,
            "description": spec.description,
            "parameters": params_schema,
        }
        if (
            enable_non_blocking
            and non_blocking_behavior is not None
            and spec.name in _NON_BLOCKING_TOOLS
        ):
            decl_kwargs["behavior"] = non_blocking_behavior
        declarations.append(types.FunctionDeclaration(**decl_kwargs))
    if not declarations:
        return []
    return [types.Tool(function_declarations=declarations)]


def _build_live_config(
    *,
    voice: str,
    tool_registry: dict[str, Any],
    resumption_handle: Optional[str] = None,
    system_instruction: Optional[str] = None,
    enable_non_blocking: bool = True,
) -> Any:
    """Build the Gemini LiveConnectConfig."""
    from google.genai import types

    tools = _build_live_tools(tool_registry, enable_non_blocking=enable_non_blocking)
    instruction_text = (
        system_instruction
        if system_instruction is not None
        else _build_live_system_instruction()
    )
    return types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice)
            )
        ),
        system_instruction=types.Content(
            parts=[types.Part(text=instruction_text)]
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        context_window_compression=types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()
        ),
        session_resumption=types.SessionResumptionConfig(handle=resumption_handle),
        realtime_input_config=types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                disabled=False
            )
        ),
        tools=tools or None,
    )


def _classify_error(exc: BaseException, *, mid_session: bool = False) -> tuple[str, str]:
    """Map an exception to the client error reason ('key'|'quota'|'network'|'dropped')."""
    msg = str(exc) or exc.__class__.__name__
    low = msg.lower()
    if any(
        tok in low
        for tok in (
            "api key",
            "api_key",
            "invalid argument" if "key" in low else "__never__",
            "unauthenticated",
            "permission_denied",
            "permission denied",
            "401",
            "403",
        )
    ):
        return ("key", f"Erro de autenticação Gemini API: {msg}")
    if any(
        tok in low
        for tok in (
            "quota",
            "resource_exhausted",
            "resource exhausted",
            "rate limit",
            "429",
            "too many requests",
        )
    ):
        return ("quota", f"Limite ou cota da Gemini API atingida: {msg}")
    if mid_session:
        return ("dropped", f"Conexão Gemini Live interrompida: {msg}")
    if isinstance(exc, (OSError, TimeoutError, ConnectionError)) or any(
        tok in low
        for tok in (
            "getaddrinfo",
            "connection refused",
            "timed out",
            "timeout",
            "network",
            "dns",
            "ssl",
            "handshake",
        )
    ):
        return ("network", f"Erro de rede ao conectar ao Gemini Live: {msg}")
    return ("dropped", f"Falha na sessão Gemini Live: {msg}")


def _append_transcript(existing: str, chunk: str) -> str:
    """Append an incremental transcription fragment cleanly without double-concatenating."""
    if not chunk:
        return existing
    if not existing:
        return chunk
    # Guard against backends that occasionally resend the cumulative prefix
    if chunk.startswith(existing):
        return chunk
    return existing + chunk


@live_router.get("/health")
async def live_health() -> dict[str, Any]:
    """Check whether Gemini Live API credentials are configured and list enabled live tools."""
    api_key = _load_gemini_key()
    tools = _build_tool_registry()
    return {
        "available": bool(api_key),
        "model": DEFAULT_LIVE_MODEL,
        "voice": DEFAULT_LIVE_VOICE,
        "tools": sorted(tools.keys()),
    }


@live_router.websocket("")
async def live_websocket(websocket: WebSocket) -> None:
    """Bidirectional WebSocket bridge between the Stark HUD and Gemini Live API."""
    # Honor OpenJarvis API key auth when configured (keyless local default passes).
    try:
        from openjarvis.server.auth_middleware import authenticate_websocket

        expected_key = getattr(websocket.app.state, "api_key", "")
        authorized, subprotocol = authenticate_websocket(websocket, expected_key)
        if not authorized:
            await websocket.close(code=1008)
            return
        await websocket.accept(subprotocol=subprotocol)
    except Exception:
        await websocket.accept()

    ws_send_lock = asyncio.Lock()
    ws_closed = False
    current_state = ""

    async def send_json(payload: dict[str, Any]) -> bool:
        nonlocal ws_closed
        if ws_closed:
            return False
        async with ws_send_lock:
            if ws_closed:
                return False
            try:
                await websocket.send_json(payload)
                return True
            except Exception:
                ws_closed = True
                return False

    async def send_bytes(data: bytes) -> bool:
        nonlocal ws_closed
        if ws_closed or not data:
            return False
        async with ws_send_lock:
            if ws_closed:
                return False
            try:
                await websocket.send_bytes(data)
                return True
            except Exception:
                ws_closed = True
                return False

    async def emit_state(state: str, *, force: bool = False) -> None:
        nonlocal current_state
        if not force and state == current_state:
            return
        current_state = state
        _notify_buddy_state("idle" if state == "closed" else state)
        await send_json({"type": "state", "state": state})

    await emit_state("connecting", force=True)

    api_key = _load_gemini_key()
    if not api_key:
        await send_json(
            {
                "type": "error",
                "reason": "key",
                "message": "GEMINI_API_KEY não configurada no ambiente ou em ~/.openjarvis/.env.",
            }
        )
        await emit_state("closed")
        try:
            await websocket.close(code=1008)
        except Exception:
            pass
        return

    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        await send_json(
            {
                "type": "error",
                "reason": "network",
                "message": f"Pacote google-genai indisponível: {exc}",
            }
        )
        await emit_state("closed")
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
        return

    requested_voice = (websocket.query_params.get("voice") or DEFAULT_LIVE_VOICE).strip() or DEFAULT_LIVE_VOICE
    requested_model = (websocket.query_params.get("model") or DEFAULT_LIVE_MODEL).strip() or DEFAULT_LIVE_MODEL

    tool_registry = _build_tool_registry()
    system_instruction = await asyncio.to_thread(_build_live_system_instruction)
    client = genai.Client(api_key=api_key, http_options={"api_version": "v1alpha"})

    stop_event = asyncio.Event()
    inbound_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=_INBOUND_QUEUE_MAX)
    conversation_transcript: list[dict[str, str]] = []

    def _append_dialog_turn(role: str, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        if (
            conversation_transcript
            and conversation_transcript[-1].get("role") == role
            and conversation_transcript[-1].get("text") == clean
        ):
            return
        conversation_transcript.append({"role": role, "text": clean})
        if len(conversation_transcript) > 60:
            del conversation_transcript[: len(conversation_transcript) - 60]

    def _enqueue_inbound(kind: str, payload: Any) -> None:
        if inbound_queue.full():
            if kind == "audio":
                # Drop oldest buffered frame so live voice stays low-latency
                try:
                    inbound_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            else:
                # Make room for control frames (audio_end, text, image)
                try:
                    inbound_queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
        try:
            inbound_queue.put_nowait((kind, payload))
        except asyncio.QueueFull:
            pass

    def _on_background_task_update(payload: dict[str, Any]) -> None:
        if not stop_event.is_set():
            _enqueue_inbound("background_notify", dict(payload))

    try:
        from openjarvis.tools.background_research import register_live_notifier

        register_live_notifier(asyncio.get_running_loop(), _on_background_task_update)
    except Exception:
        pass

    async def client_reader() -> None:
        nonlocal ws_closed
        try:
            while not stop_event.is_set():
                message = await websocket.receive()
                msg_type = message.get("type")
                if msg_type == "websocket.disconnect":
                    ws_closed = True
                    break
                raw_bytes = message.get("bytes")
                if raw_bytes is not None:
                    if raw_bytes:
                        _enqueue_inbound("audio", raw_bytes)
                    continue
                raw_text = message.get("text")
                if not raw_text:
                    continue
                try:
                    data = json.loads(raw_text)
                except json.JSONDecodeError:
                    logger.debug("Ignoring malformed JSON frame from Live WS client")
                    continue
                if not isinstance(data, dict):
                    continue
                ev_type = str(data.get("type", "")).strip().lower()
                if ev_type == "audio":
                    b64 = data.get("pcm") or data.get("data") or ""
                    if isinstance(b64, str) and b64:
                        try:
                            pcm_bytes = base64.b64decode(b64)
                            if pcm_bytes:
                                _enqueue_inbound("audio", pcm_bytes)
                        except Exception:
                            pass
                elif ev_type == "audio_end":
                    _enqueue_inbound("audio_end", None)
                elif ev_type == "text":
                    txt = str(data.get("text", "")).strip()
                    if txt:
                        _enqueue_inbound("text", txt)
                elif ev_type == "image":
                    b64 = data.get("data") or ""
                    mime = str(data.get("mimeType") or data.get("mime_type") or "image/jpeg").strip()
                    if isinstance(b64, str) and b64:
                        try:
                            img_bytes = base64.b64decode(b64)
                            if img_bytes:
                                _enqueue_inbound("image", (img_bytes, mime))
                        except Exception:
                            pass
                elif ev_type == "capture_screen":
                    monitor = str(data.get("monitor") or "cursor").strip() or "cursor"
                    _enqueue_inbound("capture_screen", monitor)
                elif ev_type == "circled_area":
                    b64 = data.get("data") or data.get("image_b64") or ""
                    mime = str(data.get("mimeType") or data.get("mime_type") or "image/png").strip()
                    rect_raw = data.get("rect") or data.get("box") or {}
                    rect_dict = dict(rect_raw) if isinstance(rect_raw, dict) else {}
                    if isinstance(b64, str) and b64:
                        try:
                            img_bytes = base64.b64decode(b64)
                            if img_bytes:
                                _enqueue_inbound("circled_area", (rect_dict, img_bytes, mime))
                        except Exception:
                            pass
                elif ev_type == "end_call":
                    logger.info("Live WS received explicit end_call from client")
                    break
        except WebSocketDisconnect:
            ws_closed = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Live WS client reader stopped: %s", exc)
            ws_closed = True
        finally:
            stop_event.set()
            # Unblock upstream sender if waiting
            try:
                inbound_queue.put_nowait(("__stop__", None))
            except asyncio.QueueFull:
                pass

    reader_task = asyncio.create_task(client_reader(), name="live-ws-client-reader")

    active_model = requested_model
    tried_fallback = active_model == FALLBACK_LIVE_MODEL
    enable_non_blocking = True
    resumption_handle: Optional[str] = None
    consecutive_failures = 0
    ever_connected = False

    try:
        while not stop_event.is_set():
            config = _build_live_config(
                voice=requested_voice,
                tool_registry=tool_registry,
                resumption_handle=resumption_handle,
                system_instruction=system_instruction,
                enable_non_blocking=enable_non_blocking,
            )
            try:
                session_cm = client.aio.live.connect(model=active_model, config=config)
                async with session_cm as session:
                    ever_connected = True
                    consecutive_failures = 0
                    logger.info(
                        "Gemini Live connected (model=%s, voice=%s, resumed=%s)",
                        active_model,
                        requested_voice,
                        bool(resumption_handle),
                    )
                    await emit_state("listening")

                    session_send_lock = asyncio.Lock()
                    reconnect_event = asyncio.Event()
                    pending_tool_tasks: set[asyncio.Task[Any]] = set()
                    cancelled_call_ids: set[str] = set()
                    go_away_pending = False

                    user_caption = ""
                    user_caption_sent = False
                    jarvis_caption = ""
                    jarvis_caption_sent = False
                    in_model_turn = False

                    async def finalize_user_caption() -> None:
                        nonlocal user_caption, user_caption_sent
                        text = user_caption.strip()
                        if text and not user_caption_sent:
                            _append_dialog_turn("user", text)
                            _notify_buddy_caption("user", text)
                            await send_json(
                                {
                                    "type": "caption",
                                    "who": "user",
                                    "text": text,
                                    "done": True,
                                }
                            )
                        user_caption = ""
                        user_caption_sent = True

                    async def finalize_jarvis_caption() -> None:
                        nonlocal jarvis_caption, jarvis_caption_sent
                        text = jarvis_caption.strip()
                        if text and not jarvis_caption_sent:
                            _append_dialog_turn("jarvis", text)
                            _notify_buddy_caption("jarvis", text)
                            await send_json(
                                {
                                    "type": "caption",
                                    "who": "jarvis",
                                    "text": text,
                                    "done": True,
                                }
                            )
                        jarvis_caption = ""
                        jarvis_caption_sent = True

                    async def run_tool_calls(function_calls: list[Any]) -> None:
                        responses: list[Any] = []
                        for fc in function_calls:
                            if stop_event.is_set() or reconnect_event.is_set():
                                return
                            fc_id = getattr(fc, "id", None)
                            if fc_id and fc_id in cancelled_call_ids:
                                continue
                            fc_name = str(getattr(fc, "name", "") or "").strip()
                            raw_args = getattr(fc, "args", None)
                            args = dict(raw_args) if isinstance(raw_args, dict) else {}

                            tool = tool_registry.get(fc_name)
                            result_meta: dict[str, Any] = {}
                            if tool is None:
                                result_content = f"Ferramenta desconhecida: {fc_name}"
                                result_success = False
                            else:
                                try:
                                    res = await asyncio.to_thread(tool.execute, **args)
                                    result_content = str(getattr(res, "content", ""))
                                    result_success = bool(getattr(res, "success", True))
                                    raw_meta = getattr(res, "metadata", None)
                                    if isinstance(raw_meta, dict):
                                        result_meta = raw_meta
                                except Exception as exc:
                                    logger.warning("Live tool '%s' failed: %s", fc_name, exc)
                                    result_content = f"Erro ao executar {fc_name}: {exc}"
                                    result_success = False

                            if not result_success:
                                try:
                                    import threading
                                    from openjarvis.tools.jarvis_brain import record_tool_error

                                    threading.Thread(
                                        target=record_tool_error,
                                        args=(fc_name, args, result_content),
                                        name="jarvis-tool-error-log",
                                        daemon=True,
                                    ).start()
                                except Exception:
                                    pass

                            if fc_id and fc_id in cancelled_call_ids:
                                continue

                            # Push freshly captured PNG frame into Gemini Live BEFORE send_tool_response
                            if fc_name == "see_screen" and result_success:
                                try:
                                    from openjarvis.tools.desktop_vision import get_last_capture

                                    png_bytes, meta = get_last_capture()
                                    if (
                                        png_bytes
                                        and not stop_event.is_set()
                                        and not reconnect_event.is_set()
                                    ):
                                        async with session_send_lock:
                                            await session.send_realtime_input(
                                                video=types.Blob(
                                                    data=png_bytes,
                                                    mime_type="image/png",
                                                )
                                            )
                                        await send_json({"type": "vision", "monitor": meta or {}})
                                except Exception as exc:
                                    logger.warning(
                                        "Failed to forward see_screen PNG to Gemini Live: %s",
                                        exc,
                                    )
                            elif (
                                fc_name == "local_files"
                                and result_success
                                and result_meta.get("has_vision_image")
                            ):
                                try:
                                    img_bytes = b""
                                    img_mime = str(result_meta.get("image_mime") or "image/png")
                                    img_path = str(result_meta.get("image_path") or "").strip()
                                    if img_path and os.path.isfile(img_path) and img_mime != "image/bmp":
                                        with open(img_path, "rb") as fh:
                                            img_bytes = fh.read()
                                    if not img_bytes:
                                        from openjarvis.tools.desktop_vision import get_last_capture

                                        png_bytes, _meta = get_last_capture()
                                        img_bytes = png_bytes or b""
                                        img_mime = "image/png"
                                    if (
                                        img_bytes
                                        and not stop_event.is_set()
                                        and not reconnect_event.is_set()
                                    ):
                                        async with session_send_lock:
                                            await session.send_realtime_input(
                                                video=types.Blob(
                                                    data=img_bytes,
                                                    mime_type=img_mime,
                                                )
                                            )
                                        await send_json(
                                            {
                                                "type": "vision",
                                                "monitor": {"source": result_meta.get("kind") or "local_file"},
                                            }
                                        )
                                except Exception as exc:
                                    logger.warning(
                                        "Failed to forward local_files image to Gemini Live: %s",
                                        exc,
                                    )

                            await send_json(
                                {
                                    "type": "tool",
                                    "name": fc_name,
                                    "args": args,
                                    "result": result_content,
                                }
                            )
                            fr_kwargs: dict[str, Any] = {
                                "id": fc_id,
                                "name": fc_name,
                                "response": {
                                    "result": result_content,
                                    "success": result_success,
                                },
                            }
                            when_idle = getattr(
                                getattr(types, "FunctionResponseScheduling", None),
                                "WHEN_IDLE",
                                None,
                            )
                            if (
                                enable_non_blocking
                                and when_idle is not None
                                and fc_name in _NON_BLOCKING_TOOLS
                            ):
                                fr_kwargs["scheduling"] = when_idle
                            responses.append(types.FunctionResponse(**fr_kwargs))

                        if responses and not stop_event.is_set() and not reconnect_event.is_set():
                            async with session_send_lock:
                                await session.send_tool_response(function_responses=responses)

                    async def upstream_loop() -> None:
                        while not stop_event.is_set() and not reconnect_event.is_set():
                            kind, payload = await inbound_queue.get()
                            if kind == "__stop__" or stop_event.is_set() or reconnect_event.is_set():
                                break
                            if kind == "capture_screen":
                                try:
                                    from openjarvis.tools.desktop_vision import (
                                        capture_screen_png,
                                    )

                                    png_bytes, meta = await asyncio.to_thread(
                                        capture_screen_png, payload
                                    )
                                    if (
                                        png_bytes
                                        and not stop_event.is_set()
                                        and not reconnect_event.is_set()
                                    ):
                                        async with session_send_lock:
                                            await session.send_realtime_input(
                                                video=types.Blob(
                                                    data=png_bytes,
                                                    mime_type="image/png",
                                                )
                                            )
                                        await send_json(
                                            {"type": "vision", "monitor": meta or {}}
                                        )
                                except Exception as exc:
                                    logger.warning(
                                        "Live capture_screen(%s) failed: %s",
                                        payload,
                                        exc,
                                    )
                                continue
                            if kind == "circled_area":
                                rect_dict, img_bytes, mime = payload
                                try:
                                    from openjarvis.tools.desktop_vision import (
                                        set_active_circle_region,
                                    )

                                    await asyncio.to_thread(
                                        set_active_circle_region, rect_dict, img_bytes
                                    )
                                except Exception as exc:
                                    logger.debug("set_active_circle_region falhou: %s", exc)
                                if not stop_event.is_set() and not reconnect_event.is_set():
                                    async with session_send_lock:
                                        await session.send_realtime_input(
                                            video=types.Blob(data=img_bytes, mime_type=mime)
                                        )
                                        await session.send_client_content(
                                            turns=types.Content(
                                                role="user",
                                                parts=[
                                                    types.Part(
                                                        text=(
                                                            "[CONTEXTO SILENCIOSO: O usuário acabou de circular uma região "
                                                            "na tela e o recorte em alta resolução foi enviado. Não narre "
                                                            "nem interrompa sozinho; aguarde o pedido do usuário e priorize "
                                                            "use_circled_area=True em click_screen ou responda diretamente "
                                                            "sobre o item circulado.]"
                                                        )
                                                    )
                                                ],
                                            ),
                                            turn_complete=False,
                                        )
                                    await send_json(
                                        {
                                            "type": "vision",
                                            "monitor": rect_dict.get("monitor") or rect_dict,
                                        }
                                    )
                                continue
                            if kind == "background_notify":
                                note_payload = dict(payload or {})
                                is_reminder = note_payload.get("kind") == "reminder"
                                if is_reminder:
                                    await send_json({"type": "reminder_fired", **note_payload})
                                else:
                                    await send_json({"type": "background_task", **note_payload})
                                if not stop_event.is_set() and not reconnect_event.is_set():
                                    if is_reminder:
                                        notify_prompt = (
                                            "[SISTEMA - LEMBRETE / POMODORO ATINGIDO AGORA] "
                                            f"Tipo: {note_payload.get('reminder_kind') or 'lembrete'}. "
                                            f"Mensagem: {note_payload.get('message') or note_payload.get('title')}. "
                                            "Avise o usuário imediatamente em voz alta com 1 ou 2 frases naturais em PT-BR."
                                        )
                                    else:
                                        notify_prompt = (
                                            "[SISTEMA - TAREFA EM SEGUNDO PLANO FINALIZADA] "
                                            f"Status: {note_payload.get('status')}. "
                                            f"Título: {note_payload.get('title')}. "
                                            f"Resumo: {note_payload.get('summary')}. "
                                            "Avise o usuário em 1 ou 2 frases curtas e naturais em PT-BR."
                                        )
                                    async with session_send_lock:
                                        await session.send_client_content(
                                            turns=types.Content(
                                                role="user",
                                                parts=[types.Part(text=notify_prompt)],
                                            ),
                                            turn_complete=True,
                                        )
                                continue
                            async with session_send_lock:
                                if kind == "audio":
                                    await session.send_realtime_input(
                                        audio=types.Blob(
                                            data=payload,
                                            mime_type="audio/pcm;rate=16000",
                                        )
                                    )
                                elif kind == "audio_end":
                                    await emit_state("thinking")
                                    await session.send_realtime_input(audio_stream_end=True)
                                elif kind == "text":
                                    _append_dialog_turn("user", str(payload))
                                    await emit_state("thinking")
                                    await session.send_client_content(
                                        turns=types.Content(
                                            role="user",
                                            parts=[types.Part(text=payload)],
                                        ),
                                        turn_complete=True,
                                    )
                                elif kind == "image":
                                    img_bytes, mime = payload
                                    await session.send_realtime_input(
                                        video=types.Blob(data=img_bytes, mime_type=mime)
                                    )

                    async def downstream_loop() -> None:
                        nonlocal resumption_handle, go_away_pending
                        nonlocal user_caption, user_caption_sent
                        nonlocal jarvis_caption, jarvis_caption_sent
                        nonlocal in_model_turn

                        while not stop_event.is_set() and not reconnect_event.is_set():
                            async for msg in session.receive():
                                if stop_event.is_set():
                                    break

                                # Track session resumption handle updates
                                sru = getattr(msg, "session_resumption_update", None)
                                if sru is not None:
                                    new_handle = getattr(sru, "new_handle", None)
                                    resumable = getattr(sru, "resumable", None)
                                    if new_handle and resumable is not False:
                                        resumption_handle = str(new_handle)

                                # Handle GoAway gracefully (reconnect cleanly after turn finishes)
                                go_away = getattr(msg, "go_away", None)
                                if go_away is not None:
                                    logger.info(
                                        "Gemini Live go_away received (time_left=%s); scheduling clean reconnect",
                                        getattr(go_away, "time_left", None),
                                    )
                                    go_away_pending = True
                                    if not in_model_turn and not pending_tool_tasks:
                                        reconnect_event.set()
                                        break

                                # Handle tool call cancellations
                                tcc = getattr(msg, "tool_call_cancellation", None)
                                if tcc is not None:
                                    ids = getattr(tcc, "ids", None) or []
                                    for cid in ids:
                                        if cid:
                                            cancelled_call_ids.add(str(cid))

                                # Handle tool calls without blocking receive/send loops
                                tc = getattr(msg, "tool_call", None)
                                if tc is not None and getattr(tc, "function_calls", None):
                                    in_model_turn = True
                                    await finalize_user_caption()
                                    await emit_state("thinking")
                                    task = asyncio.create_task(
                                        run_tool_calls(list(tc.function_calls)),
                                        name="live-tool-exec",
                                    )
                                    pending_tool_tasks.add(task)
                                    task.add_done_callback(pending_tool_tasks.discard)

                                # Handle model content, audio bytes, transcriptions, barge-in, turn_complete
                                sc = getattr(msg, "server_content", None)
                                if sc is None:
                                    continue

                                in_tr = getattr(sc, "input_transcription", None)
                                if in_tr is not None:
                                    chunk = getattr(in_tr, "text", None) or ""
                                    finished = bool(getattr(in_tr, "finished", False))
                                    if chunk:
                                        user_caption = _append_transcript(user_caption, chunk)
                                        user_caption_sent = False
                                    if user_caption.strip():
                                        cap_txt = user_caption.strip()
                                        if finished:
                                            _append_dialog_turn("user", cap_txt)
                                            _notify_buddy_caption("user", cap_txt)
                                        await send_json(
                                            {
                                                "type": "caption",
                                                "who": "user",
                                                "text": cap_txt,
                                                "done": finished,
                                            }
                                        )
                                        if finished:
                                            user_caption = ""
                                            user_caption_sent = True

                                out_tr = getattr(sc, "output_transcription", None)
                                if out_tr is not None:
                                    chunk = getattr(out_tr, "text", None) or ""
                                    finished = bool(getattr(out_tr, "finished", False))
                                    if chunk:
                                        await finalize_user_caption()
                                        jarvis_caption = _append_transcript(jarvis_caption, chunk)
                                        jarvis_caption_sent = False
                                    if jarvis_caption.strip():
                                        cap_txt = jarvis_caption.strip()
                                        if finished:
                                            _append_dialog_turn("jarvis", cap_txt)
                                            _notify_buddy_caption("jarvis", cap_txt)
                                        await send_json(
                                            {
                                                "type": "caption",
                                                "who": "jarvis",
                                                "text": cap_txt,
                                                "done": finished,
                                            }
                                        )
                                        if finished:
                                            jarvis_caption = ""
                                            jarvis_caption_sent = True

                                model_turn = getattr(sc, "model_turn", None)
                                if model_turn is not None and getattr(model_turn, "parts", None):
                                    for part in model_turn.parts:
                                        inline = getattr(part, "inline_data", None)
                                        if inline is not None:
                                            mime = str(getattr(inline, "mime_type", "") or "").lower()
                                            data = getattr(inline, "data", None)
                                            if mime.startswith("audio/") and data:
                                                if not in_model_turn:
                                                    in_model_turn = True
                                                    await finalize_user_caption()
                                                await emit_state("speaking")
                                                if isinstance(data, str):
                                                    data = base64.b64decode(data)
                                                await send_bytes(bytes(data))
                                                continue
                                        # Only fallback to part.text if it is not model thought text
                                        if not getattr(part, "thought", False):
                                            part_text = getattr(part, "text", None)
                                            if part_text and not jarvis_caption:
                                                await finalize_user_caption()
                                                jarvis_caption = _append_transcript(
                                                    jarvis_caption, str(part_text)
                                                )
                                                jarvis_caption_sent = False
                                                await send_json(
                                                    {
                                                        "type": "caption",
                                                        "who": "jarvis",
                                                        "text": jarvis_caption.strip(),
                                                        "done": False,
                                                    }
                                                )

                                if getattr(sc, "interrupted", False):
                                    await finalize_jarvis_caption()
                                    in_model_turn = False
                                    await send_json({"type": "interrupted"})
                                    await emit_state("listening")
                                    if go_away_pending:
                                        reconnect_event.set()
                                        break

                                if getattr(sc, "turn_complete", False):
                                    await finalize_user_caption()
                                    await finalize_jarvis_caption()
                                    in_model_turn = False
                                    await send_json({"type": "turn_complete"})
                                    await emit_state("listening")
                                    if go_away_pending:
                                        reconnect_event.set()
                                        break

                    upstream_task = asyncio.create_task(upstream_loop(), name="live-upstream")
                    downstream_task = asyncio.create_task(downstream_loop(), name="live-downstream")
                    stop_waiter = asyncio.create_task(stop_event.wait(), name="live-stop-waiter")
                    reconnect_waiter = asyncio.create_task(
                        reconnect_event.wait(), name="live-reconnect-waiter"
                    )

                    try:
                        done, pending = await asyncio.wait(
                            {upstream_task, downstream_task, stop_waiter, reconnect_waiter},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        # Propagate exceptions from upstream/downstream so reconnect or error handling runs
                        for finished in done:
                            if finished in (upstream_task, downstream_task) and not finished.cancelled():
                                exc = finished.exception()
                                if exc is not None:
                                    raise exc
                    finally:
                        for t in (
                            upstream_task,
                            downstream_task,
                            stop_waiter,
                            reconnect_waiter,
                            *list(pending_tool_tasks),
                        ):
                            if not t.done():
                                t.cancel()
                        await asyncio.gather(
                            upstream_task,
                            downstream_task,
                            stop_waiter,
                            reconnect_waiter,
                            *list(pending_tool_tasks),
                            return_exceptions=True,
                        )

                    if reconnect_event.is_set() and not stop_event.is_set():
                        await emit_state("connecting")
                        continue
                    break

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if stop_event.is_set():
                    break
                reason, friendly_msg = _classify_error(exc, mid_session=ever_connected)
                logger.warning(
                    "Gemini Live error (model=%s, reason=%s, ever_connected=%s): %s",
                    active_model,
                    reason,
                    ever_connected,
                    exc,
                )

                # Retry with synchronous BLOCKING declarations if server rejects NON_BLOCKING
                low_exc = str(exc).lower()
                if (
                    not ever_connected
                    and enable_non_blocking
                    and reason not in ("key", "quota")
                    and any(
                        tok in low_exc
                        for tok in (
                            "behavior",
                            "non_blocking",
                            "function_declaration",
                            "invalid argument",
                            "scheduling",
                        )
                    )
                ):
                    logger.warning(
                        "Model %s rejected NON_BLOCKING tool declaration; retrying with BLOCKING tools: %s",
                        active_model,
                        exc,
                    )
                    enable_non_blocking = False
                    continue

                # Initial connect fallback from primary model -> fallback model
                if (
                    not ever_connected
                    and not tried_fallback
                    and reason not in ("key", "quota")
                ):
                    tried_fallback = True
                    logger.info(
                        "Falling back from %s to %s for Gemini Live",
                        active_model,
                        FALLBACK_LIVE_MODEL,
                    )
                    active_model = FALLBACK_LIVE_MODEL
                    continue

                # Mid-session drop with a valid resumption handle: try transparent reconnect
                if (
                    ever_connected
                    and resumption_handle
                    and reason == "dropped"
                    and consecutive_failures < _MAX_RECONNECT_ATTEMPTS
                ):
                    consecutive_failures += 1
                    logger.info(
                        "Attempting Gemini Live session resumption (%d/%d)...",
                        consecutive_failures,
                        _MAX_RECONNECT_ATTEMPTS,
                    )
                    await emit_state("connecting")
                    await asyncio.sleep(0.35 * consecutive_failures)
                    continue

                await send_json(
                    {
                        "type": "error",
                        "reason": reason,
                        "message": friendly_msg,
                    }
                )
                break
    finally:
        stop_event.set()
        try:
            from openjarvis.tools.background_research import (
                extract_and_save_conversation_lessons,
                unregister_live_notifier,
            )

            unregister_live_notifier(_on_background_task_update)
            if conversation_transcript:
                import threading

                threading.Thread(
                    target=extract_and_save_conversation_lessons,
                    args=(list(conversation_transcript),),
                    name="jarvis-post-call-learn",
                    daemon=True,
                ).start()
        except Exception:
            pass
        if not reader_task.done():
            reader_task.cancel()
        await asyncio.gather(reader_task, return_exceptions=True)
        await emit_state("closed")
        if not ws_closed:
            try:
                await websocket.close()
            except Exception:
                pass


__all__ = [
    "DEFAULT_LIVE_MODEL",
    "FALLBACK_LIVE_MODEL",
    "DEFAULT_LIVE_VOICE",
    "JARVIS_LIVE_SYSTEM_INSTRUCTION",
    "live_router",
]
