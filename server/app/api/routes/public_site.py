"""公开报告站点：`/kb-public/...` 下的匿名只读访问。

这个前缀**不经过 DSH 鉴权**：它的入口是 Caddy 在 hermes 域名上的一条独立反代
（`/kb-public/* → 127.0.0.1:8816`），只由本模块提供内容，因此用户可以把单篇
报告公开出去，让没有 DSH 账号的人直接打开链接。

这里只做三件事：
- `/kb-public/`：公开报告目录页（只有已公开的条目）；
- `/kb-public/reports/<rel>`：命中 `kb_public.is_public()` 的报告页，内链改写
  到 `/kb-public/...` 前缀，缓存 `no-cache`；
- `/kb-public/reports/<rel>`（非 HTML）：命中 `kb_public.allowed_asset()` 的
  公开报告附件才返回，其它一律 404。

其余路径（含 `/api/*`）不会在这个路由器里注册，所以不会被匿名访问到。
"""

from __future__ import annotations

import html
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response

from app.services import kb_blob, kb_public, kb_store, report_html

router = APIRouter()

_CSS = """
:root{color-scheme:light;
  --bg:#ffffff;--fg:#171717;--fg2:#404040;--fg3:#666666;--line:rgba(0,0,0,.08);--line2:rgba(0,0,0,.14);
  --card:#ffffff;--brand:#0070f7;--subtle:#fafafa;--r-sm:6px;--r-md:8px;--r-lg:10px;
}
[data-theme="dark"]{color-scheme:dark;
  --bg:#0b0b0c;--fg:#f2f2f2;--fg2:#c4c4c9;--fg3:#9a9aa1;--line:rgba(255,255,255,.1);--line2:rgba(255,255,255,.18);
  --card:#111113;--brand:#3291ff;--subtle:#151517;}
/* 公开页拿不到插件的静态资源，token 值内联一份；主题跟随访问者的插件设置 */

*{box-sizing:border-box}
/* dsh-kb 文字规范：链接任何状态都不加下划线（docs/DESIGN.md） */
a, a:link, a:visited, a:hover, a:focus, a:active{text-decoration:none!important}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.65 'Geist','Inter','Noto Sans CJK SC','PingFang SC','Microsoft YaHei',system-ui,sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:760px;margin:0 auto;padding:40px 20px 64px}
h1{font-size:24px;font-weight:600;letter-spacing:-.035em;margin:0 0 6px}
.sub{color:var(--fg3);font-size:13px;margin:0 0 28px}
.card{display:block;background:var(--card);border:1px solid var(--line);border-radius:var(--r-md);padding:16px 18px;margin:0 0 12px;text-decoration:none;color:inherit;transition:background .15s cubic-bezier(.23,1,.32,1)}
.card:hover{border-color:var(--line2);background:var(--subtle);color:inherit}
.meta{font-size:11px;color:var(--fg3);margin-bottom:4px;font-variant-numeric:tabular-nums}
.title{font-size:15px;font-weight:600;margin:0;color:inherit;letter-spacing:-.01em}
.summary{font-size:13px;color:var(--fg2);margin:6px 0 0;line-height:1.65}
.empty{color:var(--fg3);border:1px dashed var(--line2);border-radius:var(--r-md);padding:24px;text-align:center;background:var(--subtle)}
.head{display:flex;flex-wrap:wrap;align-items:baseline;gap:10px;margin-bottom:18px}
.head h1{margin:0;flex:1 1 auto}
.brand{font-size:9px;color:var(--fg3);letter-spacing:.1em;text-transform:uppercase;font-family:'Geist Mono',ui-monospace,Menlo,monospace}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 18px}
.chip{display:inline-block;padding:4px 10px;border:1px solid var(--line2);border-radius:999px;color:var(--fg2);text-decoration:none;font-size:12px;background:var(--card)}
.chip.on{border-color:var(--brand);color:var(--brand);background:color-mix(in srgb,var(--brand) 10%,transparent)}
.meta .read{color:var(--fg3)}
footer{margin-top:32px;padding-top:16px;border-top:1px solid var(--line);color:var(--fg3);font-size:11px}
footer a{color:inherit}
a:hover{color:var(--brand)}
"""


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<meta name=\"robots\" content=\"noindex, nofollow\">"
        "<script>(function(){try{var s=localStorage.getItem('bl_theme');"
        "var d=window.matchMedia('(prefers-color-scheme: dark)').matches;"
        "document.documentElement.setAttribute('data-theme',s||(d?'dark':'light'));}catch(e){}})();</script>"
        f"<title>{html.escape(title)}</title><style>{_CSS}</style></head>"
        f"<body><div class=\"wrap\">{body}"
        "<footer>此页由 dsh-kb 知识库插件生成，仅列出作者主动公开的报告。</footer>"
        "</div></body></html>"
    )


def _esc(value: object) -> str:
    return html.escape(str(value or ""))


@router.api_route("/kb-public", methods=["GET", "HEAD"])
def public_root():
    return Response(status_code=307, headers={"Location": f"{kb_public.PUBLIC_PREFIX}/"})


@router.api_route("/kb-public/", methods=["GET", "HEAD"])
def public_index(request: Request):
    if request.method == "HEAD":
        return Response(
            status_code=200,
            media_type="text/html; charset=utf-8",
            headers=dict(report_html.REPORT_SECURITY_HEADERS),
        )
    items = kb_public.public_reports()
    if not items:
        body = (
            "<h1>公开知识库</h1>"
            "<p class=\"sub\">作者还没有公开任何报告。</p>"
            "<div class=\"empty\">在 DSH 的「知识库」面板里打开一篇报告，点「公开」后即可生成外链。</div>"
        )
        return HTMLResponse(
            _page("公开知识库", body),
            headers={"Cache-Control": "no-cache", **report_html.REPORT_SECURITY_HEADERS},
        )
    # P2-1：分类筛选（?cat=）与阅读时长，让公开页像一个能逛的目录而不是一列链接。
    cat = (request.query_params.get("cat") or "").strip()
    categories = sorted({str(item.get("category") or "其他") for item in items})
    filtered = [item for item in items if not cat or str(item.get("category") or "其他") == cat]
    chips = [f'<a class="chip{"" if cat else " on"}" href="{kb_public.PUBLIC_PREFIX}/">全部 {len(items)}</a>']
    for name in categories:
        count = sum(1 for item in items if str(item.get("category") or "其他") == name)
        active = " on" if cat == name else ""
        chips.append(
            f'<a class="chip{active}" href="{kb_public.PUBLIC_PREFIX}/?cat={quote(name)}">{_esc(name)} {count}</a>'
        )
    latest = (items[0].get("date") or "") if items else ""
    cards = []
    for item in filtered:
        rel = quote(item["path"])
        summary = item.get("summary_ai") or item.get("summary") or ""
        size_kb = max(1, int(item.get("size") or 0) // 1024)
        minutes = max(1, round(size_kb / 12))  # 中文阅读约 12KB/分钟（含 HTML 标记）
        cards.append(
            f'<a class="card" href="{kb_public.PUBLIC_REPORTS_PREFIX}/{rel}">'
            f'<div class="meta">{_esc(item.get("date"))} · {_esc(item.get("category"))}'
            f'<span class="read"> · 约 {minutes} 分钟</span></div>'
            f'<p class="title">{_esc(item.get("title"))}</p>'
            f'<p class="summary">{_esc(summary[:140])}{"…" if len(summary) > 140 else ""}</p>'
            "</a>"
        )
    if not cards:
        cards.append('<div class="empty">这个分类下还没有公开报告。</div>')
    head = (
        '<div class="head"><span class="brand">公开知识库</span>'
        f'<h1>{_esc(cat or "全部公开报告")}</h1></div>'
        f'<p class="sub">共 {len(filtered)} 篇 · 最近更新 {_esc(latest)} · 只读外链，无需账号</p>'
        f'<div class="chips">{"".join(chips)}</div>'
    )
    footer = (
        '<footer>此页由 <strong>dsh-kb</strong> 知识库插件生成，仅列出作者主动公开的报告；'
        f'最近同步 {_esc(latest)}。</footer>'
    )
    page = _page(cat or "公开知识库", head + "".join(cards))
    page = page.replace(
        "<footer>此页由 dsh-kb 知识库插件生成，仅列出作者主动公开的报告。</footer>", footer
    )
    return HTMLResponse(
        page,
        headers={"Cache-Control": "no-cache", **report_html.REPORT_SECURITY_HEADERS},
    )


def _serve(rel: str, head: bool):
    if rel in ("", "/"):
        raise HTTPException(status_code=404, detail="报告不存在")
    path = report_html.safe_path(rel)
    if path is not None and path.is_dir():
        index = path / "index.html"
        if index.is_file():
            path = index
            rel = rel.rstrip("/") + "/index.html"
    on_disk = path is not None and path.is_file()
    is_html = rel.lower().endswith((".html", ".htm"))

    if is_html and not on_disk:
        # v1.0：公开报告已迁进索引库（HTML 在私有 blob 里），按 path 回落。
        return _serve_from_blob(rel, head)

    if is_html:
        if not kb_public.is_public(rel):
            raise HTTPException(status_code=404, detail="报告不存在")
        if head:
            return Response(
                status_code=200,
                media_type="text/html; charset=utf-8",
                headers=dict(report_html.REPORT_SECURITY_HEADERS),
            )
        text = path.read_text(encoding="utf-8", errors="replace")
        return HTMLResponse(
            report_html.rewrite_html(text, prefix=kb_public.PUBLIC_PREFIX),
            headers={
                "Cache-Control": "no-cache",
                "X-Robots-Tag": "noindex, nofollow",
                **report_html.REPORT_SECURITY_HEADERS,
            },
        )

    if not kb_public.allowed_asset(rel):
        raise HTTPException(status_code=404, detail="资源不存在")
    if not on_disk:
        # v1.0：附件在内容寻址存储里，按路径查表后解密输出。
        row = kb_store.get_asset(rel)
        if row is None:
            raise HTTPException(status_code=404, detail="资源不存在")
        try:
            data = kb_blob.get(row["sha"])
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=404, detail="资源不可用") from None
        return Response(
            data,
            media_type=row.get("mime") or "application/octet-stream",
            headers={
                "Cache-Control": "public, max-age=300",
                "X-Robots-Tag": "noindex",
                "X-Content-Type-Options": "nosniff",
            },
        )
    return FileResponse(
        path,
        headers={
            "Cache-Control": "public, max-age=300",
            "X-Robots-Tag": "noindex",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _serve_from_blob(rel: str, head: bool):
    """库里文档的公开访问：正文在私有 blob，按原路径匿名输出。"""
    if not rel.lower().endswith((".html", ".htm")) or not kb_public.is_public(rel):
        raise HTTPException(status_code=404, detail="报告不存在")
    doc = kb_store.get_report(rel)
    sha = (doc or {}).get("blob_sha") or ""
    if doc is None or not sha:
        raise HTTPException(status_code=404, detail="报告不存在")
    if head:
        return Response(
            status_code=200,
            media_type="text/html; charset=utf-8",
            headers=dict(report_html.REPORT_SECURITY_HEADERS),
        )
    try:
        data = kb_blob.get(sha)
    except Exception:  # noqa: BLE001 - blob 丢失按 404 处理
        raise HTTPException(status_code=404, detail="报告内容不可用") from None
    text = data.decode("utf-8", errors="replace")
    return HTMLResponse(
        report_html.rewrite_html(text, prefix=kb_public.PUBLIC_PREFIX),
        headers={
            "Cache-Control": "no-cache",
            "X-Robots-Tag": "noindex, nofollow",
            **report_html.REPORT_SECURITY_HEADERS,
        },
    )


@router.api_route("/kb-public/reports", methods=["GET", "HEAD"])
def public_reports_root(request: Request):
    return _serve("index.html", head=request.method == "HEAD")


@router.api_route("/kb-public/reports/{path:path}", methods=["GET", "HEAD"])
def public_report_file(path: str, request: Request):
    return _serve(path, head=request.method == "HEAD")
