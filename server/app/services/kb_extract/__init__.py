"""多格式正文提取（自包含）：把上传文件变成「可检索文本 + 标题 + 缩略图 + 转写」。

设计要点：
- 单入口 `extract()` 返回定长 dict，键永远齐全，调用方不用按格式分支；
- 每种能力都允许缺失：外部 CLI（pdftotext / pdftoppm / ffmpeg / ffprobe / tesseract）、
  Python 库（python-docx / openpyxl / python-pptx / Pillow）、语音模型（sherpa-onnx
  SenseVoice）任意一个缺席都只写进 `notes`，不抛异常——上传接口不能因为一个坏文件 500；
- 临时文件统一在 `tempfile.mkdtemp(prefix='kb-extract-')` 下，finally 里整目录删除；
- 语音识别器是进程级单例：240MB 的 int8 ONNX 加载要 1–2 秒，不能每次调用都重建；加载
  失败后记住原因、不再重试，转写降级为空串。
- 正文上限 20000 字符，与 `kb_store._BODY_LIMIT` 保持一致，避免索引里出现超大 body。

支持的 kind：html / text / pdf / docx / xlsx / pptx / image / audio / video / other。

2026-12-05 从单文件 1067 行按域拆开（`__init__` 只保留入口与再导出）：

| 模块 | 覆盖 |
|---|---|
| `common` | 常量、`_Part`/`_Run`、文本清洗、子进程与临时文件工具 |
| `sniff` | 扩展名表、magic 嗅探、kind 归类 |
| `documents` | HTML / 纯文本 / PDF / docx / xlsx / pptx |
| `media` | 图片 OCR、音频视频转写与抽帧 |
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from .common import (
    DOCX_MIME,
    EXTRACT_VERSION,
    MAX_BYTES,
    MAX_TEXT,
    MAX_TITLE,
    PPTX_MIME,
    TMP_PREFIX,
    XLSX_MAX_ROWS,
    XLSX_MIME,
    _Part,
    _clean_inline,
    _short,
    _tidy,
)
from .documents import _docx_part, _html_part, _office_preview, _pdf_part, _pptx_part, _text_part, _xlsx_part
from .media import _image_part, _media_part
from .sniff import _OCTET, _kind_of, detect_mime, _sniff

__all__ = ["EXTRACT_VERSION", "detect_mime", "extract"]


def _empty_result(kind: str, notes: list[str] | None = None) -> dict:
    return {
        "text": "",
        "title": "",
        "kind": kind,
        "transcript": "",
        "duration": 0.0,
        "thumbnail": None,
        "thumbnail_mime": "",
        "notes": "; ".join(notes or []),
    }


def extract(
    data: bytes,
    mime: str,
    name: str,
    *,
    transcribe: bool = True,
    max_media_seconds: int = 1200,
) -> dict:
    """抽取正文/标题/缩略图/转写；任何失败都降级为 notes，不抛异常。

    返回 dict 的键恒定：text / title / kind / transcript / duration /
    thumbnail / thumbnail_mime / notes。
    """
    payload = data or b""
    resolved = (mime or "").strip().lower()
    if not resolved or resolved == _OCTET:
        resolved = detect_mime(name or "", payload)
    kind = _kind_of(resolved, name or "")

    if not payload:
        return _empty_result(kind, ["空文件，跳过抽取"])
    if len(payload) > MAX_BYTES:
        return _empty_result(kind, ["文件过大，跳过抽取"])

    workdir: Path | None = None
    part: _Part
    try:
        if kind == "html":
            part = _html_part(payload)
        elif kind == "text":
            part = _text_part(payload, resolved)
        elif kind in ("pdf", "image", "audio", "video"):
            workdir = Path(tempfile.mkdtemp(prefix=TMP_PREFIX))
            if kind == "pdf":
                part = _pdf_part(payload, workdir)
            elif kind == "image":
                part = _image_part(payload, resolved, name or "", workdir)
            else:
                part = _media_part(
                    payload,
                    resolved,
                    name or "",
                    workdir,
                    transcribe=transcribe,
                    max_media_seconds=max_media_seconds,
                    is_video=kind == "video",
                )
        elif kind == "docx":
            part = _docx_part(payload)
        elif kind == "xlsx":
            part = _xlsx_part(payload)
        elif kind == "pptx":
            part = _pptx_part(payload)
        else:
            part = _Part(notes=["未支持的类型"])
    except Exception as exc:  # 兜底：处理器内部任何意外都不外泄
        part = _Part(notes=[f"{kind}: 抽取异常（{type(exc).__name__}: {_short(exc, 100)}）"])
    finally:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)

    thumbnail = part.thumbnail if isinstance(part.thumbnail, bytes) else None
    return {
        "text": _tidy(part.text)[:MAX_TEXT],
        "title": _clean_inline(part.title)[:MAX_TITLE],
        "kind": kind,
        "transcript": (part.transcript or "").strip(),
        "duration": round(float(part.duration or 0.0), 3),
        "thumbnail": thumbnail,
        "thumbnail_mime": "image/png" if thumbnail else "",
        "notes": "; ".join(part.notes),
    }
