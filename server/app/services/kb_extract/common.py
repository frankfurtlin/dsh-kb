"""dsh-kb 多格式正文提取：常量、内部结构体与通用小工具。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EXTRACT_VERSION = 1

MAX_TEXT = 20000  # 正文上限（与 kb_store._BODY_LIMIT 一致）
MAX_BYTES = 200 * 1024 * 1024  # 大输入保护：超过 200MB 直接跳过抽取
MAX_TITLE = 300
MAX_TITLE_LINE = 120  # 纯文本首行只有短到像个标题时才当 title
THUMB_MAX_SIDE = 480
XLSX_MAX_ROWS = 2000
TMP_PREFIX = "kb-extract-"
PREVIEW_PREFIX = "kb-preview-"  # 每次 LibreOffice 预览转换独占的临时目录
CLI_TIMEOUT = 120  # 单个外部命令的默认超时（秒）
PREVIEW_TIMEOUT = 120  # soffice 首次启动要解压/建 profile，给足余量

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX_MIME = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

@dataclass
class _Part:
    """各格式处理器的中间结果；`notes` 是列表，最后拼成一句。"""

    text: str = ""
    title: str = ""
    transcript: str = ""
    duration: float = 0.0
    thumbnail: bytes | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class _Run:
    """一次外部命令的结果；`error` 非空即失败原因（缺失/超时/退出码）。"""

    ok: bool
    stdout: bytes = b""
    error: str = ""


def _short(value: Any, limit: int = 160) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _clean_inline(text: Any) -> str:
    """折叠所有空白为单个空格（标题/单元格用）。接受任意值，非字符串先 str()。"""
    raw = "" if text is None else str(text)
    return " ".join(raw.replace("\xa0", " ").split())


def _decode(data: bytes, charset: str | None = None) -> str:
    """先按声明编码，再 utf-8(BOM)，再 gb18030，最后 utf-8 replace 兜底。"""
    candidates: list[str] = []
    if charset:
        candidates.append(charset)
    candidates += ["utf-8-sig", "gb18030"]
    for encoding in candidates:
        try:
            return data.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return data.decode("utf-8", errors="replace")


def _tidy(text: str) -> str:
    """规范化换行/行内空白：保留段落空行，多余空行压成一个。"""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    out: list[str] = []
    blank = False
    for raw in text.split("\n"):
        line = re.sub(r"[ \t\f\v]+", " ", raw).strip()
        if line:
            out.append(line)
            blank = False
        elif out and not blank:
            out.append("")
            blank = True
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def _first_line_title(text: str) -> str:
    for raw in (text or "").split("\n"):
        line = _clean_inline(raw)
        if line:
            return line if len(line) <= MAX_TITLE_LINE else ""
    return ""


def _run(cmd: list[str], timeout: float = CLI_TIMEOUT) -> _Run:
    """跑一个外部命令；缺失/超时/非零退出都折成 `_Run.error`，不抛。"""
    exe = shutil.which(cmd[0])
    if not exe:
        return _Run(False, b"", f"{cmd[0]} 缺失")
    try:
        proc = subprocess.run(
            [exe, *cmd[1:]], capture_output=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return _Run(False, b"", f"{cmd[0]} 超时（>{int(timeout)}s）")
    except OSError as exc:
        return _Run(False, b"", f"{cmd[0]} 无法执行：{_short(exc, 80)}")
    if proc.returncode != 0:
        detail = _short(proc.stderr.decode("utf-8", "replace"))
        message = f"{cmd[0]} 退出码 {proc.returncode}"
        return _Run(False, proc.stdout, f"{message}：{detail}" if detail else message)
    return _Run(True, proc.stdout, "")


def _write(directory: Path, filename: str, data: bytes) -> Path:
    path = directory / filename
    path.write_bytes(data)
    return path
