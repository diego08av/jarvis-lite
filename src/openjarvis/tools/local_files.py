"""Direct local file reader (.txt/.md/code/.docx/.xlsx/.pdf/images) and smart Windows clipboard reader."""

from __future__ import annotations

import binascii
import ctypes
import logging
import os
import re
import struct
import sys
import xml.etree.ElementTree as ET
import zipfile
from ctypes import wintypes
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from openjarvis.tools.second_brain import _filter_secret_lines, get_vault_root

logger = logging.getLogger(__name__)

_MAX_FILE_BYTES = 16 * 1024 * 1024  # 16 MB safety limit
_MAX_TEXT_OUTPUT = 9000

_TEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".tsv",
        ".json",
        ".jsonl",
        ".log",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".xml",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".sql",
        ".sh",
        ".ps1",
        ".bat",
        ".cmd",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".go",
        ".rs",
    }
)
_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
)
_SECRET_FILENAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(^|[\\/])\.env(\..+)?$", re.IGNORECASE),
    re.compile(r"(credentials|client_secret|google_config|secrets?)\.(json|yaml|yml|ini|txt)$", re.IGNORECASE),
    re.compile(r"\.(pem|key|p12|pfx|ppk|kdbx)$", re.IGNORECASE),
    re.compile(r"(^|[\\/])id_(rsa|ed25519|ecdsa)(\.pub)?$", re.IGNORECASE),
    re.compile(r"[\\/](\.ssh|\.aws|\.gnupg|\.openjarvis[\\/]\.env)([\\/]|$)", re.IGNORECASE),
)

_CF_UNICODETEXT = 13
_CF_DIB = 8
_CF_DIBV5 = 17
_CF_HDROP = 15

_KNOWN_FOLDER_ALIASES: dict[str, tuple[str, ...]] = {
    "downloads": ("Downloads",),
    "download": ("Downloads",),
    "desktop": ("Desktop", "Área de Trabalho"),
    "area de trabalho": ("Desktop", "Área de Trabalho"),
    "área de trabalho": ("Desktop", "Área de Trabalho"),
    "documents": ("Documents", "Documentos"),
    "documentos": ("Documents", "Documentos"),
    "pictures": ("Pictures", "Imagens"),
    "imagens": ("Pictures", "Imagens"),
    "fotos": ("Pictures", "Imagens"),
    "music": ("Music", "Músicas"),
    "musicas": ("Music", "Músicas"),
    "músicas": ("Music", "Músicas"),
    "videos": ("Videos", "Vídeos"),
    "vídeos": ("Videos", "Vídeos"),
}


def _is_secret_path(path: Path) -> bool:
    s = str(path)
    return any(pat.search(s) for pat in _SECRET_FILENAME_PATTERNS)


def _clip_text(text: str, limit: int = _MAX_TEXT_OUTPUT) -> str:
    filtered = _filter_secret_lines(text or "")
    if len(filtered) <= limit:
        return filtered.strip()
    return (
        filtered[:limit].rstrip()
        + f"\n\n[... conteúdo truncado em {limit} caracteres ...]"
    )


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    import zlib

    crc = binascii.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _rgba_rows_to_png(width: int, height: int, rows: List[bytes], has_alpha: bool = True) -> bytes:
    """Encode raw scanline rows (RGB or RGBA) into PNG bytes using pure stdlib."""
    import zlib

    color_type = 6 if has_alpha else 2
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    raw = bytearray()
    for row in rows:
        raw.append(0)  # PNG filter type 0 (None)
        raw.extend(row)
    compressed = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _dib_to_png(dib_bytes: bytes) -> bytes:
    """Convert Win32 CF_DIB / CF_DIBV5 memory bytes to PNG bytes without PIL."""
    if len(dib_bytes) < 40:
        raise ValueError("Dados DIB incompletos.")
    header_size = struct.unpack_from("<I", dib_bytes, 0)[0]
    if header_size < 40 or header_size > len(dib_bytes):
        raise ValueError(f"Cabecalho DIB invalido ({header_size}).")

    width, raw_height, _planes, bpp, compression = struct.unpack_from(
        "<iiHHI", dib_bytes, 4
    )
    if width <= 0 or raw_height == 0 or width > 12000 or abs(raw_height) > 12000:
        raise ValueError(f"Dimensoes DIB invalidas: {width}x{raw_height}.")
    top_down = raw_height < 0
    height = abs(raw_height)
    if bpp not in (24, 32):
        raise ValueError(f"Profundidade de cor nao suportada no DIB: {bpp} bpp.")
    if compression not in (0, 3):
        raise ValueError(f"Compressao DIB nao suportada ({compression}).")

    # BITMAPINFOHEADER + BI_BITFIELDS has 3 extra DWORD color masks after 40-byte header
    pixel_offset = header_size
    if compression == 3 and header_size == 40:
        pixel_offset += 12
    # Skip color palette if present on uncompressed DIB
    clr_used = struct.unpack_from("<I", dib_bytes, 32)[0]
    if clr_used:
        pixel_offset += clr_used * 4

    stride = ((width * bpp + 31) // 32) * 4
    needed = pixel_offset + stride * height
    if needed > len(dib_bytes):
        raise ValueError("Buffer de pixels DIB menor que o esperado.")

    rows: List[bytes] = []
    has_alpha = False
    alpha_nonzero = False
    if bpp == 32:
        has_alpha = True
        for y_out in range(height):
            y_src = y_out if top_down else (height - 1 - y_out)
            start = pixel_offset + y_src * stride
            row_in = dib_bytes[start : start + width * 4]
            row_out = bytearray(width * 4)
            row_out[0::4] = row_in[2::4]  # R
            row_out[1::4] = row_in[1::4]  # G
            row_out[2::4] = row_in[0::4]  # B
            row_out[3::4] = row_in[3::4]  # A
            if not alpha_nonzero and any(row_in[3::4]):
                alpha_nonzero = True
            rows.append(bytes(row_out))
        if not alpha_nonzero:
            # Windows screenshots sometimes zero-fill alpha channel on 32-bit DIBs
            fixed_rows: List[bytes] = []
            for r in rows:
                ba = bytearray(r)
                ba[3::4] = b"\xff" * width
                fixed_rows.append(bytes(ba))
            rows = fixed_rows
    else:
        for y_out in range(height):
            y_src = y_out if top_down else (height - 1 - y_out)
            start = pixel_offset + y_src * stride
            row_in = dib_bytes[start : start + width * 3]
            row_out = bytearray(width * 3)
            row_out[0::3] = row_in[2::3]
            row_out[1::3] = row_in[1::3]
            row_out[2::3] = row_in[0::3]
            rows.append(bytes(row_out))

    return _rgba_rows_to_png(width, height, rows, has_alpha=has_alpha)


def read_clipboard_smart() -> Dict[str, Any]:
    """Read Windows clipboard cleanly (text, image DIB -> PNG, or copied file paths CF_HDROP)."""
    if sys.platform != "win32":
        return {"kind": "empty", "text": "", "files": [], "image_png": b""}

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE

    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalSize.restype = ctypes.c_size_t

    shell32.DragQueryFileW.argtypes = [
        wintypes.HANDLE,
        wintypes.UINT,
        wintypes.LPWSTR,
        wintypes.UINT,
    ]
    shell32.DragQueryFileW.restype = wintypes.UINT

    opened = False
    for _ in range(5):
        if user32.OpenClipboard(None):
            opened = True
            break
    if not opened:
        raise RuntimeError("Area de transferencia ocupada por outro aplicativo.")

    try:
        if user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if handle:
                ptr = kernel32.GlobalLock(handle)
                if ptr:
                    try:
                        text = ctypes.wstring_at(ptr)
                        return {
                            "kind": "text",
                            "text": _clip_text(text),
                            "char_count": len(text),
                            "files": [],
                            "image_png": b"",
                        }
                    finally:
                        kernel32.GlobalUnlock(handle)

        if user32.IsClipboardFormatAvailable(_CF_HDROP):
            handle = user32.GetClipboardData(_CF_HDROP)
            if handle:
                count = shell32.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)
                files: List[str] = []
                for idx in range(min(int(count), 20)):
                    length = shell32.DragQueryFileW(handle, idx, None, 0)
                    buf = ctypes.create_unicode_buffer(length + 2)
                    shell32.DragQueryFileW(handle, idx, buf, length + 1)
                    if buf.value:
                        files.append(buf.value)
                if files:
                    return {
                        "kind": "files",
                        "text": "",
                        "files": files,
                        "image_png": b"",
                    }

        for fmt in (_CF_DIBV5, _CF_DIB):
            if user32.IsClipboardFormatAvailable(fmt):
                handle = user32.GetClipboardData(fmt)
                if handle:
                    size = int(kernel32.GlobalSize(handle) or 0)
                    ptr = kernel32.GlobalLock(handle)
                    if ptr and size > 40:
                        try:
                            dib_bytes = ctypes.string_at(ptr, size)
                        finally:
                            kernel32.GlobalUnlock(handle)
                        png_bytes = _dib_to_png(dib_bytes)
                        return {
                            "kind": "image",
                            "text": "",
                            "files": [],
                            "image_png": png_bytes,
                        }
    finally:
        user32.CloseClipboard()

    return {"kind": "empty", "text": "", "files": [], "image_png": b""}


def _resolve_folder_path(folder: str) -> Path:
    raw = (folder or "downloads").strip()
    if not raw:
        raw = "downloads"
    low = raw.lower()
    if low in ("obsidian", "vault", "second_brain", "notas"):
        return get_vault_root()

    if low == "downloads":
        try:
            from openjarvis.tools.windows_control import _get_downloads_dir

            return _get_downloads_dir()
        except Exception:
            pass

    home = Path.home()
    if low in _KNOWN_FOLDER_ALIASES:
        candidates = _KNOWN_FOLDER_ALIASES[low]
        for sub in candidates:
            p = home / sub
            if p.is_dir():
                return p
            od = home / "OneDrive" / sub
            if od.is_dir():
                return od
        return home / candidates[0]

    candidate = Path(raw).expanduser()
    if candidate.is_dir():
        return candidate.resolve()
    rel_home = home / raw
    if rel_home.is_dir():
        return rel_home.resolve()
    raise FileNotFoundError(f"Pasta não encontrada: {folder!r}.")


def list_user_folder(
    folder: str = "downloads",
    *,
    query: str = "",
    limit: int = 20,
) -> Dict[str, Any]:
    """List recent files in a Windows user folder or Obsidian vault, newest first."""
    base = _resolve_folder_path(folder)
    if _is_secret_path(base):
        raise PermissionError("Acesso bloqueado a pasta sensivel.")

    clean_q = (query or "").strip().lower()
    capped = max(1, min(50, int(limit)))
    items: List[Dict[str, Any]] = []

    iterator = base.rglob("*") if clean_q and base == get_vault_root() else base.iterdir()
    for entry in iterator:
        try:
            if not entry.is_file() or _is_secret_path(entry):
                continue
            name = entry.name
            if name.startswith("."):
                continue
            if clean_q and clean_q not in name.lower():
                continue
            st = entry.stat()
            items.append(
                {
                    "name": name,
                    "path": str(entry),
                    "ext": entry.suffix.lower(),
                    "size_bytes": int(st.st_size),
                    "modified_ts": float(st.st_mtime),
                    "modified": datetime.fromtimestamp(st.st_mtime).strftime(
                        "%d/%m %H:%M"
                    ),
                }
            )
        except OSError:
            continue

    items.sort(key=lambda i: float(i["modified_ts"]), reverse=True)
    return {
        "folder": str(base),
        "count": len(items),
        "files": items[:capped],
    }


def _resolve_target_file(path_or_name: str, folder: str = "") -> Path:
    raw = (path_or_name or "").strip().strip('"').strip("'")
    if not raw:
        raise ValueError("Informe 'path' ou 'filename' do arquivo para ler.")

    direct = Path(raw).expanduser()
    if direct.is_file():
        return direct.resolve()

    search_folders = (
        [folder]
        if (folder or "").strip()
        else ["downloads", "desktop", "documents", "pictures", "obsidian"]
    )
    needle = raw.lower()
    matches: List[Tuple[float, Path]] = []
    for fld in search_folders:
        try:
            base = _resolve_folder_path(fld)
        except Exception:
            continue
        try:
            entries = (
                base.rglob("*") if fld == "obsidian" else base.iterdir()
            )
            for entry in entries:
                if not entry.is_file() or _is_secret_path(entry):
                    continue
                if entry.name.lower() == needle:
                    return entry.resolve()
                if needle in entry.name.lower():
                    matches.append((entry.stat().st_mtime, entry.resolve()))
        except OSError:
            continue

    if matches:
        matches.sort(key=lambda item: item[0], reverse=True)
        return matches[0][1]

    raise FileNotFoundError(
        f"Não encontrei o arquivo {path_or_name!r} em Downloads, Desktop, Documentos ou Imagens."
    )


def _extract_docx_text(path: Path) -> str:
    """Extract paragraph text from a .docx archive using pure stdlib zipfile + ElementTree."""
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs: List[str] = []
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Arquivo .docx sem word/document.xml.")
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    for p in root.findall(".//w:p", ns):
        chunks = [t.text for t in p.findall(".//w:t", ns) if t.text]
        line = "".join(chunks).strip()
        if line:
            paragraphs.append(line)
    return "\n".join(paragraphs)


def _col_letters_to_index(cell_ref: str) -> int:
    col = "".join(ch for ch in (cell_ref or "") if ch.isalpha()).upper()
    idx = 0
    for ch in col:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _extract_xlsx_text(path: Path) -> str:
    """Extract workbook sheets and rows from a .xlsx archive using stdlib zipfile + ElementTree."""
    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    ns = {"m": main_ns}

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall("m:si", ns):
                parts = [t.text for t in si.findall(".//m:t", ns) if t.text]
                shared_strings.append("".join(parts))

        sheet_targets: List[Tuple[str, str]] = []
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            rel_map: Dict[str, str] = {}
            rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rel_root:
                rid = rel.attrib.get("Id", "")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if rid and tgt:
                    if not tgt.startswith("xl/"):
                        tgt = f"xl/{tgt}"
                    rel_map[rid] = tgt
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            for sheet in wb_root.findall(".//m:sheet", ns):
                sname = sheet.attrib.get("name", "Planilha")
                rid = sheet.attrib.get(f"{{{rel_ns}}}id", "")
                target = rel_map.get(rid, "")
                if target in names:
                    sheet_targets.append((sname, target))

        if not sheet_targets:
            for item in sorted(names):
                if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", item):
                    sheet_targets.append((Path(item).stem, item))

        out_blocks: List[str] = []
        for sname, spath in sheet_targets[:6]:
            s_root = ET.fromstring(zf.read(spath))
            rows_out: List[str] = [f"[Planilha: {sname}]"]
            for row in s_root.findall(".//m:row", ns)[:120]:
                cells: Dict[int, str] = {}
                max_col = -1
                for cell in row.findall("m:c", ns):
                    c_idx = _col_letters_to_index(cell.attrib.get("r", "A1"))
                    c_type = cell.attrib.get("t", "")
                    val = ""
                    if c_type == "inlineStr":
                        val = "".join(
                            t.text for t in cell.findall(".//m:t", ns) if t.text
                        )
                    else:
                        v_el = cell.find("m:v", ns)
                        raw_v = v_el.text if (v_el is not None and v_el.text is not None) else ""
                        if c_type == "s" and raw_v.isdigit():
                            si = int(raw_v)
                            val = shared_strings[si] if 0 <= si < len(shared_strings) else raw_v
                        else:
                            val = raw_v
                    if val != "":
                        cells[c_idx] = val
                        if c_idx > max_col:
                            max_col = c_idx
                if max_col >= 0:
                    line_vals = [cells.get(i, "") for i in range(max_col + 1)]
                    rows_out.append(" | ".join(line_vals))
            if len(rows_out) > 1:
                out_blocks.append("\n".join(rows_out))
        return "\n\n".join(out_blocks)


def _extract_pdf_with_gemini(path: Path, *, question: str = "") -> str:
    pdf_bytes = path.read_bytes()
    if not pdf_bytes:
        raise ValueError("Arquivo PDF vazio.")
    from google.genai import types
    from openjarvis.tools.background_research import (
        _create_genai_client,
        _generate_content_with_fallback,
    )

    client = _create_genai_client()
    ask = (question or "").strip()
    instruction = (
        f"Analise este PDF ({path.name}) e responda em português do Brasil ao pedido: {ask}"
        if ask
        else (
            f"Leia este documento PDF ({path.name}) e faça um resumo estruturado e fiel "
            "em português do Brasil com os principais dados, datas, valores e conclusões."
        )
    )
    resp, model_name = _generate_content_with_fallback(
        client,
        contents=[
            types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
            instruction,
        ],
        config=types.GenerateContentConfig(temperature=0.15),
        preferred_model="gemini-3.5-flash-lite",
    )
    text = (getattr(resp, "text", None) or "").strip()
    if not text:
        raise RuntimeError(f"Gemini ({model_name}) não retornou conteúdo para o PDF.")
    return text


def read_local_file(
    path_or_name: str,
    *,
    folder: str = "",
    question: str = "",
) -> Dict[str, Any]:
    """Read local text, code, Office (.docx/.xlsx), PDF, or image files safely."""
    target = _resolve_target_file(path_or_name, folder=folder)
    if _is_secret_path(target):
        raise PermissionError(
            f"Por segurança, não leio arquivos sensíveis ({target.name})."
        )
    size = target.stat().st_size
    if size > _MAX_FILE_BYTES:
        raise ValueError(
            f"Arquivo muito grande ({size / (1024 * 1024):.1f} MB). Limite: 16 MB."
        )

    ext = target.suffix.lower()
    if ext in _IMAGE_EXTENSIONS:
        raw_bytes = target.read_bytes()
        mime = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
            ".gif": "image/gif",
            ".bmp": "image/bmp",
        }.get(ext, "image/png")

        # Send PNG/JPEG/WEBP directly to live vision cache
        vision_bytes = raw_bytes
        vision_mime = mime
        if ext == ".bmp" and len(raw_bytes) > 54 and raw_bytes[:2] == b"BM":
            try:
                vision_bytes = _dib_to_png(raw_bytes[14:])
                vision_mime = "image/png"
            except Exception:
                pass
        try:
            from openjarvis.tools.desktop_vision import set_last_capture

            if vision_mime == "image/png":
                set_last_capture(
                    vision_bytes,
                    {"source": "local_file", "path": str(target), "name": target.name},
                )
        except Exception:
            pass

        summary = f"Imagem carregada na visão: {target} ({size} bytes)."
        return {
            "path": str(target),
            "name": target.name,
            "kind": "image",
            "content": summary,
            "has_vision_image": vision_mime in ("image/png", "image/jpeg", "image/webp"),
            "image_mime": vision_mime,
        }

    if ext in _TEXT_EXTENSIONS or ext == "":
        raw_bytes = target.read_bytes()
        decoded = ""
        for enc in ("utf-8", "utf-8-sig", "cp1252", "latin-1"):
            try:
                decoded = raw_bytes.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if not decoded and raw_bytes:
            decoded = raw_bytes.decode("utf-8", errors="replace")
        return {
            "path": str(target),
            "name": target.name,
            "kind": "text",
            "content": _clip_text(decoded) or "(Arquivo vazio)",
            "has_vision_image": False,
        }

    if ext == ".docx":
        extracted = _extract_docx_text(target)
        return {
            "path": str(target),
            "name": target.name,
            "kind": "docx",
            "content": _clip_text(extracted) or "(Documento Word sem texto visível)",
            "has_vision_image": False,
        }

    if ext == ".xlsx":
        extracted = _extract_xlsx_text(target)
        return {
            "path": str(target),
            "name": target.name,
            "kind": "xlsx",
            "content": _clip_text(extracted) or "(Planilha Excel vazia)",
            "has_vision_image": False,
        }

    if ext == ".pdf":
        extracted = _extract_pdf_with_gemini(target, question=question)
        return {
            "path": str(target),
            "name": target.name,
            "kind": "pdf",
            "content": _clip_text(extracted),
            "has_vision_image": False,
        }

    raise ValueError(
        f"Formato '{ext}' ainda não suportado para leitura direta em {target.name}."
    )


@ToolRegistry.register("local_files")
class LocalFilesTool(BaseTool):
    """Read copied clipboard data (Ctrl+C text or screenshot), list Windows folders, or read files/PDFs/Office."""

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="local_files",
            description=(
                "Lê diretamente o que você copiou com Ctrl+C (texto, imagem/print ou arquivo no Explorer), "
                "lista arquivos de pastas do Windows (Downloads, Desktop, Documentos, Imagens, Obsidian) "
                "e lê arquivos locais (.txt, .md, código, .docx, .xlsx, .pdf e imagens). "
                "Ações: 'read_clipboard', 'list_folder', 'read_file'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["read_clipboard", "list_folder", "read_file"],
                        "description": "Operação desejada.",
                    },
                    "folder": {
                        "type": "string",
                        "description": "Pasta opcional ('downloads', 'desktop', 'documents', 'pictures', 'obsidian' ou caminho).",
                    },
                    "path": {
                        "type": "string",
                        "description": "Caminho completo ou nome/trecho do arquivo para 'read_file'.",
                    },
                    "query": {
                        "type": "string",
                        "description": "Filtro de busca no nome do arquivo (em 'list_folder').",
                    },
                    "question": {
                        "type": "string",
                        "description": "Pergunta específica sobre o PDF/arquivo.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Máximo de arquivos em 'list_folder' (padrão 15).",
                        "default": 15,
                    },
                },
                "required": ["action"],
            },
            category="system",
            latency_estimate=0.5,
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "read_clipboard").strip().lower()

        if action == "read_clipboard":
            try:
                clip = read_clipboard_smart()
            except Exception as exc:
                return ToolResult(
                    tool_name="local_files",
                    content=f"Erro ao ler área de transferência: {exc}",
                    success=False,
                )
            kind = clip.get("kind")
            if kind == "text":
                text = str(clip.get("text") or "")
                return ToolResult(
                    tool_name="local_files",
                    content=f"Texto copiado no Ctrl+C ({clip.get('char_count', len(text))} chars):\n{text}",
                    success=True,
                    metadata={"kind": "text", "has_vision_image": False},
                )
            if kind == "files":
                files = [str(f) for f in (clip.get("files") or []) if not _is_secret_path(Path(str(f)))]
                if not files:
                    return ToolResult(
                        tool_name="local_files",
                        content="Os arquivos copiados são protegidos por segurança.",
                        success=False,
                    )
                return ToolResult(
                    tool_name="local_files",
                    content="Arquivos copiados no Ctrl+C:\n" + "\n".join(f"- {f}" for f in files),
                    success=True,
                    metadata={"kind": "files", "files": files, "has_vision_image": False},
                )
            if kind == "image" and clip.get("image_png"):
                png_bytes = clip["image_png"]
                try:
                    from openjarvis.tools.desktop_vision import set_last_capture

                    set_last_capture(png_bytes, {"source": "clipboard_image"})
                except Exception:
                    pass
                return ToolResult(
                    tool_name="local_files",
                    content="Imagem copiada no Ctrl+C carregada na visão de tela para você analisar.",
                    success=True,
                    metadata={
                        "kind": "image",
                        "has_vision_image": True,
                        "bytes": len(png_bytes),
                    },
                )
            return ToolResult(
                tool_name="local_files",
                content="A área de transferência (Ctrl+C) está vazia no momento.",
                success=True,
                metadata={"kind": "empty", "has_vision_image": False},
            )

        if action == "list_folder":
            folder = str(params.get("folder") or "downloads").strip()
            query = str(params.get("query") or "").strip()
            try:
                limit = int(params.get("limit") or 15)
            except (TypeError, ValueError):
                limit = 15
            try:
                listing = list_user_folder(folder, query=query, limit=limit)
            except Exception as exc:
                return ToolResult(
                    tool_name="local_files",
                    content=f"Não consegui listar a pasta {folder!r}: {exc}",
                    success=False,
                )
            files = listing["files"]
            if not files:
                return ToolResult(
                    tool_name="local_files",
                    content=f"Nenhum arquivo encontrado em {listing['folder']}.",
                    success=True,
                    metadata=listing,
                )
            lines = [f"Arquivos mais recentes em {listing['folder']} ({len(files)} exibidos):"]
            for idx, item in enumerate(files, 1):
                kb = max(1, round(item["size_bytes"] / 1024))
                lines.append(f"{idx}. {item['name']} ({kb} KB, {item['modified']})")
            return ToolResult(
                tool_name="local_files",
                content="\n".join(lines),
                success=True,
                metadata=listing,
            )

        if action == "read_file":
            target = str(params.get("path") or params.get("filename") or "").strip()
            folder = str(params.get("folder") or "").strip()
            question = str(params.get("question") or "").strip()
            try:
                res = read_local_file(target, folder=folder, question=question)
            except Exception as exc:
                return ToolResult(
                    tool_name="local_files",
                    content=f"Falha ao ler arquivo: {exc}",
                    success=False,
                )
            extra_meta: Dict[str, Any] = {
                "path": res["path"],
                "name": res["name"],
                "kind": res["kind"],
                "has_vision_image": bool(res.get("has_vision_image", False)),
            }
            if res.get("has_vision_image"):
                extra_meta["image_mime"] = res.get("image_mime", "image/png")
                extra_meta["image_path"] = res["path"]
            return ToolResult(
                tool_name="local_files",
                content=f"Arquivo: {res['path']} ({res['kind']})\n\n{res['content']}",
                success=True,
                metadata=extra_meta,
            )

        return ToolResult(
            tool_name="local_files",
            content=f"Ação inválida em local_files: {action!r}. Use read_clipboard, list_folder ou read_file.",
            success=False,
        )


__all__ = [
    "LocalFilesTool",
    "read_clipboard_smart",
    "list_user_folder",
    "read_local_file",
    "_dib_to_png",
]
