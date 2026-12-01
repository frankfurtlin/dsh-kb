"""块级索引：把报告原文（blob 里的 HTML）切成可检索、可定位的块。

为什么不用 `reports.body`：body 是抽取后的扁平文本（126/132 篇零换行，平均只能切出
3 段），段落边界已经丢了。原文 HTML 里有 h3 小节、表格行、列表项，才是「段」的真正
来源。所以这一层只读 blob，不碰 body。

块的形态（kind）：
    h1..h6  小节标题，用于建立 heading 路径
    p       段落
    li      列表项（一组 li 共享同一 heading 路径）
    tr      表格行，单元格用 ` | ` 连接（市场报告的关键数字都在这里）
    card    容器 div 里没有子块、但有成句文本的卡片（指标卡、结论卡）
    pre     pre/code 里的原文

每个块有文档内稳定的 `ord`（0 起），前端用它做锚点：`b<ord>`。文档内容变了
（content_hash 变）整篇重建，旧 ord 自然失效——block_index.source_hash 用来判断。
"""

from __future__ import annotations

import logging
import re
import time
from html.parser import HTMLParser

from app import config
from app.services import kb_blob, kb_store

logger = logging.getLogger("dsh-kb.block")

# 这些标签里的内容不进索引：脚本、样式、内联 SVG（报告里的走势图，文字无检索价值）
SKIP_TAGS = {"script", "style", "head", "noscript", "template", "svg", "canvas", "iframe"}
# 每篇最多留这么多块：防止个别文档把表格拆成上万行把库撑爆
MAX_BLOCKS = 4000
# 单块最大字符（超出截断）：块是检索与高亮的单位，不是全文存储
MAX_BLOCK_CHARS = 1200
# 容器块（div/section）只有文本不短于这个长度才收，过滤纯布局壳
MIN_CARD_CHARS = 12
MIN_TEXT_CHARS = 4

_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_CONTAINERS = {"div", "section", "article", "main", "aside", "figure", "figcaption"}
_TEXT_BLOCKS = {"p", "blockquote", "dt", "dd", "pre"}
_CELL_TAGS = {"td", "th"}
_WS = re.compile(r"\s+")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\ufeff]")
# 有些报告的小节标题写在 div 里（「四、活跃度（换手率）」），按文本形态认出来
# 当小节用，否则它们会混进正文块，heading 路径也会断档。
_SECTION_RE = re.compile(r"^[一二三四五六七八九十百]+[、.．]|^第[一二三四五六七八九十百]+[章节部分]")
# 只有数字/符号的短块（「2.43%」「+4.66%」「8,886 亿」）：单独检索没意义，但它是
# 上文那句话的落点，丢掉会让阅读器出现「取中位」后面空一格。
_NUMERIC_RE = re.compile(r"^[\s\d.,%+\-×x/·:：~≈<>（）()\s]+$")


def clean(text: str) -> str:
    """折叠空白、去控制字符与零宽字符。"""
    return _WS.sub(" ", _CTRL.sub("", text or "")).strip()


class _BlockParser(HTMLParser):
    """流式解析：只认块级标签，容器在无子块时才自己成块。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self.stack: list[dict] = []
        self.skip = 0
        self.headings: list[tuple[int, str]] = []
        self.table_id = 0
        self.truncated = False

    # ---------- 内部 ----------

    def _add(self, kind: str, text: str, table_id: int = 0) -> None:
        text = clean(text)
        pseudo_heading = False
        if kind == "card" and len(text) <= 40 and _SECTION_RE.match(text or ""):
            kind = "h3"  # 「一、市场概况」这类写在 div 里的小节标题
            pseudo_heading = True
        if kind == "card" and _NUMERIC_RE.match(text or ""):
            minimum = 1
        else:
            minimum = 2 if kind.startswith("h") else (MIN_CARD_CHARS if kind == "card" else MIN_TEXT_CHARS)
        if len(text) < minimum:
            return
        if len(text) > MAX_BLOCK_CHARS:
            text = text[:MAX_BLOCK_CHARS]
        if len(self.blocks) >= MAX_BLOCKS:
            self.truncated = True
            return
        if self.blocks and self.blocks[-1]["text"] == text:
            return  # 合并单元格/重复标题
        heading = " › ".join(name for _, name in self.headings)
        if pseudo_heading:
            self.headings = [item for item in self.headings if item[0] < 3]
            self.headings.append((3, text))
        self.blocks.append(
            {
                "ord": len(self.blocks),
                "kind": kind,
                "heading": heading[:200],
                "text": text,
                "table_id": table_id,
            }
        )
        if self.stack:
            self.stack[-1]["emitted"] = True

    def _top(self) -> dict | None:
        return self.stack[-1] if self.stack else None

    # ---------- HTMLParser 回调 ----------

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in SKIP_TAGS:
            self.skip += 1
            return
        if self.skip:
            return
        if tag == "br":
            top = self._top()
            if top is not None:
                top["text"].append(" ")
            return
        if tag in _CELL_TAGS:
            top = self._top()
            if top is not None and "".join(top["text"]).strip():
                top["text"].append(" | ")
            return
        if tag == "table":
            self.table_id += 1
            return
        if tag in _HEADINGS or tag in _TEXT_BLOCKS or tag in ("li", "tr") or tag in _CONTAINERS:
            self.stack.append(
                {"tag": tag, "kind": tag, "text": [], "emitted": False, "table": self.table_id}
            )

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        top = self._top()
        if top is not None:
            top["text"].append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag not in _HEADINGS and tag not in _TEXT_BLOCKS and tag not in ("li", "tr") and tag not in _CONTAINERS:
            return
        # 容错：找到最内层同名节点，跳过多余的未闭合标签
        depth = None
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["tag"] == tag:
                depth = index
                break
        if depth is None:
            return
        entry = self.stack.pop(depth)
        body = "".join(entry["text"])
        if tag in _HEADINGS:
            level = _HEADINGS[tag]
            name = clean(body)[:120]
            if name:
                self._add(tag, name)  # 先收块：它自己的 heading 路径只含上级
                self.headings = [item for item in self.headings if item[0] < level]
                if level > 1:  # 文档标题（h1）不做小节前缀，否则每块都重复一遍标题
                    self.headings.append((level, name))
            return
        if tag == "tr":
            self._add("tr", body, entry.get("table") or 0)
            return
        if tag in _CONTAINERS:
            if not entry["emitted"]:
                self._add("card", body)
            return
        self._add("pre" if tag == "pre" else ("li" if tag == "li" else "p"), body)


def parse_html(raw: str) -> dict:
    """把一段 HTML 解析成块列表；返回 {blocks, truncated, chars}。"""
    parser = _BlockParser()
    try:
        parser.feed(raw)
        parser.close()
    except Exception as exc:  # 半截 HTML 也要留下已经解析出来的部分
        logger.warning("HTML 解析中断：%s", exc)
    total = sum(len(block["text"]) for block in parser.blocks)
    return {"blocks": parser.blocks, "truncated": parser.truncated, "chars": total}


# ---------- 存储 ----------


def _connect():
    return kb_store.connect()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _source_html(path: str) -> tuple[str, str] | None:
    """取某篇报告原文 HTML 与内容指纹。

    优先读 blob（v1.0 起原文都在内容寻址存储里）；老部署或测试夹具里的文件型
    报告退回到 `REPORTS_DIR` 下的原文件——两条路都拿不到才算没有原文。
    """
    row = kb_store.get_row(path)
    if not row:
        return None
    hash_value = row["content_hash"] or ""
    if row["blob_sha"]:
        try:
            data = kb_blob.get(row["blob_sha"])
        except Exception as exc:  # blob 不可读（COS 未下载/损坏）
            logger.warning("原文不可读 %s：%s", path, exc)
            data = None
        if data:
            return data.decode("utf-8", "replace"), hash_value
    from app.services import report_html  # 延迟导入：report_html 只做路径与链接处理

    file_path = report_html.safe_path(path)
    if file_path is not None and file_path.is_file():
        try:
            return file_path.read_text(encoding="utf-8", errors="replace"), hash_value
        except OSError as exc:
            logger.warning("原文读取失败 %s：%s", path, exc)
    return None


def rebuild(path: str) -> dict:
    """重建一篇报告的块索引（幂等）。返回统计。"""
    row = kb_store.get_row(path)
    if not row:
        return {"ok": False, "error": "报告不存在"}
    source = _source_html(path)
    if source is None:
        return {"ok": False, "error": "没有可解析的原文（blob 缺失）"}
    raw, source_hash = source
    parsed = parse_html(raw)
    blocks = parsed["blocks"]
    body_len = len(row["body"] or "")
    coverage = (parsed["chars"] / body_len) if body_len else 0.0
    now = _now()
    conn = _connect()
    try:
        conn.execute("DELETE FROM block WHERE path = ?", (path,))
        conn.executemany(
            "INSERT INTO block (path, ord, kind, heading, text, table_id, chars, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            [
                (path, b["ord"], b["kind"], b["heading"], b["text"], b["table_id"], len(b["text"]), now)
                for b in blocks
            ],
        )
        conn.execute(
            "INSERT INTO block_index (path, source_hash, blocks, chars, coverage, at)"
            " VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(path) DO UPDATE SET source_hash=excluded.source_hash,"
            " blocks=excluded.blocks, chars=excluded.chars, coverage=excluded.coverage, at=excluded.at",
            (path, source_hash, len(blocks), parsed["chars"], round(coverage, 3), now),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "ok": True,
        "path": path,
        "blocks": len(blocks),
        "chars": parsed["chars"],
        "coverage": round(coverage, 3),
        "truncated": parsed["truncated"],
    }


def needs_rebuild(path: str) -> bool:
    """原文变了或从没建过 → 需要重建。"""
    row = kb_store.get_row(path)
    if not row:
        return False
    conn = _connect()
    try:
        meta = conn.execute("SELECT source_hash FROM block_index WHERE path = ?", (path,)).fetchone()
        count = conn.execute("SELECT COUNT(*) FROM block WHERE path = ?", (path,)).fetchone()[0]
    finally:
        conn.close()
    if meta is None or not count:
        return True
    return (meta["source_hash"] or "") != (row["content_hash"] or "")


def backfill(limit: int | None = None, force: bool = False) -> dict:
    """给还没有块索引的报告补建（后台 worker 与 CLI 共用）。"""
    paths = kb_store.all_paths()
    todo = paths if force else [p for p in paths if needs_rebuild(p)]
    window = todo[: limit or len(todo)]
    done, failed = [], []
    for path in window:
        try:
            result = rebuild(path)
            (done if result.get("ok") else failed).append(result)
        except Exception as exc:  # 单篇失败不阻断整体
            logger.warning("建块失败 %s：%s", path, exc)
            failed.append({"path": path, "error": str(exc)})
    return {
        "ok": True,
        "built": len(done),
        "failed": len(failed),
        "remaining": max(0, len(todo) - len(window)),
        "blocks": sum(item.get("blocks", 0) for item in done),
        "errors": failed[:5],
    }


# ---------- 向量 ----------


def embed_pending(limit: int | None = None, model: str | None = None) -> dict:
    """给还没有向量的块补向量（块文本 = 小节路径 + 块正文）。"""
    from app.services import kb_embed  # 延迟导入：避免与 kb_embed→kb_store 形成环

    model = model or config.EMBED_MODEL
    if not kb_embed.available():
        return {"ok": False, "error": kb_embed.status().get("error") or "embedding 不可用", "embedded": 0}
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT path, ord, heading, text FROM block"
            " WHERE embed IS NULL OR embed_model <> ? ORDER BY path, ord LIMIT ?",
            (model, int(limit or config.EMBED_BATCH * 4)),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return {"ok": True, "embedded": 0, **block_embed_stats(model)}
    texts = [f"{row['heading']} {row['text']}"[:512] for row in rows]
    vectors = kb_embed.embed_texts(texts)
    conn = _connect()
    try:
        import numpy as np

        conn.executemany(
            "UPDATE block SET embed = ?, embed_model = ? WHERE path = ? AND ord = ?",
            [
                (np.asarray(vector, dtype=np.float32).tobytes(), model, row["path"], row["ord"])
                for row, vector in zip(rows, vectors)
            ],
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "embedded": len(rows), **block_embed_stats(model)}


def block_embed_stats(model: str | None = None) -> dict:
    model = model or config.EMBED_MODEL
    conn = _connect()
    try:
        total = conn.execute("SELECT COUNT(*) FROM block").fetchone()[0]
        embedded = conn.execute(
            "SELECT COUNT(*) FROM block WHERE embed IS NOT NULL AND embed_model = ?", (model,)
        ).fetchone()[0]
    finally:
        conn.close()
    return {"total": total, "embedded": embedded, "pending": max(0, total - embedded)}


# ---------- 读取 ----------


def blocks_for(path: str) -> list[dict]:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT ord, kind, heading, text, table_id FROM block WHERE path = ? ORDER BY ord", (path,)
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def blocks_for_paths(paths: list[str], model: str | None = None) -> list[dict]:
    """取一批文档的全部块（含向量；没补上向量的块 embed 为 None，由调用方退词法）。"""
    model = model or config.EMBED_MODEL
    if not paths:
        return []
    conn = _connect()
    try:
        marks = ",".join("?" * len(paths))
        rows = conn.execute(
            f"SELECT path, ord, kind, heading, text, table_id, chars,"
            f" CASE WHEN embed_model = ? THEN embed ELSE NULL END AS embed"
            f" FROM block WHERE path IN ({marks}) ORDER BY path, ord",
            [model, *paths],
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


def all_blocks_with_vectors(model: str | None = None) -> tuple[list[dict], str]:
    """全库块 + 向量快照（追溯页的块级语义扫描用）；返回 (rows, cache_key)。"""
    model = model or config.EMBED_MODEL
    conn = _connect()
    try:
        total, latest = conn.execute(
            "SELECT COUNT(*), MAX(updated_at) FROM block WHERE embed IS NOT NULL AND embed_model = ?",
            (model,),
        ).fetchone()
        rows = conn.execute(
            "SELECT path, ord, kind, heading, text, table_id, embed FROM block"
            " WHERE embed IS NOT NULL AND embed_model = ? ORDER BY path, ord",
            (model,),
        ).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows], f"{model}:{total}:{latest or ''}"


def stats() -> dict:
    conn = _connect()
    try:
        docs = conn.execute("SELECT COUNT(*) FROM block_index").fetchone()[0]
        blocks = conn.execute("SELECT COUNT(*) FROM block").fetchone()[0]
        cov = conn.execute("SELECT AVG(coverage) FROM block_index").fetchone()[0] or 0
        worst = conn.execute(
            "SELECT path, blocks, coverage FROM block_index ORDER BY coverage ASC LIMIT 5"
        ).fetchall()
    finally:
        conn.close()
    return {
        "docs": docs,
        "blocks": blocks,
        "avg_per_doc": round(blocks / docs, 1) if docs else 0,
        "avg_coverage": round(float(cov), 3),
        "lowest": [dict(row) for row in worst],
    }
