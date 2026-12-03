"""JSON 输出健壮性：截断抢救、预算递增、不重复烧同样的预算。

对应线上故障（2026-12-03）：推理型模型（deepseek-v4.1-flash）在小预算下只产出
reasoning、正文为空，finish=max-tokens；旧实现用同一份 payload 重试 3 次，
每次都撞同一堵墙，前端表现为 wiki 生成持续失败。
"""

from __future__ import annotations

import json

import pytest

from app.services import kb_ai


class _Resp:
    def __init__(self, payload: dict, status: int = 200):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload, ensure_ascii=False)

    def json(self) -> dict:
        return self._payload


class _Client:
    def __init__(self, responses: list[_Resp], calls: list[dict]):
        self._responses = responses
        self._calls = calls

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, json=None, headers=None):
        self._calls.append(dict(json or {}))
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]


def _install(monkeypatch, responses):
    calls: list[dict] = []
    monkeypatch.setattr(kb_ai, "is_configured", lambda: True)
    monkeypatch.setattr(kb_ai, "selected", lambda: None)
    monkeypatch.setattr(kb_ai.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        kb_ai.httpx, "Client", lambda **_kw: _Client(responses, calls)
    )
    return calls


def _ok(text: str) -> _Resp:
    return _Resp({"ok": True, "text": text})


def _truncated() -> _Resp:
    return _Resp(
        {
            "ok": False,
            "error": (
                "模型返回空内容（chunks: block-start,reasoning-delta,block-end,usage,finish; "
                '结尾: {"type":"finish","reason":{"kind":"max-tokens"}）'
            ),
        }
    )


def test_salvage_truncated_json_closes_brackets():
    raw = '{"title": "元件", "sections": [{"heading": "驱动因素", "sources": [1, 2]}'
    parsed = kb_ai._parse_json_object(raw)
    assert parsed["title"] == "元件"
    assert parsed["sections"][0]["heading"] == "驱动因素"


def test_salvage_truncated_json_keeps_complete_members():
    raw = '{"title": "元件", "overview": "总览", "takeaways": ["甲", "乙'
    parsed = kb_ai._parse_json_object(raw)
    assert parsed["title"] == "元件"
    assert parsed["overview"] == "总览"


def test_truncation_error_raises_budget_to_ceiling(monkeypatch):
    calls = _install(monkeypatch, [_truncated(), _ok('{"title": "ok"}')])

    assert kb_ai.chat_json("sys", "user", max_tokens=1200) == {"title": "ok"}
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 1200
    # 第二次直接顶到宿主桥上限，而不是重复 1200。
    assert calls[1]["max_tokens"] == kb_ai._BRIDGE_TOKEN_CEILING
    assert all(call["reasoning_effort"] == "low" for call in calls)


def test_invalid_json_retry_doubles_budget_and_tightens_prompt(monkeypatch):
    calls = _install(monkeypatch, [_ok("这不是 JSON"), _ok('{"title": "ok"}')])

    assert kb_ai.chat_json("原始 system", "user", max_tokens=2000) == {"title": "ok"}
    assert calls[0]["max_tokens"] == 2000
    assert calls[1]["max_tokens"] == 4000
    assert "无法解析为 JSON" in calls[1]["system"]
    assert calls[1]["temperature"] == 0.0


def test_budget_never_exceeds_bridge_ceiling(monkeypatch):
    calls = _install(
        monkeypatch,
        [_ok("坏输出"), _ok("坏输出"), _ok("坏输出")],
    )

    with pytest.raises(kb_ai.KBAIError):
        kb_ai.chat_json("sys", "user", max_tokens=6000)

    assert [call["max_tokens"] for call in calls] == [6000, 8000, 8000]


def test_model_unavailable_is_not_retried(monkeypatch):
    calls = _install(
        monkeypatch,
        [_Resp({"ok": False, "code": "MODEL_UNAVAILABLE", "error": "模型不可用"})],
    )

    with pytest.raises(kb_ai.KBAIUnavailable):
        kb_ai.chat_json("sys", "user")
    assert len(calls) == 1
