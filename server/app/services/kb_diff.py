"""同系列两期报告的差异对比（只读）：回答「今天这份比上一份变了什么」。

背景
----
知识库里有一批同系列、不同日期的报告（每天一份的「A股市场全景分析报告」这类），
series 相同、date 相邻。用户要知道的不是「相似度多少」，而是「多了哪几句、少了哪
几句、哪句被改写、数字动了没」。这一层只读 `reports` / `block`，不写库、不改报告，
也不判断哪一期更好。

段落从哪来（关键取舍）
--------------------
两个来源，先块后正文：

1. `block` 表：`reports.body` 是 HTML 转纯文本时把所有空白折叠成空格的产物——实测
   126/132 篇零换行，按行切只能切出 1 段，比对直接退化成「整篇换没换」。块级索引
   里有段落、列表项、表格行，才是「一句一句比」的粒度；
2. 正文纯文本：按换行切段，单段超过 `LONG_SEGMENT_CHARS` 再按句末标点（。！？；）
   切句群，仍超长就硬切。

两篇必须走同一条路（都用块，或都用正文），否则「一行表格」和「一句正文」会被错配成
「改写」。块索引可能落后于正文（正文更新后块没重建），用覆盖率兜底：块文本总量不到
正文的 `BLOCK_COVERAGE_MIN` 就退回正文切段。

比对策略
--------
- 段落文本先归一化（复用 `kb_dupes` 的口径：去 HTML 残留、空白、标点、符号，转小写）
  再做集合比对，所以「只换了标点/空格」不算变化；
- added = 只在 B、removed = 只在 A，都按首次出现顺序输出；
- changed = 「换了一种说法」的段落对：先按字符 2-gram 倒排取共享最多的前
  `MATCH_TOP_K` 个候选，再用 difflib.SequenceMatcher 精确算 ratio，≥`MATCH_MIN`
  才算一对，最后按分数全局贪心分配（一段最多配一次，取最相似的一条）。倒排是必须
  的：两篇 2 万字报告各约 700 段，全量两两是 49 万次 SequenceMatcher，秒级以上；
  倒排后每个删除段只对 8 个候选做精确比对；
- similarity = (2×未变段数 + 2×Σ改写分数) / (A 段数 + B 段数)，收敛在 0–1；
- 数值：正文按出现顺序抽 `\\d+(\\.\\d+)?%?`，只给两边前 `MAX_NUMBERS` 个代表数值与
  「计数不一致的数值种类数」，不展开成长列表（报告里数字太多，全列没有可读性）。

输出上限：changed 按 score 降序、added/removed 按出现顺序，各最多 `MAX_ITEMS` 条；
单条文本截到 `MAX_SHOW_CHARS` 字。stats 里的计数是截断前的真实总数。

已知取舍
--------
表格行这类「只有数字变」的块（`上证指数 | 3,653.22 | -0.58%` → `… 3,667.76 …`）
归一化后共同字符不满 0.6，会落在 added/removed 而不是 changed——这是「相似度 ≥0.6
才算改写」的直接后果。想看的数字漂移由 `numbers` 概览兜底，不必硬把这类块凑成
「改写」（凑了反而会把「换了说法」和「换了个数字」混成一类）。

性能（本机实测，Python 3.11）
--------------------------
- 合成的一对 2 万字报告（260 段）：正文切段路径 57ms、块路径 62ms；
- 真实相邻两期「A股市场全景分析报告」（正文 8.9K/9.0K 字、块 295/299 个）：
  120–127ms（含 4 次连库，块路径）；
- 病态上限：两篇 2 万字、各约 600 段、零重叠，约 280ms。
单次调用固定 2 条 `reports` 查询 + 2 条 `block` 查询，不扫全库。
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from datetime import date as _date
from difflib import SequenceMatcher

from app.services import kb_block, kb_dupes, kb_store

logger = logging.getLogger("dsh-kb.diff")

# 短于这个长度的段落不算「一段话」：目录行、按钮文字、单个数字都会在这里被滤掉，
# 否则 added/removed 会被这类碎片刷满（与 kb_block 的 MIN_CARD_CHARS 对齐）。
MIN_SEGMENT_CHARS = 12
# 单段超过这个长度就按句末标点再切（正文被折叠成一行时的主力路径）。
LONG_SEGMENT_CHARS = 240
# 块文本总量不到正文的这个比例 → 认为块索引落后于正文，退回正文切段。
BLOCK_COVERAGE_MIN = 0.4
# 一段不足 MIN_BLOCK_SEGMENTS 个块时，块索引没什么信息量，也退回正文。
MIN_BLOCK_SEGMENTS = 2

# 改写段落对的相似度门槛与候选数（见模块 docstring「比对策略」）。
MATCH_MIN = 0.6
MATCH_TOP_K = 8

# 输出上限：单条文本字数、每类条数、数值样本数。
MAX_SHOW_CHARS = 200
MAX_ITEMS = 40
MAX_NUMBERS = 10
DEFAULT_LIMIT = 5

_SENTENCE = re.compile(r"[^。！？；!?;\n]+[。！？；!?;]?")
_NUMBER = re.compile(r"\d+(?:\.\d+)?%?")


# ---------- 段落切分 ----------


def _plain(text: str) -> str:
    """去 HTML 残留并折叠空白（body 通常已是纯文本，这层兜底 DB 型文档里的 HTML）。"""
    return " ".join(kb_dupes._plain(text or "").split())


def _normalize(text: str) -> str:
    """段落归一化：复用 `kb_dupes._normalize`，两处对「同一段文字」的口径必须一致。"""
    return kb_dupes._normalize(text or "")


def _chunk_sentences(text: str) -> list[str]:
    """把一段超长文本按句末标点切成 ≈LONG_SEGMENT_CHARS 的句群。"""
    chunks: list[str] = []
    buffer = ""
    for sentence in _SENTENCE.findall(text):
        sentence = sentence.strip()
        if not sentence:
            continue
        if buffer and len(buffer) + len(sentence) > LONG_SEGMENT_CHARS:
            chunks.append(buffer)
            buffer = sentence
        else:
            buffer += sentence
    if buffer:
        chunks.append(buffer)
    return chunks


def _hard_wrap(text: str) -> list[str]:
    """没有句末标点的超长块（表格被压成一行时会出现）按字数硬切。"""
    if len(text) <= LONG_SEGMENT_CHARS:
        return [text]
    return [text[i:i + LONG_SEGMENT_CHARS] for i in range(0, len(text), LONG_SEGMENT_CHARS)]


def _split_text(body: str) -> list[str]:
    """正文纯文本 → 段落列表：先按换行切，过长的段再按句末标点切。"""
    segments: list[str] = []
    for raw in re.split(r"\r?\n+", body or ""):
        part = _plain(raw)
        if not part:
            continue
        pieces = _chunk_sentences(part) if len(part) > LONG_SEGMENT_CHARS else [part]
        for piece in pieces:
            piece = piece.strip()
            if piece:
                segments.extend(_hard_wrap(piece))
    return segments


def _usable_blocks(blocks: list[dict], body_len: int) -> bool:
    """块索引够不够用：块太少、或文本量明显少于正文（说明没跟上正文变化）就不用。"""
    if len(blocks) < MIN_BLOCK_SEGMENTS:
        return False
    total = sum(len(block.get("text") or "") for block in blocks)
    if body_len <= 0:
        return True
    return total >= BLOCK_COVERAGE_MIN * body_len


def _segments(path: str, body: str) -> tuple[list[str], str]:
    """取一篇报告用于比对的段落；返回 (段落列表, "block"|"body")。"""
    blocks = kb_block.blocks_for(path)
    if _usable_blocks(blocks, len(body or "")):
        return [_plain(block["text"]) for block in blocks], "block"
    return _split_text(body), "body"


def _filtered(segments: list[str]) -> list[str]:
    """去掉过短段落（见 MIN_SEGMENT_CHARS）。"""
    return [text for text in segments if len(text) >= MIN_SEGMENT_CHARS]


def _unique(segments: list[str]) -> tuple[list[str], list[str]]:
    """按归一化文本去重，保持首次出现顺序；返回 (归一化键, 展示文本)。"""
    displays: dict[str, str] = {}
    for text in segments:
        key = _normalize(text)
        if key and key not in displays:
            displays[key] = text
    return list(displays.keys()), list(displays.values())


def _bigrams(text: str) -> set[str]:
    """字符 2-gram 集合：中文段落短，2-gram 的召回比 5-gram 高，精确分由 difflib 补。"""
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


# ---------- 配对与打分 ----------


def _changed_pairs(
    keys_a: list[str], removed: list[int], keys_b: list[str], added: list[int]
) -> list[tuple[int, int, float]]:
    """把 removed × added 里「像同一段被改写」的配对挑出来。

    返回 [(a 下标, b 下标, ratio)]，已按 score 降序且每段最多出现一次。
    """
    if not removed or not added:
        return []
    index: dict[str, list[int]] = {}
    for j in added:
        for gram in _bigrams(keys_b[j]):
            index.setdefault(gram, []).append(j)

    scored: list[tuple[float, int, int]] = []
    for i in removed:
        overlap: Counter[int] = Counter()
        for gram in _bigrams(keys_a[i]):
            posting = index.get(gram)
            if posting:
                overlap.update(posting)
        if not overlap:
            continue
        for j, _count in overlap.most_common(MATCH_TOP_K):
            ratio = SequenceMatcher(None, keys_a[i], keys_b[j]).ratio()
            if ratio >= MATCH_MIN:
                scored.append((ratio, i, j))

    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    used_a: set[int] = set()
    used_b: set[int] = set()
    pairs: list[tuple[int, int, float]] = []
    for ratio, i, j in scored:
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        pairs.append((i, j, ratio))
    return pairs


def _similarity(total_a: int, total_b: int, common: int, pairs: list[tuple[int, int, float]]) -> float:
    """整体相似度：未变段记满分，改写段按 ratio 记分，分母是两边段数之和。"""
    denominator = total_a + total_b
    if denominator <= 0:
        return 0.0
    credit = 2 * common + 2 * sum(ratio for _, _, ratio in pairs)
    return round(min(1.0, credit / denominator), 4)


# ---------- 数值 ----------


def _number_sample(tokens: list[str]) -> list[str]:
    """按出现顺序取前 MAX_NUMBERS 个不重复数值。"""
    sample: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if token in seen:
            continue
        seen.add(token)
        sample.append(token)
        if len(sample) >= MAX_NUMBERS:
            break
    return sample


def _numbers_overview(text_a: str, text_b: str) -> dict:
    """数值概览：两边代表数值 + 「计数不一致的数值种类数」（含只在一边出现的）。"""
    tokens_a = _NUMBER.findall(text_a or "")
    tokens_b = _NUMBER.findall(text_b or "")
    counts_a, counts_b = Counter(tokens_a), Counter(tokens_b)
    changed = sum(
        1 for token in set(counts_a) | set(counts_b) if counts_a[token] != counts_b[token]
    )
    return {
        "a": _number_sample(tokens_a),
        "b": _number_sample(tokens_b),
        "diff": changed,
    }


# ---------- 展示 ----------


def _clip(text: str) -> str:
    """单条文本截到 MAX_SHOW_CHARS 字；被截断时补一个省略号（总长仍不超限）。"""
    if len(text) <= MAX_SHOW_CHARS:
        return text
    return text[: MAX_SHOW_CHARS - 1] + "…"


def _info(row) -> dict:
    """结果里单边的展示信息（path 是 API 里的身份，日期/系列帮人定位是哪一期）。"""
    return {
        "path": row["path"],
        "title": row["title"],
        "date": row["date"],
        "series": row["series"],
    }


# ---------- 公开入口 ----------


def diff_reports(path_a: str, path_b: str) -> dict:
    """对比两篇报告的正文差异：A 是「上一期」，B 是「这一期」。

    返回::

        {"ok": True,
         "a": {"path", "title", "date", "series"},
         "b": {...},
         "stats": {"added", "removed", "changed", "similarity", "basis"},
         "numbers": {"a": [...], "b": [...], "diff": int},
         "added": [{"text"}], "removed": [{"text"}],
         "changed": [{"before": {"text"}, "after": {"text"}, "score"}]}

    路径不存在时返回 ``{"ok": False, "error": ..., "missing": [...]}``，不抛异常——
    调用方（路由）可以直接把结果原样写回。任一侧正文为空时仍是 ok=True：added 或
    removed 会等于另一边的全部段落，similarity 为 0。
    """
    wanted = [str(path_a or ""), str(path_b or "")]
    rows = {path: (kb_store.get_row(path) if path else None) for path in wanted}
    missing = [path for path in wanted if rows.get(path) is None]
    if missing:
        names = "、".join(path or "（空路径）" for path in missing)
        return {"ok": False, "error": f"报告不存在：{names}", "missing": missing}

    row_a, row_b = rows[wanted[0]], rows[wanted[1]]
    body_a, body_b = row_a["body"] or "", row_b["body"] or ""

    started = time.perf_counter()
    segments_a, basis_a = _segments(wanted[0], body_a)
    segments_b, basis_b = _segments(wanted[1], body_b)
    if basis_a != basis_b:
        # 两篇粒度必须一致（见模块 docstring「段落从哪来」）：一边有块索引、另一边没有
        # 时统一退回正文切段，否则「一块表格」会被当成「一句正文」的改写。
        segments_a, segments_b = _split_text(body_a), _split_text(body_b)
        basis = "body"
    else:
        basis = basis_a
    segments_a, segments_b = _filtered(segments_a), _filtered(segments_b)

    keys_a, texts_a = _unique(segments_a)
    keys_b, texts_b = _unique(segments_b)
    set_a, set_b = set(keys_a), set(keys_b)
    common = len(set_a & set_b)
    removed = [i for i, key in enumerate(keys_a) if key not in set_b]
    added = [j for j, key in enumerate(keys_b) if key not in set_a]
    pairs = _changed_pairs(keys_a, removed, keys_b, added)
    # 已配成「改写」的段落不能再算「新增/删除」，否则同一段话会同时出现在三个列表里。
    matched_a = {i for i, _, _ in pairs}
    matched_b = {j for _, j, _ in pairs}
    removed = [i for i in removed if i not in matched_a]
    added = [j for j in added if j not in matched_b]

    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.debug(
        "差异对比 %s ↔ %s：%s 段 / %s 段（%s），新增 %s 删除 %s 改写 %s，%.1fms",
        wanted[0], wanted[1], len(keys_a), len(keys_b), basis,
        len(added), len(removed), len(pairs), elapsed_ms,
    )

    return {
        "ok": True,
        "a": _info(row_a),
        "b": _info(row_b),
        "stats": {
            "added": len(added),
            "removed": len(removed),
            "changed": len(pairs),
            "similarity": _similarity(len(keys_a), len(keys_b), common, pairs),
            "basis": basis,
        },
        "numbers": _numbers_overview(body_a, body_b),
        "added": [{"text": _clip(texts_b[j])} for j in added[:MAX_ITEMS]],
        "removed": [{"text": _clip(texts_a[i])} for i in removed[:MAX_ITEMS]],
        "changed": [
            {
                "before": {"text": _clip(texts_a[i])},
                "after": {"text": _clip(texts_b[j])},
                "score": round(ratio, 3),
            }
            for i, j, ratio in pairs[:MAX_ITEMS]
        ],
    }


def _day_ordinal(value) -> int | None:
    """日期字符串 → 序数；兼容 `2026-01-01` 与 `20260101`，解析不了返回 None。"""
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) < 8:
        return None
    try:
        return _date(int(digits[:4]), int(digits[4:6]), int(digits[6:8])).toordinal()
    except ValueError:
        return None


def _brief(peer: dict) -> dict:
    return {"path": peer["path"], "title": peer["title"], "date": peer["date"]}


def neighbors(path: str, limit: int = DEFAULT_LIMIT) -> list[dict]:
    """找同系列的前后几期（`series` 为空时退回同 `category`）。

    返回 ``[{"path", "title", "date"}, ...]``：离目标最近的一篇排最前，同一天的报告
    优先，再按「更新的在前」排。前后各取 `limit` 篇（最多 ``2 * limit`` 条）。
    没有日期的同系列报告无法定位前后，不返回；路径为空或不存在时返回 ``[]``。
    """
    path = str(path or "")
    row = kb_store.get_row(path) if path else None
    if row is None:
        return []
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT

    series = (row["series"] or "").strip()
    category = (row["category"] or "").strip()
    conn = kb_store.connect()
    try:
        if series:
            peers = conn.execute(
                "SELECT path, title, date FROM reports WHERE series = ? AND path <> ?",
                (series, path),
            ).fetchall()
        elif category:
            peers = conn.execute(
                "SELECT path, title, date FROM reports WHERE category = ? AND path <> ?",
                (category, path),
            ).fetchall()
        else:
            peers = []
    finally:
        conn.close()

    day = _day_ordinal(row["date"])
    rows = [
        {
            "path": peer["path"],
            "title": peer["title"],
            "date": (peer["date"] or "")[:10],
            "day": _day_ordinal(peer["date"]),
        }
        for peer in peers
    ]
    if day is None:
        # 目标本身没日期：按日期倒序给最近的 limit 篇（没有日期的排最后）。
        rows.sort(key=lambda peer: (peer["day"] is None, -(peer["day"] or 0), peer["path"]))
        return [_brief(peer) for peer in rows[:limit]]

    same = sorted((p for p in rows if p["day"] == day), key=lambda p: p["path"])
    # 前几期（更新）与后几期（更旧）各自「最近的在前」，最后再按距离合并。
    newer = sorted(
        (p for p in rows if p["day"] is not None and p["day"] > day),
        key=lambda p: (p["day"], p["path"]),
    )
    older = sorted(
        (p for p in rows if p["day"] is not None and p["day"] < day),
        key=lambda p: (-p["day"], p["path"]),
    )
    picked = same[:limit] + newer[:limit] + older[:limit]
    picked.sort(key=lambda p: (abs((p["day"] or day) - day), -(p["day"] or day), p["path"]))
    return [_brief(peer) for peer in picked[: 2 * limit]]
