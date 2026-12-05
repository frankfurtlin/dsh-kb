"""dsh-kb 多格式正文提取：MIME 判定：扩展名表 + magic 嗅探 + 归类。"""

from __future__ import annotations

import os
import re

from .common import DOCX_MIME, PPTX_MIME, XLSX_MIME

_OCTET = "application/octet-stream"

_EXT_MIME = {
    ".html": "text/html",
    ".htm": "text/html",
    ".xhtml": "application/xhtml+xml",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".text": "text/plain",
    ".log": "text/plain",
    ".csv": "text/csv",
    ".json": "application/json",
    ".xml": "application/xml",
    ".pdf": "application/pdf",
    ".docx": DOCX_MIME,
    ".xlsx": XLSX_MIME,
    ".pptx": PPTX_MIME,
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".heic": "image/heic",
    ".avif": "image/avif",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".amr": "audio/amr",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}


_MIME_EXT = {
    "audio/mpeg": ".mp3",
    "audio/wav": ".wav",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/amr": ".amr",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
    "video/x-matroska": ".mkv",
    "video/x-msvideo": ".avi",
}


_TEXTUAL_MIMES = {
    "application/json",
    "application/xml",
    "application/xhtml+xml",
    "text/csv",
}


_MARKDOWN_MIMES = {"text/markdown", "text/x-markdown"}


_HTML_MIMES = {"text/html", "application/xhtml+xml"}


_HTML_SUFFIXES = {".html", ".htm", ".xhtml"}


_IMAGE_MIMES = {m for e, m in _EXT_MIME.items() if m.startswith("image/")}


def detect_mime(name: str, data: bytes) -> str:
    """按扩展名 → 内容嗅探的顺序判断 mime；都不认识返回 octet-stream。"""
    ext = os.path.splitext((name or "").strip())[1].lower()
    known = _EXT_MIME.get(ext)
    if known:
        return known
    return _sniff(data or b"") or _OCTET


def _sniff(data: bytes) -> str:
    if not data:
        return ""
    head = data[:65536]
    if head.startswith(b"%PDF"):
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:2] == b"BM":
        return "image/bmp"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    if head[:4] == b"RIFF":
        if head[8:12] == b"WAVE":
            return "audio/wav"
        if head[8:12] == b"WEBP":
            return "image/webp"
    if head[:4] == b"OggS":
        return "audio/ogg"
    if head[:4] == b"fLaC":
        return "audio/flac"
    if head[:3] == b"ID3":
        return "audio/mpeg"
    if head[:2] in (b"\xff\xfb", b"\xff\xfa", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    if head[:5] == b"#!AMR":
        return "audio/amr"
    if head[:4] == b"PK\x03\x04":
        # OOXML 本质是 zip：靠包内顶层目录名区分
        if b"word/" in head:
            return DOCX_MIME
        if b"xl/" in head:
            return XLSX_MIME
        if b"ppt/" in head:
            return PPTX_MIME
        return ""
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"M4A ", b"M4B ", b"M4P "):
            return "audio/mp4"
        if brand == b"qt  ":
            return "video/quicktime"
        if brand in (b"avif", b"avis"):
            return "image/avif"
        if brand in (b"heic", b"heix", b"hevc", b"mif1", b"msf1"):
            return "image/heic"
        return "video/mp4"
    low = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if low.startswith(b"<!doctype html") or low.startswith(b"<html"):
        return "text/html"
    return ""


def _kind_of(mime: str, name: str = "") -> str:
    """mime → 处理器 kind（也是对外返回的 kind 枚举值）。"""
    mime = (mime or "").strip().lower()
    ext = os.path.splitext(name or "")[1].lower()
    if mime in _HTML_MIMES or (not mime and ext in _HTML_SUFFIXES):
        return "html"
    if mime == "application/pdf":
        return "pdf"
    if mime == DOCX_MIME:
        return "docx"
    if mime == XLSX_MIME:
        return "xlsx"
    if mime == PPTX_MIME:
        return "pptx"
    if mime in _TEXTUAL_MIMES or mime.startswith("text/"):
        return "text"
    if mime.startswith("image/") or mime in _IMAGE_MIMES:
        return "image"
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    return "other"


def _suffix(name: str, mime: str) -> str:
    ext = os.path.splitext(name or "")[1].lower()
    if re.fullmatch(r"\.[a-z0-9]{1,8}", ext):
        return ext
    return _MIME_EXT.get((mime or "").lower(), ".bin")
