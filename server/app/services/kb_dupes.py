"""近重复报告扫描（只读）：找出「同一篇内容被收录两次」的报告对。

背景与边界
----------
`content_hash` 是对报告 HTML 整体取的 sha1：同一篇内容换个来源（转录版、剪藏版、
换页面模板）hash 就变。库里 136 篇 hash 完全相同的重复是 0，但确实存在同一篇文章的
两种收录（例：`20261117` 的转录+点评版 18KB 与 `20261119` 的剪藏版 9.9KB）。这一层
只回答「哪两篇像、为什么像」，不删不改任何报告——留哪篇、要不要合并由人决定。

相似度
------
- 归一化：去 HTML 残留（script/style/注释/标签）、反转义实体、去掉所有空白、标点、
  符号与控制字符，字符转小写（中文不受影响）。中英混排下这一步把「排版差异」抹平，
  只留下内容字。
- 指纹：归一化正文按字符切 5-gram 集合。n=5 是权衡：中文 3-gram 太碎，常用词组
  就能把无关文本刷到 0.3 以上；5-gram 对「换词 / 改写 / 增删一句」更稳，又不像
  整段 hash 那样一个标点就归零。英文侧 5 个字符也足够当词形指纹。
- 长度控制：正文先清掉 HTML 残留、再截到 8000 个字符，归一化后取前 4000 字，单篇
  最多 3996 个 shingle。近重复文档开头必然重合，截头不影响判定；不截的话长报告两两
  比较会把 136 篇的扫描拖到秒级以上。
- Jaccard = |A∩B| / |A∪B|；同时算包含度 Containment = |A∩B| / min(|A|,|B|)。
  最终 score = max(Jaccard, Containment)。为什么加包含度：Jaccard 会惩罚长度差，
  「长文里放着短文的全文」这类重复的 Jaccard 天然偏低（实测真实的那对报告
  Jaccard 0.66、包含度 0.97，只按 Jaccard + 0.8 阈值会漏掉），包含度补的就是
  这一类。两个分量都原样返回，人能看到分数是怎么来的。
- 正文归一化后不足 300 字时 n-gram 不稳定，退回「标题字符 2-gram Jaccard × 0.7 +
  体量比例 × 0.3」；reason 里会写明这是弱证据。

候选分桶（先粗筛再桶内两两比较）
------------------------------
136 篇全量两两是 9180 对，正文指纹又不小，所以先用三路桶取并集，只比桶内的对：

1. 同分类 + 日期相差 ≤ 45 天：主通道，抓「同一篇被换标题重收」；
2. 标题前 6 个字相同 + 日期相差 ≤ 120 天：抓跨分类 / 隔一阵又收一次的同一篇；
3. 标题字符 2-gram Jaccard ≥ 0.6 + 日期相差 ≤ 120 天：抓标题只微调过的；
另外 content_hash 相同（以后若再出现）直接成对。

桶只决定「要比哪些」，是否重复仍由正文分数决定。桶内按日期排序做窗口扫描（超窗
就 break），避免同分类几十篇日报互相比较上千次。

实测（本机 136 篇真实报告，正文平均 7348 字）
--------------------------------------------
读库 + 归一化 + 建指纹约 0.26s，生成 2108 对候选约 0.02s，桶内比较约 0.47s，
合计约 0.75s；走 `find_duplicates()` 的完整路径（含连接、建表检查与首次读盘）
冷启动约 1.2s、热后约 0.8s。阈值 0.8 下命中 1 对——正是上面那对转录版/剪藏版
（score 0.97、Jaccard 0.66、包含度 0.97）。阈值降到 0.5 会多出 6 对（同一事件的
日报/周报互相包含），那部分就是留给人复核的。

阈值
----
默认 0.8：score ≥ 0.8 才进结果，含义是「两篇大部分内容一致」。调低到 0.6–0.7
会多出「同题材改写 / 同一事件的不同报道」，那点人工复核成本是算法替不了的。
"""

from __future__ import annotations

import html
import logging
import re
import time
import unicodedata
from datetime import date as _date

from app.services import kb_store

logger = logging.getLogger("dsh-kb.dupes")

# 字符 n-gram 长度与正文长度上限（见模块 docstring「相似度」）。
NGRAM = 5
RAW_CAP = 8000
FINGERPRINT_CHARS = 4000

# 低于这个长度的正文改用标题 + 体量判定（n-gram 太短没有统计意义）。
MIN_BODY_CHARS = 300

# 候选分桶参数（见模块 docstring「候选分桶」）。
DATE_WINDOW_DAYS = 45
TITLE_WINDOW_DAYS = 120
TITLE_PREFIX_CHARS = 6
TITLE_SIM_MIN = 0.6

# 短正文退化评分权重。
FALLBACK_TITLE_WEIGHT = 0.7
FALLBACK_SIZE_WEIGHT = 0.3

# 包含度比 Jaccard 高出这个量，reason 才点明「包含关系」（否则一律叫「高度重合」）。
CONTAINMENT_LEAD = 0.08

DEFAULT_THRESHOLD = 0.8
DEFAULT_LIMIT = 20

_SCRIPT = re.compile(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>")
_COMMENT = re.compile(r"(?s)<!--.*?-->")
_TAG = re.compile(r"(?s)<[^>]+>")


class DuplicatePairs(list):
    """`find_duplicates()` 的返回：是 list（可直接遍历 / JSON 序列化），另带扫描计数。

    这样既符合「返回 `[pair]`」的调用习惯，又能把 `scanned` / `pairs_checked` /
    耗时一起带出去；`/api` 可以直接把 items 和计数拼进同一个响应，不必再扫一遍。
    """

    def __init__(self, items=(), *, scanned=0, pairs_checked=0, threshold=DEFAULT_THRESHOLD, elapsed_ms=0.0):
        super().__init__(items)
        self.scanned = scanned
        self.pairs_checked = pairs_checked
        self.threshold = threshold
        self.elapsed_ms = elapsed_ms


# ---------- 归一化与指纹 ----------


def _plain(text: str) -> str:
    """去 script/style/注释/标签并反转义实体（body 通常已是纯文本，这层兜底）。"""
    text = _SCRIPT.sub(" ", text or "")
    text = _COMMENT.sub(" ", text)
    text = _TAG.sub(" ", text)
    return html.unescape(text)


def _content_chars(text: str) -> str:
    """只留内容字：去空白、标点、符号、控制字符，字符转小写。

    用 Unicode 类别而不是写死一张标点表：全角逗号、破折号、引号、emoji 都能被去掉，
    不同来源的排版差异因此不会影响指纹；中文不受 lower() 影响，英文统一小写。
    """
    kept = []
    for ch in text:
        if ch.isspace():
            continue
        if unicodedata.category(ch)[0] in "PSZC":
            continue
        kept.append(ch.lower())
    return "".join(kept)


def _normalize(text: str) -> str:
    """归一化统一入口：先清 HTML 残留，再压成内容字。"""
    return _content_chars(_plain(text))


def _ngrams(text: str, n: int) -> set[str]:
    """字符 n-gram 集合；文本比 n 还短时整串当一个 shingle。"""
    if not text:
        return set()
    if len(text) < n:
        return {text}
    return {text[i:i + n] for i in range(len(text) - n + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a) + len(b) - inter
    return inter / union if union else 0.0


def _date_ordinal(value: str) -> int | None:
    try:
        return _date.fromisoformat(str(value or "")[:10]).toordinal()
    except (TypeError, ValueError):
        return None


# ---------- 文档装载 ----------


def _doc_from_row(row) -> dict:
    """把一行 reports 变成扫描用的轻量结构（只保留判定需要的字段）。"""
    body = row["body"] or ""
    # 先清 HTML 残留再截窗：个别报告的 body 里带标签，先截会把正文窗口吃掉一部分。
    normalized = _content_chars(_plain(body)[:RAW_CAP])
    title_key = _normalize(row["title"] or "")
    return {
        "path": row["path"] or "",
        "title": row["title"] or "",
        "date": (row["date"] or "")[:10],
        "category": row["category"] or "",
        "size": int(row["size"] or 0),
        "content_hash": row["content_hash"] or "",
        "chars": len(normalized),
        "shingles": _ngrams(normalized[:FINGERPRINT_CHARS], NGRAM),
        "title_grams": _ngrams(title_key, 2),
        "prefix": title_key[:TITLE_PREFIX_CHARS],
        "day": _date_ordinal(row["date"]),
    }


def _load_docs() -> list[dict]:
    """读全库正文并建指纹。

    只用 `kb_store.connect()` 的公开连接（与其它只读路径一致）；SELECT 的列都是
    reports 的稳定列，旧库升级时也不会缺。
    """
    conn = kb_store.connect()
    try:
        rows = conn.execute(
            "SELECT path, title, date, category, size, body, content_hash FROM reports"
        ).fetchall()
    finally:
        conn.close()
    return [_doc_from_row(row) for row in rows]


def _info(doc: dict) -> dict:
    """结果里单边的展示信息（路径是 API 里的身份，日期/分类帮人快速定位）。"""
    return {
        "path": doc["path"],
        "title": doc["title"],
        "date": doc["date"],
        "size": doc["size"],
        "category": doc["category"],
    }


# ---------- 候选生成 ----------


def _add_windowed(group: list[int], docs: list[dict], window: int, pairs: set[tuple[int, int]]) -> None:
    """桶内按日期排序后做窗口扫描：日期差超过 window 就 break。

    入参按 (小索引, 大索引) 归一化：同一对可能被「同分类」和「同标题前缀」两个桶
    各生成一次，顺序相反，不归一化就会比较两遍、结果里出现重复行。
    """
    ordered = sorted(group, key=lambda i: (docs[i]["day"] is None, docs[i]["day"] or 0))
    for pos, i in enumerate(ordered):
        day_i = docs[i]["day"]
        for j in ordered[pos + 1:]:
            day_j = docs[j]["day"]
            if day_i is None or day_j is None or day_j - day_i <= window:
                pairs.add((i, j) if i < j else (j, i))
            else:
                break


def _candidate_pairs(docs: list[dict]) -> set[tuple[int, int]]:
    """三路分桶取并集（见模块 docstring「候选分桶」）。"""
    pairs: set[tuple[int, int]] = set()
    by_category: dict[str, list[int]] = {}
    by_prefix: dict[str, list[int]] = {}
    by_hash: dict[str, list[int]] = {}
    for index, doc in enumerate(docs):
        by_category.setdefault(doc["category"], []).append(index)
        if doc["prefix"]:
            by_prefix.setdefault(doc["prefix"], []).append(index)
        if doc["content_hash"]:
            by_hash.setdefault(doc["content_hash"], []).append(index)

    for group in by_category.values():
        _add_windowed(group, docs, DATE_WINDOW_DAYS, pairs)
    for group in by_prefix.values():
        if len(group) > 1:
            _add_windowed(group, docs, TITLE_WINDOW_DAYS, pairs)
    for group in by_hash.values():
        for pos, i in enumerate(group):
            for j in group[pos + 1:]:
                pairs.add((i, j))

    # 标题只微调过的：全局 O(n²) 但只比标题 bigram 集合（136 篇约 9000 次，可忽略）。
    for i in range(len(docs)):
        day_i = docs[i]["day"]
        grams_i = docs[i]["title_grams"]
        if not grams_i:
            continue
        for j in range(i + 1, len(docs)):
            day_j = docs[j]["day"]
            if day_i is not None and day_j is not None and abs(day_j - day_i) > TITLE_WINDOW_DAYS:
                continue
            if _jaccard(grams_i, docs[j]["title_grams"]) >= TITLE_SIM_MIN:
                pairs.add((i, j))
    return pairs


# ---------- 打分 ----------


def _title_score(doc_a: dict, doc_b: dict) -> tuple[float, float, float]:
    """短正文的退化评分：(score, 标题相似度, 体量比例)。"""
    title_sim = _jaccard(doc_a["title_grams"], doc_b["title_grams"])
    biggest = max(doc_a["size"], doc_b["size"])
    size_ratio = (min(doc_a["size"], doc_b["size"]) / biggest) if biggest else 0.0
    score = FALLBACK_TITLE_WEIGHT * title_sim + FALLBACK_SIZE_WEIGHT * size_ratio
    return score, title_sim, size_ratio


def _score_pair(doc_a: dict, doc_b: dict, threshold: float) -> dict | None:
    """给一对报告打分；低于阈值返回 None（compare() 传 threshold=0 拿全量解释）。"""
    if doc_a["content_hash"] and doc_a["content_hash"] == doc_b["content_hash"]:
        score = jaccard = containment = 1.0
        basis = "hash"
        reason = "内容指纹相同（content_hash 一致，HTML 逐字节相同）"
    elif doc_a["chars"] < MIN_BODY_CHARS or doc_b["chars"] < MIN_BODY_CHARS:
        score, title_sim, size_ratio = _title_score(doc_a, doc_b)
        if score < threshold:
            return None
        jaccard = containment = 0.0
        basis = "title"
        short = min(doc_a["chars"], doc_b["chars"])
        reason = (
            f"正文过短（{short} 字），改按标题相似度 {title_sim:.2f}"
            f" 与体量比例 {size_ratio:.2f} 判定"
        )
    else:
        shingles_a, shingles_b = doc_a["shingles"], doc_b["shingles"]
        if not shingles_a or not shingles_b:
            return None
        inter = len(shingles_a & shingles_b)
        union = len(shingles_a) + len(shingles_b) - inter
        jaccard = inter / union if union else 0.0
        containment = inter / min(len(shingles_a), len(shingles_b))
        score = max(jaccard, containment)
        if score < threshold:
            return None
        basis = "body"
        if containment >= threshold and containment > jaccard + CONTAINMENT_LEAD:
            reason = "正文包含关系：短的那篇基本被长的那篇覆盖"
        else:
            reason = "正文高度重合"
    return {
        "score": round(score, 4),
        "jaccard": round(jaccard, 4),
        "containment": round(containment, 4),
        "basis": basis,
        "reason": reason,
        "a": _info(doc_a),
        "b": _info(doc_b),
    }


# ---------- 扫描引擎 ----------


def _threshold(value) -> float:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return DEFAULT_THRESHOLD
    return min(max(value, 0.0), 1.0)


def _scan(threshold: float) -> dict:
    """一次完整扫描：返回 items（已按 score 降序）+ 计数，供两个公开入口复用。"""
    started = time.perf_counter()
    docs = _load_docs()
    candidates = _candidate_pairs(docs)
    items = []
    for i, j in candidates:
        item = _score_pair(docs[i], docs[j], threshold)
        if item is not None:
            items.append(item)
    items.sort(key=lambda pair: (-pair["score"], pair["a"]["path"], pair["b"]["path"]))
    elapsed_ms = (time.perf_counter() - started) * 1000
    logger.debug(
        "近重复扫描：%s 篇 / %s 对候选 / %s 组命中 / %.0fms",
        len(docs), len(candidates), len(items), elapsed_ms,
    )
    return {
        "items": items,
        "scanned": len(docs),
        "pairs_checked": len(candidates),
        "threshold": threshold,
        "elapsed_ms": elapsed_ms,
    }


def find_duplicates(threshold: float = DEFAULT_THRESHOLD, limit: int = DEFAULT_LIMIT) -> list[dict]:
    """扫全库，返回相似度 ≥ threshold 的报告对（按 score 降序，最多 limit 组）。

    参数：
        threshold: 0–1，默认 0.8（含义见模块 docstring「阈值」）；
        limit: 最多返回多少组，0 表示不截断，默认 20。

    返回（`DuplicatePairs`，是 list 的子类）：
        ``[{"score", "jaccard", "containment", "basis", "reason", "a", "b"}, ...]``
        ``a`` / ``b`` 是 ``{"path", "title", "date", "size", "category"}``。
        列表本身带 ``.scanned``（扫描篇数）、``.pairs_checked``（实际比较的候选对）、
        ``.elapsed_ms`` 三个属性，路由可以直接把它们拼进响应。

    算法、阈值与分桶策略见模块 docstring；本函数只做判定，不修改任何报告（连接走
    `kb_store` 的公开入口，与其它只读路径一致；留哪篇由人决定）。
    """
    run = _scan(_threshold(threshold))
    items = run["items"]
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    if limit > 0:
        items = items[:limit]
    return DuplicatePairs(
        items,
        scanned=run["scanned"],
        pairs_checked=run["pairs_checked"],
        threshold=run["threshold"],
        elapsed_ms=run["elapsed_ms"],
    )


def compare(path_a: str, path_b: str) -> dict:
    """单独比较两篇报告（前端「为什么判为重复」用）。

    与 `find_duplicates()` 共用同一套归一化 / 指纹 / 打分，所以两边算出的 score 一致。
    路径不存在时返回 ``{"ok": False, "error": ..., "missing": [...], "score": 0.0,
    "a": None, "b": None}``，不抛异常——调用方（路由）可以直接把结果原样写回。
    """
    wanted = [str(path_a or ""), str(path_b or "")]
    rows = {path: (kb_store.get_row(path) if path else None) for path in wanted}
    missing = [path for path in wanted if rows.get(path) is None]
    if missing:
        return {
            "ok": False,
            "error": f"报告不存在：{'、'.join(missing)}",
            "missing": missing,
            "score": 0.0,
            "a": None,
            "b": None,
        }
    doc_a = _doc_from_row(rows[wanted[0]])
    doc_b = _doc_from_row(rows[wanted[1]])
    item = _score_pair(doc_a, doc_b, 0.0)
    if item is None:  # 正文为空等极端行：也给出完整形状，调用方不必分支处理
        item = {
            "score": 0.0,
            "jaccard": 0.0,
            "containment": 0.0,
            "basis": "body",
            "reason": "正文为空，无法比较",
            "a": _info(doc_a),
            "b": _info(doc_b),
        }
    item["ok"] = True
    item["missing"] = []
    return item


def stats(threshold: float = DEFAULT_THRESHOLD) -> dict:
    """概览：扫一次全库要多少时间、比了多少对、有几组疑似重复。

    每次调用都重新扫（不缓存，避免库更新后给出过期结论）；136 篇量级下 < 2 秒，
    适合挂在 `/api` 上手动查看，不建议放进高频轮询。
    """
    run = _scan(_threshold(threshold))
    involved: set[str] = set()
    for item in run["items"]:
        involved.add(item["a"]["path"])
        involved.add(item["b"]["path"])
    return {
        "reports": run["scanned"],
        "pairs_checked": run["pairs_checked"],
        "duplicates": len(run["items"]),
        "reports_involved": len(involved),
        "threshold": run["threshold"],
        "elapsed_ms": round(run["elapsed_ms"], 1),
    }
