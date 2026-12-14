"""Malleable Personality, Error Learning & Skills Brain for OpenJarvis (J.A.R.V.I.S.).

Stores user-customizable assistant personality (``personality.json``), learned
lessons / error corrections (``lessons.json``), and Markdown skills
(``skills/<slug>/SKILL.md`` plus optional read-only Obsidian vault skills under
``<JARVIS_SECOND_BRAIN_ROOT>/.agents/skills``) inside ``JARVIS_BRAIN_DIR`` (default ``~/.openjarvis``).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

ENV_BRAIN_DIR = "JARVIS_BRAIN_DIR"
ENV_SECOND_BRAIN_ROOT = "JARVIS_SECOND_BRAIN_ROOT"
DEFAULT_SECOND_BRAIN_ROOT = os.path.join(os.path.expanduser("~"), "Obsidian")

_BRAIN_LOCK = threading.RLock()

# ---------------------------------------------------------------------------
# Personality configuration
# ---------------------------------------------------------------------------

VALID_TONES: dict[str, str] = {
    "stark": "elegante, preciso, espirituoso e educado, estilo Tony Stark / J.A.R.V.I.S.",
    "descontraido": "amigável, natural, leve e brasileiro casual",
    "direto": "ultra-objetivo, sem rodeios, foco total em resposta e ação",
    "engracado": "leve, bem-humorado, espirituoso e divertido sem perder precisão",
    "mentor": "didático, paciente, estruturado e encorajador",
}

VALID_VERBOSITY: dict[str, str] = {
    "curto": "curto e direto (1 a 2 frases rápidas)",
    "equilibrado": "natural e completo: confirmações breves para comandos simples e respostas bem explicadas e conversacionais (3 a 6 frases) para perguntas, explicações e conversas",
    "detalhado": "detalhado, didático e completo, explicando contexto, opções e exemplos com calma",
}

DEFAULT_PERSONALITY: dict[str, Any] = {
    "assistant_name": "J.A.R.V.I.S.",
    "user_name": "Usuário",
    "address_as": "senhor",
    "tone": "stark",
    "verbosity": "equilibrado",
    "conversation_mode": False,
    "custom_instructions": "",
}

_TONE_ALIASES: dict[str, str] = {
    "tony stark": "stark",
    "jarvis": "stark",
    "formal": "stark",
    "casual": "descontraido",
    "descontraído": "descontraido",
    "amigavel": "descontraido",
    "amigável": "descontraido",
    "objetivo": "direto",
    "seco": "direto",
    "engraçado": "engracado",
    "bem-humorado": "engracado",
    "bem humorado": "engracado",
    "humor": "engracado",
    "professor": "mentor",
    "didatico": "mentor",
    "didático": "mentor",
}

_VERBOSITY_ALIASES: dict[str, str] = {
    "curta": "curto",
    "breve": "curto",
    "conciso": "curto",
    "medio": "equilibrado",
    "médio": "equilibrado",
    "normal": "equilibrado",
    "equilibrada": "equilibrado",
    "longo": "detalhado",
    "detalhada": "detalhado",
    "completo": "detalhado",
}


# ---------------------------------------------------------------------------
# Path & atomic I/O helpers
# ---------------------------------------------------------------------------


def get_brain_dir() -> Path:
    """Resolve the active Jarvis Brain directory (honoring ``JARVIS_BRAIN_DIR``)."""
    env_dir = (os.environ.get(ENV_BRAIN_DIR) or "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return (Path.home() / ".openjarvis").expanduser()


def _get_readonly_skills_dir() -> Path:
    """Resolve the read-only Second Brain ``.agents/skills`` directory."""
    env_root = (os.environ.get(ENV_SECOND_BRAIN_ROOT) or "").strip()
    if env_root:
        return Path(env_root).expanduser() / ".agents" / "skills"
    try:
        from openjarvis.tools.second_brain import get_vault_root

        return get_vault_root() / ".agents" / "skills"
    except Exception:
        return Path(DEFAULT_SECOND_BRAIN_ROOT) / ".agents" / "skills"


def _personality_path() -> Path:
    return get_brain_dir() / "personality.json"


def _lessons_path() -> Path:
    return get_brain_dir() / "lessons.json"


def _user_skills_dir() -> Path:
    return get_brain_dir() / "skills"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _atomic_write_text(path: Path, text: str) -> None:
    """Write *text* atomically to *path* using a same-directory temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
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
            fh.write(text)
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


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return default
        return json.loads(raw)
    except Exception as exc:
        logger.warning("Failed to read JSON file %s: %s", path, exc)
        return default


def _write_json(path: Path, data: Any) -> None:
    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(path, payload)


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _normalize_text_key(text: str) -> str:
    folded = _strip_accents(text or "").lower()
    return re.sub(r"\s+", " ", folded).strip()


def _normalize_tone(value: Any, fallback: str = "stark") -> str:
    raw = str(value or "").strip().lower()
    if raw in VALID_TONES:
        return raw
    folded = _strip_accents(raw)
    if folded in VALID_TONES:
        return folded
    if raw in _TONE_ALIASES:
        return _TONE_ALIASES[raw]
    if folded in _TONE_ALIASES:
        return _TONE_ALIASES[folded]
    return fallback


def _parse_bool_flag(value: Any, fallback: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return fallback
    low = str(value).strip().lower()
    if low in ("true", "1", "sim", "yes", "on", "ativo", "ativado"):
        return True
    if low in ("false", "0", "nao", "não", "no", "off", "inativo", "desativado"):
        return False
    return fallback


def _normalize_verbosity(value: Any, fallback: str = "equilibrado") -> str:
    raw = str(value or "").strip().lower()
    if raw in VALID_VERBOSITY:
        return raw
    folded = _strip_accents(raw)
    if folded in VALID_VERBOSITY:
        return folded
    if raw in _VERBOSITY_ALIASES:
        return _VERBOSITY_ALIASES[raw]
    if folded in _VERBOSITY_ALIASES:
        return _VERBOSITY_ALIASES[folded]
    return fallback


# ---------------------------------------------------------------------------
# A. Personality API
# ---------------------------------------------------------------------------


def load_personality() -> dict[str, Any]:
    """Load persisted assistant personality merged cleanly over defaults."""
    with _BRAIN_LOCK:
        stored = _read_json(_personality_path(), {})
        if not isinstance(stored, dict):
            stored = {}
        result = dict(DEFAULT_PERSONALITY)
        for key in ("assistant_name", "user_name", "address_as", "custom_instructions"):
            if key in stored and stored[key] is not None:
                val = str(stored[key]).strip()
                if key == "assistant_name" and not val:
                    continue
                result[key] = val
        result["tone"] = _normalize_tone(stored.get("tone"), DEFAULT_PERSONALITY["tone"])
        result["verbosity"] = _normalize_verbosity(
            stored.get("verbosity"), DEFAULT_PERSONALITY["verbosity"]
        )
        result["conversation_mode"] = _parse_bool_flag(
            stored.get("conversation_mode"), False
        )
        return result


def save_personality(patch: dict[str, Any]) -> dict[str, Any]:
    """Patch and persist assistant personality settings."""
    if not isinstance(patch, dict):
        raise ValueError("patch must be a dict")
    with _BRAIN_LOCK:
        current = load_personality()

        if "assistant_name" in patch and patch["assistant_name"] is not None:
            name = str(patch["assistant_name"]).strip()
            if name:
                current["assistant_name"] = name[:80]

        if "user_name" in patch and patch["user_name"] is not None:
            uname = str(patch["user_name"]).strip()
            if uname:
                current["user_name"] = uname[:80]

        if "address_as" in patch and patch["address_as"] is not None:
            current["address_as"] = str(patch["address_as"]).strip()[:60]

        if "tone" in patch and patch["tone"] is not None and str(patch["tone"]).strip():
            current["tone"] = _normalize_tone(patch["tone"], current["tone"])

        explicit_verbosity = False
        if (
            "verbosity" in patch
            and patch["verbosity"] is not None
            and str(patch["verbosity"]).strip()
        ):
            current["verbosity"] = _normalize_verbosity(
                patch["verbosity"], current["verbosity"]
            )
            explicit_verbosity = True

        if "conversation_mode" in patch and patch["conversation_mode"] is not None:
            conv_flag = _parse_bool_flag(
                patch["conversation_mode"], bool(current.get("conversation_mode", False))
            )
            current["conversation_mode"] = conv_flag
            if conv_flag and not explicit_verbosity and current.get("verbosity") == "curto":
                current["verbosity"] = "equilibrado"

        if "custom_instructions" in patch and patch["custom_instructions"] is not None:
            current["custom_instructions"] = str(patch["custom_instructions"]).strip()[:2000]

        append_text = str(patch.get("append_instruction") or "").strip()
        if append_text:
            existing = current.get("custom_instructions", "").strip()
            existing_lines = [line.strip() for line in existing.splitlines() if line.strip()]
            norm_existing = {_normalize_text_key(line) for line in existing_lines}
            if _normalize_text_key(append_text) not in norm_existing:
                combined = (existing + "\n" + append_text).strip() if existing else append_text
                current["custom_instructions"] = combined[:2000]

        _write_json(_personality_path(), current)
        return dict(current)


@ToolRegistry.register("update_personality")
class UpdatePersonalityTool(BaseTool):
    """Mold assistant personality, name, user addressing, tone, and style by voice."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="update_personality",
            description=(
                "Atualiza a personalidade do assistente em tempo real (nome do assistente, "
                "nome do usuário, como chamar o usuário, tom de voz, tamanho das respostas "
                "e instruções personalizadas)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "assistant_name": {
                        "type": "string",
                        "description": "Novo nome do assistente (ex.: J.A.R.V.I.S., Sexta-Feira).",
                    },
                    "user_name": {
                        "type": "string",
                        "description": "Nome do usuário (ex.: Alex).",
                    },
                    "address_as": {
                        "type": "string",
                        "description": "Como chamar o usuário (ex.: senhor, Alex, chefe, vazio para não usar título).",
                    },
                    "tone": {
                        "type": "string",
                        "enum": ["stark", "descontraido", "direto", "engracado", "mentor"],
                        "description": "Tom de voz: stark, descontraido, direto, engracado ou mentor.",
                    },
                    "verbosity": {
                        "type": "string",
                        "enum": ["curto", "equilibrado", "detalhado"],
                        "description": "Tamanho das respostas: curto, equilibrado ou detalhado.",
                    },
                    "conversation_mode": {
                        "type": "boolean",
                        "description": (
                            "Ativa (true) ou desativa (false) o Modo Conversa (escuta atenta e respostas "
                            "mais conversacionais, sem executar ações no PC sem pedido explícito)."
                        ),
                    },
                    "custom_instructions": {
                        "type": "string",
                        "description": "Substitui completamente as instruções personalizadas de estilo.",
                    },
                    "append_instruction": {
                        "type": "string",
                        "description": "Adiciona uma nova instrução de personalidade sem apagar as anteriores.",
                    },
                },
            },
            category="brain",
        )

    def execute(self, **params: Any) -> ToolResult:
        patch: dict[str, Any] = {}
        for key in (
            "assistant_name",
            "user_name",
            "address_as",
            "tone",
            "verbosity",
            "custom_instructions",
            "append_instruction",
        ):
            if key in params and params[key] is not None:
                val = str(params[key])
                if key in ("address_as", "custom_instructions") or val.strip():
                    patch[key] = val
        if "conversation_mode" in params and params["conversation_mode"] is not None:
            patch["conversation_mode"] = _parse_bool_flag(params["conversation_mode"])

        if not patch:
            current = load_personality()
            conv_lbl = "ativo" if current.get("conversation_mode") else "desativado"
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=(
                    f"Personalidade atual: {current['assistant_name']}, chamando "
                    f"{current['user_name']} de '{current['address_as'] or current['user_name']}', "
                    f"tom '{current['tone']}', respostas '{current['verbosity']}', "
                    f"modo conversa {conv_lbl}."
                ),
                metadata=current,
            )

        updated = save_personality(patch)
        conv_lbl = "ativo" if updated.get("conversation_mode") else "desativado"
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=(
                f"Personalidade atualizada! Agora sou {updated['assistant_name']}, "
                f"tom '{updated['tone']}', respostas '{updated['verbosity']}', "
                f"modo conversa {conv_lbl}, chamando você de '{updated['address_as'] or updated['user_name']}'."
            ),
            metadata=updated,
        )


# ---------------------------------------------------------------------------
# B. Learning from Mistakes & Rules API
# ---------------------------------------------------------------------------


def _sanitize_lesson_item(raw: Any) -> Optional[dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    rule = str(raw.get("rule") or "").strip()
    if not rule:
        return None
    return {
        "id": str(raw.get("id") or uuid.uuid4().hex[:12]).strip(),
        "topic": str(raw.get("topic") or "geral").strip() or "geral",
        "mistake": str(raw.get("mistake") or "").strip(),
        "rule": rule,
        "enabled": bool(raw.get("enabled", True)),
        "created_at": str(raw.get("created_at") or _now_iso()).strip(),
    }


def load_lessons() -> list[dict[str, Any]]:
    """Load all persisted learned lessons / error corrections."""
    with _BRAIN_LOCK:
        raw = _read_json(_lessons_path(), [])
        if isinstance(raw, dict) and isinstance(raw.get("lessons"), list):
            raw = raw["lessons"]
        if not isinstance(raw, list):
            return []
        lessons: list[dict[str, Any]] = []
        for item in raw:
            clean = _sanitize_lesson_item(item)
            if clean is not None:
                lessons.append(clean)
        return lessons


def _save_lessons(lessons: list[dict[str, Any]]) -> None:
    _write_json(_lessons_path(), lessons)


_RUNTIME_ERROR_LOCK = threading.Lock()
_RECENT_RUNTIME_ERRORS: dict[tuple[str, str], float] = {}
_RUNTIME_ERROR_COOLDOWN_S = 180.0
_REDACTED_ARG_TOKENS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "body",
    "image_b64",
    "data",
)


def _should_sync_obsidian_error_log() -> bool:
    """Avoid mutating the real Obsidian vault when tests isolate only JARVIS_BRAIN_DIR."""
    if os.environ.get("JARVIS_SECOND_BRAIN_ROOT", "").strip():
        return True
    if os.environ.get(ENV_BRAIN_DIR, "").strip():
        return False
    return True


def _mirror_mistake_to_obsidian(
    *,
    topic: str,
    rule: str,
    mistake: str,
    source: str = "jarvis",
    evidence: str = "",
    status: str = "Ativo",
) -> None:
    if not mistake.strip() or not _should_sync_obsidian_error_log():
        return
    try:
        from openjarvis.tools.second_brain import append_error_log_entry

        append_error_log_entry(
            title=topic or "Lição aprendida",
            error=mistake,
            rule=rule,
            category=topic or "geral",
            evidence=evidence,
            source=source,
            status=status,
        )
    except Exception as exc:
        logger.debug("Obsidian error log sync ignorado: %s", exc)


def record_tool_error(
    tool_name: str,
    args: dict[str, Any] | None,
    error_text: str,
) -> bool:
    """Record unexpected live tool failures cleanly into `Jarvis/Notas/Registro de Erros.md`."""
    clean_tool = str(tool_name or "").strip() or "unknown_tool"
    clean_err = re.sub(r"\s+", " ", str(error_text or "")).strip()
    if not clean_err or len(clean_err) < 6:
        return False
    low = clean_err.lower()
    if any(skip in low for skip in ("informe ", "não pode ser vazio", "cancelad")):
        return False
    if not _should_sync_obsidian_error_log():
        return False

    key = (clean_tool.lower(), _normalize_text_key(clean_err[:140]))
    now = time.monotonic()
    with _RUNTIME_ERROR_LOCK:
        prev = _RECENT_RUNTIME_ERRORS.get(key)
        if prev is not None and (now - prev) < _RUNTIME_ERROR_COOLDOWN_S:
            return False
        _RECENT_RUNTIME_ERRORS[key] = now
        if len(_RECENT_RUNTIME_ERRORS) > 128:
            cutoff = now - _RUNTIME_ERROR_COOLDOWN_S
            stale = [k for k, ts in _RECENT_RUNTIME_ERRORS.items() if ts < cutoff]
            for k in stale:
                _RECENT_RUNTIME_ERRORS.pop(k, None)

    safe_parts: list[str] = []
    if isinstance(args, dict):
        for k, v in list(args.items())[:6]:
            kl = str(k).lower()
            if any(tok in kl for tok in _REDACTED_ARG_TOKENS):
                safe_parts.append(f"{k} (oculto)")
            else:
                val_s = re.sub(r"\s+", " ", str(v)).strip()
                if len(val_s) > 48:
                    val_s = val_s[:45] + "..."
                safe_parts.append(f"{k}={val_s!r}")
    evidence = f"Parâmetros: {', '.join(safe_parts)}" if safe_parts else ""

    try:
        from openjarvis.tools.second_brain import append_error_log_entry

        res = append_error_log_entry(
            title=f"Falha em {clean_tool}",
            error=clean_err[:320],
            category=f"ferramenta:{clean_tool}",
            evidence=evidence[:220],
            source="runtime",
            status="Ativo",
        )
        return bool(res.get("ok"))
    except Exception as exc:
        logger.debug("record_tool_error falhou: %s", exc)
        return False


def add_lesson(
    topic: str,
    rule: str,
    mistake: str = "",
    enabled: bool = True,
    *,
    sync_obsidian: bool = True,
    source: str = "jarvis",
) -> dict[str, Any]:
    """Add a new lesson/rule, cleanly deduplicating and syncing errors to Obsidian."""
    clean_rule = str(rule or "").strip()
    if not clean_rule:
        raise ValueError("A regra ('rule') não pode ser vazia.")
    clean_topic = str(topic or "").strip() or "geral"
    clean_mistake = str(mistake or "").strip()
    rule_key = _normalize_text_key(clean_rule)

    saved_item: dict[str, Any]
    with _BRAIN_LOCK:
        lessons = load_lessons()
        for idx, existing in enumerate(lessons):
            if _normalize_text_key(existing["rule"]) == rule_key:
                updated = dict(existing)
                if clean_topic and clean_topic != "geral":
                    updated["topic"] = clean_topic
                elif not updated.get("topic"):
                    updated["topic"] = "geral"
                if clean_mistake:
                    updated["mistake"] = clean_mistake
                updated["rule"] = clean_rule
                updated["enabled"] = bool(enabled)
                lessons[idx] = updated
                _save_lessons(lessons)
                saved_item = dict(updated)
                break
        else:
            item = {
                "id": uuid.uuid4().hex[:12],
                "topic": clean_topic[:80],
                "mistake": clean_mistake[:300],
                "rule": clean_rule[:500],
                "enabled": bool(enabled),
                "created_at": _now_iso(),
            }
            lessons.append(item)
            _save_lessons(lessons)
            saved_item = dict(item)

    if sync_obsidian and clean_mistake:
        _mirror_mistake_to_obsidian(
            topic=saved_item.get("topic") or clean_topic,
            rule=saved_item.get("rule") or clean_rule,
            mistake=clean_mistake,
            source=source,
        )
    return saved_item


def update_lesson(lesson_id: str, patch: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Update an existing lesson by ID; returns updated dict or ``None`` if not found."""
    target_id = str(lesson_id or "").strip()
    if not target_id or not isinstance(patch, dict):
        return None
    with _BRAIN_LOCK:
        lessons = load_lessons()
        for idx, item in enumerate(lessons):
            if item["id"] == target_id:
                updated = dict(item)
                if "topic" in patch and patch["topic"] is not None:
                    val = str(patch["topic"]).strip()
                    if val:
                        updated["topic"] = val[:80]
                if "mistake" in patch and patch["mistake"] is not None:
                    updated["mistake"] = str(patch["mistake"]).strip()[:300]
                if "rule" in patch and patch["rule"] is not None:
                    val = str(patch["rule"]).strip()
                    if not val:
                        raise ValueError("A regra ('rule') não pode ser vazia.")
                    updated["rule"] = val[:500]
                if "enabled" in patch and patch["enabled"] is not None:
                    updated["enabled"] = bool(patch["enabled"])
                lessons[idx] = updated
                _save_lessons(lessons)
                return dict(updated)
    return None


def delete_lesson(lesson_id: str) -> bool:
    """Delete a lesson by ID; returns ``True`` if removed."""
    target_id = str(lesson_id or "").strip()
    if not target_id:
        return False
    with _BRAIN_LOCK:
        lessons = load_lessons()
        filtered = [item for item in lessons if item["id"] != target_id]
        if len(filtered) == len(lessons):
            return False
        _save_lessons(filtered)
        return True


@ToolRegistry.register("learn_lesson")
class LearnLessonTool(BaseTool):
    """Save, list, or delete learned lessons and error corrections."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="learn_lesson",
            description=(
                "Salva, lista ou remove lições aprendidas e correções de erros do usuário "
                "(espelha erros automaticamente na página única 'Jarvis/Notas/Registro de Erros.md') "
                "para nunca repetir o mesmo erro nas próximas interações."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["save", "log_error", "list", "delete"],
                        "description": (
                            "Ação: 'save' ou 'log_error' para registrar erro e regra aprendida "
                            "(salva no cérebro E em Jarvis/Notas/Registro de Erros.md), "
                            "'list' para listar, 'delete' para remover."
                        ),
                    },
                    "topic": {
                        "type": "string",
                        "description": "Assunto ou categoria da lição (ex.: tela, cliques, downloads, antigravity, voz, geral).",
                    },
                    "rule": {
                        "type": "string",
                        "description": "Regra correta que deve ser seguida sempre daqui para frente.",
                    },
                    "mistake": {
                        "type": "string",
                        "description": "Erro cometido ou comportamento que deve ser evitado.",
                    },
                    "lesson_id": {
                        "type": "string",
                        "description": "ID da lição (usado com action='delete').",
                    },
                },
                "required": ["action"],
            },
            category="brain",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "").strip().lower()
        if action in ("save", "log_error"):
            rule = str(params.get("rule") or "").strip()
            mistake = str(params.get("mistake") or "").strip()
            topic = str(params.get("topic") or "geral").strip() or "geral"
            if action == "log_error" and not rule and mistake:
                rule = f"Evitar repetir erro ({topic}): {mistake[:180]}"
            if not rule:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content="Informe a regra correta ('rule') para salvar a lição.",
                )
            saved = add_lesson(topic=topic, rule=rule, mistake=mistake)
            sync_note = (
                " e registrada em Jarvis/Notas/Registro de Erros.md"
                if mistake
                else ""
            )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=f"Lição salva ({saved['topic']}){sync_note}: {saved['rule']}",
                metadata=saved,
            )

        if action == "list":
            lessons = load_lessons()
            if not lessons:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content="Nenhuma lição aprendida cadastrada ainda.",
                    metadata={"lessons": []},
                )
            lines = []
            for item in lessons:
                status = "ativa" if item["enabled"] else "desativada"
                mistake_part = f" | evitar: {item['mistake']}" if item["mistake"] else ""
                lines.append(
                    f"- [{item['id']}] ({item['topic']}, {status}): {item['rule']}{mistake_part}"
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content="\n".join(lines),
                metadata={"lessons": lessons},
            )

        if action == "delete":
            lesson_id = str(params.get("lesson_id") or "").strip()
            if not lesson_id:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content="Informe o 'lesson_id' da lição que deseja apagar.",
                )
            removed = delete_lesson(lesson_id)
            if not removed:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=f"Lição '{lesson_id}' não encontrada.",
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=f"Lição '{lesson_id}' removida.",
                metadata={"deleted": True, "lesson_id": lesson_id},
            )

        return ToolResult(
            tool_name=self.spec.name,
            success=False,
            content=f"Ação inválida para learn_lesson: '{action}'. Use save, list ou delete.",
        )


# ---------------------------------------------------------------------------
# C. Skills API (EricTechPro/jarvis skills.mjs-inspired SKILL.md format)
# ---------------------------------------------------------------------------

_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)


def slug_of(name: str) -> str:
    """Return a lowercase ASCII path-traversal-safe slug (``a-z0-9-``, max 48 chars)."""
    folded = _strip_accents(str(name or "")).lower()
    cleaned = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    if len(cleaned) > 48:
        cleaned = cleaned[:48].rstrip("-")
    return cleaned


def _unquote_yaml_scalar(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        try:
            decoded = json.loads(val)
            return str(decoded)
        except Exception:
            return val[1:-1]
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        return val[1:-1].replace("''", "'")
    return val


def _quote_yaml_scalar(value: str) -> str:
    clean = re.sub(r"[\r\n]+", " ", str(value or "")).strip()
    return json.dumps(clean, ensure_ascii=False)


def parse_skill_file(
    text: str,
    fallback: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Parse a Markdown ``SKILL.md`` file with YAML frontmatter."""
    fb = dict(fallback or {})
    raw_text = str(text or "")
    if raw_text.startswith("\ufeff"):
        raw_text = raw_text[1:]

    meta: dict[str, Any] = {}
    body = raw_text
    match = _FRONTMATTER_RE.match(raw_text)
    if match:
        fm_block = match.group(1)
        body = raw_text[match.end() :]
        for line in fm_block.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or ":" not in stripped:
                continue
            key, raw_val = stripped.split(":", 1)
            k = key.strip().lower()
            v = raw_val.strip()
            if k == "enabled":
                meta["enabled"] = v.lower() not in ("false", "0", "no", "off")
            elif k in ("name", "description"):
                meta[k] = _unquote_yaml_scalar(v)

    name = str(meta.get("name") or fb.get("name") or fb.get("slug") or "").strip()
    slug = slug_of(str(fb.get("slug") or name))
    description = str(meta.get("description") or fb.get("description") or "").strip()
    enabled = bool(meta.get("enabled", fb.get("enabled", True)))
    steps = body.strip()

    if not description and steps:
        first_line = next(
            (ln.strip().lstrip("#-* ").strip() for ln in steps.splitlines() if ln.strip()),
            "",
        )
        description = first_line[:160]

    return {
        "slug": slug,
        "name": name or slug,
        "description": description,
        "steps": steps,
        "enabled": enabled,
    }


def render_skill_file(
    name: str,
    description: str,
    steps: str,
    enabled: bool = True,
) -> str:
    """Render a Markdown ``SKILL.md`` file with YAML frontmatter."""
    clean_name = str(name or "").strip()
    clean_desc = str(description or "").strip()
    clean_steps = str(steps or "").strip()
    enabled_str = "true" if bool(enabled) else "false"
    return (
        "---\n"
        f"name: {_quote_yaml_scalar(clean_name)}\n"
        f"description: {_quote_yaml_scalar(clean_desc)}\n"
        f"enabled: {enabled_str}\n"
        "---\n\n"
        f"{clean_steps}\n"
    )


def _is_within_dir(base_dir: Path, target: Path) -> bool:
    try:
        base_real = os.path.realpath(str(base_dir))
        target_real = os.path.realpath(str(target))
        return os.path.commonpath([base_real, target_real]) == base_real
    except Exception:
        return False


def _load_skill_from_file(
    skill_md: Path,
    folder_name: str,
    *,
    readonly: bool,
    source: str,
) -> Optional[dict[str, Any]]:
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        parsed = parse_skill_file(
            text,
            fallback={"slug": slug_of(folder_name), "name": folder_name, "enabled": True},
        )
        if not parsed["slug"]:
            return None
        mtime = datetime.fromtimestamp(skill_md.stat().st_mtime, tz=timezone.utc).isoformat()
        parsed["readonly"] = readonly
        parsed["source"] = source
        parsed["updated_at"] = mtime
        return parsed
    except Exception as exc:
        logger.warning("Failed to parse skill file %s: %s", skill_md, exc)
        return None


def _scan_skills_root(
    skills_root: Path,
    *,
    readonly: bool,
    source: str,
) -> list[dict[str, Any]]:
    if not skills_root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    try:
        entries = sorted(skills_root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        skill_md = entry / "SKILL.md"
        if not skill_md.is_file():
            continue
        if not _is_within_dir(skills_root, skill_md):
            continue
        parsed = _load_skill_from_file(
            skill_md, entry.name, readonly=readonly, source=source
        )
        if parsed is not None:
            found.append(parsed)
    return found


def list_skills() -> list[dict[str, Any]]:
    """List user skills from ``<brain_dir>/skills`` plus read-only Second Brain skills."""
    with _BRAIN_LOCK:
        user_skills = _scan_skills_root(
            _user_skills_dir(), readonly=False, source="jarvis"
        )
        seen_slugs = {s["slug"] for s in user_skills}

        readonly_skills = _scan_skills_root(
            _get_readonly_skills_dir(), readonly=True, source="obsidian-vault"
        )
        merged = list(user_skills)
        for item in readonly_skills:
            if item["slug"] not in seen_slugs:
                seen_slugs.add(item["slug"])
                merged.append(item)

        merged.sort(key=lambda s: (bool(s.get("readonly")), s["name"].lower()))
        return merged


def get_skill(slug: str) -> Optional[dict[str, Any]]:
    """Fetch a single skill by slug (user skill first, then read-only Second Brain skill)."""
    safe_slug = slug_of(slug)
    if not safe_slug:
        return None
    with _BRAIN_LOCK:
        user_root = _user_skills_dir()
        candidate = user_root / safe_slug / "SKILL.md"
        if candidate.is_file() and _is_within_dir(user_root, candidate):
            loaded = _load_skill_from_file(
                candidate, safe_slug, readonly=False, source="jarvis"
            )
            if loaded is not None:
                return loaded

        ro_root = _get_readonly_skills_dir()
        if ro_root.is_dir():
            for item in _scan_skills_root(
                ro_root, readonly=True, source="obsidian-vault"
            ):
                if item["slug"] == safe_slug:
                    return item
    return None


def save_skill(
    name: str,
    description: str,
    steps: str,
    enabled: bool = True,
    slug: Optional[str] = None,
) -> dict[str, Any]:
    """Create or update a user skill at ``<brain_dir>/skills/<slug>/SKILL.md``."""
    clean_name = str(name or "").strip()
    clean_steps = str(steps or "").strip()
    if not clean_name:
        raise ValueError("O nome da skill não pode ser vazio.")
    if not clean_steps:
        raise ValueError("Os passos da skill ('steps') não podem ser vazios.")

    safe_slug = slug_of(slug if slug else clean_name)
    if not safe_slug:
        raise ValueError("Não foi possível gerar um slug válido para esta skill.")

    clean_desc = str(description or "").strip()
    rendered = render_skill_file(
        name=clean_name,
        description=clean_desc,
        steps=clean_steps,
        enabled=bool(enabled),
    )

    with _BRAIN_LOCK:
        user_root = _user_skills_dir()
        user_root.mkdir(parents=True, exist_ok=True)
        skill_dir = user_root / safe_slug
        skill_md = skill_dir / "SKILL.md"
        if not _is_within_dir(user_root, skill_md):
            raise ValueError("Slug inválido (fora do diretório de skills).")
        _atomic_write_text(skill_md, rendered)
        loaded = _load_skill_from_file(
            skill_md, safe_slug, readonly=False, source="jarvis"
        )
        if loaded is None:
            raise RuntimeError("Falha ao ler a skill recém-salva.")
        return loaded


def delete_skill(slug: str) -> bool:
    """Delete a user skill from ``<brain_dir>/skills/<slug>``.

    Never deletes read-only Second Brain skills.
    """
    safe_slug = slug_of(slug)
    if not safe_slug:
        return False
    with _BRAIN_LOCK:
        user_root = _user_skills_dir()
        if not user_root.is_dir():
            return False
        skill_dir = user_root / safe_slug
        if not skill_dir.is_dir():
            return False
        if not _is_within_dir(user_root, skill_dir):
            return False
        if os.path.realpath(str(skill_dir)) == os.path.realpath(str(user_root)):
            return False
        shutil.rmtree(skill_dir)
        return True


@ToolRegistry.register("jarvis_skills")
class JarvisSkillsTool(BaseTool):
    """List, load/use, create/update, or delete Markdown skills."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="jarvis_skills",
            description=(
                "Gerencia skills (rotinas e procedimentos em SKILL.md) do J.A.R.V.I.S.: "
                "lista skills disponíveis, lê os passos completos de uma skill ('use'), "
                "salva uma nova skill ensinada pelo usuário ('save') ou remove uma skill do usuário ('delete')."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "use", "save", "delete"],
                        "description": "Ação: list, use, save ou delete.",
                    },
                    "slug": {
                        "type": "string",
                        "description": "Identificador (slug) da skill para use, save (opcional) ou delete.",
                    },
                    "name": {
                        "type": "string",
                        "description": "Nome da skill (usado em save ou como busca alternativa em use).",
                    },
                    "description": {
                        "type": "string",
                        "description": "Quando usar esta skill (resumo curto de 1 linha).",
                    },
                    "steps": {
                        "type": "string",
                        "description": "Passos e instruções completas da skill em Markdown.",
                    },
                },
                "required": ["action"],
            },
            category="brain",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "").strip().lower()
        slug = str(params.get("slug") or "").strip()
        name = str(params.get("name") or "").strip()
        description = str(params.get("description") or "").strip()
        steps = str(params.get("steps") or "").strip()

        if action == "list":
            skills = list_skills()
            if not skills:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=True,
                    content="Nenhuma skill cadastrada ainda.",
                    metadata={"skills": []},
                )
            lines = []
            for s in skills:
                tag = " [Obsidian]" if s.get("readonly") else ""
                state = "" if s.get("enabled", True) else " (desativada)"
                desc = f" — {s['description']}" if s.get("description") else ""
                lines.append(f"- {s['slug']}: {s['name']}{tag}{state}{desc}")
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content="\n".join(lines),
                metadata={"count": len(skills)},
            )

        if action == "use":
            lookup = slug or name
            if not lookup:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content="Informe o 'slug' (ou 'name') da skill que deseja usar.",
                )
            skill = get_skill(lookup)
            if skill is None:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=f"Skill '{lookup}' não encontrada.",
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=(
                    f"SKILL: {skill['name']} ({skill['slug']})\n"
                    f"Descrição: {skill['description']}\n\n"
                    f"PASSOS A SEGUIR:\n{skill['steps']}"
                ),
                metadata=skill,
            )

        if action == "save":
            if not name:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content="Informe 'name' para salvar a skill.",
                )
            if not steps:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content="Informe 'steps' (os passos da skill) para salvar.",
                )
            try:
                saved = save_skill(
                    name=name,
                    description=description,
                    steps=steps,
                    enabled=True,
                    slug=slug or None,
                )
            except ValueError as exc:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=str(exc),
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=f"Skill '{saved['name']}' salva com sucesso (slug: {saved['slug']}).",
                metadata=saved,
            )

        if action == "delete":
            lookup = slug or name
            if not lookup:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content="Informe o 'slug' da skill que deseja remover.",
                )
            existing = get_skill(lookup)
            if existing is None:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=f"Skill '{lookup}' não encontrada.",
                )
            if existing.get("readonly"):
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=(
                        f"A skill '{existing['name']}' vem do cofre Obsidian "
                        "(somente leitura) e não pode ser apagada."
                    ),
                )
            removed = delete_skill(existing["slug"])
            if not removed:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=f"Não foi possível remover a skill '{existing['slug']}'.",
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=f"Skill '{existing['name']}' ({existing['slug']}) removida.",
                metadata={"deleted": True, "slug": existing["slug"]},
            )

        return ToolResult(
            tool_name=self.spec.name,
            success=False,
            content=f"Ação inválida para jarvis_skills: '{action}'. Use list, use, save ou delete.",
        )


# ---------------------------------------------------------------------------
# D. Dynamic Live System Prompt Builder
# ---------------------------------------------------------------------------


def build_brain_prompt_section(max_chars: int = 2400) -> str:
    """Format Personality + enabled Lessons + compact Skills index for system prompt."""
    p = load_personality()
    tone_desc = VALID_TONES.get(p["tone"], VALID_TONES["stark"])
    verb_desc = VALID_VERBOSITY.get(p["verbosity"], VALID_VERBOSITY["curto"])

    address_part = (
        f"Chame {p['user_name']} de '{p['address_as']}' de forma natural."
        if p.get("address_as")
        else f"Chame o usuário diretamente pelo nome ({p['user_name']}), sem títulos formais."
    )

    sections: list[str] = []

    # 1. Personality block
    pers_lines = [
        "PERSONALIDADE ATIVA DO ASSISTENTE:",
        f"- Nome do assistente: {p['assistant_name']} | Usuário: {p['user_name']}. {address_part}",
        f"- Tom de voz ({p['tone']}): {tone_desc}.",
        f"- Tamanho das respostas ({p['verbosity']}): {verb_desc}.",
    ]
    if p.get("conversation_mode"):
        pers_lines.append(
            "- MODO CONVERSA ATIVO: O usuário quer conversar com calma, desabafar, trocar ideias ou tirar dúvidas. "
            "Ouça com atenção, responda de forma acolhedora, inteligente e completa (3 a 6+ frases naturais, faça perguntas de retorno "
            "quando ajudar a raciocinar), e NÃO execute ações automáticas na tela/janelas nem narre a tela sem que ele peça."
        )
    if p.get("custom_instructions"):
        pers_lines.append(f"- Instruções personalizadas: {p['custom_instructions']}")
    sections.append("\n".join(pers_lines))

    # 2. Enabled Lessons block (ALL enabled lessons)
    enabled_lessons = [item for item in load_lessons() if item.get("enabled", True)]
    if enabled_lessons:
        lesson_lines = ["LIÇÕES APRENDIDAS E CORREÇÕES DO USUÁRIO — SIGA SEMPRE:"]
        for item in enabled_lessons:
            mistake_note = f" (evitar: {item['mistake']})" if item.get("mistake") else ""
            lesson_lines.append(f"- [{item['topic']}] {item['rule']}{mistake_note}")
        sections.append("\n".join(lesson_lines))

    # 3. Compact 1-line enabled Skills index
    enabled_skills = [s for s in list_skills() if s.get("enabled", True)]
    if enabled_skills:
        skill_lines = [
            "SKILLS DISPONÍVEIS (chame jarvis_skills(action='use', slug='...') para ler os passos):"
        ]
        for s in enabled_skills:
            desc = re.sub(r"\s+", " ", s.get("description") or "").strip()
            if len(desc) > 110:
                desc = desc[:107].rstrip() + "..."
            desc_part = f" — {desc}" if desc else ""
            skill_lines.append(f"- {s['slug']}: {s['name']}{desc_part}")
        sections.append("\n".join(skill_lines))

    combined = "\n\n".join(sections).strip()
    cap = max(200, int(max_chars or 2400))
    if len(combined) > cap:
        combined = combined[: cap - 3].rstrip() + "..."
    return combined


__all__ = [
    "ENV_BRAIN_DIR",
    "DEFAULT_PERSONALITY",
    "VALID_TONES",
    "VALID_VERBOSITY",
    "get_brain_dir",
    "load_personality",
    "save_personality",
    "UpdatePersonalityTool",
    "load_lessons",
    "add_lesson",
    "update_lesson",
    "delete_lesson",
    "record_tool_error",
    "LearnLessonTool",
    "slug_of",
    "parse_skill_file",
    "render_skill_file",
    "list_skills",
    "get_skill",
    "save_skill",
    "delete_skill",
    "JarvisSkillsTool",
    "build_brain_prompt_section",
]
