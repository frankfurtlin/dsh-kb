"""dsh-kb 多格式正文提取：图片 OCR、音频/视频转写与抽帧。"""

from __future__ import annotations

import io
import os
import re
import sys
import signal
import subprocess
import tempfile
import threading
from array import array
from pathlib import Path
from typing import Any

from .sniff import _suffix
from .common import (
    MAX_TEXT,
    _decode,
    _tidy,
    THUMB_MAX_SIDE,
    _Part,
    _clean_inline,
    _run,
    _short,
    _write,
)

_LANG_LOCK = threading.Lock()


_LANG_CACHE: dict[str, set[str]] = {}


_ASR_LOCK = threading.Lock()


_ASR_DECODE_LOCK = threading.Lock()


_ASR: Any = None


_ASR_ERROR = ""


_DEFAULT_ASR_DIR = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh")) / (
    "speech-to-text/sensevoice/models/sensevoice-onnx"
)


def _pil() -> Any:
    try:
        from PIL import Image, ImageOps

        return Image, ImageOps
    except Exception:  # pragma: no cover - 依赖缺失
        return None


def _png_thumbnail(image: Any, max_side: int = THUMB_MAX_SIDE) -> bytes | None:
    """把已打开的图像缩成最长边 max_side 的 PNG bytes。"""
    pil = _pil()
    if pil is None:
        return None
    _, image_ops = pil
    shot = image_ops.exif_transpose(image)
    try:
        if shot.mode not in ("RGB", "RGBA", "L"):
            shot = shot.convert("RGBA" if "A" in shot.mode else "RGB")
        shot.thumbnail((max_side, max_side))
        buffer = io.BytesIO()
        shot.save(buffer, format="PNG", optimize=True)
        return buffer.getvalue()
    except Exception:
        return None


def _tesseract_langs() -> set[str]:
    """`tesseract --list-langs`（进程内缓存；失败缓存空集合）。"""
    with _LANG_LOCK:
        if "langs" in _LANG_CACHE:
            return _LANG_CACHE["langs"]
        langs: set[str] = set()
        run = _run(["tesseract", "--list-langs"], timeout=30)
        if run.ok:
            for line in run.stdout.decode("utf-8", "replace").splitlines():
                token = line.strip()
                if token and " " not in token and ":" not in token:
                    langs.add(token)
        _LANG_CACHE["langs"] = langs
        return langs


def _ocr_enabled() -> bool:
    value = (os.environ.get("KB_OCR") or "").strip().lower()
    return value not in ("", "0", "false", "no", "off")


def _ocr_image(data: bytes, mime: str, name: str, workdir: Path) -> tuple[str, str]:
    """tesseract chi_sim OCR；返回 (文本, 备注)。只在 KB_OCR 打开时调用。"""
    langs = _tesseract_langs()
    if "chi_sim" not in langs:
        return "", "image: OCR 不可用（tesseract 缺少 chi_sim）"
    source = _write(workdir, "ocr" + _suffix(name, mime), data)
    run = _run(["tesseract", str(source), "stdout", "-l", "chi_sim"], timeout=180)
    if not run.ok:
        return "", f"image: {run.error or 'OCR 失败'}"
    return _tidy(_decode(run.stdout)), ""


def _image_part(data: bytes, mime: str, name: str, workdir: Path) -> _Part:
    pil = _pil()
    if pil is None:
        return _Part(notes=["image: Pillow 不可用"])
    image_module, _ = pil
    try:
        with image_module.open(io.BytesIO(data)) as image:
            image.load()  # 立刻解码，让截断文件/解压炸弹在这里暴露
            thumbnail = _png_thumbnail(image)
    except Exception as exc:
        return _Part(notes=[f"image: 无法解码（{type(exc).__name__}: {_short(exc, 80)}）"])

    part = _Part(thumbnail=thumbnail)
    if thumbnail is None:
        part.notes.append("image: 缩略图生成失败")
    if not _ocr_enabled():
        part.notes.append("image: 未启用 OCR（KB_OCR=1 时用 tesseract chi_sim）")
        return part
    text, note = _ocr_image(data, mime, name, workdir)
    part.text = text
    if note:
        part.notes.append(note)
    if not text and not note:
        part.notes.append("image: OCR 未识别到文字")
    return part


def _asr_model_dir() -> Path:
    override = (os.environ.get("KB_ASR_MODEL_DIR") or "").strip()
    return Path(override) if override else _DEFAULT_ASR_DIR


def _recognizer() -> Any:
    """SenseVoice 识别器（模块级单例；失败不重试，返回 None）。"""
    global _ASR, _ASR_ERROR
    if _ASR is not None or _ASR_ERROR:
        return _ASR
    with _ASR_LOCK:
        if _ASR is not None or _ASR_ERROR:
            return _ASR
        try:
            import sherpa_onnx
        except Exception as exc:
            _ASR_ERROR = f"sherpa_onnx 不可用（{type(exc).__name__}）"
            return None
        model_dir = _asr_model_dir()
        model = model_dir / "model.int8.onnx"
        tokens = model_dir / "tokens.txt"
        if not model.exists() or not tokens.exists():
            _ASR_ERROR = "SenseVoice 模型未安装"
            return None
        try:
            _ASR = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(model),
                tokens=str(tokens),
                num_threads=2,
                use_itn=True,
                language="auto",
                debug=False,
            )
        except Exception as exc:
            _ASR_ERROR = f"SenseVoice 加载失败（{_short(exc, 100)}）"
            return None
    return _ASR


def _transcribe_wav(wav_path: Path) -> tuple[str, str]:
    """16k 单声道 16-bit wav → 文本；返回 (文本, 备注)。"""
    recognizer = _recognizer()
    if recognizer is None:
        return "", f"asr: {_ASR_ERROR or '识别器不可用'}"
    try:
        import wave

        with wave.open(str(wav_path), "rb") as handle:
            if handle.getsampwidth() != 2:
                return "", "asr: 音频不是 16-bit PCM，跳过转写"
            sample_rate = handle.getframerate()
            frames = handle.readframes(handle.getnframes())
        samples = array("h", frames)
        if sys.byteorder != "little":
            samples.byteswap()
        if not samples:
            return "", "asr: 空音频，跳过转写"
        with _ASR_DECODE_LOCK:
            stream = recognizer.create_stream()
            stream.accept_waveform(sample_rate, [s / 32768.0 for s in samples])
            recognizer.decode_stream(stream)
            return (stream.result.text or "").strip(), ""
    except Exception as exc:
        return "", f"asr: 转写失败（{type(exc).__name__}: {_short(exc, 80)}）"


def _probe_duration(source: Path) -> tuple[float, str]:
    run = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(source),
        ],
        timeout=60,
    )
    if not run.ok:
        return 0.0, f"media: {run.error}"
    try:
        return max(0.0, float(run.stdout.decode("utf-8", "replace").strip())), ""
    except ValueError:
        return 0.0, "media: ffprobe 时长不可解析"


def _video_frame(
    source: Path, duration: float, workdir: Path
) -> tuple[bytes | None, str]:
    """在 min(3.0, duration*0.1) 秒处抽一帧 PNG，再统一缩到 480。"""
    stamp = min(3.0, duration * 0.1) if duration > 0 else 0.0
    frame = workdir / "frame.png"
    run = _run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(source),
            "-ss",
            f"{stamp:.3f}",
            "-frames:v",
            "1",
            str(frame),
        ]
    )
    if not run.ok or not frame.exists():
        return None, f"video: {run.error or '抽帧未产出图片'}"
    try:
        raw = frame.read_bytes()
    except OSError as exc:
        return None, f"video: 缩略图读取失败（{_short(exc, 60)}）"
    pil = _pil()
    if pil is None:
        return raw, ""  # 没有 Pillow 就交原始帧（已经是 PNG）
    image_module, _ = pil
    try:
        with image_module.open(io.BytesIO(raw)) as image:
            image.load()
            thumbnail = _png_thumbnail(image)
    except Exception as exc:
        return None, f"video: 缩略图处理失败（{type(exc).__name__}）"
    return (thumbnail, "") if thumbnail else (None, "video: 缩略图处理失败")


def _has_audio(source: Path) -> bool:
    """ffprobe 看有没有音频流（无音轨的视频不该报 ffmpeg 错误）。"""
    run = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a",
            "-show_entries",
            "stream=codec_type",
            "-of",
            "csv=p=0",
            str(source),
        ],
        timeout=30,
    )
    return bool(run.ok and b"audio" in (run.stdout or b""))


def _media_part(
    data: bytes,
    mime: str,
    name: str,
    workdir: Path,
    *,
    transcribe: bool,
    max_media_seconds: int,
    is_video: bool,
) -> _Part:
    part = _Part()
    source = _write(workdir, "input" + _suffix(name, mime), data)

    duration, note = _probe_duration(source)
    part.duration = duration
    if note:
        part.notes.append(note)

    limit = max(0, int(max_media_seconds or 0))
    if transcribe and limit <= 0:
        part.notes.append("media: max_media_seconds=0，跳过转写")
    elif transcribe and not _has_audio(source):
        part.notes.append("media: 没有音轨，跳过转写")
    elif transcribe:
        wav = workdir / "audio.wav"
        run = _run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(source),
                "-t",
                str(limit),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-acodec",
                "pcm_s16le",
                str(wav),
            ],
            timeout=max(60.0, min(600.0, float(limit) + 120.0)),
        )
        if run.ok and wav.exists():
            part.transcript, asr_note = _transcribe_wav(wav)
            if asr_note:
                part.notes.append(asr_note)
            if duration > limit > 0:
                part.notes.append(f"media: 仅转写前 {limit} 秒")
        else:
            part.notes.append(f"media: {run.error or 'ffmpeg 未产出音频'}")

    if is_video:
        frame, frame_note = _video_frame(source, duration, workdir)
        part.thumbnail = frame
        if frame_note:
            part.notes.append(frame_note)
    return part
