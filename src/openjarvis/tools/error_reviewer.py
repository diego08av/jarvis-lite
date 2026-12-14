"""Continuous self-review & improvement engine for Jarvis logged errors and Brain lessons."""

from __future__ import annotations

import atexit
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.jarvis_brain import add_lesson, get_brain_dir, load_lessons
from openjarvis.tools.second_brain import get_vault_root, list_error_log_entries

logger = logging.getLogger(__name__)

_CONFIG_FILENAME = "error_review_config.json"
_REPORT_FILENAME = "error_review_report.json"
_PLAN_REL_PATH = "Jarvis/Notas/Plano de Melhorias do Jarvis.md"

_REVIEW_LOCK = threading.RLock()
_SCHEDULER_LOCK = threading.Lock()
_SCHEDULER_STOP = threading.Event()
_SCHEDULER_THREAD: Optional[threading.Thread] = None

DEFAULT_ERROR_REVIEW_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "interval_minutes": 60,
    "last_reviewed_at": "",
    "last_reviewed_ts": 0.0,
    "last_fingerprint": "",
}


def _now_local_str() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{uuid.uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _get_config_path() -> Path:
    return get_brain_dir() / _CONFIG_FILENAME


def _get_report_path() -> Path:
    return get_brain_dir() / _REPORT_FILENAME


def load_error_review_config() -> Dict[str, Any]:
    with _REVIEW_LOCK:
        path = _get_config_path()
        cfg = dict(DEFAULT_ERROR_REVIEW_CONFIG)
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg.update(raw)
            except Exception as exc:
                logger.warning("Falha ao ler error_review_config.json: %s", exc)
        cfg["enabled"] = bool(cfg.get("enabled", True))
        try:
            cfg["interval_minutes"] = max(5, min(1440, int(cfg.get("interval_minutes") or 60)))
        except (TypeError, ValueError):
            cfg["interval_minutes"] = 60
        try:
            cfg["last_reviewed_ts"] = float(cfg.get("last_reviewed_ts") or 0.0)
        except (TypeError, ValueError):
            cfg["last_reviewed_ts"] = 0.0
        cfg["last_reviewed_at"] = str(cfg.get("last_reviewed_at") or "")
        cfg["last_fingerprint"] = str(cfg.get("last_fingerprint") or "")
        return cfg


def save_error_review_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    with _REVIEW_LOCK:
        cfg = load_error_review_config()
        if "enabled" in patch and patch["enabled"] is not None:
            cfg["enabled"] = bool(patch["enabled"])
        if "interval_minutes" in patch and patch["interval_minutes"] is not None:
            try:
                cfg["interval_minutes"] = max(5, min(1440, int(patch["interval_minutes"])))
            except (TypeError, ValueError):
                pass
        if "last_reviewed_at" in patch and patch["last_reviewed_at"] is not None:
            cfg["last_reviewed_at"] = str(patch["last_reviewed_at"])
        if "last_reviewed_ts" in patch and patch["last_reviewed_ts"] is not None:
            cfg["last_reviewed_ts"] = float(patch["last_reviewed_ts"])
        if "last_fingerprint" in patch and patch["last_fingerprint"] is not None:
            cfg["last_fingerprint"] = str(patch["last_fingerprint"])
        _atomic_write_json(_get_config_path(), cfg)
        return cfg


def load_last_error_review_report() -> Dict[str, Any]:
    with _REVIEW_LOCK:
        path = _get_report_path()
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return dict(raw) if isinstance(raw, dict) else {}
        except Exception:
            return {}


def get_error_review_status() -> Dict[str, Any]:
    """Return current auto-review config merged with latest review report summary."""
    cfg = load_error_review_config()
    report = load_last_error_review_report()
    return {
        **cfg,
        "plan_note_path": _PLAN_REL_PATH,
        "last_report": report,
    }


def _compute_entries_fingerprint(entries: List[Dict[str, Any]]) -> str:
    payload = [
        {
            "timestamp": e.get("timestamp", ""),
            "category": e.get("category", ""),
            "title": e.get("title", ""),
            "status": e.get("status", ""),
            "error": e.get("error", ""),
            "rule": e.get("rule", ""),
        }
        for e in entries
    ]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _resolve_plan_note_path(vault_root: Optional[Path | str] = None) -> Path:
    root = Path(vault_root).expanduser().resolve() if vault_root else get_vault_root().resolve()
    notes_dir = root / "Jarvis" / "Notas"
    notes_dir.mkdir(parents=True, exist_ok=True)
    target = (notes_dir / "Plano de Melhorias do Jarvis.md").resolve()
    if os.path.normcase(os.path.commonpath([str(root), str(target)])) != os.path.normcase(str(root)):
        raise PermissionError("Caminho de melhoria fora do cofre Obsidian.")
    return target


def _strip_json_fences(raw: str) -> str:
    txt = (raw or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def _deterministic_review(
    entries: List[Dict[str, Any]],
    existing_lessons: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Offline fallback analyzer extracting concrete missing rules and recurring error clusters."""
    seen_rules = {
        str(l.get("rule") or "").strip().casefold()
        for l in existing_lessons
        if l.get("rule")
    }
    new_lessons: List[Dict[str, str]] = []
    code_improvements: List[Dict[str, Any]] = []
    cat_counts: Counter[str] = Counter()

    active_entries = [e for e in entries if "resolvido" not in str(e.get("status") or "").lower()]
    for e in entries:
        cat = str(e.get("category") or "geral").strip()
        if cat:
            cat_counts[cat] += 1

    for e in active_entries:
        cat = str(e.get("category") or "geral").strip() or "geral"
        title = str(e.get("title") or cat).strip()
        err = str(e.get("error") or "").strip()
        rule = str(e.get("rule") or "").strip()
        status_low = str(e.get("status") or "").lower()

        if rule and len(rule) >= 12 and rule.casefold() not in seen_rules and len(new_lessons) < 5:
            new_lessons.append(
                {
                    "topic": cat[:60],
                    "rule": rule[:260],
                    "mistake": err[:180],
                }
            )
            seen_rules.add(rule.casefold())

        is_pending_cfg = "pendente" in status_low or "senha de app" in status_low
        if is_pending_cfg or "ferramenta:" in cat.lower() or cat_counts[cat] >= 2:
            probable = ["src/openjarvis/server/live_routes.py"]
            if "browser" in cat.lower() or "click" in cat.lower():
                probable = [
                    "src/openjarvis/tools/browser_control.py",
                    "src/openjarvis/tools/desktop_vision.py",
                ]
            elif "gmail" in cat.lower() or "calendar" in cat.lower():
                probable = ["src/openjarvis/tools/google_workspace.py"]
            elif "tela" in cat.lower() or "screen" in cat.lower():
                probable = [
                    "src/openjarvis/tools/desktop_vision.py",
                    "src/openjarvis/tools/screen_agent.py",
                ]
            code_improvements.append(
                {
                    "title": title[:100],
                    "category": cat,
                    "probable_files": probable,
                    "root_cause": err[:220] or f"Falha recorrente ou pendente em {cat}.",
                    "suggested_fix": rule[:220]
                    or (
                        "Revisar fluxo e validar tratamento de erro na ferramenta correspondente."
                        if not is_pending_cfg
                        else "Concluir configuração externa pendente em Cérebro & Skills -> Conexões."
                    ),
                    "severity": "alta" if cat_counts[cat] >= 2 else "media",
                }
            )

    if not entries:
        summary_pt = "Nenhum erro encontrado no Registro de Erros no momento."
    elif not active_entries:
        summary_pt = (
            f"Revisei {len(entries)} registros recentes no Obsidian; "
            f"todos os problemas de código constam como resolvidos ({len(new_lessons)} regra(s) nova(s))."
        )
    else:
        summary_pt = (
            f"Analisei {len(entries)} registros ({len(active_entries)} ainda ativos/pendentes). "
            f"Apliquei {len(new_lessons)} nova(s) regra(s) no Cérebro e listei {len(code_improvements)} melhoria(s) no Plano."
        )
    return {
        "new_lessons": new_lessons,
        "code_improvements": code_improvements[:8],
        "summary_pt": summary_pt,
        "model": "deterministic",
    }


def _llm_review(
    entries: List[Dict[str, Any]],
    existing_lessons: List[Dict[str, Any]],
) -> Dict[str, Any]:
    from google.genai import types
    from openjarvis.tools.background_research import (
        _create_genai_client,
        _generate_content_with_fallback,
    )

    existing_block = "\n".join(
        f"- {l.get('topic', '')}: {l.get('rule', '')}"
        for l in existing_lessons[-35:]
        if l.get("rule")
    ) or "(nenhuma)"

    entries_json = json.dumps(entries[:25], ensure_ascii=False)
    prompt = (
        "Você é o Engenheiro de Autoaprimoramento do J.A.R.V.I.S.\n"
        "Analise os erros registrados abaixo e as lições já aprendidas.\n"
        "1) Em 'new_lessons', extraia SOMENTE regras duráveis NOVAS (não repita nada já salvo abaixo) "
        "que evitem que o Jarvis repita os erros nas próximas conversas.\n"
        "2) Em 'code_improvements', liste problemas recorrentes ou limitações técnicas que exijam melhoria "
        "no código-fonte Python/React ou configuração.\n"
        "3) Em 'summary_pt', escreva 2 ou 3 frases claras em PT-BR resumindo o diagnóstico.\n\n"
        'Responda SOMENTE JSON puro: {"new_lessons": [{"topic": "...", "rule": "...", "mistake": "..."}], '
        '"code_improvements": [{"title": "...", "category": "...", "probable_files": ["..."], "root_cause": "...", "suggested_fix": "...", "severity": "alta|media|baixa"}], '
        '"summary_pt": "..."}\n\n'
        f"LIÇÕES JÁ SALVAS NO CÉREBRO:\n{existing_block}\n\n"
        f"REGISTROS DE ERROS RECENTES:\n{entries_json}"
    )

    client = _create_genai_client()
    resp, model_name = _generate_content_with_fallback(
        client,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            temperature=0.15,
        ),
        preferred_model="gemini-3.5-flash-lite",
    )
    raw = _strip_json_fences(getattr(resp, "text", None) or "")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("LLM error review returned non-object JSON.")
    return {
        "new_lessons": list(parsed.get("new_lessons") or [])[:5],
        "code_improvements": list(parsed.get("code_improvements") or [])[:10],
        "summary_pt": str(parsed.get("summary_pt") or "").strip(),
        "model": model_name,
    }


def _render_improvement_plan_md(
    *,
    reviewed_at: str,
    model_used: str,
    entries: List[Dict[str, Any]],
    applied_lessons: List[Dict[str, Any]],
    code_improvements: List[Dict[str, Any]],
    summary_pt: str,
) -> str:
    cat_counts = Counter(str(e.get("category") or "geral").strip() for e in entries)
    active_count = sum(
        1 for e in entries if "resolvido" not in str(e.get("status") or "").lower()
    )
    resolved_count = len(entries) - active_count
    recurring = [(cat, cnt) for cat, cnt in cat_counts.most_common() if cnt >= 2]

    lines: List[str] = [
        "# Plano de Melhorias Contínuas do J.A.R.V.I.S.",
        "",
        f"> Última revisão automática: **{reviewed_at}** · Motor: `{model_used}`  ",
        f"> Registros analisados: **{len(entries)}** ({active_count} ativo(s)/pendente(s), {resolved_count} resolvido(s))",
        "",
        "## Resumo da Revisão",
        summary_pt or "Revisão concluída.",
        "",
        "## Lições aplicadas automaticamente no Cérebro",
    ]
    if applied_lessons:
        for item in applied_lessons:
            lines.append(
                f"- **{item.get('topic', 'geral')}**: {item.get('rule', '')}"
            )
    else:
        lines.append("- Nenhuma lição inédita precisou ser adicionada nesta revisão (Cérebro já atualizado).")

    lines.extend(["", "## Sugestões e Melhorias de Código (Backlog para Antigravity)"])
    if code_improvements:
        for idx, imp in enumerate(code_improvements, 1):
            sev = str(imp.get("severity") or "media").upper()
            files = ", ".join(f"`{f}`" for f in (imp.get("probable_files") or []) if f)
            lines.append(f"### {idx}. [{sev}] {imp.get('title', 'Melhoria')}")
            lines.append(f"- **Categoria:** {imp.get('category', 'geral')}")
            if files:
                lines.append(f"- **Arquivos prováveis:** {files}")
            lines.append(f"- **Causa raiz:** {imp.get('root_cause', '')}")
            lines.append(f"- **Correção sugerida:** {imp.get('suggested_fix', '')}")
            lines.append("")
    else:
        lines.append("- Nenhuma pendência estrutural de código aberta no momento.")

    lines.extend(["", "## Padrões Recorrentes por Categoria"])
    if recurring:
        for cat, cnt in recurring:
            lines.append(f"- `{cat}`: {cnt} ocorrência(s)")
    else:
        lines.append("- Nenhuma recorrência significativa detectada.")
    lines.append("")
    return "\n".join(lines)


def run_error_review(
    *,
    force: bool = False,
    use_llm: bool = True,
    vault_root: Optional[Path | str] = None,
) -> Dict[str, Any]:
    """Review recent Obsidian error logs, distill durable Brain lessons, and update improvement backlog."""
    with _REVIEW_LOCK:
        cfg = load_error_review_config()
        entries = list_error_log_entries(limit=40, vault_root=vault_root)
        fingerprint = _compute_entries_fingerprint(entries)

        if not force and fingerprint == cfg.get("last_fingerprint") and cfg.get("last_reviewed_at"):
            report = load_last_error_review_report()
            return {
                "ok": True,
                "skipped": True,
                "reason": "Nenhum erro novo ou alterado desde a última revisão.",
                "plan_note_path": _PLAN_REL_PATH,
                **report,
            }

        existing_lessons = load_lessons()
        if use_llm and entries:
            try:
                analysis = _llm_review(entries, existing_lessons)
            except Exception as exc:
                logger.debug("LLM error review fallback to deterministic: %s", exc)
                analysis = _deterministic_review(entries, existing_lessons)
        else:
            analysis = _deterministic_review(entries, existing_lessons)

        seen_rules = {
            str(l.get("rule") or "").strip().casefold()
            for l in existing_lessons
            if l.get("rule")
        }
        seen_pairs = {
            (
                str(l.get("topic") or "").strip().casefold(),
                str(l.get("rule") or "").strip().casefold(),
            )
            for l in existing_lessons
        }

        applied_lessons: List[Dict[str, Any]] = []
        for candidate in analysis.get("new_lessons") or []:
            if not isinstance(candidate, dict):
                continue
            topic = str(candidate.get("topic") or "geral").strip()[:60] or "geral"
            rule = str(candidate.get("rule") or "").strip()[:260]
            mistake = str(candidate.get("mistake") or "").strip()[:200]
            if not rule or len(rule) < 8:
                continue
            r_key = rule.casefold()
            pair_key = (topic.casefold(), r_key)
            if r_key in seen_rules or pair_key in seen_pairs:
                continue
            created = add_lesson(
                topic=topic,
                rule=rule,
                mistake=mistake,
                enabled=True,
                sync_obsidian=False,
                source="error_reviewer",
            )
            seen_rules.add(r_key)
            seen_pairs.add(pair_key)
            applied_lessons.append(created)

        reviewed_at = _now_local_str()
        code_improvements = list(analysis.get("code_improvements") or [])
        summary_pt = str(analysis.get("summary_pt") or "").strip() or (
            f"Revisão concluída com {len(applied_lessons)} nova(s) lição(ões) e {len(code_improvements)} melhoria(s)."
        )
        model_used = str(analysis.get("model") or "deterministic")

        plan_md = _render_improvement_plan_md(
            reviewed_at=reviewed_at,
            model_used=model_used,
            entries=entries,
            applied_lessons=applied_lessons,
            code_improvements=code_improvements,
            summary_pt=summary_pt,
        )
        plan_path = _resolve_plan_note_path(vault_root=vault_root)
        plan_path.write_text(plan_md, encoding="utf-8")

        report = {
            "reviewed_at": reviewed_at,
            "model": model_used,
            "entries_analyzed": len(entries),
            "applied_lessons_count": len(applied_lessons),
            "applied_lessons": applied_lessons,
            "improvements_count": len(code_improvements),
            "code_improvements": code_improvements,
            "summary": summary_pt,
            "plan_note_path": _PLAN_REL_PATH,
        }
        _atomic_write_json(_get_report_path(), report)
        save_error_review_config(
            {
                "last_reviewed_at": reviewed_at,
                "last_reviewed_ts": time.time(),
                "last_fingerprint": fingerprint,
            }
        )

    try:
        from openjarvis.server.desktop_routes import broadcast_hotkey_event

        broadcast_hotkey_event(
            {
                "event": "error_review_done",
                "reviewed_at": report["reviewed_at"],
                "applied_lessons_count": report["applied_lessons_count"],
                "improvements_count": report["improvements_count"],
                "summary": report["summary"],
            }
        )
    except Exception:
        pass

    return {"ok": True, "skipped": False, **report}


def _error_review_scheduler_loop() -> None:
    logger.info("Jarvis continuous error review scheduler started.")
    # Initial startup grace so boot stays instant and quiet
    if _SCHEDULER_STOP.wait(45.0):
        return
    while not _SCHEDULER_STOP.is_set():
        try:
            cfg = load_error_review_config()
            if cfg.get("enabled", True):
                interval_secs = max(300, int(cfg.get("interval_minutes") or 60) * 60)
                elapsed = time.time() - float(cfg.get("last_reviewed_ts") or 0.0)
                if elapsed >= interval_secs:
                    run_error_review(force=False, use_llm=True)
        except Exception as exc:
            logger.debug("Error review scheduler tick failed: %s", exc)
        _SCHEDULER_STOP.wait(5.0)
    logger.info("Jarvis continuous error review scheduler stopped.")


def start_error_review_scheduler() -> bool:
    """Start daemon thread that periodically audits Registro de Erros and updates improvements."""
    global _SCHEDULER_THREAD
    with _SCHEDULER_LOCK:
        if _SCHEDULER_THREAD is not None and _SCHEDULER_THREAD.is_alive():
            return False
        _SCHEDULER_STOP.clear()
        _SCHEDULER_THREAD = threading.Thread(
            target=_error_review_scheduler_loop,
            name="jarvis-error-reviewer",
            daemon=True,
        )
        _SCHEDULER_THREAD.start()
        return True


def stop_error_review_scheduler() -> None:
    """Stop continuous error review scheduler gracefully."""
    global _SCHEDULER_THREAD
    with _SCHEDULER_LOCK:
        _SCHEDULER_STOP.set()
        thread = _SCHEDULER_THREAD
        _SCHEDULER_THREAD = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.5)


atexit.register(stop_error_review_scheduler)


@ToolRegistry.register("error_review")
class ErrorReviewTool(BaseTool):
    """Audit Obsidian error logs, distill permanent Brain lessons, and manage continuous auto-review."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="error_review",
            description=(
                "Revisa periodicamente os erros registrados no Obsidian ('Jarvis/Notas/Registro de Erros.md'), "
                "extrai lições permanentes para o Cérebro do Jarvis e mantém um plano de melhorias de código em "
                "'Jarvis/Notas/Plano de Melhorias do Jarvis.md'. Ações: 'review_now', 'status', 'configure'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["review_now", "status", "configure"],
                        "description": "Operação desejada.",
                    },
                    "enabled": {
                        "type": "boolean",
                        "description": "Ativa ou desativa a auto-revisão periódica (action='configure').",
                    },
                    "interval_minutes": {
                        "type": "integer",
                        "description": "Intervalo entre revisões automáticas em minutos (5 a 1440).",
                    },
                    "force": {
                        "type": "boolean",
                        "description": "Se true em 'review_now', reanalisa mesmo sem erros novos.",
                        "default": True,
                    },
                },
                "required": ["action"],
            },
            category="system",
            latency_estimate=1.2,
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "status").strip().lower()
        try:
            if action == "status":
                st = get_error_review_status()
                last_rep = st.get("last_report") or {}
                state_txt = "ativada" if st["enabled"] else "desativada"
                last_txt = st["last_reviewed_at"] or "ainda não executada"
                extra = (
                    f" Último resumo: {last_rep.get('summary')}"
                    if last_rep.get("summary")
                    else ""
                )
                return ToolResult(
                    tool_name="error_review",
                    content=(
                        f"Auto-revisão de erros {state_txt} (a cada {st['interval_minutes']} min). "
                        f"Última revisão: {last_txt}.{extra}"
                    ),
                    success=True,
                    metadata=st,
                )

            if action == "configure":
                patch: Dict[str, Any] = {}
                if "enabled" in params and params["enabled"] is not None:
                    patch["enabled"] = bool(params["enabled"])
                if "interval_minutes" in params and params["interval_minutes"] is not None:
                    patch["interval_minutes"] = int(params["interval_minutes"])
                cfg = save_error_review_config(patch)
                if cfg.get("enabled"):
                    start_error_review_scheduler()
                return ToolResult(
                    tool_name="error_review",
                    content=(
                        f"Auto-revisão {'ativada' if cfg['enabled'] else 'pausada'} "
                        f"(intervalo: {cfg['interval_minutes']} min)."
                    ),
                    success=True,
                    metadata=cfg,
                )

            if action == "review_now":
                force = bool(params.get("force", True))
                res = run_error_review(force=force, use_llm=True)
                if res.get("skipped"):
                    return ToolResult(
                        tool_name="error_review",
                        content=str(res.get("reason") or "Nenhum erro novo para revisar."),
                        success=True,
                        metadata=res,
                    )
                return ToolResult(
                    tool_name="error_review",
                    content=str(res.get("summary") or "Revisão de erros concluída."),
                    success=True,
                    metadata=res,
                )

            return ToolResult(
                tool_name="error_review",
                content=f"Ação inválida em error_review: {action!r}. Use review_now, status ou configure.",
                success=False,
            )
        except Exception as exc:
            logger.warning("ErrorReviewTool(%s) failed: %s", action, exc)
            return ToolResult(
                tool_name="error_review",
                content=f"Falha na revisão de erros: {exc}",
                success=False,
            )


__all__ = [
    "ErrorReviewTool",
    "DEFAULT_ERROR_REVIEW_CONFIG",
    "load_error_review_config",
    "save_error_review_config",
    "get_error_review_status",
    "run_error_review",
    "start_error_review_scheduler",
    "stop_error_review_scheduler",
]
