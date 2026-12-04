"""中文检索词切分与命中打分——「证据定位」和「引用锚点」共用同一套口径。

两个调用方原本各自实现（或互相 import 私有函数）：
`kb_evidence`（只看证据）与 `kb_wiki.anchors`（把 `[n]` 锚到来源块）。
两边口径一旦不一致，就会出现「证据页说命中、锚点说没命中」的怪现象，
所以统一放到这里，只留一份实现。
"""

from __future__ import annotations

import re

_RUN = re.compile(r"[\u4e00-\u9fa5]{2,}|[A-Za-z]{3,}")
_STOP = {"什么", "怎么", "哪些", "为什么", "多少", "一下", "最近", "这周", "本周", "情况", "如何"}
MAX_TERMS = 24


def terms(text: str, limit: int = MAX_TERMS) -> list[str]:
    """把一段文本拆成检索词。

    中文按连续片段切 2-gram 与 3-gram（「半导体资金流出」→ 半导/导体/资金/金流/流出），
    比整串做子串匹配更抗措辞差异；英文按整词小写。
    """
    seen, out = set(), []

    def add(token: str) -> None:
        token = token.strip()
        if len(token) < 2 or token in _STOP or token in seen:
            return
        seen.add(token)
        out.append(token)

    for run in _RUN.findall(text or ""):
        if run.isascii():
            add(run.lower())
            continue
        for size in (2, 3):
            for index in range(0, len(run) - size + 1):
                add(run[index:index + size])
        if len(run) <= 6:
            add(run)
    return out[:max(1, limit)]


def score(text: str, tokens: list[str]) -> float:
    """命中密度：命中次数 / 长度惩罚。长文本不会因为长而占便宜。"""
    lowered = (text or "").lower()
    if not lowered:
        return 0.0
    hits = sum(lowered.count(token.lower()) for token in tokens)
    return hits / (1 + len(lowered) / 600)
