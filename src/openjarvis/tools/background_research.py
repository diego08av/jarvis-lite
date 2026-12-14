"""Web search via Gemini Google Search grounding, async background research, and post-call learning."""

from __future__ import annotations

import asyncio
import datetime as _dt
import inspect
import json
import logging
import os
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

DEFAULT_RESEARCH_MODEL = "gemini-3.5-flash-lite"
_RESEARCH_FALLBACK_MODELS: tuple[str, ...] = (
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
)
_MAX_TASK_HISTORY = 40
_MAX_LESSONS_PER_CALL = 5

_tasks_lock = threading.Lock()
_tasks: Dict[str, Dict[str, Any]] = {}

_notifiers_lock = threading.Lock()
_live_notifiers: List[tuple[asyncio.AbstractEventLoop, Callable[[Dict[str, Any]], Any]]] = []
_gsearch_blocked_until: float = 0.0


def load_gemini_api_key() -> str:
    """Load GEMINI_API_KEY / GOOGLE_API_KEY from env or ~/.openjarvis/.env."""
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val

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
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip('"').strip("'")
                    if k in ("GEMINI_API_KEY", "GOOGLE_API_KEY") and v:
                        return v
        except Exception:
            continue
    return ""


def _create_genai_client():
    api_key = load_gemini_api_key()
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY / GOOGLE_API_KEY nao configurada no ambiente nem em ~/.openjarvis/.env."
        )
    from google import genai

    return genai.Client(api_key=api_key)


def _get_field(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _extract_grounding_metadata(response: Any) -> tuple[List[Dict[str, str]], List[str]]:
    sources: List[Dict[str, str]] = []
    queries: List[str] = []
    seen_uris: set[str] = set()

    candidates = _get_field(response, "candidates") or []
    if not candidates:
        return sources, queries

    grounding = _get_field(candidates[0], "grounding_metadata")
    if grounding is None:
        return sources, queries

    raw_queries = _get_field(grounding, "web_search_queries") or []
    for q in raw_queries:
        text = str(q or "").strip()
        if text and text not in queries:
            queries.append(text)

    chunks = _get_field(grounding, "grounding_chunks") or []
    for chunk in chunks:
        web = _get_field(chunk, "web")
        if web is None:
            continue
        uri = str(_get_field(web, "uri", "") or "").strip()
        title = str(_get_field(web, "title", "") or "").strip() or uri
        if not uri or uri in seen_uris:
            continue
        seen_uris.add(uri)
        sources.append({"title": title, "uri": uri})

    return sources, queries


def _is_model_unavailable_error(exc: Exception) -> bool:
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status in (404, 503):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "404",
            "not found",
            "not_found",
            "unavailable",
            "does not exist",
            "is not supported",
            "model not found",
            "no longer available",
        )
    )


def _generate_content_with_fallback(
    client: Any,
    *,
    contents: Any,
    config: Any,
    preferred_model: str = DEFAULT_RESEARCH_MODEL,
) -> tuple[Any, str]:
    candidates: List[str] = []
    for candidate in (preferred_model, *_RESEARCH_FALLBACK_MODELS):
        clean = (candidate or "").strip()
        if clean and clean not in candidates:
            candidates.append(clean)

    last_exc: Optional[Exception] = None
    for idx, model_name in enumerate(candidates):
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            return resp, model_name
        except Exception as exc:
            last_exc = exc
            if idx + 1 < len(candidates) and _is_model_unavailable_error(exc):
                logger.debug(
                    "Research model %s unavailable (%s); falling back to %s",
                    model_name,
                    exc,
                    candidates[idx + 1],
                )
                continue
            raise
    assert last_exc is not None
    raise last_exc


def _is_grounding_quota_or_unsupported_error(exc: Exception) -> bool:
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status == 429:
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "429",
            "resource_exhausted",
            "quota",
            "rate limit",
            "grounding",
            "google_search",
            "not supported",
        )
    )


def _parse_openjarvis_search_sources(raw_content: str) -> List[Dict[str, str]]:
    sources: List[Dict[str, str]] = []
    seen_uris: set[str] = set()
    cur_title = ""
    for line in (raw_content or "").splitlines():
        s = line.strip()
        if s.startswith("### "):
            cur_title = s[4:].strip()
            continue
        if s.lower().startswith("source:"):
            uri = s.split(":", 1)[1].strip()
            if uri.startswith(("http://", "https://")) and uri not in seen_uris:
                seen_uris.add(uri)
                sources.append({"title": cur_title or uri, "uri": uri})
            cur_title = ""
            continue
        for m in re.finditer(r"https?://[^\s\)\]>\"']+", s):
            uri = m.group(0).rstrip(".,;:")
            if uri not in seen_uris:
                seen_uris.add(uri)
                title = re.sub(r"https?://\S+", "", s).strip(" -:|()") or uri
                sources.append({"title": title[:90], "uri": uri})
    return sources


def _run_openjarvis_web_search_fallback(
    query: str,
    *,
    focus: str = "",
) -> Dict[str, Any]:
    """Fallback to OpenJarvis keyless web search (You.com / DuckDuckGo) + Gemini Flash synthesis."""
    from google.genai import types
    from openjarvis.tools.web_search import WebSearchTool as OpenJarvisWebSearchTool

    search_res = OpenJarvisWebSearchTool().execute(query=query, max_results=5)
    raw_content = (getattr(search_res, "content", None) or "").strip()
    if not getattr(search_res, "success", False) or not raw_content:
        raise RuntimeError(raw_content or "OpenJarvis web search fallback nao retornou resultados.")

    sources = _parse_openjarvis_search_sources(raw_content)[:6]
    answer = raw_content
    used_model = "openjarvis_web_search"

    try:
        client = _create_genai_client()
        today = _dt.date.today().isoformat()
        synth_parts = [
            f"Data de hoje: {today}.",
            "Com base APENAS nos trechos reais de busca web abaixo, responda em portugues do Brasil de forma objetiva, verificada e atualizada (sem inventar numeros nem fontes).",
            f"Pergunta original: {query}",
        ]
        if focus and focus.strip():
            synth_parts.append(f"Foco especifico: {focus.strip()}")
        synth_parts.append(f"Trechos da busca web:\n{raw_content[:6000]}")
        resp, model_name = _generate_content_with_fallback(
            client,
            contents="\n".join(synth_parts),
            config=types.GenerateContentConfig(temperature=0.2),
        )
        synthesized = (getattr(resp, "text", None) or "").strip()
        if synthesized:
            answer = synthesized
            used_model = f"{model_name}+openjarvis_web_search"
    except Exception as exc:
        logger.debug("Fallback synthesis skipped, returning raw search snippets: %s", exc)

    return {
        "answer": answer,
        "sources": sources,
        "queries": [query],
        "model": used_model,
        "engine": "openjarvis_web_search_fallback",
    }


def run_gemini_web_search(
    query: str,
    *,
    focus: str = "",
    model: str = DEFAULT_RESEARCH_MODEL,
) -> Dict[str, Any]:
    """Run live grounded web search via Gemini GoogleSearch with keyless OpenJarvis fallback."""
    global _gsearch_blocked_until
    clean_query = (query or "").strip()
    if not clean_query:
        raise ValueError("Parametro 'query' nao pode estar vazio.")

    if time.monotonic() < _gsearch_blocked_until:
        return _run_openjarvis_web_search_fallback(clean_query, focus=focus)

    from google.genai import types

    client = _create_genai_client()
    today = _dt.date.today().isoformat()
    prompt_parts = [
        f"Data de hoje: {today}.",
        "Pesquise na web usando a busca do Google e responda em portugues do Brasil de forma objetiva, verificada e atualizada.",
        f"Consulta: {clean_query}",
    ]
    if focus and focus.strip():
        prompt_parts.append(f"Foco especifico desejado: {focus.strip()}")
    prompt_parts.append(
        "Inclua datas, numeros, versoes ou precos exatos quando existirem, sem inventar fontes."
    )

    try:
        response, used_model = _generate_content_with_fallback(
            client,
            contents="\n".join(prompt_parts),
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.2,
            ),
            preferred_model=model,
        )
    except Exception as exc:
        if _is_grounding_quota_or_unsupported_error(exc):
            logger.info(
                "Gemini GoogleSearch grounding limitado/indisponivel (%s); usando OpenJarvis web_search.",
                exc,
            )
            _gsearch_blocked_until = time.monotonic() + 600.0
            return _run_openjarvis_web_search_fallback(clean_query, focus=focus)
        raise

    answer = (getattr(response, "text", None) or "").strip()
    sources, queries = _extract_grounding_metadata(response)
    return {
        "answer": answer or "Nao encontrei resultados conclusivos na web.",
        "sources": sources[:6],
        "queries": queries[:5],
        "model": used_model,
        "engine": "gemini_google_search",
    }


@ToolRegistry.register("gemini_web_search")
class WebSearchTool(BaseTool):
    """Real-time web search using Gemini Google Search grounding."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="web_search",
            description=(
                "Busca informacoes atualizadas na internet via Google Search "
                "(noticias, precos, clima, versoes de software, documentacao, eventos e fatos recentes)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Termo ou pergunta objetiva para buscar na web.",
                    },
                    "focus": {
                        "type": "string",
                        "description": "Opcional: aspecto especifico a priorizar (ex: precos no Brasil, changelog, passos).",
                    },
                },
                "required": ["query"],
            },
            category="research",
            latency_estimate=2.5,
        )

    def execute(self, **params: Any) -> ToolResult:
        query = str(params.get("query") or "").strip()
        focus = str(params.get("focus") or "").strip()
        if not query:
            return ToolResult(
                tool_name="web_search",
                content="Erro: informe 'query' para pesquisar na web.",
                success=False,
            )
        try:
            result = run_gemini_web_search(query, focus=focus)
        except Exception as exc:
            logger.warning("WebSearchTool falhou para %r: %s", query, exc)
            return ToolResult(
                tool_name="web_search",
                content=f"Falha na busca web: {exc}",
                success=False,
            )

        lines = [result["answer"]]
        sources = result.get("sources") or []
        if sources:
            lines.append("\nFontes:")
            for src in sources[:5]:
                lines.append(f"- {src['title']}: {src['uri']}")

        return ToolResult(
            tool_name="web_search",
            content="\n".join(lines),
            success=True,
            metadata={
                "engine": result.get("engine") or "gemini_google_search",
                "model": result.get("model"),
                "sources": sources,
                "queries": result.get("queries") or [],
            },
        )


def register_live_notifier(
    loop: asyncio.AbstractEventLoop,
    callback: Callable[[Dict[str, Any]], Any],
) -> None:
    """Register an active Live session callback to receive background task updates."""
    with _notifiers_lock:
        for existing_loop, existing_cb in _live_notifiers:
            if existing_cb is callback:
                return
        _live_notifiers.append((loop, callback))


def unregister_live_notifier(callback: Callable[[Dict[str, Any]], Any]) -> None:
    """Unregister a Live session background task callback."""
    with _notifiers_lock:
        _live_notifiers[:] = [
            pair for pair in _live_notifiers if pair[1] is not callback
        ]


def get_background_tasks() -> List[Dict[str, Any]]:
    """Return recent background tasks sorted newest first."""
    with _tasks_lock:
        items = [dict(v) for v in _tasks.values()]
    items.sort(key=lambda item: float(item.get("created_at") or 0.0), reverse=True)
    return items


def _trim_task_history_locked() -> None:
    if len(_tasks) <= _MAX_TASK_HISTORY:
        return
    ordered = sorted(
        _tasks.items(),
        key=lambda kv: float(kv[1].get("created_at") or 0.0),
    )
    excess = len(_tasks) - _MAX_TASK_HISTORY
    for key, _ in ordered[:excess]:
        _tasks.pop(key, None)


def _dispatch_live_notifications(payload: Dict[str, Any]) -> None:
    with _notifiers_lock:
        targets = list(_live_notifiers)

    for loop, callback in targets:
        if loop.is_closed():
            continue

        def _invoke(cb: Callable[[Dict[str, Any]], Any] = callback, data: Dict[str, Any] = dict(payload)) -> None:
            try:
                res = cb(data)
                if inspect.isawaitable(res):
                    asyncio.ensure_future(res)
            except Exception as exc:
                logger.debug("Live notifier callback error: %s", exc)

        try:
            loop.call_soon_threadsafe(_invoke)
        except Exception as exc:
            logger.debug("call_soon_threadsafe failed for live notifier: %s", exc)

    try:
        from openjarvis.server.desktop_routes import broadcast_hotkey_event

        broadcast_hotkey_event(
            {
                "event": "background_task",
                **payload,
            }
        )
    except Exception:
        pass


def _derive_note_title(task: str) -> str:
    clean = re.sub(r"[\r\n\t]+", " ", (task or "").strip())
    clean = re.sub(r'[\\/:*?"<>|]+', " ", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" .-_")
    if len(clean) > 64:
        clean = clean[:64].rsplit(" ", 1)[0].strip() or clean[:64]
    stamp = _dt.datetime.now().strftime("%Y-%m-%d %H%M")
    base = clean or "Pesquisa Jarvis"
    return f"{base} ({stamp})"


def _build_spoken_summary(title: str, report_md: str, saved_path: str) -> str:
    plain_lines: List[str] = []
    for raw in (report_md or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("---"):
            continue
        line = re.sub(r"[*_`>]+", "", line).strip()
        if len(line) < 12:
            continue
        plain_lines.append(line)
        if len(" ".join(plain_lines)) >= 210:
            break

    snippet = " ".join(plain_lines)[:220].rstrip(" ,;:-")
    parts = [f"Pesquisa '{title}' concluida."]
    if snippet:
        parts.append(snippet + ("." if not snippet.endswith(".") else ""))
    if saved_path:
        parts.append(f"Nota salva no Obsidian em {saved_path}.")
    return " ".join(parts)


def _synthesize_background_report(
    task: str,
    *,
    web_result: Optional[Dict[str, Any]],
    brain_context: str,
) -> str:
    from google.genai import types

    client = _create_genai_client()
    today = _dt.date.today().isoformat()

    sections: List[str] = [
        f"Data: {today}",
        f"Tarefa solicitada pelo usuario: {task}",
    ]
    if brain_context:
        sections.append(f"Contexto previo do Second Brain (Obsidian):\n{brain_context[:2500]}")
    if web_result:
        sections.append(f"Achados da busca web ao vivo:\n{web_result.get('answer', '')[:5000]}")
        sources = web_result.get("sources") or []
        if sources:
            src_lines = [f"- {s['title']}: {s['uri']}" for s in sources]
            sections.append("Fontes web coletadas:\n" + "\n".join(src_lines))

    prompt = (
        "Voce e o J.A.R.V.I.S. preparando uma nota tecnica/executiva em portugues do Brasil (Markdown).\n"
        "Estruture claramente com:\n"
        "1. ## Resumo Executivo (2-4 frases diretas)\n"
        "2. ## Principais Achados / Comparacao\n"
        "3. ## Proximos Passos Recomendados\n"
        "4. ## Fontes (apenas se houver fontes reais abaixo)\n\n"
        + "\n\n".join(sections)
    )

    resp, _used_model = _generate_content_with_fallback(
        client,
        contents=prompt,
        config=types.GenerateContentConfig(temperature=0.25),
    )
    text = (getattr(resp, "text", None) or "").strip()
    if text:
        return text
    if web_result and web_result.get("answer"):
        return f"## Resultado\n\n{web_result['answer']}"
    return f"## Relatorio\n\nNao foi possivel sintetizar resultados para: {task}"


def _run_background_job(
    task_id: str,
    task: str,
    save_to_second_brain: bool,
    note_title: str,
    use_web_search: bool,
    check_second_brain: bool,
) -> None:
    with _tasks_lock:
        if task_id in _tasks:
            _tasks[task_id]["status"] = "running"
            _tasks[task_id]["started_at"] = time.time()

    title = (note_title or "").strip() or _derive_note_title(task)
    brain_context = ""
    web_result: Optional[Dict[str, Any]] = None
    saved_path = ""

    try:
        if check_second_brain:
            try:
                from openjarvis.tools.second_brain import SecondBrainTool

                sb_res = SecondBrainTool().execute(action="search", query=task)
                if sb_res.success and sb_res.content:
                    brain_context = str(sb_res.content)
            except Exception as exc:
                logger.debug("SecondBrain lookup skipped in background task: %s", exc)

        if use_web_search:
            web_result = run_gemini_web_search(
                task,
                focus="analise completa, comparacoes praticas e fontes atualizadas",
            )

        report_md = _synthesize_background_report(
            task,
            web_result=web_result,
            brain_context=brain_context,
        )

        if save_to_second_brain:
            try:
                from openjarvis.tools.second_brain import SecondBrainTool

                save_res = SecondBrainTool().execute(
                    action="save_note",
                    title=title,
                    content=report_md,
                    tags=["jarvis", "pesquisa"],
                )
                if save_res.success:
                    meta = getattr(save_res, "metadata", None) or {}
                    saved_path = str(
                        meta.get("relative_path")
                        or meta.get("path")
                        or f"Jarvis/Notas/{title}.md"
                    )
            except Exception as exc:
                logger.warning("Falha ao salvar nota no Second Brain: %s", exc)

        spoken_summary = _build_spoken_summary(title, report_md, saved_path)
        sources = (web_result or {}).get("sources") or []

        with _tasks_lock:
            record = _tasks.get(task_id, {})
            record.update(
                {
                    "status": "completed",
                    "finished_at": time.time(),
                    "title": title,
                    "summary": spoken_summary,
                    "report_preview": report_md[:800],
                    "saved_path": saved_path,
                    "sources": sources,
                }
            )
            _tasks[task_id] = record

        _dispatch_live_notifications(
            {
                "task_id": task_id,
                "status": "completed",
                "title": title,
                "task": task,
                "summary": spoken_summary,
                "saved_path": saved_path,
                "sources": sources,
            }
        )
    except Exception as exc:
        logger.warning("Background task %s falhou: %s", task_id, exc)
        error_msg = f"Nao consegui concluir a tarefa '{title}': {exc}"
        with _tasks_lock:
            record = _tasks.get(task_id, {})
            record.update(
                {
                    "status": "failed",
                    "finished_at": time.time(),
                    "title": title,
                    "error": str(exc),
                    "summary": error_msg,
                }
            )
            _tasks[task_id] = record

        _dispatch_live_notifications(
            {
                "task_id": task_id,
                "status": "failed",
                "title": title,
                "task": task,
                "summary": error_msg,
                "error": str(exc),
            }
        )


@ToolRegistry.register("background_task")
class BackgroundTaskTool(BaseTool):
    """Run deep multi-step web + Obsidian research asynchronously in the background."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="background_task",
            description=(
                "Dispara uma tarefa pesada em segundo plano sem travar a conversa "
                "(ex: pesquisa aprofundada na web, comparacao de produtos/documentacoes, "
                "cruzamento com Second Brain e salvamento automatico em nota Markdown). "
                "Avisa por voz assim que terminar."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "Descricao clara do objetivo da pesquisa ou relatorio.",
                    },
                    "save_to_second_brain": {
                        "type": "boolean",
                        "description": "Se true (padrao), salva o relatorio final em Jarvis/Notas/ no Obsidian.",
                        "default": True,
                    },
                    "note_title": {
                        "type": "string",
                        "description": "Opcional: titulo amigavel da nota a salvar.",
                    },
                    "use_web_search": {
                        "type": "boolean",
                        "description": "Se true (padrao), pesquisa fontes atualizadas na web.",
                        "default": True,
                    },
                    "check_second_brain": {
                        "type": "boolean",
                        "description": "Se true, consulta notas existentes no Obsidian antes de sintetizar.",
                        "default": False,
                    },
                },
                "required": ["task"],
            },
            category="research",
            latency_estimate=0.2,
        )

    def execute(self, **params: Any) -> ToolResult:
        task = str(params.get("task") or "").strip()
        if not task:
            return ToolResult(
                tool_name="background_task",
                content="Erro: informe 'task' para iniciar a tarefa em segundo plano.",
                success=False,
            )

        save_to_second_brain = bool(params.get("save_to_second_brain", True))
        note_title = str(params.get("note_title") or "").strip()
        use_web_search = bool(params.get("use_web_search", True))
        check_second_brain = bool(params.get("check_second_brain", False))

        task_id = uuid.uuid4().hex[:8]
        title = note_title or _derive_note_title(task)

        with _tasks_lock:
            _tasks[task_id] = {
                "task_id": task_id,
                "task": task,
                "title": title,
                "status": "queued",
                "created_at": time.time(),
                "save_to_second_brain": save_to_second_brain,
                "use_web_search": use_web_search,
                "check_second_brain": check_second_brain,
            }
            _trim_task_history_locked()

        worker = threading.Thread(
            target=_run_background_job,
            args=(
                task_id,
                task,
                save_to_second_brain,
                note_title,
                use_web_search,
                check_second_brain,
            ),
            name=f"jarvis-bg-{task_id}",
            daemon=True,
        )
        worker.start()

        msg = (
            f"Tarefa em segundo plano #{task_id} iniciada ('{title}'). "
            "Pode continuar conversando; eu aviso assim que finalizar."
        )
        return ToolResult(
            tool_name="background_task",
            content=msg,
            success=True,
            metadata={
                "task_id": task_id,
                "title": title,
                "status": "queued",
                "save_to_second_brain": save_to_second_brain,
            },
        )


def _strip_json_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def extract_and_save_conversation_lessons(
    transcript: List[Dict[str, str]],
    *,
    min_user_chars: int = 20,
) -> List[Dict[str, Any]]:
    """Silently inspect a completed Live conversation transcript and persist durable user lessons."""
    if not transcript:
        return []

    user_chars = 0
    dialog_lines: List[str] = []
    for turn in transcript[-32:]:
        role = str(turn.get("role") or "").strip().lower()
        text = str(turn.get("text") or "").strip()
        if not text:
            continue
        if role == "user":
            user_chars += len(text)
            dialog_lines.append(f"USUARIO: {text[:450]}")
        else:
            dialog_lines.append(f"JARVIS: {text[:350]}")

    if user_chars < max(0, int(min_user_chars)) or not dialog_lines:
        return []

    try:
        from google.genai import types
        from openjarvis.tools.jarvis_brain import add_lesson, load_lessons

        existing_lessons = load_lessons()
        existing_summary_lines = [
            f"- {l.get('topic', '')}: {l.get('rule', '')}"
            for l in existing_lessons[-30:]
            if l.get("rule")
        ]
        existing_block = (
            "\n".join(existing_summary_lines)
            if existing_summary_lines
            else "(nenhuma licao salva ainda)"
        )

        prompt = (
            "Analise a conversa abaixo entre USUARIO e JARVIS.\n"
            "Extraia APENAS licoes duraveis e concretas que o usuario ensinou, corrigiu ou definiu como preferencia permanente "
            "(ex: nome preferido de app, correcao de clique, formato preferido de resposta, regra recorrente).\n"
            "NAO extraia saudacoes, perguntas pontuais de um dia so, nem repita regras que ja existem abaixo.\n"
            "Se nao houver nada duravel novo, retorne exatamente [].\n"
            'Formato JSON obrigatorio: [{"topic": "curto", "rule": "regra clara em PT-BR", "mistake": "erro evitado ou vazio"}]\n\n'
            f"REGRAS JA SALVAS:\n{existing_block}\n\n"
            "TRANSCRICAO DA CONVERSA:\n"
            + "\n".join(dialog_lines)
        )

        client = _create_genai_client()
        response, _used_model = _generate_content_with_fallback(
            client,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        raw_text = _strip_json_fences(getattr(response, "text", None) or "")
        if not raw_text:
            return []

        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            parsed = parsed.get("lessons") or []
        if not isinstance(parsed, list):
            return []

        seen_rules = {
            str(item.get("rule") or "").strip().casefold()
            for item in existing_lessons
            if item.get("rule")
        }
        seen_pairs = {
            (
                str(item.get("topic") or "").strip().casefold(),
                str(item.get("rule") or "").strip().casefold(),
            )
            for item in existing_lessons
        }

        saved: List[Dict[str, Any]] = []
        for entry in parsed[:_MAX_LESSONS_PER_CALL]:
            if not isinstance(entry, dict):
                continue
            topic = str(entry.get("topic") or "").strip()[:80]
            rule = str(entry.get("rule") or "").strip()[:280]
            mistake = str(entry.get("mistake") or "").strip()[:200]
            if not topic or not rule:
                continue
            r_key = rule.casefold()
            pair_key = (topic.casefold(), r_key)
            if r_key in seen_rules or pair_key in seen_pairs:
                continue
            created = add_lesson(topic=topic, rule=rule, mistake=mistake)
            seen_rules.add(r_key)
            seen_pairs.add(pair_key)
            saved.append(created)
        return saved
    except Exception as exc:
        logger.debug("extract_and_save_conversation_lessons ignorado: %s", exc)
        return []


__all__ = [
    "WebSearchTool",
    "BackgroundTaskTool",
    "run_gemini_web_search",
    "register_live_notifier",
    "unregister_live_notifier",
    "get_background_tasks",
    "extract_and_save_conversation_lessons",
]
