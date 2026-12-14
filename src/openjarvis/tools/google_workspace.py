"""Google Calendar & Gmail integration for OpenJarvis (J.A.R.V.I.S.).

Supports two connection paths for both services using only stdlib + ``httpx``:
- **Zero-OAuth fast path:**
  - Google Calendar via Secret iCal (``.ics``) URL with a pure-Python RFC-5545 parser.
  - Gmail via Gmail App Password using stdlib ``imaplib`` (993) and ``smtplib`` (465).
- **Full OAuth2 path:**
  - Google Calendar API v3 (read + create events) and Gmail API v1 (read + send)
    with automatic refresh-token rotation.

Safety invariant: ``gmail(action="send_email", ..., confirmed=False)`` NEVER sends
an email — it returns a preview and requires explicit voice confirmation first.
"""

from __future__ import annotations

import base64
import email
import html
import imaplib
import json
import logging
import os
import re
import shutil
import smtplib
import tempfile
import threading
import unicodedata
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode, urlparse

import httpx

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.jarvis_brain import get_brain_dir

logger = logging.getLogger(__name__)

_GOOGLE_LOCK = threading.RLock()

GOOGLE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"
GOOGLE_GMAIL_API_BASE = "https://gmail.googleapis.com/gmail/v1/users/me"

GOOGLE_OAUTH_SCOPES: tuple[str, ...] = (
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.send",
)

DEFAULT_GOOGLE_CONFIG: dict[str, Any] = {
    "calendar_ical_url": "",
    "calendar_id": "primary",
    "gmail_email": "",
    "gmail_app_password": "",
    "oauth_client_id": "",
    "oauth_client_secret": "",
    "oauth_access_token": "",
    "oauth_refresh_token": "",
    "oauth_token_expiry": "",
    "oauth_scopes": [],
    "gmail_verified": False,
    "gmail_error": "",
    "calendar_verified": False,
    "calendar_error": "",
    "last_tested_at": "",
}

DEFAULT_CONNECTIONS_ENABLED: dict[str, bool] = {
    "gmail": True,
    "google_calendar": True,
    "second_brain": True,
    "spotify": True,
    "youtube": True,
    "weather": True,
    "windows_control": True,
}

_CONNECTIONS_METADATA: tuple[dict[str, str], ...] = (
    {
        "id": "gmail",
        "name": "Gmail",
        "category": "google",
        "description": "Ler, buscar e enviar e-mails com confirmação por voz.",
    },
    {
        "id": "google_calendar",
        "name": "Google Agenda",
        "category": "google",
        "description": "Consultar compromissos de hoje, próximos dias e criar eventos.",
    },
    {
        "id": "second_brain",
        "name": "Obsidian (Second Brain)",
        "category": "apps",
        "description": "Consultar notas do cofre pessoal e salvar aprendizados.",
    },
    {
        "id": "spotify",
        "name": "Spotify",
        "category": "apps",
        "description": "Buscar e tocar músicas, artistas, playlists e curtidas.",
    },
    {
        "id": "youtube",
        "name": "YouTube & Navegador",
        "category": "apps",
        "description": "Reproduzir vídeos, pesquisar na web e controlar abas.",
    },
    {
        "id": "weather",
        "name": "Clima",
        "category": "apps",
        "description": "Previsão do tempo e condições climáticas em tempo real.",
    },
    {
        "id": "windows_control",
        "name": "Windows & Visão de Tela",
        "category": "apps",
        "description": "Abrir apps, clicar com precisão, desenhar diagramas e digitar.",
    },
)

_SECRET_FIELDS: frozenset[str] = frozenset(
    {
        "calendar_ical_url",
        "gmail_app_password",
        "oauth_client_secret",
        "oauth_access_token",
        "oauth_refresh_token",
    }
)


# ---------------------------------------------------------------------------
# Timezone & config storage helpers
# ---------------------------------------------------------------------------


def _get_local_tz() -> timezone:
    """Return local Brazil timezone (-03:00) safely even when tzdata is absent."""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/Sao_Paulo")  # type: ignore[return-value]
    except Exception:
        return timezone(timedelta(hours=-3))


def _resolve_tzid(tzid: Optional[str], default_tz: Any) -> Any:
    if not tzid:
        return default_tz
    cleaned = tzid.strip().strip('"')
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(cleaned)
    except Exception:
        low = cleaned.lower()
        if "sao_paulo" in low or "brasilia" in low or "america/fortaleza" in low:
            return timezone(timedelta(hours=-3))
        if low in ("utc", "gmt", "etc/utc"):
            return timezone.utc
        return default_tz


def _config_path() -> Path:
    return get_brain_dir() / "google_workspace.json"


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd: Optional[int] = None
    tmp_name: Optional[str] = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fd = None
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _is_masked_placeholder(val: str) -> bool:
    s = val.strip()
    if not s:
        return False
    return set(s) <= {"*", "•"}


def _safe_url_host(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = urlparse(url)
        return parsed.netloc or ""
    except Exception:
        return ""


def _mask_preview(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 10:
        return s[:2] + "••••"
    return f"{s[:6]}••••{s[-4:]}"


def _connections_path() -> Path:
    return get_brain_dir() / "connections.json"


def _friendly_google_error(raw_err: str, *, service: str = "") -> str:
    """Translate raw Google IMAP/SMTP/iCal/OAuth errors into clear Portuguese guidance."""
    text = str(raw_err or "").strip()
    if not text:
        return "Erro desconhecido ao conectar com o Google."
    low = text.lower()

    if "application-specific password required" in low or "185833" in low:
        return (
            "O Google recusou sua senha comum. Ative a Verificação em 2 Etapas e gere uma "
            "Senha de App de 16 letras em myaccount.google.com/apppasswords "
            "(não use sua senha normal do Google)."
        )

    if (
        "authenticationfailed" in low
        or "invalid credentials" in low
        or "535" in low
        or "username and password not accepted" in low
        or "badcredentials" in low
    ):
        return (
            "E-mail ou Senha de App inválidos. Confira o e-mail e cole a Senha de App "
            "de 16 letras gerada no Google."
        )

    if service != "gmail" and (
        any(code in low for code in ("401", "403", "404"))
        or "não retornou um calendário ical" in low
        or "vcalendar" in low
    ):
        if service == "ical" or any(
            hint in low for hint in ("ical", ".ics", "calendar", "agenda", "vcalendar")
        ) or service == "":
            return (
                "Link iCal inválido ou expirado. Copie o 'Endereço secreto no formato iCal' "
                "nas Configurações da Google Agenda."
            )

    if any(
        tok in low
        for tok in ("timed out", "timeout", "getaddrinfo", "connection refused", "connecterror")
    ):
        return (
            "Não foi possível alcançar os servidores do Google. Verifique sua conexão "
            "com a internet."
        )

    if "invalid_grant" in low or "token has been expired or revoked" in low:
        return "Sessão OAuth2 do Google expirou ou foi revogada. Reconecte sua conta Google."

    return text


def load_google_config() -> dict[str, Any]:
    """Load persisted Google Workspace configuration (internal — contains secrets)."""
    with _GOOGLE_LOCK:
        result = dict(DEFAULT_GOOGLE_CONFIG)
        path = _config_path()
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in DEFAULT_GOOGLE_CONFIG:
                        if key in raw and raw[key] is not None:
                            result[key] = raw[key]
            except Exception as exc:
                logger.warning("Failed to load google_workspace.json: %s", exc)
        if not str(result.get("calendar_id") or "").strip():
            result["calendar_id"] = "primary"
        if not isinstance(result.get("oauth_scopes"), list):
            result["oauth_scopes"] = []
        result["gmail_verified"] = bool(result.get("gmail_verified", False))
        result["gmail_error"] = str(result.get("gmail_error") or "")
        result["calendar_verified"] = bool(result.get("calendar_verified", False))
        result["calendar_error"] = str(result.get("calendar_error") or "")
        result["last_tested_at"] = str(result.get("last_tested_at") or "")
        return result


def save_google_config(patch: dict[str, Any]) -> dict[str, Any]:
    """Update and persist Google Workspace config safely without clobbering masked secrets."""
    if not isinstance(patch, dict):
        raise ValueError("patch must be a dict")
    with _GOOGLE_LOCK:
        cfg = load_google_config()
        gmail_changed = False
        calendar_changed = False

        if patch.get("clear_calendar_ical_url") or patch.get("clear_ical_url"):
            cfg["calendar_ical_url"] = ""
            calendar_changed = True
        if patch.get("clear_gmail_app_password"):
            cfg["gmail_app_password"] = ""
            gmail_changed = True
        if patch.get("clear_oauth_client_secret"):
            cfg["oauth_client_secret"] = ""
        if patch.get("disconnect_oauth"):
            cfg["oauth_access_token"] = ""
            cfg["oauth_refresh_token"] = ""
            cfg["oauth_token_expiry"] = ""
            cfg["oauth_scopes"] = []
            gmail_changed = True
            calendar_changed = True

        # Support UI alias `ical_url` alongside `calendar_ical_url`
        normalized_patch = dict(patch)
        if "ical_url" in normalized_patch and "calendar_ical_url" not in normalized_patch:
            normalized_patch["calendar_ical_url"] = normalized_patch["ical_url"]

        for key in (
            "calendar_ical_url",
            "calendar_id",
            "gmail_email",
            "gmail_app_password",
            "oauth_client_id",
            "oauth_client_secret",
            "oauth_access_token",
            "oauth_refresh_token",
            "oauth_token_expiry",
        ):
            if key not in normalized_patch or normalized_patch[key] is None:
                continue
            val = str(normalized_patch[key]).strip()
            if key in _SECRET_FIELDS:
                # Preserve existing secret if UI submits empty string or masked placeholder
                if not val or _is_masked_placeholder(val):
                    continue
                if key == "gmail_app_password":
                    # Google formats 16-char app passwords in 4 groups separated by spaces
                    val = re.sub(r"\s+", "", val)
            if key == "calendar_id" and not val:
                val = "primary"
            if cfg.get(key) != val:
                if key in ("gmail_email", "gmail_app_password"):
                    gmail_changed = True
                elif key in ("calendar_ical_url", "calendar_id"):
                    calendar_changed = True
            cfg[key] = val

        if "oauth_scopes" in patch and isinstance(patch["oauth_scopes"], list):
            cfg["oauth_scopes"] = [str(s).strip() for s in patch["oauth_scopes"] if str(s).strip()]

        # Reset verification flags whenever credentials change (until explicitly re-verified)
        if gmail_changed:
            cfg["gmail_verified"] = False
            cfg["gmail_error"] = ""
        if calendar_changed:
            cfg["calendar_verified"] = False
            cfg["calendar_error"] = ""

        # Allow explicit persistence of verification fields (used by test_google_connections / OAuth)
        if "gmail_verified" in patch and patch["gmail_verified"] is not None:
            cfg["gmail_verified"] = bool(patch["gmail_verified"])
        if "gmail_error" in patch and patch["gmail_error"] is not None:
            cfg["gmail_error"] = str(patch["gmail_error"])
        if "calendar_verified" in patch and patch["calendar_verified"] is not None:
            cfg["calendar_verified"] = bool(patch["calendar_verified"])
        if "calendar_error" in patch and patch["calendar_error"] is not None:
            cfg["calendar_error"] = str(patch["calendar_error"])
        if "last_tested_at" in patch and patch["last_tested_at"] is not None:
            cfg["last_tested_at"] = str(patch["last_tested_at"])

        _atomic_write_json(_config_path(), cfg)
        return dict(cfg)


def get_public_google_status() -> dict[str, Any]:
    """Return strictly non-sensitive public connection status (NEVER leaks secrets/tokens)."""
    cfg = load_google_config()
    has_ical = bool(str(cfg.get("calendar_ical_url") or "").strip())
    gmail_email = str(cfg.get("gmail_email") or "").strip()
    has_app_pwd = bool(str(cfg.get("gmail_app_password") or "").strip())
    has_oauth_client = bool(
        str(cfg.get("oauth_client_id") or "").strip()
        and str(cfg.get("oauth_client_secret") or "").strip()
    )
    oauth_connected = bool(
        str(cfg.get("oauth_refresh_token") or "").strip()
        or str(cfg.get("oauth_access_token") or "").strip()
    )

    gmail_verified = bool(cfg.get("gmail_verified", False))
    gmail_error = str(cfg.get("gmail_error") or "")
    calendar_verified = bool(cfg.get("calendar_verified", False))
    calendar_error = str(cfg.get("calendar_error") or "")
    last_tested_at = str(cfg.get("last_tested_at") or "")

    if oauth_connected:
        calendar_method = "oauth2"
        gmail_method = "oauth2"
    else:
        calendar_method = "ical" if has_ical else "none"
        gmail_method = "app_password" if (gmail_email and has_app_pwd) else "none"

    gmail_configured = bool(oauth_connected or (bool(gmail_email) and has_app_pwd))
    calendar_configured = bool(oauth_connected or has_ical)

    # Honest connection flags: NEVER report connected unless OAuth2 OR verified!
    gmail_connected = bool(oauth_connected or (has_app_pwd and gmail_verified))
    calendar_connected = bool(oauth_connected or (has_ical and calendar_verified))

    ical_host = _safe_url_host(str(cfg.get("calendar_ical_url") or ""))
    ical_preview = f"https://{ical_host}/••••.ics" if has_ical and ical_host else ("••••.ics" if has_ical else "")

    return {
        "gmail_email": gmail_email,
        "calendar_id": str(cfg.get("calendar_id") or "primary"),
        "has_ical_url": has_ical,
        "ical_host": ical_host,
        "ical_url_preview": ical_preview,
        "has_app_password": has_app_pwd,
        "has_oauth_client": has_oauth_client,
        "oauth_client_id_preview": _mask_preview(str(cfg.get("oauth_client_id") or "")),
        "oauth_connected": oauth_connected,
        "calendar_configured": calendar_configured,
        "calendar_verified": calendar_verified,
        "calendar_error": calendar_error,
        "calendar_connected": calendar_connected,
        "calendar_method": calendar_method,
        "gmail_configured": gmail_configured,
        "gmail_verified": gmail_verified,
        "gmail_error": gmail_error,
        "gmail_connected": gmail_connected,
        "gmail_method": gmail_method,
        "last_tested_at": last_tested_at,
    }


# ---------------------------------------------------------------------------
# Gemini-style Connections Registry (<brain_dir>/connections.json)
# ---------------------------------------------------------------------------


def load_connections_state() -> dict[str, bool]:
    """Load persisted ON/OFF toggles for all Jarvis integrations."""
    with _GOOGLE_LOCK:
        state = dict(DEFAULT_CONNECTIONS_ENABLED)
        path = _connections_path()
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    source = raw.get("connections") if isinstance(raw.get("connections"), dict) else raw
                    for key in DEFAULT_CONNECTIONS_ENABLED:
                        if key in source and source[key] is not None:
                            state[key] = bool(source[key])
            except Exception as exc:
                logger.warning("Failed to load connections.json: %s", exc)
        return state


def save_connections_state(patch: dict[str, bool]) -> dict[str, bool]:
    """Persist ON/OFF toggle updates into ``<brain_dir>/connections.json``."""
    if not isinstance(patch, dict):
        raise ValueError("patch must be a dict")
    with _GOOGLE_LOCK:
        state = load_connections_state()
        for key, val in patch.items():
            if key in DEFAULT_CONNECTIONS_ENABLED and val is not None:
                state[key] = bool(val)
        _atomic_write_json(_connections_path(), state)
        return dict(state)


def _detect_second_brain_status() -> tuple[bool, str]:
    """Check whether the Obsidian vault exists and count notes quickly."""
    try:
        from openjarvis.tools.second_brain import get_vault_root

        vault_root = get_vault_root()
    except Exception:
        env_root = os.environ.get("JARVIS_SECOND_BRAIN_ROOT", "").strip()
        vault_root = (
            Path(env_root).expanduser()
            if env_root
            else Path.home() / "Obsidian"
        )

    if not vault_root.is_dir():
        return False, f"Pasta do cofre não encontrada ({vault_root})"

    note_count = 0
    try:
        for dirpath, dirnames, filenames in os.walk(vault_root):
            dirnames[:] = [
                d
                for d in dirnames
                if not d.startswith(".") and d.lower() not in ("node_modules", "__pycache__", ".obsidian", ".trash")
            ]
            for fn in filenames:
                if fn.lower().endswith(".md"):
                    note_count += 1
                    if note_count >= 5000:
                        break
            if note_count >= 5000:
                break
    except OSError:
        pass

    count_label = f"{note_count}+ notas" if note_count >= 5000 else f"{note_count} notas"
    return True, f"Cofre ativo ({count_label})"


def _detect_spotify_installed() -> tuple[bool, str]:
    """Check whether Spotify Desktop executable (classic or Microsoft Store) is installed on Windows."""
    appdata = os.environ.get("APPDATA", "")
    localappdata = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        os.path.join(appdata, "Spotify", "Spotify.exe") if appdata else "",
        os.path.join(localappdata, "Microsoft", "WindowsApps", "Spotify.exe") if localappdata else "",
        os.path.join(localappdata, "Spotify", "Spotify.exe") if localappdata else "",
        r"C:\Program Files\Spotify\Spotify.exe",
        r"C:\Program Files (x86)\Spotify\Spotify.exe",
        os.path.join(appdata, r"Microsoft\Windows\Start Menu\Programs\Spotify.lnk") if appdata else "",
    ]
    for path in candidates:
        if not path:
            continue
        try:
            # os.path.lexists also detects Windows Store AppExecLink reparse points
            if os.path.isfile(path) or os.path.lexists(path):
                return True, "Spotify Desktop instalado"
        except OSError:
            continue

    if shutil.which("Spotify.exe") or shutil.which("spotify"):
        return True, "Spotify Desktop instalado"

    return False, "Spotify Desktop não encontrado (usa Spotify Web)"


def get_all_connections_overview() -> dict[str, Any]:
    """Return structured status for all 7 integrations plus nested masked Google status."""
    enabled_map = load_connections_state()
    google = get_public_google_status()

    # Gmail status
    if google["gmail_connected"]:
        gmail_status = "connected"
        gmail_detail = (
            f"Conectado ({google['gmail_email']})"
            if google["gmail_email"]
            else "Conectado via Google OAuth2"
        )
        gmail_error = ""
    elif google["gmail_error"]:
        gmail_status = "error"
        gmail_detail = "Erro de autenticação no Gmail"
        gmail_error = google["gmail_error"]
    elif google["gmail_configured"]:
        gmail_status = "disconnected"
        gmail_detail = "Salvo, mas ainda não verificado"
        gmail_error = ""
    else:
        gmail_status = "disconnected"
        gmail_detail = "Não conectado"
        gmail_error = ""

    # Google Calendar status
    if google["calendar_connected"]:
        cal_status = "connected"
        cal_detail = (
            "Conectada via Google OAuth2 (leitura e criação)"
            if google["calendar_method"] == "oauth2"
            else "Link iCal verificado (leitura)"
        )
        cal_error = ""
    elif google["calendar_error"]:
        cal_status = "error"
        cal_detail = "Erro ao validar Google Agenda"
        cal_error = google["calendar_error"]
    elif google["calendar_configured"]:
        cal_status = "disconnected"
        cal_detail = "Salva, mas ainda não verificada"
        cal_error = ""
    else:
        cal_status = "disconnected"
        cal_detail = "Não conectada"
        cal_error = ""

    # Local & built-in integrations
    sb_exists, sb_detail = _detect_second_brain_status()
    spotify_installed, spotify_detail = _detect_spotify_installed()

    runtime_info: dict[str, dict[str, Any]] = {
        "gmail": {
            "connected": bool(google["gmail_connected"]),
            "status": gmail_status,
            "detail": gmail_detail,
            "error": gmail_error,
        },
        "google_calendar": {
            "connected": bool(google["calendar_connected"]),
            "status": cal_status,
            "detail": cal_detail,
            "error": cal_error,
        },
        "second_brain": {
            "connected": sb_exists,
            "status": "connected" if sb_exists else "disconnected",
            "detail": sb_detail,
            "error": "",
        },
        "spotify": {
            "connected": spotify_installed,
            "status": "connected" if spotify_installed else "ready",
            "detail": spotify_detail,
            "error": "",
        },
        "youtube": {
            "connected": True,
            "status": "ready",
            "detail": "Pronto via navegador padrão",
            "error": "",
        },
        "weather": {
            "connected": True,
            "status": "ready",
            "detail": "Previsão em tempo real pronta",
            "error": "",
        },
        "windows_control": {
            "connected": True,
            "status": "ready",
            "detail": "Apps, visão de tela, cliques e diagramas prontos",
            "error": "",
        },
    }

    connections: dict[str, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    for meta in _CONNECTIONS_METADATA:
        cid = meta["id"]
        info = runtime_info[cid]
        entry = {
            **meta,
            "enabled": bool(enabled_map.get(cid, True)),
            "connected": bool(info["connected"]),
            "status": info["status"],
            "detail": info["detail"],
            "error": info["error"],
        }
        connections[cid] = entry
        items.append(entry)

    return {
        "connections": connections,
        "items": items,
        "enabled": enabled_map,
        "google": google,
    }


# ---------------------------------------------------------------------------
# OAuth2 helpers
# ---------------------------------------------------------------------------


def build_oauth_start_url(redirect_uri: str, state: Optional[str] = None) -> str:
    """Build Google OAuth2 consent URL for Calendar + Gmail scopes."""
    cfg = load_google_config()
    client_id = str(cfg.get("oauth_client_id") or "").strip()
    if not client_id:
        raise ValueError(
            "OAuth2 Client ID não configurado. Salve Client ID e Client Secret primeiro."
        )
    params: dict[str, str] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(GOOGLE_OAUTH_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    if state:
        params["state"] = state
    return f"{GOOGLE_OAUTH_AUTH_URL}?{urlencode(params)}"


def exchange_oauth_code(code: str, redirect_uri: str) -> dict[str, Any]:
    """Exchange Google OAuth2 authorization code for tokens and persist them."""
    clean_code = str(code or "").strip()
    if not clean_code:
        raise ValueError("Código OAuth2 ausente.")
    cfg = load_google_config()
    client_id = str(cfg.get("oauth_client_id") or "").strip()
    client_secret = str(cfg.get("oauth_client_secret") or "").strip()
    if not client_id or not client_secret:
        raise ValueError("Configure OAuth2 Client ID e Client Secret antes de autenticar.")

    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "code": clean_code,
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Erro OAuth2 Google ({resp.status_code}): {resp.text[:300]}")

    payload = resp.json()
    access_token = str(payload.get("access_token") or "").strip()
    if not access_token:
        raise RuntimeError("Resposta OAuth2 do Google não retornou access_token.")

    refresh_token = str(payload.get("refresh_token") or "").strip()
    expires_in = int(payload.get("expires_in") or 3600)
    expiry_iso = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    raw_scope = str(payload.get("scope") or "").strip()
    scopes = [s for s in raw_scope.split() if s] if raw_scope else list(GOOGLE_OAUTH_SCOPES)

    patch: dict[str, Any] = {
        "oauth_access_token": access_token,
        "oauth_token_expiry": expiry_iso,
        "oauth_scopes": scopes,
        "gmail_verified": True,
        "gmail_error": "",
        "calendar_verified": True,
        "calendar_error": "",
        "last_tested_at": datetime.now(timezone.utc).isoformat(),
    }
    if refresh_token:
        patch["oauth_refresh_token"] = refresh_token
    save_google_config(patch)
    return get_public_google_status()


def _is_token_expired(expiry_iso: str, margin_seconds: int = 90) -> bool:
    if not expiry_iso:
        return True
    try:
        exp = datetime.fromisoformat(expiry_iso.replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= (exp - timedelta(seconds=margin_seconds))
    except Exception:
        return True


def _ensure_oauth_access_token(cfg: Optional[dict[str, Any]] = None) -> str:
    """Return a valid OAuth2 access token, refreshing automatically when expired."""
    current = cfg if cfg is not None else load_google_config()
    access_token = str(current.get("oauth_access_token") or "").strip()
    refresh_token = str(current.get("oauth_refresh_token") or "").strip()
    expiry_iso = str(current.get("oauth_token_expiry") or "").strip()

    if access_token and not _is_token_expired(expiry_iso):
        return access_token

    if not refresh_token:
        if access_token:
            return access_token
        raise RuntimeError("Conta Google OAuth2 não está conectada.")

    client_id = str(current.get("oauth_client_id") or "").strip()
    client_secret = str(current.get("oauth_client_secret") or "").strip()
    if not client_id or not client_secret:
        raise RuntimeError("Client ID ou Client Secret ausentes para renovar token OAuth2.")

    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            GOOGLE_OAUTH_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
    if resp.status_code >= 400:
        raise RuntimeError(
            f"Falha ao renovar token OAuth2 ({resp.status_code}): {resp.text[:250]}"
        )
    payload = resp.json()
    new_token = str(payload.get("access_token") or "").strip()
    if not new_token:
        raise RuntimeError("Renovação OAuth2 não retornou access_token.")
    expires_in = int(payload.get("expires_in") or 3600)
    new_expiry = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    save_google_config(
        {
            "oauth_access_token": new_token,
            "oauth_token_expiry": new_expiry,
        }
    )
    return new_token


# ---------------------------------------------------------------------------
# Pure-Python RFC-5545 iCal (.ics) Parser
# ---------------------------------------------------------------------------


def _unfold_ical_lines(ics_text: str) -> list[str]:
    """Unfold RFC-5545 folded lines (CRLF/LF followed by single space or tab)."""
    normalized = (ics_text or "").replace("\r\n", "\n").replace("\r", "\n")
    unfolded = re.sub(r"\n[ \t]", "", normalized)
    return unfolded.split("\n")


def _unescape_ical_text(value: str) -> str:
    """Unescape RFC-5545 text escapes (\\n, \\N, \\,, \\;, \\\\)."""
    if not value:
        return ""

    def _repl(match: re.Match[str]) -> str:
        ch = match.group(1)
        if ch in ("n", "N"):
            return "\n"
        return ch

    return re.sub(r"\\([nN,;\\])", _repl, value).strip()


def _parse_ical_datetime(
    raw_val: str,
    params: dict[str, str],
    local_tz: Any,
) -> tuple[Optional[datetime], bool]:
    """Parse iCal DATE or DATE-TIME into timezone-aware ``datetime`` + ``all_day`` flag."""
    val = (raw_val or "").strip()
    if not val:
        return None, False

    value_type = (params.get("VALUE") or "").upper()
    tzid = params.get("TZID")

    # All-day DATE: YYYYMMDD
    if value_type == "DATE" or (len(val) == 8 and val.isdigit()):
        try:
            d = datetime.strptime(val[:8], "%Y%m%d").date()
            return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=local_tz), True
        except ValueError:
            return None, False

    # DATE-TIME UTC: YYYYMMDDTHHMMSSZ
    if val.endswith("Z"):
        for fmt in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%MZ"):
            try:
                dt = datetime.strptime(val, fmt).replace(tzinfo=timezone.utc)
                return dt.astimezone(local_tz), False
            except ValueError:
                continue
        return None, False

    # DATE-TIME floating or TZID: YYYYMMDDTHHMMSS
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
        try:
            naive = datetime.strptime(val, fmt)
            src_tz = _resolve_tzid(tzid, local_tz)
            dt = naive.replace(tzinfo=src_tz).astimezone(local_tz)
            return dt, False
        except ValueError:
            continue

    return None, False


def _parse_ical_property_line(line: str) -> tuple[str, dict[str, str], str]:
    """Split an iCal property line into ``(name, params_dict, value)``."""
    colon_idx = -1
    in_quotes = False
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            colon_idx = idx
            break
    if colon_idx == -1:
        return "", {}, ""

    left = line[:colon_idx]
    value = line[colon_idx + 1 :]
    parts = left.split(";")
    name = parts[0].strip().upper()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            pk, pv = part.split("=", 1)
            params[pk.strip().upper()] = pv.strip().strip('"')
    return name, params, value


def parse_ical_events(
    ics_text: str,
    local_tz: Optional[Any] = None,
) -> list[dict[str, Any]]:
    """Parse VEVENT blocks from an RFC-5545 ``.ics`` payload cleanly in pure Python."""
    tz = local_tz if local_tz is not None else _get_local_tz()
    lines = _unfold_ical_lines(ics_text)
    events: list[dict[str, Any]] = []
    in_event = False
    current: dict[str, Any] = {}

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        upper = line.upper()
        if upper == "BEGIN:VEVENT":
            in_event = True
            current = {}
            continue
        if upper == "END:VEVENT":
            if in_event and current.get("start") is not None:
                status = str(current.get("status") or "").upper()
                if status != "CANCELLED":
                    start_dt: datetime = current["start"]
                    end_dt: Optional[datetime] = current.get("end")
                    events.append(
                        {
                            "uid": current.get("uid", ""),
                            "summary": current.get("summary") or "(Sem título)",
                            "start": start_dt,
                            "end": end_dt,
                            "start_iso": start_dt.isoformat(),
                            "end_iso": end_dt.isoformat() if end_dt else "",
                            "all_day": bool(current.get("all_day", False)),
                            "location": current.get("location", ""),
                            "description": current.get("description", ""),
                        }
                    )
            in_event = False
            current = {}
            continue

        if not in_event:
            continue

        prop_name, prop_params, prop_val = _parse_ical_property_line(line)
        if not prop_name:
            continue
        if prop_name == "DTSTART":
            dt, all_day = _parse_ical_datetime(prop_val, prop_params, tz)
            if dt is not None:
                current["start"] = dt
                current["all_day"] = all_day
        elif prop_name == "DTEND":
            dt, _ = _parse_ical_datetime(prop_val, prop_params, tz)
            if dt is not None:
                current["end"] = dt
        elif prop_name == "SUMMARY":
            current["summary"] = _unescape_ical_text(prop_val)
        elif prop_name == "LOCATION":
            current["location"] = _unescape_ical_text(prop_val)
        elif prop_name == "DESCRIPTION":
            current["description"] = _unescape_ical_text(prop_val)
        elif prop_name == "UID":
            current["uid"] = prop_val.strip()
        elif prop_name == "STATUS":
            current["status"] = prop_val.strip().upper()

    events.sort(key=lambda e: e["start"])
    return events


def _format_event_line(ev: dict[str, Any]) -> str:
    start_dt = ev.get("start")
    end_dt = ev.get("end")
    all_day = bool(ev.get("all_day"))
    if isinstance(start_dt, datetime):
        day_str = start_dt.strftime("%d/%m/%Y")
        if all_day:
            when = f"{day_str} (dia inteiro)"
        else:
            start_hm = start_dt.strftime("%H:%M")
            if isinstance(end_dt, datetime):
                end_hm = end_dt.strftime("%H:%M")
                when = f"{day_str} {start_hm}-{end_hm}"
            else:
                when = f"{day_str} {start_hm}"
    else:
        when = str(ev.get("start_iso") or "")

    summary = str(ev.get("summary") or "(Sem título)")
    loc = str(ev.get("location") or "").strip()
    loc_part = f" | Local: {loc}" if loc else ""
    return f"- {when} — {summary}{loc_part}"


def _parse_api_event_dt(raw_obj: dict[str, Any], local_tz: Any) -> tuple[Optional[datetime], bool]:
    if not isinstance(raw_obj, dict):
        return None, False
    if raw_obj.get("dateTime"):
        s = str(raw_obj["dateTime"]).replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=local_tz)
            return dt.astimezone(local_tz), False
        except ValueError:
            return None, False
    if raw_obj.get("date"):
        try:
            d = date.fromisoformat(str(raw_obj["date"])[:10])
            return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=local_tz), True
        except ValueError:
            return None, False
    return None, False


def _normalize_iso_for_calendar(iso_str: str, local_tz: Any) -> tuple[str, bool]:
    """Return ``(normalized_iso, is_date_only)`` ensuring timezone offset on datetimes."""
    s = str(iso_str or "").strip()
    if not s:
        raise ValueError("Data/hora não informada.")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s, True
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz)
    return dt.isoformat(), False


# ---------------------------------------------------------------------------
# Google Calendar Operations
# ---------------------------------------------------------------------------


def _calendar_fetch_ical_events(ical_url: str) -> list[dict[str, Any]]:
    with httpx.Client(timeout=15.0, follow_redirects=True) as client:
        resp = client.get(ical_url)
    if resp.status_code >= 400:
        raise RuntimeError(f"Erro ao baixar iCal ({resp.status_code}). Verifique a URL secreta.")
    text = resp.text
    if "BEGIN:VCALENDAR" not in text.upper():
        raise RuntimeError("A URL informada não retornou um calendário iCal (.ics) válido.")
    return parse_ical_events(text)


def _calendar_oauth_list_events(
    cfg: dict[str, Any],
    *,
    time_min: Optional[datetime] = None,
    time_max: Optional[datetime] = None,
    query: Optional[str] = None,
    max_results: int = 25,
) -> list[dict[str, Any]]:
    token = _ensure_oauth_access_token(cfg)
    cal_id = quote(str(cfg.get("calendar_id") or "primary"), safe="")
    url = f"{GOOGLE_CALENDAR_API_BASE}/calendars/{cal_id}/events"
    params: dict[str, Any] = {
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": max(1, min(50, int(max_results))),
    }
    if time_min is not None:
        params["timeMin"] = time_min.astimezone(timezone.utc).isoformat()
    if time_max is not None:
        params["timeMax"] = time_max.astimezone(timezone.utc).isoformat()
    if query:
        params["q"] = query

    with httpx.Client(timeout=15.0) as client:
        resp = client.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Erro Google Calendar API ({resp.status_code}): {resp.text[:250]}")

    local_tz = _get_local_tz()
    items = resp.json().get("items") or []
    events: list[dict[str, Any]] = []
    for item in items:
        if str(item.get("status") or "").lower() == "cancelled":
            continue
        start_dt, all_day = _parse_api_event_dt(item.get("start") or {}, local_tz)
        end_dt, _ = _parse_api_event_dt(item.get("end") or {}, local_tz)
        events.append(
            {
                "uid": str(item.get("id") or ""),
                "summary": str(item.get("summary") or "(Sem título)"),
                "start": start_dt,
                "end": end_dt,
                "start_iso": start_dt.isoformat() if start_dt else "",
                "end_iso": end_dt.isoformat() if end_dt else "",
                "all_day": all_day,
                "location": str(item.get("location") or ""),
                "description": str(item.get("description") or ""),
                "html_link": str(item.get("htmlLink") or ""),
            }
        )
    return events


def _calendar_oauth_create_event(
    cfg: dict[str, Any],
    *,
    summary: str,
    start_iso: str,
    end_iso: str = "",
    description: str = "",
    location: str = "",
) -> dict[str, Any]:
    token = _ensure_oauth_access_token(cfg)
    local_tz = _get_local_tz()
    start_norm, is_date_only = _normalize_iso_for_calendar(start_iso, local_tz)

    if end_iso.strip():
        end_norm, end_date_only = _normalize_iso_for_calendar(end_iso, local_tz)
    elif is_date_only:
        d = date.fromisoformat(start_norm) + timedelta(days=1)
        end_norm = d.isoformat()
        end_date_only = True
    else:
        dt_start = datetime.fromisoformat(start_norm)
        end_norm = (dt_start + timedelta(hours=1)).isoformat()
        end_date_only = False

    body: dict[str, Any] = {
        "summary": summary.strip(),
        "start": {"date": start_norm} if is_date_only else {"dateTime": start_norm},
        "end": {"date": end_norm} if end_date_only else {"dateTime": end_norm},
    }
    if description.strip():
        body["description"] = description.strip()
    if location.strip():
        body["location"] = location.strip()

    cal_id = quote(str(cfg.get("calendar_id") or "primary"), safe="")
    url = f"{GOOGLE_CALENDAR_API_BASE}/calendars/{cal_id}/events"
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=body,
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Erro ao criar evento ({resp.status_code}): {resp.text[:250]}")
    created = resp.json()
    return {
        "id": str(created.get("id") or ""),
        "summary": str(created.get("summary") or summary),
        "start_iso": start_norm,
        "end_iso": end_norm,
        "html_link": str(created.get("htmlLink") or ""),
    }


@ToolRegistry.register("google_calendar")
class GoogleCalendarTool(BaseTool):
    """Read upcoming events, search calendar, or create events in Google Calendar."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="google_calendar",
            description=(
                "Consulta e gerencia a Google Agenda do usuário: compromissos de hoje, "
                "próximos dias, busca por palavra-chave, criação de eventos (via OAuth2) "
                "e status da conexão."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["today", "upcoming", "search", "create_event", "status"],
                        "description": "Ação: today, upcoming, search, create_event ou status.",
                    },
                    "days": {
                        "type": "integer",
                        "description": "Quantidade de dias à frente para 'upcoming' (padrão 7).",
                        "minimum": 1,
                        "maximum": 60,
                    },
                    "query": {
                        "type": "string",
                        "description": "Termo de busca para action='search'.",
                    },
                    "summary": {
                        "type": "string",
                        "description": "Título do evento para action='create_event'.",
                    },
                    "start_iso": {
                        "type": "string",
                        "description": "Data/hora de início ISO 8601 (ex.: 2026-12-11T15:00:00-03:00 ou 2026-12-11).",
                    },
                    "end_iso": {
                        "type": "string",
                        "description": "Data/hora de término ISO 8601 (opcional; padrão +1 hora).",
                    },
                    "description": {
                        "type": "string",
                        "description": "Descrição opcional do evento.",
                    },
                    "location": {
                        "type": "string",
                        "description": "Local opcional do evento.",
                    },
                },
                "required": ["action"],
            },
            category="google",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "").strip().lower()
        status = get_public_google_status()

        if action == "status":
            if status["calendar_connected"]:
                msg = f"Google Agenda conectada via {status['calendar_method']}."
            elif status["calendar_error"]:
                msg = f"Google Agenda com erro de conexão: {status['calendar_error']}"
            else:
                msg = (
                    "Google Agenda não conectada. Cole o link secreto iCal (.ics) ou conecte "
                    "OAuth2 na página Conexões."
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=msg,
                metadata=status,
            )

        cfg = load_google_config()
        method = status["calendar_method"]
        if method == "none":
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=(
                    "Google Agenda não configurada. Configure o link secreto iCal (.ics) ou "
                    "conecte sua conta Google OAuth2 na página Conexões."
                ),
            )

        local_tz = _get_local_tz()
        now = datetime.now(local_tz)
        today_start = datetime(now.year, now.month, now.day, 0, 0, 0, tzinfo=local_tz)
        today_end = today_start + timedelta(days=1)

        try:
            if action == "create_event":
                if method != "oauth2":
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=False,
                        content=(
                            "Criar eventos requer conexão Google OAuth2 (o link iCal é somente "
                            "leitura). Conecte sua conta Google em Cérebro & Skills -> Conexões."
                        ),
                    )
                summary = str(params.get("summary") or "").strip()
                start_iso = str(params.get("start_iso") or "").strip()
                if not summary or not start_iso:
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=False,
                        content="Informe 'summary' (título) e 'start_iso' (data/hora) para criar o evento.",
                    )
                created = _calendar_oauth_create_event(
                    cfg,
                    summary=summary,
                    start_iso=start_iso,
                    end_iso=str(params.get("end_iso") or ""),
                    description=str(params.get("description") or ""),
                    location=str(params.get("location") or ""),
                )
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content=f"Evento '{created['summary']}' criado em {created['start_iso']}.",
                    metadata=created,
                )

            if action == "today":
                if method == "oauth2":
                    events = _calendar_oauth_list_events(
                        cfg, time_min=today_start, time_max=today_end, max_results=25
                    )
                else:
                    all_events = _calendar_fetch_ical_events(cfg["calendar_ical_url"])
                    events = [
                        e
                        for e in all_events
                        if e["start"] < today_end
                        and (e["end"] or (e["start"] + timedelta(minutes=1))) > today_start
                    ]
                if not events:
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=True,
                        content="Nenhum compromisso encontrado para hoje.",
                        metadata={"count": 0, "method": method},
                    )
                lines = [_format_event_line(e) for e in events[:20]]
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content=f"Compromissos de hoje ({len(events)}):\n" + "\n".join(lines),
                    metadata={"count": len(events), "method": method},
                )

            if action == "upcoming":
                try:
                    days = max(1, min(60, int(params.get("days") or 7)))
                except (TypeError, ValueError):
                    days = 7
                window_end = today_start + timedelta(days=days + 1)
                if method == "oauth2":
                    events = _calendar_oauth_list_events(
                        cfg, time_min=now, time_max=window_end, max_results=25
                    )
                else:
                    all_events = _calendar_fetch_ical_events(cfg["calendar_ical_url"])
                    events = [
                        e
                        for e in all_events
                        if e["start"] < window_end
                        and (e["end"] or (e["start"] + timedelta(minutes=1))) >= now
                    ]
                if not events:
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=True,
                        content=f"Nenhum compromisso nos próximos {days} dias.",
                        metadata={"count": 0, "days": days, "method": method},
                    )
                lines = [_format_event_line(e) for e in events[:20]]
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content=f"Próximos compromissos ({days} dias):\n" + "\n".join(lines),
                    metadata={"count": len(events), "days": days, "method": method},
                )

            if action == "search":
                query = str(params.get("query") or "").strip()
                if not query:
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=False,
                        content="Informe 'query' para buscar na agenda.",
                    )
                if method == "oauth2":
                    events = _calendar_oauth_list_events(
                        cfg,
                        time_min=today_start - timedelta(days=30),
                        query=query,
                        max_results=20,
                    )
                else:
                    all_events = _calendar_fetch_ical_events(cfg["calendar_ical_url"])
                    needle = _strip_accents(query).lower()
                    events = [
                        e
                        for e in all_events
                        if needle in _strip_accents(
                            f"{e.get('summary', '')} {e.get('description', '')} {e.get('location', '')}"
                        ).lower()
                    ]
                if not events:
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=True,
                        content=f"Nenhum compromisso encontrado para '{query}'.",
                        metadata={"count": 0, "query": query, "method": method},
                    )
                lines = [_format_event_line(e) for e in events[:15]]
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content=f"Compromissos encontrados para '{query}':\n" + "\n".join(lines),
                    metadata={"count": len(events), "query": query, "method": method},
                )

            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Ação inválida para google_calendar: '{action}'.",
            )
        except Exception as exc:
            friendly = _friendly_google_error(
                str(exc), service="ical" if method == "ical" else "calendar"
            )
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Erro ao acessar Google Agenda: {friendly}",
            )


# ---------------------------------------------------------------------------
# Gmail helpers (RFC-2047 header decoding, body extraction, IMAP/SMTP, OAuth2)
# ---------------------------------------------------------------------------


def _decode_mime_header(raw_header: Optional[str]) -> str:
    if not raw_header:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw_header):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _html_to_plain(raw_html: str) -> str:
    cleaned = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
    cleaned = re.sub(r"(?i)<br\s*/?>", "\n", cleaned)
    cleaned = re.sub(r"(?i)</p\s*>", "\n", cleaned)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _extract_email_body(msg: email.message.Message) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            cdisp = str(part.get("Content-Disposition") or "").lower()
            if "attachment" in cdisp:
                continue
            ctype = part.get_content_type().lower()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if msg.get_content_type().lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    if plain_parts:
        text = "\n".join(p.strip() for p in plain_parts if p.strip()).strip()
    elif html_parts:
        text = _html_to_plain("\n".join(html_parts))
    else:
        text = ""
    return text[:2500]


def _imap_connect(email_addr: str, app_password: str) -> imaplib.IMAP4_SSL:
    imap = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=15)
    imap.login(email_addr, app_password)
    return imap


def _imap_list_messages(
    cfg: dict[str, Any],
    *,
    mode: str,
    query: str = "",
    limit: int = 5,
) -> list[dict[str, str]]:
    email_addr = str(cfg.get("gmail_email") or "").strip()
    app_pwd = str(cfg.get("gmail_app_password") or "").strip()
    imap = _imap_connect(email_addr, app_pwd)
    try:
        imap.select("INBOX", readonly=True)
        filter_local = False
        if mode == "unread":
            status, data = imap.search(None, "UNSEEN")
        elif mode == "search" and query.strip():
            safe_ascii = query.strip().replace('"', "")
            try:
                safe_ascii.encode("ascii")
                status, data = imap.search(
                    None, f'(OR SUBJECT "{safe_ascii}" FROM "{safe_ascii}")'
                )
            except Exception:
                status, data = imap.search(None, "ALL")
                filter_local = True
        else:
            status, data = imap.search(None, "ALL")

        if status != "OK" or not data or not data[0]:
            return []

        ids = data[0].split()
        ids.reverse()  # newest first
        scan_ids = ids[:40] if filter_local else ids[:limit]
        needle = _strip_accents(query).lower()
        results: list[dict[str, str]] = []

        for raw_id in scan_ids:
            mid = raw_id.decode("ascii", errors="ignore")
            st, fetched = imap.fetch(
                raw_id, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)])"
            )
            if st != "OK" or not fetched:
                continue
            header_bytes = b""
            for item in fetched:
                if isinstance(item, tuple) and len(item) >= 2:
                    header_bytes = item[1]
                    break
            if not header_bytes:
                continue
            msg = email.message_from_bytes(header_bytes)
            subj = _decode_mime_header(msg.get("Subject")) or "(Sem assunto)"
            sender = _decode_mime_header(msg.get("From"))
            date_str = _decode_mime_header(msg.get("Date"))
            if filter_local and needle:
                if needle not in _strip_accents(f"{subj} {sender}").lower():
                    continue
            results.append(
                {
                    "id": mid,
                    "subject": subj,
                    "from": sender,
                    "date": date_str,
                }
            )
            if len(results) >= limit:
                break
        return results
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def _imap_read_message(cfg: dict[str, Any], message_id: str) -> dict[str, str]:
    email_addr = str(cfg.get("gmail_email") or "").strip()
    app_pwd = str(cfg.get("gmail_app_password") or "").strip()
    imap = _imap_connect(email_addr, app_pwd)
    try:
        imap.select("INBOX", readonly=True)
        st, fetched = imap.fetch(message_id.encode("ascii"), "(RFC822)")
        if st != "OK" or not fetched:
            raise RuntimeError(f"Mensagem '{message_id}' não encontrada no Gmail.")
        raw_bytes = b""
        for item in fetched:
            if isinstance(item, tuple) and len(item) >= 2:
                raw_bytes = item[1]
                break
        if not raw_bytes:
            raise RuntimeError(f"Não foi possível ler a mensagem '{message_id}'.")
        msg = email.message_from_bytes(raw_bytes)
        return {
            "id": message_id,
            "subject": _decode_mime_header(msg.get("Subject")) or "(Sem assunto)",
            "from": _decode_mime_header(msg.get("From")),
            "to": _decode_mime_header(msg.get("To")),
            "date": _decode_mime_header(msg.get("Date")),
            "body": _extract_email_body(msg),
        }
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def _smtp_send_email(
    cfg: dict[str, Any],
    *,
    to: str,
    subject: str,
    body: str,
) -> None:
    email_addr = str(cfg.get("gmail_email") or "").strip()
    app_pwd = str(cfg.get("gmail_app_password") or "").strip()
    msg = EmailMessage()
    msg["From"] = email_addr
    msg["To"] = to.strip()
    msg["Subject"] = subject.strip()
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as smtp:
        smtp.login(email_addr, app_pwd)
        smtp.send_message(msg)


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_gmail_api_body(payload: dict[str, Any]) -> str:
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def _walk(node: dict[str, Any]) -> None:
        mime = str(node.get("mimeType") or "").lower()
        body_data = (node.get("body") or {}).get("data")
        if body_data:
            decoded = _decode_b64url(str(body_data))
            if mime == "text/plain":
                plain_parts.append(decoded)
            elif mime == "text/html":
                html_parts.append(decoded)
        for child in node.get("parts") or []:
            if isinstance(child, dict):
                _walk(child)

    _walk(payload)
    if plain_parts:
        return "\n".join(p.strip() for p in plain_parts if p.strip()).strip()[:2500]
    if html_parts:
        return _html_to_plain("\n".join(html_parts))[:2500]
    return ""


def _gmail_oauth_list_messages(
    cfg: dict[str, Any],
    *,
    q: str = "",
    limit: int = 5,
) -> list[dict[str, str]]:
    token = _ensure_oauth_access_token(cfg)
    headers = {"Authorization": f"Bearer {token}"}
    params: dict[str, Any] = {"maxResults": max(1, min(20, int(limit)))}
    if q.strip():
        params["q"] = q.strip()

    with httpx.Client(timeout=15.0) as client:
        resp = client.get(f"{GOOGLE_GMAIL_API_BASE}/messages", headers=headers, params=params)
        if resp.status_code >= 400:
            raise RuntimeError(f"Erro Gmail API ({resp.status_code}): {resp.text[:250]}")
        msg_refs = resp.json().get("messages") or []
        results: list[dict[str, str]] = []
        for ref in msg_refs[:limit]:
            mid = str(ref.get("id") or "")
            if not mid:
                continue
            detail = client.get(
                f"{GOOGLE_GMAIL_API_BASE}/messages/{mid}",
                headers=headers,
                params=[
                    ("format", "metadata"),
                    ("metadataHeaders", "Subject"),
                    ("metadataHeaders", "From"),
                    ("metadataHeaders", "Date"),
                ],
            )
            if detail.status_code >= 400:
                continue
            data = detail.json()
            hdrs = {
                str(h.get("name") or "").lower(): str(h.get("value") or "")
                for h in ((data.get("payload") or {}).get("headers") or [])
            }
            results.append(
                {
                    "id": mid,
                    "subject": hdrs.get("subject") or "(Sem assunto)",
                    "from": hdrs.get("from") or "",
                    "date": hdrs.get("date") or "",
                    "snippet": str(data.get("snippet") or ""),
                }
            )
        return results


def _gmail_oauth_read_message(cfg: dict[str, Any], message_id: str) -> dict[str, str]:
    token = _ensure_oauth_access_token(cfg)
    with httpx.Client(timeout=15.0) as client:
        resp = client.get(
            f"{GOOGLE_GMAIL_API_BASE}/messages/{quote(message_id, safe='')}",
            headers={"Authorization": f"Bearer {token}"},
            params={"format": "full"},
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Erro ao ler mensagem ({resp.status_code}): {resp.text[:250]}")
    data = resp.json()
    payload = data.get("payload") or {}
    hdrs = {
        str(h.get("name") or "").lower(): str(h.get("value") or "")
        for h in (payload.get("headers") or [])
    }
    body = _extract_gmail_api_body(payload) or str(data.get("snippet") or "")
    return {
        "id": message_id,
        "subject": hdrs.get("subject") or "(Sem assunto)",
        "from": hdrs.get("from") or "",
        "to": hdrs.get("to") or "",
        "date": hdrs.get("date") or "",
        "body": body,
    }


def _gmail_oauth_send_email(
    cfg: dict[str, Any],
    *,
    to: str,
    subject: str,
    body: str,
) -> dict[str, Any]:
    token = _ensure_oauth_access_token(cfg)
    msg = EmailMessage()
    msg["To"] = to.strip()
    msg["Subject"] = subject.strip()
    if cfg.get("gmail_email"):
        msg["From"] = str(cfg["gmail_email"]).strip()
    msg.set_content(body)
    raw_b64 = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(
            f"{GOOGLE_GMAIL_API_BASE}/messages/send",
            headers={"Authorization": f"Bearer {token}"},
            json={"raw": raw_b64},
        )
    if resp.status_code >= 400:
        raise RuntimeError(f"Erro ao enviar e-mail ({resp.status_code}): {resp.text[:250]}")
    return resp.json()


def _parse_confirmed_strict(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() == "true"
    return False


@ToolRegistry.register("gmail")
class GmailTool(BaseTool):
    """Read, search, and send Gmail messages (requires explicit confirmation to send)."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="gmail",
            description=(
                "Lê, busca e envia e-mails no Gmail do usuário. "
                "REGRA OBRIGATÓRIA: para send_email, SEMPRE chame primeiro com confirmed=false "
                "para gerar a prévia e peça confirmação explícita por voz antes de chamar com confirmed=true."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["unread", "recent", "search", "read", "send_email", "status"],
                        "description": "Ação: unread, recent, search, read, send_email ou status.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Termo de busca para action='search'.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Número máximo de e-mails a listar (padrão 5).",
                        "minimum": 1,
                        "maximum": 20,
                    },
                    "message_id": {
                        "type": "string",
                        "description": "ID da mensagem retornado pela listagem para action='read'.",
                    },
                    "to": {
                        "type": "string",
                        "description": "Endereço de e-mail do destinatário para action='send_email'.",
                    },
                    "subject": {
                        "type": "string",
                        "description": "Assunto do e-mail para action='send_email'.",
                    },
                    "body": {
                        "type": "string",
                        "description": "Corpo da mensagem para action='send_email'.",
                    },
                    "confirmed": {
                        "type": "boolean",
                        "description": "OBRIGATÓRIO manter false na primeira chamada de send_email; só passe true após o usuário confirmar em voz alta.",
                    },
                },
                "required": ["action"],
            },
            category="google",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "").strip().lower()
        status = get_public_google_status()

        if action == "status":
            if status["gmail_connected"]:
                msg = f"Gmail conectado via {status['gmail_method']} ({status['gmail_email'] or 'OAuth2'})."
            elif status["gmail_error"]:
                msg = f"Gmail com erro de autenticação: {status['gmail_error']}"
            else:
                msg = (
                    "Gmail não conectado. Informe seu e-mail + Senha de App de 16 letras ou "
                    "conecte OAuth2 na página Conexões."
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=msg,
                metadata=status,
            )

        # MANDATORY SAFETY RULE: Always block send_email when confirmed=False (even before credential check!)
        if action == "send_email":
            to = str(params.get("to") or "").strip()
            subject = str(params.get("subject") or "").strip()
            body = str(params.get("body") or "").strip()
            confirmed = _parse_confirmed_strict(params.get("confirmed", False))

            if not to or not subject or not body:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content="Para enviar e-mail, informe 'to' (destinatário), 'subject' (assunto) e 'body' (mensagem).",
                    metadata={"sent": False, "confirmed": False},
                )

            if not confirmed:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content=(
                        "ENVIO BLOQUEADO — CONFIRMAÇÃO OBRIGATÓRIA:\n"
                        f"Para: {to}\n"
                        f"Assunto: {subject}\n"
                        f"Mensagem: {body}\n\n"
                        "NENHUM e-mail foi enviado ainda. Leia o resumo acima ao usuário e peça "
                        "confirmação explícita por voz antes de chamar "
                        "gmail(action='send_email', ..., confirmed=True)."
                    ),
                    metadata={
                        "sent": False,
                        "confirmed": False,
                        "needs_confirmation": True,
                        "to": to,
                        "subject": subject,
                        "body": body,
                    },
                )

        cfg = load_google_config()
        method = status["gmail_method"]
        if method == "none":
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=(
                    "Gmail não configurado. Informe seu e-mail Gmail e Senha de App do Google "
                    "(ou conecte OAuth2) em Cérebro & Skills -> Conexões."
                ),
            )

        try:
            limit = max(1, min(20, int(params.get("limit") or 5)))
        except (TypeError, ValueError):
            limit = 5

        try:
            if action == "send_email":
                to = str(params.get("to") or "").strip()
                subject = str(params.get("subject") or "").strip()
                body = str(params.get("body") or "").strip()
                if method == "oauth2":
                    res = _gmail_oauth_send_email(cfg, to=to, subject=subject, body=body)
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=True,
                        content=f"E-mail enviado para {to} com assunto '{subject}'.",
                        metadata={"sent": True, "method": "oauth2", "id": res.get("id", "")},
                    )
                _smtp_send_email(cfg, to=to, subject=subject, body=body)
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content=f"E-mail enviado para {to} com assunto '{subject}'.",
                    metadata={"sent": True, "method": "app_password"},
                )

            if action in ("unread", "recent", "search"):
                query = str(params.get("query") or "").strip()
                if action == "search" and not query:
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=False,
                        content="Informe 'query' para pesquisar e-mails.",
                    )
                if method == "oauth2":
                    q = "is:unread" if action == "unread" else (query if action == "search" else "")
                    msgs = _gmail_oauth_list_messages(cfg, q=q, limit=limit)
                else:
                    msgs = _imap_list_messages(cfg, mode=action, query=query, limit=limit)

                if not msgs:
                    label = {
                        "unread": "Nenhum e-mail não lido.",
                        "recent": "Nenhum e-mail recente encontrado.",
                        "search": f"Nenhum e-mail encontrado para '{query}'.",
                    }[action]
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=True,
                        content=label,
                        metadata={"count": 0, "method": method},
                    )
                lines = [
                    f"- [id:{m['id']}] De: {m['from']} | Assunto: {m['subject']} | Data: {m['date']}"
                    for m in msgs
                ]
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content=f"E-mails ({len(msgs)}):\n" + "\n".join(lines),
                    metadata={"count": len(msgs), "method": method, "messages": msgs},
                )

            if action == "read":
                message_id = str(params.get("message_id") or "").strip()
                if not message_id:
                    return ToolResult(
                        tool_name=self.spec.name,
                        success=False,
                        content="Informe 'message_id' para ler o conteúdo do e-mail.",
                    )
                if method == "oauth2":
                    msg = _gmail_oauth_read_message(cfg, message_id)
                else:
                    msg = _imap_read_message(cfg, message_id)
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content=(
                        f"De: {msg['from']}\n"
                        f"Assunto: {msg['subject']}\n"
                        f"Data: {msg['date']}\n\n"
                        f"{msg['body'] or '(sem texto legível)'}"
                    ),
                    metadata=msg,
                )

            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Ação inválida para gmail: '{action}'.",
            )
        except Exception as exc:
            friendly = _friendly_google_error(str(exc), service="gmail")
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Erro ao acessar Gmail: {friendly}",
            )


# ---------------------------------------------------------------------------
# Connection tester for Settings / Conexões UI
# ---------------------------------------------------------------------------


def test_google_connections() -> dict[str, dict[str, Any]]:
    """Test configured Google Calendar & Gmail connections and persist verified status."""
    cfg = load_google_config()
    status = get_public_google_status()

    # 1. Test Calendar
    cal_method = status["calendar_method"]
    cal_verified = False
    cal_error = ""
    if cal_method == "none":
        cal_res = {
            "ok": False,
            "method": "none",
            "message": "Agenda não configurada (cole o link secreto iCal .ics ou conecte OAuth2).",
        }
    elif cal_method == "oauth2":
        try:
            events = _calendar_oauth_list_events(
                cfg,
                time_min=datetime.now(timezone.utc),
                time_max=datetime.now(timezone.utc) + timedelta(days=7),
                max_results=5,
            )
            cal_verified = True
            cal_res = {
                "ok": True,
                "method": "oauth2",
                "message": f"Google Agenda OAuth2 conectada ({len(events)} eventos próximos encontrados).",
            }
        except Exception as exc:
            cal_error = _friendly_google_error(str(exc), service="calendar")
            cal_res = {
                "ok": False,
                "method": "oauth2",
                "message": cal_error,
            }
    else:
        try:
            events = _calendar_fetch_ical_events(cfg["calendar_ical_url"])
            cal_verified = True
            cal_res = {
                "ok": True,
                "method": "ical",
                "message": f"Link iCal válido ({len(events)} eventos carregados).",
            }
        except Exception as exc:
            cal_error = _friendly_google_error(str(exc), service="ical")
            cal_res = {
                "ok": False,
                "method": "ical",
                "message": cal_error,
            }

    # 2. Test Gmail
    gmail_method = status["gmail_method"]
    gmail_verified = False
    gmail_error = ""
    if gmail_method == "none":
        gmail_res = {
            "ok": False,
            "method": "none",
            "message": "Gmail não configurado (informe e-mail + Senha de App de 16 letras ou conecte OAuth2).",
        }
    elif gmail_method == "oauth2":
        try:
            msgs = _gmail_oauth_list_messages(cfg, limit=1)
            gmail_verified = True
            gmail_res = {
                "ok": True,
                "method": "oauth2",
                "message": f"Gmail OAuth2 conectado ({len(msgs)} mensagem recente verificada).",
            }
        except Exception as exc:
            gmail_error = _friendly_google_error(str(exc), service="gmail")
            gmail_res = {
                "ok": False,
                "method": "oauth2",
                "message": gmail_error,
            }
    else:
        try:
            imap = _imap_connect(cfg["gmail_email"], cfg["gmail_app_password"])
            try:
                imap.select("INBOX", readonly=True)
            finally:
                try:
                    imap.logout()
                except Exception:
                    pass
            gmail_verified = True
            gmail_res = {
                "ok": True,
                "method": "app_password",
                "message": f"Gmail IMAP conectado com sucesso ({cfg['gmail_email']}).",
            }
        except Exception as exc:
            gmail_error = _friendly_google_error(str(exc), service="gmail")
            gmail_res = {
                "ok": False,
                "method": "app_password",
                "message": gmail_error,
            }

    tested_at = datetime.now(timezone.utc).isoformat()
    save_google_config(
        {
            "calendar_verified": cal_verified,
            "calendar_error": cal_error,
            "gmail_verified": gmail_verified,
            "gmail_error": gmail_error,
            "last_tested_at": tested_at,
        }
    )

    return {"calendar": cal_res, "gmail": gmail_res}


__all__ = [
    "GOOGLE_OAUTH_SCOPES",
    "DEFAULT_GOOGLE_CONFIG",
    "DEFAULT_CONNECTIONS_ENABLED",
    "_friendly_google_error",
    "load_google_config",
    "save_google_config",
    "get_public_google_status",
    "load_connections_state",
    "save_connections_state",
    "get_all_connections_overview",
    "build_oauth_start_url",
    "exchange_oauth_code",
    "parse_ical_events",
    "test_google_connections",
    "GoogleCalendarTool",
    "GmailTool",
]
