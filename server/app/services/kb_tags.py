"""R2：标签合并 —— 把 AI 自由生成的近重复标签收敛成「一个规范标签 + 别名」。

背景：标签由模型逐篇自由生成，629 个标签里 543 个只出现 1 次，「A股收盘 / 收盘」
这类近重复很多；`tag_aliases(alias, canonical_id, created_at)` 表早已建好，却一直
没有代码使用。本模块只做三件事：

- `suggest_merges()`：只读，把字面近似的标签聚成组供人工确认，不写库；
- `apply_merge()`：确认后把别名的报告关系挂到规范标签并登记别名；
- `list_aliases()` / `remove_alias()`：别名清单的读取与撤销。

相似判定（命中任意一条即可，取分数最高的一条作为理由）：

1. 包含关系：短名是长名子串，且长度差 ≤ 2（「收盘」⊂「A股收盘」）；
2. 字面相似：`difflib.SequenceMatcher` 比值 ≥ 0.82（容忍个别错字、增删字词）；
3. 2-gram 重叠：字符二元组 Jaccard ≥ 0.6（长标签增删虚词、局部换序）。

比较前统一归一：全角转半角（NFKC）、英文小写、去掉空白与标点；归一键完全相同的
标签直接判 1.0。阈值刻意保守（宁可少合并、不可错合并）：三条规则都只处理「字面
几乎一样」的标签，语义同义（如「AI」与「人工智能」）不在本模块范围内。

分组不追求把「连通」的标签全塞进一组：每个别名都必须与组内 canonical 直接相似。
否则 A~B、B~C 的链式关系会把整组滚成大杂烩（实测会把「普跌」并进「A股收盘」），
所以这里只做 canonical 中心的一步归并；本轮因只和非规范成员相似而没被收进来的
标签，等 canonical 更新后下一轮还有机会。

另外两条保守规则：单例标签（reports=1）之间不互相凑对，除非归一键完全相同；已登记
为别名的名字不再进入候选（规范标签本身仍可作为候选）。所有建议都只是只读结果，
真正落库要等 `apply_merge()` 被显式调用。
"""

from __future__ import annotations

import difflib
import unicodedata
from collections import Counter

from app.services import kb_store

# 三条相似规则的阈值（模块文档里已说明依据）。
CONTAIN_LEN_DIFF = 2
SEQ_RATIO_MIN = 0.82
BIGRAM_JACCARD_MIN = 0.6

_SINGLETON = 1


def _merge_key(value: str) -> str:
    """比较用的归一键：全角转半角、英文小写、去掉空白与标点。

    只用于「像不像」的判定，不写回 tags.name —— 标签展示保留 AI 生成的原始写法。
    """
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    return "".join(
        ch
        for ch in text
        if ch.isprintable()
        and not ch.isspace()
        and not unicodedata.category(ch).startswith("P")
    )


def _bigrams(value: str) -> set[str]:
    return {value[i : i + 2] for i in range(len(value) - 1)}


def _similarity(left: str, right: str) -> tuple[float, str] | None:
    """两个归一键的相似度；不相似返回 None，否则返回 (分数, 理由)。"""
    if not left or not right:
        return None
    if left == right:
        return 1.0, "规范化后相同"
    short, long = (left, right) if len(left) <= len(right) else (right, left)
    if len(long) - len(short) <= CONTAIN_LEN_DIFF and short in long:
        return 0.9, "包含关系"

    candidates: list[tuple[float, str]] = []
    short_bigrams, long_bigrams = _bigrams(short), _bigrams(long)
    if short_bigrams:
        most = max(len(short_bigrams), len(long_bigrams))
        # 上界先筛：Jaccard 不可能超过 小集合/大集合，省掉大量无意义的交集计算。
        if min(len(short_bigrams), len(long_bigrams)) / most >= BIGRAM_JACCARD_MIN:
            union = short_bigrams | long_bigrams
            jaccard = len(short_bigrams & long_bigrams) / len(union)
            if jaccard >= BIGRAM_JACCARD_MIN:
                candidates.append((round(jaccard, 3), "2-gram 重叠"))

    # SequenceMatcher 能匹配的字符不可能超过两串的字符多重集交集，先用它筛一遍；
    # 它的比值上界是 2*交集/(短+长)，长度差超过这个上界也直接跳过。
    if len(long) <= len(short) * 1.44:
        common = sum((Counter(short) & Counter(long)).values())
        if 2 * common / (len(short) + len(long)) >= SEQ_RATIO_MIN:
            ratio = difflib.SequenceMatcher(None, short, long, autojunk=False).ratio()
            if ratio >= SEQ_RATIO_MIN:
                candidates.append((round(ratio, 3), "字面相似"))

    if not candidates:
        return None
    return max(candidates, key=lambda item: item[0])


def _should_compare(left: dict, right: dict) -> bool:
    """单例标签之间不凑对，除非归一键完全相同（只是写法不同）。"""
    if left["reports"] > _SINGLETON or right["reports"] > _SINGLETON:
        return True
    return left["key"] == right["key"]


def suggest_merges(limit: int = 20) -> list[dict]:
    """把近重复标签聚成「规范标签 + 别名」的建议，只读、不改库。

    相似判定见模块文档：包含关系（长度差 ≤ 2）、SequenceMatcher ≥ 0.82、
    2-gram Jaccard ≥ 0.6，命中任一条即视为相似。分组按「canonical 中心」扫描：
    标签按 reports 从多到少排序，每个标签只与已有组的 canonical 直接比较，命中就
    并入最相似的一组，否则自己开一组 —— 每个别名都与组 canonical 直接相似，不会
    因 A~B、B~C 的链式关系把 A、C 并到一起。单例标签之间不凑对，除非归一后完全
    相同；已登记为别名的名字不参与。

    canonical 取组内 `tags.reports` 最多者，数量相同取名字更短的（扫描顺序保证）；
    组别名按 reports 倒序。结果按组内各标签 reports 之和降序，最多 `limit` 组。

    返回形如：
    `[{"canonical": "A股收盘", "aliases": [{"name": "收盘", "reports": 7}],
    "score": 0.9, "reason": "包含关系"}]`；score 是组内最强一对的相似度（3 位小数）。
    """
    limit = int(limit)
    if limit <= 0:
        return []

    conn = kb_store.connect()
    try:
        rows = conn.execute(
            "SELECT name, reports FROM tags WHERE reports > 0 ORDER BY reports DESC, name ASC"
        ).fetchall()
        alias_names = {row["alias"] for row in conn.execute("SELECT alias FROM tag_aliases")}
    finally:
        conn.close()

    entries: list[dict] = []
    for row in rows:
        name = row["name"]
        if name in alias_names:
            continue
        key = _merge_key(name)
        if not key:
            continue
        entries.append({"name": name, "reports": int(row["reports"] or 0), "key": key})
    if len(entries) < 2:
        return []

    entries.sort(key=lambda item: (-item["reports"], len(item["name"]), item["name"]))
    groups: list[dict] = []
    for entry in entries:
        chosen: dict | None = None
        chosen_match: tuple[float, str] | None = None
        chosen_rank: tuple[int, int, str] | None = None
        for group in groups:
            canonical = group["canonical"]
            if not _should_compare(entry, canonical):
                continue
            match = _similarity(entry["key"], canonical["key"])
            if match is None:
                continue
            # 同时像多个组时：先看相似度，再优先挂到 reports 更多（名字更短）的 canonical。
            rank = (-canonical["reports"], len(canonical["name"]), canonical["name"])
            if (
                chosen_match is None
                or match[0] > chosen_match[0]
                or (match[0] == chosen_match[0] and rank < chosen_rank)
            ):
                chosen, chosen_match, chosen_rank = group, match, rank
        if chosen is None:
            groups.append({"canonical": entry, "aliases": [], "score": 0.0, "reason": ""})
            continue
        chosen["aliases"].append(entry)
        if chosen_match[0] > chosen["score"]:
            chosen["score"], chosen["reason"] = chosen_match

    suggestions: list[dict] = []
    for group in groups:
        if not group["aliases"]:
            continue
        canonical = group["canonical"]
        aliases = sorted(group["aliases"], key=lambda item: (-item["reports"], item["name"]))
        suggestions.append(
            {
                "canonical": canonical["name"],
                "aliases": [
                    {"name": item["name"], "reports": item["reports"]} for item in aliases
                ],
                "score": round(group["score"], 3),
                "reason": group["reason"],
                "_total": canonical["reports"] + sum(item["reports"] for item in aliases),
            }
        )

    suggestions.sort(
        key=lambda group: (-group["_total"], -group["score"], group["canonical"])
    )
    return [
        {
            "canonical": group["canonical"],
            "aliases": group["aliases"],
            "score": group["score"],
            "reason": group["reason"],
        }
        for group in suggestions[:limit]
    ]


def _parse_aliases(aliases) -> tuple[list, str]:
    """把入参规整成列表；不可解析时返回 (纯量, 错误)。"""
    if isinstance(aliases, str):
        return [aliases], ""
    if aliases is None:
        return [], ""
    try:
        return list(aliases), ""
    except TypeError:
        return [], "aliases 必须是标签名列表"


def _alias_state(conn, alias: str, canonical_id: int):
    """查一个别名的现状：返回 (tags 行, tag_aliases 行, 另一个规范标签名)。"""
    alias_row = conn.execute("SELECT id FROM tags WHERE name = ?", (alias,)).fetchone()
    existing = conn.execute(
        "SELECT canonical_id FROM tag_aliases WHERE alias = ?", (alias,)
    ).fetchone()
    other = None
    if existing is not None and int(existing["canonical_id"]) != int(canonical_id):
        other = conn.execute(
            "SELECT name FROM tags WHERE id = ?", (existing["canonical_id"],)
        ).fetchone()
    return alias_row, existing, other


def _skip_reason(alias_row, existing, other) -> str:
    """不能合并时的原因（能合并返回空串）。"""
    if alias_row is None:
        if existing is None:
            return "标签不存在"
        if other is None:
            return "已合并到该规范标签"
        return f"已合并到「{other['name'] if other else '已失效的标签'}」"
    if existing is not None and other is not None:
        # 同一别名只能指向一个规范标签；不允许悄悄改挂到别的组。
        return f"已合并到「{other['name']}」"
    return ""


def _move_relations(conn, canonical_id: int, alias_id: int) -> int:
    """把别名下的报告关系挂到规范标签，再删旧行；返回真正新增的行数。"""
    # 不能用 conn.total_changes：report_tags 上的知识版本触发器也会让它变大。
    moved = conn.execute(
        "SELECT COUNT(*) AS n FROM report_tags alias"
        " WHERE alias.tag_id = ? AND NOT EXISTS ("
        "   SELECT 1 FROM report_tags canon"
        "   WHERE canon.report_id = alias.report_id AND canon.tag_id = ?"
        ")",
        (alias_id, canonical_id),
    ).fetchone()["n"]
    conn.execute(
        "INSERT OR IGNORE INTO report_tags (report_id, tag_id, source, created_at)"
        " SELECT report_id, ?, source, created_at FROM report_tags WHERE tag_id = ?",
        (canonical_id, alias_id),
    )
    conn.execute("DELETE FROM report_tags WHERE tag_id = ?", (alias_id,))
    return int(moved)


def _link_alias(conn, alias: str, canonical_id: int, now: str, existing) -> None:
    """登记 别名 → 规范标签，并把指向被合并标签的子别名一并改挂。"""
    if existing is None:
        conn.execute(
            "INSERT INTO tag_aliases (alias, canonical_id, created_at) VALUES (?, ?, ?)",
            (alias, canonical_id, now),
        )
    else:
        # 别名映射已在（tags 行还在的异常中间态）：只更新目标，保留登记时间。
        conn.execute(
            "UPDATE tag_aliases SET canonical_id = ? WHERE alias = ?", (canonical_id, alias)
        )


def apply_merge(canonical: str, aliases: list[str]) -> dict:
    """把一批别名标签合并到规范标签，整组操作在同一个事务里完成。

    步骤：确保 canonical 存在（不存在就建）→ 把每个别名在 report_tags 里的行
    `INSERT OR IGNORE` 挂到 canonical 后删旧行（同一篇报告同时带两名时靠主键
    ignore 掉重复）→ 写 `tag_aliases`（别名自己也是规范标签时，其子别名一并改挂，
    不留悬空 canonical_id）→ 删别名的 tags 行 → `_refresh_tag_counts` → commit。

    幂等：同一组重复调用不报错，`merged`/`moved` 归零、重复项进 `skipped`，计数
    不会重复累加。报告表的 `tags` JSON 不在本函数里改写：重新做 AI 抽取仍可能把
    自由标签写回 tags 表，但别名映射会保留，建议里不会再重复出现。

    非法输入（canonical 为空、别名与 canonical 相同、别名不存在、canonical 本身
    已是别人的别名）只写进 `skipped` 或返回 `ok: False` + `error`，不抛裸异常。

    返回 `{"ok": bool, "canonical": str, "merged": int, "moved": int,
    "skipped": [{"alias": str, "reason": str}]}`；`merged` 是本次真正合并的标签数，
    `moved` 是真正改挂的报告关系行数；`ok: False` 时另带 `error`。
    """
    canonical_name = kb_store.normalize_tag(canonical)
    result: dict = {"ok": True, "canonical": canonical_name, "merged": 0, "moved": 0, "skipped": []}
    if not canonical_name:
        return {**result, "ok": False, "error": "canonical 不能为空"}

    values, error = _parse_aliases(aliases)
    if error:
        return {**result, "ok": False, "error": error}

    conn = kb_store.connect()
    try:
        mapped = conn.execute(
            "SELECT canonical_id FROM tag_aliases WHERE alias = ?", (canonical_name,)
        ).fetchone()
        if mapped is not None:
            # 一个标签不能同时是别名和规范名，否则 tag_aliases 会自相矛盾。
            return {**result, "ok": False, "error": "canonical 已登记为其他标签的别名（先 remove_alias）"}

        now = kb_store._now()
        conn.execute(
            "INSERT OR IGNORE INTO tags (name, created_at, updated_at) VALUES (?, ?, ?)",
            (canonical_name, now, now),
        )
        canonical_id = conn.execute(
            "SELECT id FROM tags WHERE name = ?", (canonical_name,)
        ).fetchone()["id"]

        seen: set[str] = set()
        for raw in values:
            alias = kb_store.normalize_tag(raw)
            if not alias:
                result["skipped"].append({"alias": str(raw), "reason": "标签为空"})
                continue
            if alias in seen:
                continue
            seen.add(alias)
            if alias == canonical_name:
                result["skipped"].append({"alias": alias, "reason": "与规范标签相同"})
                continue

            alias_row, existing, other = _alias_state(conn, alias, canonical_id)
            reason = _skip_reason(alias_row, existing, other)
            if reason:
                result["skipped"].append({"alias": alias, "reason": reason})
                continue

            result["moved"] += _move_relations(conn, canonical_id, alias_row["id"])
            _link_alias(conn, alias, canonical_id, now, existing)
            conn.execute(
                "UPDATE tag_aliases SET canonical_id = ? WHERE canonical_id = ?",
                (canonical_id, alias_row["id"]),
            )
            conn.execute("DELETE FROM tags WHERE id = ?", (alias_row["id"],))
            result["merged"] += 1

        kb_store._refresh_tag_counts(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return result


def list_aliases(limit: int = 200) -> list[dict]:
    """别名清单（最近登记的在前）：`[{"alias", "canonical", "created_at"}]`。"""
    limit = max(0, int(limit))
    conn = kb_store.connect()
    try:
        rows = conn.execute(
            "SELECT a.alias AS alias, COALESCE(t.name, '') AS canonical,"
            " a.created_at AS created_at"
            " FROM tag_aliases a LEFT JOIN tags t ON t.id = a.canonical_id"
            " ORDER BY a.created_at DESC, a.alias ASC LIMIT ?",
            (limit,),
        ).fetchall()
    finally:
        conn.close()
    return [
        {
            "alias": row["alias"],
            "canonical": row["canonical"],
            "created_at": row["created_at"],
        }
        for row in rows
    ]


def remove_alias(alias: str) -> bool:
    """撤销一条别名映射，返回是否真的删掉了。

    只删映射，不回滚已经迁移到规范标签的 report_tags；之后再调用
    `apply_merge()` 可以把同一别名重新登记回来。
    """
    name = kb_store.normalize_tag(alias)
    if not name:
        return False
    conn = kb_store.connect()
    try:
        cursor = conn.execute("DELETE FROM tag_aliases WHERE alias = ?", (name,))
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()
