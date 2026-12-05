"""dsh-kb 多格式正文提取：HTML / 纯文本 / PDF / Office 的正文与缩略图。"""

from __future__ import annotations

import html as html_lib
import io
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

from .sniff import _MARKDOWN_MIMES, _suffix
from .common import (
    CLI_TIMEOUT,
    MAX_TEXT,
    MAX_TITLE,
    MAX_TITLE_LINE,
    PREVIEW_PREFIX,
    PREVIEW_TIMEOUT,
    THUMB_MAX_SIDE,
    XLSX_MAX_ROWS,
    _Part,
    _clean_inline,
    _decode,
    _first_line_title,
    _run,
    _short,
    _tidy,
    _write,
)

_DROP_BLOCKS_RE = re.compile(
    r"<(script|style|noscript|template|head|svg)\b[^>]*>.*?</\1\s*>", re.I | re.S
)


_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)


_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title\s*>", re.I | re.S)


_PARA_BREAK_RE = re.compile(
    r"</(?:p|div|h[1-6]|section|article|blockquote|pre|ul|ol|table|tr|dl|figure)\s*>",
    re.I,
)


_LINE_BREAK_RE = re.compile(r"<(?:br|/li|/td|/th|/dt|/dd)\s*/?>", re.I)


_TAG_RE = re.compile(r"<[^>]+>")


_META_CHARSET_RE = re.compile(
    rb"<meta[^>]+charset\s*=\s*[\"']?\s*([a-zA-Z0-9_\-]+)", re.I
)


_MD_HEADING_RE = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", re.M)


def _html_part(data: bytes) -> _Part:
    charset_match = _META_CHARSET_RE.search(data[:4096])
    charset = (
        charset_match.group(1).decode("ascii", "ignore") if charset_match else None
    )
    raw = _decode(data, charset)

    title = ""
    title_match = _TITLE_RE.search(raw)
    if title_match:
        title = _clean_inline(
            html_lib.unescape(_TAG_RE.sub("", title_match.group(1)))
        )

    body = _COMMENT_RE.sub(" ", raw)
    body = _DROP_BLOCKS_RE.sub(" ", body)
    body = _PARA_BREAK_RE.sub("\n\n", body)
    body = _LINE_BREAK_RE.sub("\n", body)
    body = _TAG_RE.sub("", body)
    body = html_lib.unescape(body)
    return _Part(text=_tidy(body), title=title)


def _text_part(data: bytes, mime: str) -> _Part:
    text = _decode(data)
    if (mime or "").lower() in _MARKDOWN_MIMES:
        heading = _MD_HEADING_RE.search(text)
        title = _clean_inline(heading.group(1)) if heading else _first_line_title(text)
    else:
        title = _first_line_title(text)
    return _Part(text=text, title=title)


def _pdf_part(data: bytes, workdir: Path) -> _Part:
    part = _Part()
    pdf = _write(workdir, "input.pdf", data)

    text_out = workdir / "text.txt"
    run = _run(["pdftotext", "-layout", str(pdf), str(text_out)])
    if run.ok and text_out.exists():
        part.text = _tidy(_decode(text_out.read_bytes()))
        if not part.text:
            part.notes.append("pdf: 未提取到文本（可能是扫描件）")
    else:
        part.notes.append(f"pdf: {run.error or 'pdftotext 未产出文本'}")

    thumb, note = _pdf_thumbnail(pdf, workdir)
    part.thumbnail = thumb
    if note:
        part.notes.append(note)
    if part.text:
        part.title = _first_line_title(part.text)
    return part


def _pdf_thumbnail(pdf: Path, workdir: Path) -> tuple[bytes | None, str]:
    prefix = workdir / "page"
    run = _run(
        [
            "pdftoppm",
            "-png",
            "-f",
            "1",
            "-l",
            "1",
            "-scale-to",
            str(THUMB_MAX_SIDE),
            str(pdf),
            str(prefix),
        ]
    )
    if not run.ok:
        return None, f"pdf: {run.error or 'pdftoppm 未生成缩略图'}"
    pages = sorted(workdir.glob("page*.png"))
    if not pages:
        return None, "pdf: 首屏渲染未产出图片"
    try:
        return pages[0].read_bytes(), ""
    except OSError as exc:
        return None, f"pdf: 缩略图读取失败（{_short(exc, 60)}）"


_SOFFICE_NAMES = ("soffice", "libreoffice")


def _soffice() -> str:
    """返回可用的 LibreOffice 可执行文件路径；没装返回空串（测试 monkeypatch 这里）。"""
    for name in _SOFFICE_NAMES:
        exe = shutil.which(name)
        if exe:
            return exe
    return ""


def _kill_office(proc: subprocess.Popen[bytes]) -> None:
    """超时后杀掉整个进程组。

    `soffice` 脚本 exec 的是 `oosplash`，真正干活的是它 fork 出来的 `soffice.bin`；
    只杀直接子进程会留下孤儿继续往 profile 里写文件，临时目录就删不干净。
    """
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:  # pragma: no cover - 已 SIGKILL，理论上不会等到
        pass


def _office_preview(data: bytes, suffix: str) -> tuple[bytes | None, str]:
    """Office 文件首屏预览：soffice 转 PDF → pdftoppm 渲染第 1 页。

    返回 `(PNG bytes, note)`；成功时 note 是 `preview: libreoffice`，失败时是
    `preview: <原因>`。任何异常都在内部折成 note，绝不外抛。
    """
    exe = _soffice()
    if not exe:
        return None, "preview: soffice 不可用"
    workdir = Path(tempfile.mkdtemp(prefix=PREVIEW_PREFIX))
    try:
        source = _write(workdir, f"input{suffix}", data)
        # soffice 并发转换会抢同一个用户配置目录，给每次转换一个独占的 UserInstallation
        profile = workdir / "profile"
        profile.mkdir()
        # 不用 _run()：它的 timeout 只杀直接子进程，会留下 soffice.bin 孤儿；
        # 这里让 soffice 独占一个会话，超时时按进程组清理。
        try:
            proc = subprocess.Popen(
                [
                    exe,
                    f"-env:UserInstallation={profile.as_uri()}",
                    "--headless",
                    "--norestore",
                    "--nolockcheck",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(workdir),
                    str(source),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            return None, f"preview: soffice 无法执行（{_short(exc, 80)}）"
        try:
            _, stderr = proc.communicate(timeout=PREVIEW_TIMEOUT)
        except subprocess.TimeoutExpired:
            _kill_office(proc)
            return None, f"preview: soffice 超时（>{int(PREVIEW_TIMEOUT)}s）"
        if proc.returncode != 0:
            detail = _short((stderr or b"").decode("utf-8", "replace"))
            message = f"preview: soffice 退出码 {proc.returncode}"
            return None, f"{message}：{detail}" if detail else message
        pdf = workdir / "input.pdf"
        if not pdf.exists():
            found = sorted(workdir.glob("*.pdf"))
            if not found:
                return None, "preview: soffice 未产出 PDF"
            pdf = found[0]
        thumb, note = _pdf_thumbnail(pdf, workdir)
        if thumb is None:
            return None, f"preview: {note.removeprefix('pdf: ') or '首屏渲染失败'}"
        return thumb, "preview: libreoffice"
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _docx_part(data: bytes) -> _Part:
    try:
        from docx import Document
    except Exception as exc:  # pragma: no cover - 依赖缺失
        return _Part(notes=[f"docx: python-docx 不可用（{type(exc).__name__}）"])
    try:
        document = Document(io.BytesIO(data))
    except Exception as exc:
        return _Part(notes=[f"docx: 解析失败（{_short(exc, 100)}）"])

    blocks = [p.text.strip() for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [_clean_inline(cell.text) for cell in row.cells]
            line = " | ".join(cell for cell in cells if cell)
            if line:
                blocks.append(line)

    try:
        doc_title = _clean_inline(document.core_properties.title or "")
    except Exception:
        doc_title = ""
    title = doc_title or (blocks[0][:MAX_TITLE_LINE] if blocks else "")
    part = _Part(text="\n".join(blocks), title=title)
    part.thumbnail, note = _office_preview(data, ".docx")
    if note:
        part.notes.append(note)
    return part


def _xlsx_part(data: bytes) -> _Part:
    try:
        from openpyxl import load_workbook
    except Exception as exc:  # pragma: no cover - 依赖缺失
        return _Part(notes=[f"xlsx: openpyxl 不可用（{type(exc).__name__}）"])
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        return _Part(notes=[f"xlsx: 解析失败（{_short(exc, 100)}）"])

    lines: list[str] = []
    truncated = False
    try:
        try:
            sheet_title = _clean_inline(
                (workbook.properties.title if workbook.properties else "") or ""
            )
        except Exception:
            sheet_title = ""
        for worksheet in workbook.worksheets:
            for row in worksheet.iter_rows(values_only=True):
                if len(lines) >= XLSX_MAX_ROWS:
                    truncated = True
                    break
                cells = ["" if value is None else _clean_inline(value) for value in row]
                if not any(cells):
                    continue
                line = " | ".join(cells).strip(" |")
                if line:
                    lines.append(line)
            if truncated:
                break
    finally:
        try:
            workbook.close()
        except Exception:
            pass

    notes = ["xlsx: 超过 2000 行，已截断"] if truncated else []
    if not lines:
        notes.append("xlsx: 未提取到有效单元格")
    part = _Part(text="\n".join(lines), title=sheet_title, notes=notes)
    part.thumbnail, note = _office_preview(data, ".xlsx")
    if note:
        part.notes.append(note)
    return part


def _pptx_part(data: bytes) -> _Part:
    try:
        from pptx import Presentation
    except Exception as exc:  # pragma: no cover - 依赖缺失
        return _Part(notes=[f"pptx: python-pptx 不可用（{type(exc).__name__}）"])
    try:
        deck = Presentation(io.BytesIO(data))
    except Exception as exc:
        return _Part(notes=[f"pptx: 解析失败（{_short(exc, 100)}）"])

    pages: list[str] = []
    for slide in deck.slides:
        chunks: list[str] = []
        for shape in slide.shapes:
            try:
                if shape.has_text_frame:
                    value = shape.text_frame.text.strip()
                    if value:
                        chunks.append(value)
            except Exception:
                continue
            try:
                if getattr(shape, "has_table", False):
                    for row in shape.table.rows:
                        cells = [_clean_inline(cell.text) for cell in row.cells]
                        line = " | ".join(cell for cell in cells if cell)
                        if line:
                            chunks.append(line)
            except Exception:
                continue
        if chunks:
            pages.append("\n".join(chunks))

    text = "\n\n".join(pages)
    try:
        deck_title = _clean_inline(deck.core_properties.title or "")
    except Exception:
        deck_title = ""
    title = deck_title or _first_line_title(text)
    notes = [] if pages else ["pptx: 未提取到页面文本"]
    part = _Part(text=text, title=title, notes=notes)
    part.thumbnail, note = _office_preview(data, ".pptx")
    if note:
        part.notes.append(note)
    return part
