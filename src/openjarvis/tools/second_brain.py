"""Second Brain (Obsidian vault) tool and Live memory context loader for OpenJarvis.

Connects OpenJarvis persistent memory/profile (``MEMORY.md``, ``USER.md``) with
the user's Obsidian vault (default ``~/Obsidian``,
overridable via ``JARVIS_SECOND_BRAIN_ROOT``) under strict read/write security
and preservation guardrails.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

logger = logging.getLogger(__name__)

DEFAULT_SECOND_BRAIN_ROOT = os.path.join(os.path.expanduser("~"), "Obsidian")
ENV_SECOND_BRAIN_ROOT = "JARVIS_SECOND_BRAIN_ROOT"

_SUMMARY_FILES: tuple[tuple[str, str], ...] = (
    ("AGENTS.md", "Regras e preferências (AGENTS.md)"),
    ("Aprendizados/Índice da wiki.md", "Índice da wiki"),
)

_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({".md", ".txt"})

_BLOCKED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".obsidian",
        ".trash",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".idea",
        ".vscode",
        ".pytest_cache",
        ".mypy_cache",
    }
)

_SENSITIVE_PATH_PATTERNS: tuple[str, ...] = (
    "credencial",
    "credenciais",
    "credential",
    "senha",
    "password",
    "passwd",
    "secret",
    "segredo",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "paciente",
    "pacientes",
)

_SECRET_LINE_RE = re.compile(
    r"(?i)(?:^|\b)(?:api[_-]?key|secret|token|password|passwd|senha|credencial|"
    r"private[_-]?key|access[_-]?key)\s*[:=]|"
    r"\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[0-9A-Za-z\-_]{16,}|ghp_[0-9A-Za-z]{20,})"
)

_MAX_FILE_BYTES = 1_048_576  # 1 MiB ceiling for vault text files
_DEFAULT_SUMMARY_CHARS = 2000
_DEFAULT_READ_CHARS = 4000
_DEFAULT_SEARCH_LIMIT = 8
_NOTES_SUBDIR = os.path.join("Jarvis", "Notas")
_ERROR_LOG_FILENAME = "Registro de Erros.md"
_ERROR_LOG_REL_PATH = "Jarvis/Notas/Registro de Erros.md"
_ERROR_LOG_LOCK = threading.RLock()


def _read_openjarvis_dotenv_var(var_name: str) -> str:
    """Read a non-empty variable from OPENJARVIS_HOME/.env or ~/.openjarvis/.env."""
    oj_home = (os.environ.get("OPENJARVIS_HOME") or "").strip()
    env_path = (
        Path(oj_home).expanduser() / ".env"
        if oj_home
        else Path.home() / ".openjarvis" / ".env"
    )
    if not env_path.is_file():
        return ""
    try:
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == var_name:
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    except OSError:
        pass
    return ""


def get_vault_root(vault_root: Path | str | None = None) -> Path:
    """Resolve the active Obsidian vault root (honoring ``JARVIS_SECOND_BRAIN_ROOT``)."""
    if vault_root is not None:
        return Path(vault_root).expanduser()
    env_root = os.environ.get(ENV_SECOND_BRAIN_ROOT, "").strip()
    if env_root:
        return Path(env_root).expanduser()
    dotenv_root = _read_openjarvis_dotenv_var(ENV_SECOND_BRAIN_ROOT)
    if dotenv_root:
        return Path(dotenv_root).expanduser()
    return Path(DEFAULT_SECOND_BRAIN_ROOT)


def _strip_accents(text: str) -> str:
    """Return ASCII-folded lowercase string for resilient matching."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _is_env_name(name_lower: str) -> bool:
    """Return True if a path component represents an environment/secrets file."""
    return (
        name_lower == ".env"
        or name_lower.startswith(".env.")
        or name_lower.endswith(".env")
    )


def _is_blocked_dir_name(dirname: str) -> bool:
    """Return True if a directory name must never be entered or exposed."""
    low = dirname.strip().lower()
    if not low:
        return True
    if low in _BLOCKED_DIRS or low.startswith(".") or _is_env_name(low):
        return True
    folded = _strip_accents(low)
    return any(pat in folded for pat in _SENSITIVE_PATH_PATTERNS)


def _is_sensitive_relative_path(rel_path: str) -> bool:
    """Return True if any segment of *rel_path* matches blocked or sensitive rules."""
    parts = [p for p in re.split(r"[\\/]+", rel_path.strip()) if p and p != "."]
    if not parts:
        return True
    for idx, part in enumerate(parts):
        low = part.lower()
        if low == ".." or _is_env_name(low):
            return True
        is_dir = idx < len(parts) - 1
        if is_dir and _is_blocked_dir_name(part):
            return True
        if not is_dir and (low.startswith(".") or low in _BLOCKED_DIRS):
            return True
        folded = _strip_accents(low)
        if any(pat in folded for pat in _SENSITIVE_PATH_PATTERNS):
            return True
    return False


def _is_allowed_extension(path: str) -> bool:
    """Return True only for allowed plain-text / Markdown note extensions."""
    _, ext = os.path.splitext(path)
    return ext.lower() in _ALLOWED_EXTENSIONS


def _resolve_safe_read_path(
    root: Path,
    rel_path: str,
) -> tuple[Optional[str], Optional[str]]:
    """Validate and resolve *rel_path* inside *root* using ``os.path.realpath``.

    Returns ``(real_target, None)`` on success or ``(None, error_message)`` if
    blocked or invalid.
    """
    raw = (rel_path or "").strip()
    if not raw:
        return None, "Informe o caminho relativo da nota dentro do cofre."

    if os.path.isabs(raw) or Path(raw).drive or raw.startswith(("\\", "/")):
        return None, "Acesso negado: informe apenas caminhos relativos dentro do cofre."

    if _is_sensitive_relative_path(raw):
        return None, "Acesso negado: caminho bloqueado pelas regras de segurança do cofre."

    real_root = os.path.realpath(str(root))
    if not os.path.isdir(real_root):
        return None, f"Cofre não encontrado em '{root}'."

    candidate = os.path.join(real_root, raw)
    real_target = os.path.realpath(candidate)

    try:
        common = os.path.commonpath([real_root, real_target])
    except ValueError:
        return None, "Acesso negado: caminho fora do cofre."

    if os.path.normcase(common) != os.path.normcase(real_root):
        return None, "Acesso negado: tentativa de travessia fora do cofre bloqueada."

    if os.path.normcase(real_target) == os.path.normcase(real_root):
        return None, "Caminho inválido: aponta para a raiz do cofre."

    resolved_rel = os.path.relpath(real_target, real_root)
    if _is_sensitive_relative_path(resolved_rel):
        return None, "Acesso negado: caminho resolvido bloqueado pelas regras de segurança."

    if not _is_allowed_extension(real_target):
        return None, "Acesso negado: apenas arquivos de texto .md e .txt podem ser lidos."

    if not os.path.isfile(real_target):
        return None, f"Nota não encontrada no cofre: '{raw}'."

    return real_target, None


def _read_safe_text_file(real_path: str, max_bytes: int = _MAX_FILE_BYTES) -> Optional[str]:
    """Read UTF-8 text safely, rejecting binary files (NUL bytes) and oversized files."""
    try:
        if os.path.getsize(real_path) > max_bytes:
            return None
        with open(real_path, "rb") as fh:
            raw = fh.read(max_bytes + 1)
    except OSError:
        return None

    if len(raw) > max_bytes or b"\x00" in raw:
        return None

    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw.decode("utf-8", errors="replace")
        except Exception:
            return None


def _truncate_clean(text: str, max_chars: int) -> str:
    """Trim *text* to at most *max_chars*, preferring clean line/word boundaries."""
    cleaned = text.strip()
    if max_chars <= 0:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    suffix = "\n...[truncado]"
    if max_chars <= len(suffix) + 8:
        return cleaned[:max_chars]
    cutoff = max_chars - len(suffix)
    slice_text = cleaned[:cutoff]
    last_nl = slice_text.rfind("\n")
    if last_nl >= int(cutoff * 0.6):
        slice_text = slice_text[:last_nl]
    else:
        last_sp = slice_text.rfind(" ")
        if last_sp >= int(cutoff * 0.7):
            slice_text = slice_text[:last_sp]
    return slice_text.rstrip() + suffix


def _filter_secret_lines(text: str) -> str:
    """Drop lines that appear to hold raw API keys or credentials."""
    if not text:
        return ""
    kept: list[str] = []
    for line in text.splitlines():
        if _SECRET_LINE_RE.search(line):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def _slugify(title: str, max_len: int = 64) -> str:
    """Create a filesystem-safe ASCII slug from a note title."""
    folded = _strip_accents(title or "")
    slug = re.sub(r"[^a-z0-9]+", "-", folded).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "nota"


def _parse_tags(raw_tags: str | list[str] | None) -> list[str]:
    """Parse comma-separated tags (or list) into clean unique tag strings."""
    if not raw_tags:
        return []
    items = raw_tags if isinstance(raw_tags, list) else str(raw_tags).split(",")
    tags: list[str] = []
    seen: set[str] = set()
    for item in items:
        cleaned = re.sub(r"[\r\n\"'\\\[\]]+", "", str(item)).strip().lstrip("#").strip()
        if not cleaned:
            continue
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            tags.append(cleaned)
    return tags


def _format_yaml_tags(tags: list[str]) -> str:
    if not tags:
        return "[]"
    escaped: list[str] = []
    for tag in tags:
        if re.fullmatch(r"[A-Za-z0-9_\-/]+", tag):
            escaped.append(tag)
        else:
            escaped.append(f'"{tag}"')
    return "[" + ", ".join(escaped) + "]"


def _read_vault_summary_sections(root: Path) -> list[tuple[str, str]]:
    """Load available summary sections from ``AGENTS.md`` and ``Aprendizados/Índice da wiki.md``."""
    sections: list[tuple[str, str]] = []
    if not root.is_dir():
        return sections
    for rel_path, label in _SUMMARY_FILES:
        real_path, err = _resolve_safe_read_path(root, rel_path)
        if err or not real_path:
            continue
        text = _read_safe_text_file(real_path)
        if text is None:
            continue
        safe_text = _filter_secret_lines(text)
        if safe_text:
            sections.append((label, safe_text))
    return sections


def _combine_sections_within_budget(
    sections: list[tuple[str, str]],
    max_chars: int,
) -> str:
    """Pack labelled sections fairly into *max_chars* without starving shorter ones."""
    valid = [(label, body.strip()) for label, body in sections if body and body.strip()]
    if not valid or max_chars <= 0:
        return ""

    sep = "\n\n"
    overhead = sum(len(f"## {label}\n") for label, _ in valid) + len(sep) * (len(valid) - 1)
    available = max_chars - overhead
    if available <= 0:
        combined = sep.join(f"## {label}\n{body}" for label, body in valid)
        return _truncate_clean(combined, max_chars)

    # Water-filling allocation: short sections keep full content; surplus goes to long ones.
    lengths = [len(body) for _, body in valid]
    budgets = [0] * len(valid)
    remaining_indices = list(range(len(valid)))
    remaining_budget = available

    while remaining_indices and remaining_budget > 0:
        share = remaining_budget // len(remaining_indices)
        if share <= 0:
            for idx in remaining_indices:
                if remaining_budget <= 0:
                    break
                budgets[idx] += 1
                remaining_budget -= 1
            break
        progressed = False
        next_indices: list[int] = []
        for idx in remaining_indices:
            need = lengths[idx] - budgets[idx]
            if need <= share:
                budgets[idx] += need
                remaining_budget -= need
                progressed = True
            else:
                next_indices.append(idx)
        if not progressed:
            per = remaining_budget // len(next_indices)
            rem = remaining_budget % len(next_indices)
            for pos, idx in enumerate(next_indices):
                budgets[idx] += per + (1 if pos < rem else 0)
            remaining_budget = 0
            break
        remaining_indices = next_indices

    rendered: list[str] = []
    for (label, body), budget in zip(valid, budgets):
        if budget <= 0:
            continue
        snippet = _truncate_clean(body, budget)
        rendered.append(f"## {label}\n{snippet}")

    result = sep.join(rendered)
    return _truncate_clean(result, max_chars) if len(result) > max_chars else result


def _make_excerpt(text: str, query_low: str, query_folded: str, radius: int = 90) -> str:
    """Build a short single-line excerpt centered around the first match."""
    collapsed = re.sub(r"\s+", " ", text).strip()
    if not collapsed:
        return ""

    idx = collapsed.lower().find(query_low)
    if idx < 0 and query_folded:
        # Fallback: find first matching token in folded text
        tokens = [t for t in re.split(r"\s+", query_folded) if len(t) >= 2]
        for tok in tokens:
            m = re.search(re.escape(tok), _strip_accents(collapsed))
            if m:
                # Approximate position safely within original string
                idx = min(m.start(), max(0, len(collapsed) - 1))
                break

    if idx < 0:
        return collapsed[:160] + ("..." if len(collapsed) > 160 else "")

    start = max(0, idx - radius)
    end = min(len(collapsed), idx + len(query_low) + radius)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(collapsed) else ""
    return f"{prefix}{collapsed[start:end].strip()}{suffix}"


def _read_openjarvis_memory_and_profile() -> tuple[str, str]:
    """Safely load OpenJarvis ``USER.md`` and ``MEMORY.md`` without crashing."""
    profile_text = ""
    memory_text = ""

    try:
        from openjarvis.tools.user_profile_manage import UserProfileManageTool

        res = UserProfileManageTool().execute(action="read")
        if res.success and res.content and res.content.strip() != "(empty)":
            profile_text = _filter_secret_lines(res.content)
    except Exception as exc:
        logger.debug("Could not load OpenJarvis user profile: %s", exc)

    try:
        from openjarvis.tools.memory_manage import MemoryManageTool

        res = MemoryManageTool().execute(action="read")
        if res.success and res.content and res.content.strip() != "(empty)":
            memory_text = _filter_secret_lines(res.content)
    except Exception as exc:
        logger.debug("Could not load OpenJarvis memory: %s", exc)

    return profile_text, memory_text


def _tail_lines(text: str, max_chars: int) -> str:
    """Prefer the most recent lines from *text* when trimming memory entries."""
    cleaned = text.strip()
    if len(cleaned) <= max_chars:
        return cleaned
    lines = [ln for ln in cleaned.splitlines() if ln.strip()]
    selected: list[str] = []
    total = 0
    for line in reversed(lines):
        cost = len(line) + (1 if selected else 0)
        if total + cost > max_chars and selected:
            break
        selected.append(line)
        total += cost
    selected.reverse()
    out = "\n".join(selected)
    return _truncate_clean(out, max_chars) if len(out) > max_chars else out


def load_live_memory_context(
    max_chars: int = 2400,
    vault_root: Path | str | None = None,
) -> str:
    """Load combined OpenJarvis profile/memory + Obsidian Second Brain summary.

    Returns a clean Portuguese-ready context block capped strictly at
    ``max_chars`` (or an empty string if nothing is available). Never raises.
    """
    if max_chars <= 0:
        return ""

    sections: list[tuple[str, str]] = []

    try:
        profile_text, memory_text = _read_openjarvis_memory_and_profile()
        if profile_text:
            sections.append(("Perfil do usuário (OpenJarvis)", profile_text))
        if memory_text:
            # Keep the most recent memories prioritized
            recent_budget = max(300, max_chars // 3)
            sections.append(
                ("Memórias recentes (OpenJarvis)", _tail_lines(memory_text, recent_budget))
            )
    except Exception as exc:
        logger.debug("Failed loading OpenJarvis memory/profile context: %s", exc)

    try:
        root = get_vault_root(vault_root)
        vault_sections = _read_vault_summary_sections(root)
        for label, body in vault_sections:
            sections.append((f"Second Brain — {label}", body))
    except Exception as exc:
        logger.debug("Failed loading Second Brain vault summary: %s", exc)

    if not sections:
        return ""

    return _combine_sections_within_budget(sections, max_chars)


@ToolRegistry.register("second_brain")
class SecondBrainTool(BaseTool):
    """Read, search, summarize, and safely save notes to the Obsidian Second Brain vault."""

    tool_id = "second_brain"
    is_local = True

    def __init__(self, vault_root: Path | str | None = None) -> None:
        self._explicit_vault_root = Path(vault_root).expanduser() if vault_root is not None else None

    @property
    def vault_root(self) -> Path:
        """Resolve the vault root dynamically unless explicitly overridden."""
        return get_vault_root(self._explicit_vault_root)

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="second_brain",
            description=(
                "Access the user's Obsidian Second Brain vault safely. "
                "Use action='summary' to inspect vault rules and the wiki index, "
                "action='search' to find notes by filename or content, "
                "action='read' to read a specific note by relative path, "
                "action='log_error' to append a structured error entry into the unified "
                "'Jarvis/Notas/Registro de Erros.md' file, "
                "action='read_errors' to inspect the unified error log, or "
                "action='save_note' to create a new Markdown note inside Jarvis/Notas "
                "(never modifies or deletes other vault notes)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "summary",
                            "search",
                            "read",
                            "save_note",
                            "log_error",
                            "read_errors",
                        ],
                        "description": "Action to perform on the Obsidian Second Brain vault.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Search query (used when action='search').",
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "Relative path inside the vault (used when action='read', "
                            "e.g. 'Aprendizados/Índice da wiki.md')."
                        ),
                    },
                    "title": {
                        "type": "string",
                        "description": "Note title (used when action='save_note' or 'log_error').",
                    },
                    "content": {
                        "type": "string",
                        "description": "Markdown body of the note (used when action='save_note').",
                    },
                    "tags": {
                        "type": "string",
                        "description": (
                            "Optional comma-separated tags for YAML frontmatter "
                            "(used when action='save_note')."
                        ),
                    },
                    "error": {
                        "type": "string",
                        "description": "Concise description of the error committed (used when action='log_error').",
                    },
                    "rule": {
                        "type": "string",
                        "description": "Corrective rule to prevent repeating the error (used when action='log_error').",
                    },
                    "category": {
                        "type": "string",
                        "description": "Error category (ex: tela, clique, download, antigravity, voz, ferramenta).",
                    },
                    "evidence": {
                        "type": "string",
                        "description": "Root cause or tool output evidence (optional for action='log_error').",
                    },
                    "status": {
                        "type": "string",
                        "description": "Error status ('Ativo' or 'Resolvido', default 'Ativo').",
                    },
                },
                "required": ["action"],
            },
            category="memory",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "")).strip().lower()
        if action == "summary":
            return self._summary()
        if action == "search":
            return self._search(str(params.get("query", "") or ""))
        if action == "read":
            return self._read(str(params.get("path", "") or ""))
        if action == "save_note":
            return self._save_note(
                title=str(params.get("title", "") or ""),
                content=str(params.get("content", "") or ""),
                tags=params.get("tags"),
            )
        if action == "log_error":
            err_txt = str(params.get("error") or params.get("content") or "").strip()
            rule_txt = str(params.get("rule") or "").strip()
            title_txt = str(params.get("title") or "").strip()
            cat_txt = str(params.get("category") or "geral").strip() or "geral"
            ev_txt = str(params.get("evidence") or "").strip()
            status_txt = str(params.get("status") or "Ativo").strip() or "Ativo"
            res = append_error_log_entry(
                title=title_txt,
                error=err_txt,
                rule=rule_txt,
                category=cat_txt,
                evidence=ev_txt,
                source="jarvis",
                status=status_txt,
                vault_root=self._explicit_vault_root,
            )
            if not res.get("ok"):
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=str(res.get("message") or "Falha ao registrar erro no Obsidian."),
                )
            msg = (
                f"Erro já constava em '{_ERROR_LOG_REL_PATH}' (evitei duplicação)."
                if res.get("deduplicated")
                else f"Erro registrado na página única '{_ERROR_LOG_REL_PATH}'."
            )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=msg,
                metadata=res,
            )
        if action == "read_errors":
            res = read_error_log(vault_root=self._explicit_vault_root)
            if not res.get("ok"):
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=str(res.get("message") or "Não foi possível ler o registro de erros."),
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=str(res.get("content") or ""),
                metadata={"relative_path": res.get("relative_path"), "exists": res.get("exists")},
            )
        return ToolResult(
            tool_name=self.spec.name,
            success=False,
            content=f"Ação desconhecida para second_brain: '{action}'. Use summary, search, read, save_note, log_error ou read_errors.",
        )

    def _summary(self) -> ToolResult:
        root = self.vault_root
        if not root.is_dir():
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Cofre Second Brain não encontrado em '{root}'.",
            )

        sections = _read_vault_summary_sections(root)
        if not sections:
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=(
                    "Cofre acessível, mas os arquivos de resumo "
                    "(AGENTS.md e Aprendizados/Índice da wiki.md) não foram encontrados."
                ),
            )

        summary = _combine_sections_within_budget(sections, _DEFAULT_SUMMARY_CHARS)
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=summary,
        )

    def _search(self, query: str) -> ToolResult:
        cleaned_query = query.strip()
        if not cleaned_query:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Informe uma consulta (query) para pesquisar no cofre.",
            )

        root = self.vault_root
        real_root = os.path.realpath(str(root))
        if not os.path.isdir(real_root):
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Cofre Second Brain não encontrado em '{root}'.",
            )

        query_low = cleaned_query.lower()
        query_folded = _strip_accents(cleaned_query)
        terms = [t for t in re.split(r"\s+", query_folded) if len(t) >= 2] or [query_folded]

        scored_matches: list[tuple[int, str, str]] = []

        for dirpath, dirnames, filenames in os.walk(real_root, topdown=True, followlinks=False):
            # Prune blocked/sensitive directories before descending
            dirnames[:] = sorted(d for d in dirnames if not _is_blocked_dir_name(d))

            for filename in sorted(filenames):
                if not _is_allowed_extension(filename):
                    continue
                full_path = os.path.join(dirpath, filename)
                real_file = os.path.realpath(full_path)
                try:
                    common = os.path.commonpath([real_root, real_file])
                except ValueError:
                    continue
                if os.path.normcase(common) != os.path.normcase(real_root):
                    continue

                rel_native = os.path.relpath(real_file, real_root)
                if _is_sensitive_relative_path(rel_native):
                    continue

                rel_posix = rel_native.replace("\\", "/")
                name_low = rel_posix.lower()
                name_folded = _strip_accents(rel_posix)

                score = 0
                if query_low in name_low or (query_folded and query_folded in name_folded):
                    score += 12
                elif len(terms) > 1 and all(t in name_folded for t in terms):
                    score += 7
                else:
                    name_term_hits = sum(1 for t in terms if t in name_folded)
                    if name_term_hits:
                        score += name_term_hits * 3

                text = _read_safe_text_file(real_file)
                if text is None:
                    continue

                safe_text = _filter_secret_lines(text)
                text_low = safe_text.lower()
                text_folded = _strip_accents(safe_text)

                if query_low in text_low or (query_folded and query_folded in text_folded):
                    score += 8
                    occurrences = text_folded.count(query_folded) if query_folded else 1
                    score += min(occurrences, 5)
                elif len(terms) > 1 and all(t in text_folded for t in terms):
                    score += 5
                else:
                    body_hits = sum(1 for t in terms if t in text_folded)
                    if body_hits == len(terms):
                        score += 4
                    elif body_hits > 0 and len(terms) > 2 and body_hits >= len(terms) - 1:
                        score += body_hits

                if score > 0 and rel_posix == _ERROR_LOG_REL_PATH and (
                    "erro" in query_folded or "registro" in query_folded
                ):
                    score += 12

                if score > 0:
                    excerpt = _make_excerpt(safe_text, query_low, query_folded)
                    scored_matches.append((score, rel_posix, excerpt))

        if not scored_matches:
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=f"Nenhuma nota encontrada para '{cleaned_query}'.",
            )

        scored_matches.sort(key=lambda item: (-item[0], item[1].lower()))
        top_matches = scored_matches[:_DEFAULT_SEARCH_LIMIT]

        lines = [f"Encontradas {len(scored_matches)} notas (exibindo top {len(top_matches)}):"]
        for idx, (_score, rel_posix, excerpt) in enumerate(top_matches, start=1):
            if excerpt:
                lines.append(f"{idx}. {rel_posix} — {excerpt}")
            else:
                lines.append(f"{idx}. {rel_posix}")

        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content="\n".join(lines),
            metadata={"matches": [m[1] for m in top_matches]},
        )

    def _read(self, rel_path: str) -> ToolResult:
        root = self.vault_root
        real_target, err = _resolve_safe_read_path(root, rel_path)
        if err or not real_target:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=err or "Não foi possível ler o arquivo solicitado.",
            )

        text = _read_safe_text_file(real_target)
        if text is None:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Arquivo não pôde ser lido (binário, grande demais ou ilegível).",
            )

        safe_text = _filter_secret_lines(text)
        real_root = os.path.realpath(str(root))
        rel_posix = os.path.relpath(real_target, real_root).replace("\\", "/")
        capped = _truncate_clean(safe_text, _DEFAULT_READ_CHARS)
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=f"# {rel_posix}\n\n{capped}" if capped else f"# {rel_posix}\n\n(vazio)",
            metadata={"relative_path": rel_posix},
        )

    def _save_note(
        self,
        *,
        title: str,
        content: str,
        tags: str | list[str] | None = None,
    ) -> ToolResult:
        clean_title = title.strip()
        clean_content = content.strip()
        if not clean_title:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Informe um título (title) para salvar a nota.",
            )
        if not clean_content:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Informe o conteúdo (content) para salvar a nota.",
            )

        root = self.vault_root
        real_root = os.path.realpath(str(root))
        if not os.path.isdir(real_root):
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content=f"Cofre Second Brain não encontrado em '{root}'.",
            )

        notes_dir = os.path.join(real_root, _NOTES_SUBDIR)
        os.makedirs(notes_dir, exist_ok=True)
        real_notes_dir = os.path.realpath(notes_dir)

        try:
            common = os.path.commonpath([real_root, real_notes_dir])
        except ValueError:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Erro de segurança: diretório Jarvis/Notas fora do cofre.",
            )
        if os.path.normcase(common) != os.path.normcase(real_root):
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Erro de segurança: diretório Jarvis/Notas fora do cofre.",
            )

        date_str = datetime.now().strftime("%Y-%m-%d")
        slug = _slugify(clean_title)
        if _is_central_error_log_title(clean_title):
            err_res = append_error_log_entry(
                title=clean_title,
                error=clean_content,
                category="nota",
                source="jarvis",
                vault_root=root,
            )
            if not err_res.get("ok"):
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=str(err_res.get("message") or "Falha ao registrar erro em Jarvis/Notas."),
                )
            return ToolResult(
                tool_name=self.spec.name,
                success=True,
                content=(
                    f"Entrada adicionada ao registro único em '{_ERROR_LOG_REL_PATH}'."
                ),
                metadata=err_res,
            )

        parsed_tags = _parse_tags(tags)
        yaml_tags = _format_yaml_tags(parsed_tags)

        heading_prefix = "" if clean_content.startswith("#") else f"# {clean_title}\n\n"
        note_body = (
            "---\n"
            f"date: {date_str}\n"
            "source: jarvis\n"
            f"tags: {yaml_tags}\n"
            "---\n\n"
            f"{heading_prefix}{clean_content}\n"
        )

        # Exclusive creation loop guarantees we NEVER overwrite an existing note.
        suffix_num = 1
        created_path: Optional[str] = None
        while suffix_num <= 9999:
            filename = (
                f"{date_str}-{slug}.md"
                if suffix_num == 1
                else f"{date_str}-{slug}-{suffix_num}.md"
            )
            candidate = os.path.join(real_notes_dir, filename)
            real_candidate_dir = os.path.realpath(os.path.dirname(candidate))
            if os.path.normcase(real_candidate_dir) != os.path.normcase(real_notes_dir):
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content="Erro de segurança ao resolver caminho da nova nota.",
                )
            try:
                with open(candidate, "x", encoding="utf-8", newline="\n") as fh:
                    fh.write(note_body)
                created_path = candidate
                break
            except FileExistsError:
                suffix_num += 1
            except OSError as exc:
                return ToolResult(
                    tool_name=self.spec.name,
                    success=False,
                    content=f"Erro ao salvar nota no cofre: {exc}",
                )

        if not created_path:
            return ToolResult(
                tool_name=self.spec.name,
                success=False,
                content="Não foi possível gerar um nome único para a nota.",
            )

        rel_posix = os.path.relpath(created_path, real_root).replace("\\", "/")
        return ToolResult(
            tool_name=self.spec.name,
            success=True,
            content=f"Nota salva com sucesso em '{rel_posix}'.",
            metadata={"relative_path": rel_posix, "path": created_path},
        )


def _is_central_error_log_title(title: str) -> bool:
    """Detect note titles aimed at the unified Jarvis error log to avoid fragmented notes."""
    folded = _strip_accents(title or "")
    folded = re.sub(r"[\s\-_]+", " ", folded).strip()
    if not folded:
        return False
    return folded in {
        "registro de erros",
        "registro de erros adicao",
        "registro de erros atualizacao",
        "registro de erros do jarvis",
        "log de erros",
        "erros do jarvis",
    } or folded.startswith("registro de erros")


def _resolve_error_log_paths(vault_root: Path | str | None = None) -> tuple[Optional[str], Optional[str], str]:
    root = get_vault_root(vault_root)
    real_root = os.path.realpath(str(root))
    if not os.path.isdir(real_root):
        return None, None, f"Cofre Second Brain não encontrado em '{root}'."
    notes_dir = os.path.join(real_root, _NOTES_SUBDIR)
    os.makedirs(notes_dir, exist_ok=True)
    real_notes_dir = os.path.realpath(notes_dir)
    target = os.path.join(real_notes_dir, _ERROR_LOG_FILENAME)
    real_target = os.path.realpath(target)
    try:
        common = os.path.commonpath([real_root, real_target])
    except ValueError:
        return None, None, "Erro de segurança: caminho de Registro de Erros fora do cofre."
    if os.path.normcase(common) != os.path.normcase(real_root):
        return None, None, "Erro de segurança: caminho de Registro de Erros fora do cofre."
    return real_root, real_target, ""


def _sanitize_error_log_fields(
    raw_error: str, raw_rule: str, raw_title: str, raw_category: str
) -> tuple[str, str, str]:
    """Strip nested Markdown headers/bullets so error entries never corrupt Registro de Erros.md."""
    extracted_rules: list[str] = []
    cleaned_lines: list[str] = []
    for raw_ln in (raw_error or "").splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        if re.match(r"^#{1,6}\s+", ln):
            heading_txt = re.sub(r"^#{1,6}\s+", "", ln).strip()
            low_h = _strip_accents(heading_txt)
            if "registro de erros" in low_h or re.match(r"^\[\d{4}-\d{2}-\d{2}", heading_txt):
                continue
        m_rule = re.match(r"^(?:[-*]\s*)?\*\*Regra(?:\s+aprendida)?:\*\*\s*(.+)$", ln, flags=re.IGNORECASE)
        if m_rule:
            extracted_rules.append(m_rule.group(1).strip())
            continue
        m_err = re.match(r"^(?:[-*]\s*)?\*\*Erro:\*\*\s*(.+)$", ln, flags=re.IGNORECASE)
        if m_err:
            cleaned_lines.append(m_err.group(1).strip())
            continue
        ln = re.sub(r"^[-*]\s+", "", ln).strip()
        if ln:
            cleaned_lines.append(ln)

    clean_error = re.sub(r"\s+", " ", " ".join(cleaned_lines)).strip()
    rule_candidate = (raw_rule or "").strip() or (" ".join(extracted_rules)).strip()
    rule_lines: list[str] = []
    for raw_rln in rule_candidate.splitlines():
        rln = raw_rln.strip()
        if not rln or re.match(r"^#{1,6}\s+", rln):
            continue
        rln = re.sub(
            r"^(?:[-*]\s*)?\*\*Regra(?:\s+aprendida)?:\*\*\s*",
            "",
            rln,
            flags=re.IGNORECASE,
        )
        rln = re.sub(r"^[-*]\s+", "", rln).strip()
        if rln:
            rule_lines.append(rln)
    clean_rule = re.sub(r"\s+", " ", " ".join(rule_lines)).strip()

    clean_title = raw_title.strip()
    title_norm = _strip_accents(clean_title)
    cat_norm = _strip_accents(raw_category)
    if (
        not clean_title
        or title_norm == cat_norm
        or title_norm in ("geral", "tela", "sistema", "antigravity", "registro de erros do jarvis", "registro de erros")
    ):
        snippet = clean_error or clean_rule or "Erro operacional"
        clean_title = (snippet[:64].rsplit(" ", 1)[0] if len(snippet) > 64 else snippet) or "Erro operacional"

    return clean_error, clean_rule, clean_title[:100]


def append_error_log_entry(
    *,
    title: str = "",
    error: str = "",
    rule: str = "",
    category: str = "geral",
    evidence: str = "",
    source: str = "jarvis",
    status: str = "Ativo",
    vault_root: Path | str | None = None,
) -> dict[str, Any]:
    """Append a structured, deduplicated error entry to `Jarvis/Notas/Registro de Erros.md`."""
    raw_error = _filter_secret_lines(str(error or "")).strip()
    raw_rule = _filter_secret_lines(str(rule or "")).strip()
    clean_evidence = _filter_secret_lines(str(evidence or "")).strip()
    clean_category = re.sub(r"[\r\n]+", " ", str(category or "geral")).strip()[:50] or "geral"
    clean_source = re.sub(r"[\r\n]+", " ", str(source or "jarvis")).strip()[:40] or "jarvis"
    clean_status = re.sub(r"[\r\n]+", " ", str(status or "Ativo")).strip()[:30] or "Ativo"
    raw_title = re.sub(r"[\r\n]+", " ", str(title or "")).strip()[:100]

    clean_error, clean_rule, clean_title = _sanitize_error_log_fields(
        raw_error, raw_rule, raw_title, clean_category
    )

    if not clean_error and clean_rule:
        clean_error = f"Correção registrada para '{clean_title or clean_category}'."
    if not clean_error:
        return {"ok": False, "message": "Informe a descrição do erro ('error') para registrar."}

    real_root, real_target, err_msg = _resolve_error_log_paths(vault_root)
    if not real_target or not real_root:
        return {"ok": False, "message": err_msg or "Falha ao resolver caminho do registro."}

    now = datetime.now()
    date_iso = now.strftime("%Y-%m-%d")
    stamp = now.strftime("%Y-%m-%d %H:%M")

    norm_err_key = _strip_accents(re.sub(r"\s+", " ", clean_error))
    norm_status_key = _strip_accents(clean_status)

    with _ERROR_LOG_LOCK:
        existing_text = ""
        if os.path.isfile(real_target):
            existing_text = _read_safe_text_file(real_target) or ""

        if not existing_text.strip():
            header = (
                "---\n"
                f"date: {date_iso}\n"
                "source: jarvis\n"
                "tags: [erros, jarvis, sistema]\n"
                "---\n\n"
                "# Registro de Erros do J.A.R.V.I.S.\n\n"
                "Página única e centralizada para registrar erros cometidos pelo Jarvis, "
                "causas identificadas e regras aprendidas (sincronizada automaticamente com o cérebro em `~/.openjarvis/brain/lessons.json`).\n"
            )
            existing_text = header
        else:
            # Check individual recent sections for an identical error + status to avoid false dedup
            sections = existing_text[-16000:].split("\n### ")
            for sec in sections:
                sec_folded = _strip_accents(re.sub(r"\s+", " ", sec))
                if norm_err_key and norm_err_key in sec_folded and f"**status:** {norm_status_key}" in sec_folded:
                    return {
                        "ok": True,
                        "deduplicated": True,
                        "relative_path": _ERROR_LOG_REL_PATH,
                        "path": real_target,
                    }

        lines = [
            "",
            f"### [{stamp}] {clean_category} — {clean_title}",
            f"- **Status:** {clean_status}",
            f"- **Origem:** {clean_source}",
            f"- **Erro:** {clean_error}",
        ]
        if clean_evidence:
            lines.append(f"- **Causa / Evidência:** {clean_evidence}")
        if clean_rule:
            lines.append(f"- **Regra aprendida:** {clean_rule}")

        block = "\n".join(lines) + "\n"
        new_full = existing_text.rstrip() + "\n" + block
        try:
            with open(real_target, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(new_full)
        except OSError as exc:
            return {"ok": False, "message": f"Falha ao gravar {_ERROR_LOG_REL_PATH}: {exc}"}

    return {
        "ok": True,
        "deduplicated": False,
        "relative_path": _ERROR_LOG_REL_PATH,
        "path": real_target,
        "status": clean_status,
        "category": clean_category,
    }


def read_error_log(
    max_chars: int = _DEFAULT_READ_CHARS,
    vault_root: Path | str | None = None,
) -> dict[str, Any]:
    """Read the central `Jarvis/Notas/Registro de Erros.md` file safely."""
    root = get_vault_root(vault_root)
    real_root = os.path.realpath(str(root))
    if not os.path.isdir(real_root):
        return {"ok": False, "message": f"Cofre Second Brain não encontrado em '{root}'."}
    target = os.path.join(real_root, _NOTES_SUBDIR, _ERROR_LOG_FILENAME)
    real_target = os.path.realpath(target)
    try:
        common = os.path.commonpath([real_root, real_target])
    except ValueError:
        return {"ok": False, "message": "Erro de segurança ao ler Registro de Erros."}
    if os.path.normcase(common) != os.path.normcase(real_root):
        return {"ok": False, "message": "Erro de segurança ao ler Registro de Erros."}

    if not os.path.isfile(real_target):
        return {
            "ok": True,
            "exists": False,
            "relative_path": _ERROR_LOG_REL_PATH,
            "content": "Ainda não há entradas em Jarvis/Notas/Registro de Erros.md.",
        }

    text = _read_safe_text_file(real_target)
    if text is None:
        return {"ok": False, "message": "Não foi possível ler Registro de Erros.md."}
    safe_text = _filter_secret_lines(text).strip()
    if len(safe_text) > max_chars:
        safe_text = "...\n" + safe_text[-(max_chars - 4) :].lstrip()
    return {
        "ok": True,
        "exists": True,
        "relative_path": _ERROR_LOG_REL_PATH,
        "content": f"# {_ERROR_LOG_REL_PATH}\n\n{safe_text}",
    }


def list_error_log_entries(
    limit: int = 12,
    vault_root: Path | str | None = None,
) -> list[dict[str, str]]:
    """Parse structured entries from `Jarvis/Notas/Registro de Erros.md`, newest first."""
    _real_root, real_target, _err = _resolve_error_log_paths(vault_root)
    if not real_target or not os.path.isfile(real_target):
        return []
    text = _read_safe_text_file(real_target)
    if not text:
        return []
    safe = _filter_secret_lines(text)
    chunks = re.split(r"(?m)^###\s+", safe)
    entries: list[dict[str, str]] = []
    for chunk in chunks:
        lines = [ln.rstrip() for ln in chunk.splitlines() if ln.strip()]
        if not lines:
            continue
        header = lines[0].strip()
        m_hdr = re.match(r"^\[([^\]]+)\]\s*([^—-]+?)\s*(?:—|-)\s*(.+)$", header)
        if not m_hdr:
            continue
        item: dict[str, str] = {
            "timestamp": m_hdr.group(1).strip(),
            "category": m_hdr.group(2).strip(),
            "title": m_hdr.group(3).strip(),
            "status": "Ativo",
            "origin": "",
            "error": "",
            "evidence": "",
            "rule": "",
        }
        for ln in lines[1:]:
            s = ln.strip()
            if s.lower().startswith("- **status:**"):
                item["status"] = s.split(":**", 1)[1].strip()
            elif s.lower().startswith("- **origem:**"):
                item["origin"] = s.split(":**", 1)[1].strip()
            elif s.lower().startswith("- **erro:**"):
                item["error"] = s.split(":**", 1)[1].strip()
            elif s.lower().startswith("- **causa"):
                item["evidence"] = s.split(":**", 1)[1].strip()
            elif s.lower().startswith("- **regra"):
                item["rule"] = s.split(":**", 1)[1].strip()
        entries.append(item)

    entries.reverse()
    return entries[: max(1, int(limit))]


__all__ = [
    "DEFAULT_SECOND_BRAIN_ROOT",
    "ENV_SECOND_BRAIN_ROOT",
    "SecondBrainTool",
    "append_error_log_entry",
    "get_vault_root",
    "list_error_log_entries",
    "load_live_memory_context",
    "read_error_log",
]
