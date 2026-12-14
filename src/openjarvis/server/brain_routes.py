"""REST & OAuth2 routes for J.A.R.V.I.S. Brain (Personality, Lessons, Skills, Google Workspace)."""

from __future__ import annotations

import asyncio
import html
import logging
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field

from openjarvis.tools.google_workspace import (
    DEFAULT_CONNECTIONS_ENABLED,
    build_oauth_start_url,
    exchange_oauth_code,
    get_all_connections_overview,
    get_public_google_status,
    save_connections_state,
    save_google_config,
    test_google_connections,
)
from openjarvis.tools.jarvis_brain import (
    VALID_TONES,
    VALID_VERBOSITY,
    add_lesson,
    delete_lesson,
    delete_skill,
    get_skill,
    list_skills,
    load_lessons,
    load_personality,
    save_personality,
    save_skill,
    update_lesson,
)

logger = logging.getLogger(__name__)

brain_router = APIRouter(prefix="/v1/brain", tags=["brain"])


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class PersonalityUpdateRequest(BaseModel):
    assistant_name: Optional[str] = None
    user_name: Optional[str] = None
    address_as: Optional[str] = None
    tone: Optional[str] = None
    verbosity: Optional[str] = None
    conversation_mode: Optional[bool] = None
    custom_instructions: Optional[str] = None
    append_instruction: Optional[str] = None


class LessonCreateRequest(BaseModel):
    topic: str = Field(default="geral")
    rule: str
    mistake: str = Field(default="")
    enabled: bool = Field(default=True)


class LessonPatchRequest(BaseModel):
    topic: Optional[str] = None
    rule: Optional[str] = None
    mistake: Optional[str] = None
    enabled: Optional[bool] = None


class SkillSaveRequest(BaseModel):
    name: str
    description: str = Field(default="")
    steps: str
    enabled: bool = Field(default=True)
    slug: Optional[str] = None


class GoogleConfigUpdateRequest(BaseModel):
    calendar_ical_url: Optional[str] = None
    ical_url: Optional[str] = None
    calendar_id: Optional[str] = None
    gmail_email: Optional[str] = None
    gmail_app_password: Optional[str] = None
    oauth_client_id: Optional[str] = None
    oauth_client_secret: Optional[str] = None
    clear_calendar_ical_url: bool = False
    clear_ical_url: bool = False
    clear_gmail_app_password: bool = False
    clear_oauth_client_secret: bool = False
    disconnect_oauth: bool = False


class ConnectionsUpdateRequest(BaseModel):
    id: Optional[str] = None
    enabled: Optional[bool] = None
    connections: Optional[dict[str, bool]] = None


# ---------------------------------------------------------------------------
# Personality Routes
# ---------------------------------------------------------------------------


@brain_router.get("/personality")
async def get_personality() -> dict[str, Any]:
    data = load_personality()
    return {
        **data,
        "valid_tones": dict(VALID_TONES),
        "valid_verbosity": dict(VALID_VERBOSITY),
    }


@brain_router.put("/personality")
@brain_router.patch("/personality")
async def put_personality(body: PersonalityUpdateRequest) -> dict[str, Any]:
    patch = body.model_dump(exclude_none=True)
    updated = save_personality(patch)
    return {
        **updated,
        "valid_tones": dict(VALID_TONES),
        "valid_verbosity": dict(VALID_VERBOSITY),
    }


# ---------------------------------------------------------------------------
# Lessons / Error Learning Routes
# ---------------------------------------------------------------------------


@brain_router.get("/lessons")
async def get_lessons() -> dict[str, Any]:
    return {"lessons": load_lessons()}


@brain_router.post("/lessons")
async def post_lesson(body: LessonCreateRequest) -> dict[str, Any]:
    try:
        item = add_lesson(
            topic=body.topic,
            rule=body.rule,
            mistake=body.mistake,
            enabled=body.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"lesson": item, "lessons": load_lessons()}


@brain_router.patch("/lessons/{lesson_id}")
async def patch_lesson(lesson_id: str, body: LessonPatchRequest) -> dict[str, Any]:
    patch = body.model_dump(exclude_none=True)
    try:
        updated = update_lesson(lesson_id, patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Lição '{lesson_id}' não encontrada.")
    return {"lesson": updated, "lessons": load_lessons()}


@brain_router.delete("/lessons/{lesson_id}")
async def remove_lesson(lesson_id: str) -> dict[str, Any]:
    removed = delete_lesson(lesson_id)
    if not removed:
        raise HTTPException(status_code=404, detail=f"Lição '{lesson_id}' não encontrada.")
    return {"deleted": True, "id": lesson_id, "lessons": load_lessons()}


# ---------------------------------------------------------------------------
# Skills Routes
# ---------------------------------------------------------------------------


@brain_router.get("/skills")
async def get_skills() -> dict[str, Any]:
    return {"skills": list_skills()}


@brain_router.get("/skills/{slug}")
async def get_skill_detail(slug: str) -> dict[str, Any]:
    skill = get_skill(slug)
    if skill is None:
        raise HTTPException(status_code=404, detail=f"Skill '{slug}' não encontrada.")
    return skill


@brain_router.post("/skills")
async def post_skill(body: SkillSaveRequest) -> dict[str, Any]:
    try:
        saved = save_skill(
            name=body.name,
            description=body.description,
            steps=body.steps,
            enabled=body.enabled,
            slug=body.slug,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"skill": saved, "skills": list_skills()}


@brain_router.delete("/skills/{slug}")
async def remove_skill(slug: str) -> dict[str, Any]:
    existing = get_skill(slug)
    if existing is None:
        raise HTTPException(status_code=404, detail=f"Skill '{slug}' não encontrada.")
    if existing.get("readonly"):
        raise HTTPException(
            status_code=403,
            detail="Skills do cofre Obsidian são somente leitura e não podem ser apagadas.",
        )
    removed = delete_skill(existing["slug"])
    if not removed:
        raise HTTPException(status_code=404, detail=f"Skill '{slug}' não encontrada.")
    return {"deleted": True, "slug": existing["slug"], "skills": list_skills()}


# ---------------------------------------------------------------------------
# Google Calendar & Gmail Routes
# ---------------------------------------------------------------------------


def _build_oauth_callback_uri(request: Request) -> str:
    try:
        return str(request.url_for("google_oauth_callback"))
    except Exception:
        base = str(request.base_url).rstrip("/")
        return f"{base}/v1/brain/google/oauth/callback"


@brain_router.get("/google/config")
async def get_google_config() -> dict[str, Any]:
    return get_public_google_status()


@brain_router.put("/google/config")
async def put_google_config(body: GoogleConfigUpdateRequest) -> dict[str, Any]:
    patch = body.model_dump(exclude_none=True)
    save_google_config(patch)
    test_res = await asyncio.to_thread(test_google_connections)
    return {
        "ok": True,
        "config": get_public_google_status(),
        "test": test_res,
    }


@brain_router.post("/google/test")
async def post_google_test() -> dict[str, Any]:
    test_res = await asyncio.to_thread(test_google_connections)
    return {
        **test_res,
        "config": get_public_google_status(),
    }


# ---------------------------------------------------------------------------
# Gemini-style Connections Registry Routes
# ---------------------------------------------------------------------------


@brain_router.get("/connections")
async def get_connections() -> dict[str, Any]:
    return await asyncio.to_thread(get_all_connections_overview)


@brain_router.put("/connections")
async def put_connections(body: ConnectionsUpdateRequest) -> dict[str, Any]:
    patch: dict[str, bool] = {}

    if body.connections is not None:
        for conn_id, is_enabled in body.connections.items():
            clean_id = str(conn_id or "").strip()
            if clean_id not in DEFAULT_CONNECTIONS_ENABLED:
                raise HTTPException(
                    status_code=400,
                    detail=f"Conexão desconhecida: '{clean_id}'.",
                )
            patch[clean_id] = bool(is_enabled)

    if body.id is not None:
        clean_id = body.id.strip()
        if clean_id not in DEFAULT_CONNECTIONS_ENABLED:
            raise HTTPException(
                status_code=400,
                detail=f"Conexão desconhecida: '{clean_id}'.",
            )
        if body.enabled is None:
            raise HTTPException(
                status_code=400,
                detail="Informe 'enabled' (true ou false) junto com 'id'.",
            )
        patch[clean_id] = bool(body.enabled)

    if not patch:
        raise HTTPException(
            status_code=400,
            detail="Informe 'id' e 'enabled' ou um mapa 'connections'.",
        )

    save_connections_state(patch)
    return await asyncio.to_thread(get_all_connections_overview)


@brain_router.get("/google/oauth/start")
async def google_oauth_start(
    request: Request,
    redirect: bool = Query(default=False),
) -> Any:
    redirect_uri = _build_oauth_callback_uri(request)
    try:
        auth_url = build_oauth_start_url(redirect_uri=redirect_uri)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if redirect:
        return RedirectResponse(url=auth_url, status_code=302)
    return {"url": auth_url, "redirect_uri": redirect_uri}


def _render_oauth_html(title: str, subtitle: str, *, ok: bool) -> str:
    accent = "#38e8ff" if ok else "#ffb838"
    badge = "CONECTADO" if ok else "ATENÇÃO"
    safe_title = html.escape(title)
    safe_sub = html.escape(subtitle)
    return (
        "<!doctype html>"
        "<html lang='pt-BR'>"
        "<head>"
        "<meta charset='utf-8' />"
        "<meta name='viewport' content='width=device-width,initial-scale=1' />"
        f"<title>{safe_title} — J.A.R.V.I.S.</title>"
        "<style>"
        "body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;"
        "background:#020810;color:#e6f4ff;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;}"
        ".card{max-width:460px;padding:32px;border-radius:18px;background:#061322;"
        f"border:1px solid {accent}44;box-shadow:0 20px 60px rgba(0,0,0,.55);text-align:center;}}"
        f".badge{{display:inline-block;padding:4px 12px;border-radius:999px;font-size:12px;"
        f"letter-spacing:.12em;font-weight:700;color:{accent};background:{accent}1a;margin-bottom:16px;}}"
        "h1{margin:0 0 12px;font-size:22px;font-weight:600;}"
        "p{margin:0;color:#9bb7d0;font-size:15px;line-height:1.5;}"
        "</style>"
        "</head>"
        "<body>"
        "<div class='card'>"
        f"<div class='badge'>{badge}</div>"
        f"<h1>{safe_title}</h1>"
        f"<p>{safe_sub}</p>"
        "</div>"
        "</body>"
        "</html>"
    )


@brain_router.get("/google/oauth/callback", name="google_oauth_callback")
async def google_oauth_callback(
    request: Request,
    code: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
) -> HTMLResponse:
    if error:
        page = _render_oauth_html(
            "Autorização Google cancelada",
            f"O Google retornou: {error}. Feche esta aba e tente novamente no J.A.R.V.I.S.",
            ok=False,
        )
        return HTMLResponse(content=page, status_code=400)

    if not code:
        page = _render_oauth_html(
            "Código de autorização ausente",
            "Nenhum código OAuth2 foi recebido. Feche esta aba e tente novamente no J.A.R.V.I.S.",
            ok=False,
        )
        return HTMLResponse(content=page, status_code=400)

    redirect_uri = _build_oauth_callback_uri(request)
    try:
        await asyncio.to_thread(exchange_oauth_code, code, redirect_uri)
    except Exception as exc:
        logger.warning("Google OAuth2 callback failed: %s", exc)
        page = _render_oauth_html(
            "Falha ao conectar Conta Google",
            f"Erro ao trocar credenciais: {exc}",
            ok=False,
        )
        return HTMLResponse(content=page, status_code=400)

    page = _render_oauth_html(
        "Conta Google conectada!",
        "Conta Google conectada! Pode fechar esta aba e voltar ao J.A.R.V.I.S.",
        ok=True,
    )
    return HTMLResponse(content=page, status_code=200)


__all__ = ["brain_router"]
