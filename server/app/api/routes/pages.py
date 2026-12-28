"""知识库页面与健康检查：`/`、`/kb/`、`/healthz`、`/kb/healthz`。"""

from __future__ import annotations

import time

import html as html_lib
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from app import config
from app.config import APP_VERSION, ASSET_VERSION, TEMPLATES_DIR
from app.services import kb_ai, kb_blob, kb_embed, kb_store

_EXT_BY_MIME = {
    "text/html": ".html", "application/xhtml+xml": ".html", "text/markdown": ".md",
    "text/plain": ".txt", "application/pdf": ".pdf", "application/json": ".json",
    "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp",
    "image/svg+xml": ".svg", "video/mp4": ".mp4", "audio/mpeg": ".mp3", "audio/mp4": ".m4a",
}


def _ext_for(mime: str, path: str) -> str:
    """下载用的扩展名：优先按 mime，退回落原始路径的后缀。"""
    if mime in _EXT_BY_MIME:
        return _EXT_BY_MIME[mime]
    suffix = ("." + path.rsplit(".", 1)[-1].lower()) if "." in (path or "") else ""
    return suffix if len(suffix) <= 6 and suffix.replace(".", "").isalnum() else ".bin"


def _read_text(sha: str, limit: int = 2_000_000) -> str:
    """把 blob 当文本读出来（markdown / 纯文本查看用）。"""
    if not sha:
        return ""
    try:
        data = kb_blob.get(sha)
    except Exception:
        return ""
    if not data:
        return ""
    return data[:limit].decode("utf-8", "replace")


# 原生渲染原文：把 <body> 与 <style> 搬进 shadow root。
# 不用 iframe —— 内容在真实 DOM 里（可选中、可搜索、可读屏），样式又被影子边界隔离。
_SHADOW_READER_JS = """<script>
(function () {
  var host = document.getElementById('doc-host');
  if (!host || !host.attachShadow) return;
  var src = host.getAttribute('data-src');

  // 影子树里没有 :root / html，报告写在这些选择器上的 CSS 变量会全部丢失
  // （结果就是整页纯白、卡片没边界、SVG 图表全空）。把选择器搬到 :host 上。
  function scopedCss(text) {
    return String(text || '')
      .replace(/:root(?![\w-])/g, ':host')
      .replace(/(^|[},])\s*html\s*(?=[,{])/g, '$1:host')
      .replace(/\[data-theme="dark"\]/g, ':host([data-theme="dark"])')
      // 生成器历史遗留：var(up) / var(dn) 少写了两个减号，等于无效声明
      .replace(/var\(\s*(?!--)/g, 'var(--');
  }

  function injectStyle(css) {
    var node = document.createElement('style');
    node.textContent = scopedCss(css);
    host.shadowRoot.appendChild(node);
  }

  host.setAttribute('data-state', 'loading');
  fetch(src, { credentials: 'same-origin' }).then(function (r) {
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.text();
  }).then(function (html) {
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var root = host.attachShadow({ mode: 'open' });

    var pending = [];
    doc.head.querySelectorAll('style').forEach(function (node) { injectStyle(node.textContent); });
    doc.head.querySelectorAll('link[rel="stylesheet"]').forEach(function (link) {
      // 外链样式也要先取回来再作用域化，否则 <link> 里的 :root 一样失效
      pending.push(fetch(link.getAttribute('href'), { credentials: 'same-origin' })
        .then(function (r) { return r.ok ? r.text() : ''; })
        .then(injectStyle)
        .catch(function () {}));
    });

    var body = document.createElement('body');
    body.innerHTML = doc.body.innerHTML;
    // 历史报告把颜色写在行内 style 里（var(up) 少两个减号，等于无效声明），
    // 这些不走样式表，得逐个属性修一遍，否则图表只剩网格线。
    body.querySelectorAll('[style]').forEach(function (el) {
      var st = el.getAttribute('style');
      if (st && st.indexOf('var(') >= 0) el.setAttribute('style', st.replace(/var\(\s*(?!--)/g, 'var(--'));
    });
    root.appendChild(body);
    // 全站文字规范：原文里的链接也不加下划线（样式表可能带 hover 下划线）。
    body.querySelectorAll('a').forEach(function (a) {
      a.style.setProperty('text-decoration', 'none', 'important');
    });

    Promise.all(pending).then(function () {
      host.setAttribute('data-state', 'ready');
    });
  }).catch(function () {
    host.setAttribute('data-state', 'error');
    host.innerHTML = '<p class="doc-empty">原文加载失败，请用下方「下载原文」。</p>';
  });
})();
</script>"""

router = APIRouter()
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

_STARTED_AT = time.time()


@router.get("/")
def kb_page(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"app_title": "知识库", "app_version": APP_VERSION, "asset_version": ASSET_VERSION},
        # 页面本身不缓存：静态资源用 ?v=<指纹> 走长缓存，页面取到的一定是新 HTML。
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/healthz")
def healthz():
    """轻量健康检查：进程活着 + 索引可读 + AI/向量能力状态（不触发模型加载）。"""
    try:
        stats = kb_store.overview()
        ok = True
        error = ""
    except Exception as exc:  # 索引损坏/被锁时给出可诊断信息，而不是 500 堆栈
        stats = {"total": 0, "unread": 0, "starred": 0, "public": 0}
        ok = False
        error = f"{type(exc).__name__}: {exc}"[:200]
    body = {
        "ok": ok,
        "version": APP_VERSION,
        "uptime_seconds": int(time.time() - _STARTED_AT),
        "reports": stats,
        "ai": {"configured": kb_ai.is_configured()},
        "embed": {
            "enabled": config.EMBED_ENABLED,
            "available": kb_embed.status().get("available", False),
        },
    }
    if error:
        body["error"] = error
    return JSONResponse(body, status_code=200 if ok else 503)


def _kb_api_base(request: Request) -> str:
    """页面可能挂在 `/` 或 `/kb` 前缀下，按实际路径推 API 前缀。"""
    path = request.url.path or "/"
    return "/kb/api" if path.startswith("/kb/") else "/api"


def _fmt_size(n: int) -> str:
    value = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


@router.get("/doc/{uid}", response_class=HTMLResponse)
def kb_document_page(uid: str, request: Request):
    """DB 型文档的只读查看页（iframe 里「打开」落到这里）。"""
    from app.services import kb_blob

    item = kb_store.get_document((uid or "").strip())
    api = _kb_api_base(request)
    static_base = api.replace("/api", "") or ""
    if item is None:
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><title>文档不存在</title>"
            "<div style='font:15px -apple-system,system-ui;padding:48px;color:#666'>文档不存在或已删除。</div>",
            status_code=404,
        )

    mime = item.get("mime") or ""
    blob = item.get("blob_sha") or ""
    body = item.get("body") or ""
    title = item.get("title") or "未命名文档"
    meta_bits = []
    for label, value in (
        ("分类", item.get("category")),
        ("系列", item.get("series")),
        ("日期", item.get("published_at") or item.get("date")),
        ("来源", item.get("source")),
        ("类型", mime),
        ("大小", _fmt_size(int(item.get("size") or 0))),
    ):
        if value:
            meta_bits.append(f"<span class='chip'>{html_lib.escape(label)} · {html_lib.escape(str(value))}</span>")

    body_class = "doc-narrow" if mime in ("text/markdown", "text/x-markdown", "text/plain") else "doc-wide"
    blob_url = f"{api}/kb/blob/{blob}" if blob else ""
    # 下载文件名用报告标题（旧版用 blob 的原始名，全是 paste.html 之类）
    ext = _ext_for(mime, item.get("path") or "")
    download_name = f"{title}{ext}"
    download_href = f"{blob_url}?download=1&name={quote(download_name)}" if blob_url else ""

    if blob_url and mime == "text/html":
        # 原生渲染：把原文放进 shadow root（DOM 里是真的节点，能选中/搜索/读屏），
        # 不用 iframe，也不再触发脚本拦截。样式靠 shadow 隔离，不污染查看器自身。
        viewer = (
            f"<div class='doc-host' id='doc-host' data-src='{html_lib.escape(blob_url)}?inline=1'>"
            f"<noscript><a href='{download_href}'>下载原文</a></noscript></div>"
            + _SHADOW_READER_JS
        )
    elif blob_url and mime in ("text/markdown", "text/x-markdown"):
        text = _read_text(blob) or body or ""
        from app.api.routes.graph import render_markdown  # 复用 Wiki/图谱的 markdown 渲染

        rendered = render_markdown(text, static_base) if text.strip() else "<p class='doc-empty'>原文为空。</p>"
        viewer = f"<article class='doc-md'>{rendered}</article>"
    elif blob_url and mime == "text/plain":
        text = _read_text(blob) or body or ""
        viewer = f"<pre class='text'>{html_lib.escape(text) or '（原文为空）'}</pre>"
    elif blob_url and mime.startswith("image/"):
        viewer = f"<img class='media' src='{blob_url}' alt='{html_lib.escape(title)}'>"
    elif blob_url and mime.startswith("video/"):
        viewer = f"<video class='media' controls preload='metadata' src='{blob_url}'></video>"
    elif blob_url and mime.startswith("audio/"):
        viewer = f"<audio controls src='{blob_url}'></audio>"
    elif blob_url and mime == "application/pdf":
        viewer = f"<embed class='pdf' type='application/pdf' src='{blob_url}'>"
    else:
        viewer = "<p class='doc-empty'>这类文件没有可内嵌的预览，用下面的「下载原文」打开。</p>"

    download = f"<a class='btn' href='{download_href}'>下载原文</a>" if blob_url else ""
    page = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" type="image/svg+xml" href="{static_base}/static/icon-book.svg">
<link rel="stylesheet" href="{static_base}/static/tokens.css">
<script>(function(){{try{{var s=localStorage.getItem('bl_theme');var d=window.matchMedia('(prefers-color-scheme: dark)').matches;document.documentElement.setAttribute('data-theme',s||(d?'dark':'light'));}}catch(e){{}}}})();</script>
<title>{html_lib.escape(title)}</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0 auto;padding:28px clamp(20px,4vw,48px) 64px;max-width:1040px;
  font:15px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  color:var(--dsw-alias-label-primary);background:var(--dsw-alias-bg-base)}}
h1{{font-size:22px;font-weight:600;line-height:1.35;margin:0 0 10px;max-width:860px;letter-spacing:-.01em}}
.meta{{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 20px}}
.chip{{font-size:12px;color:var(--dsw-alias-label-secondary);background:var(--dsw-alias-bg-subtle);
  border:1px solid var(--dsw-alias-border-l1);border-radius:999px;padding:2px 10px}}
.text{{white-space:pre-wrap;word-break:break-word;max-width:880px;font:14px/1.75 inherit;margin:0;
  color:var(--dsw-alias-label-primary)}}
.media{{max-width:100%;border-radius:var(--dsw-radius-md);display:block}}
.pdf{{width:100%;height:78vh;border:1px solid var(--dsw-alias-border-l2);border-radius:var(--dsw-radius-md)}}
.doc-host{{position:relative;border:1px solid var(--dsw-alias-border-l1);
  border-radius:var(--dsw-radius-md);overflow:hidden;background:var(--dsw-alias-bg-layer-1)}}
.doc-host[data-state="loading"]{{min-height:320px}}
.doc-host[data-state="loading"]::before{{content:'正在加载原文…';position:absolute;inset:0;
  display:grid;place-items:center;color:var(--dsw-alias-label-tertiary);font-size:13px}}
body.doc-narrow{{max-width:880px}}
.doc-md{{max-width:none}}
.doc-md h1{{font-size:24px;font-weight:600;line-height:1.35;margin:6px 0 14px}}
.doc-md h2{{font-size:19px;font-weight:600;margin:26px 0 10px}}
.doc-md h3{{font-size:16px;font-weight:600;margin:20px 0 8px}}
.doc-md p{{margin:0 0 12px;line-height:1.8}}
.doc-md ul,.doc-md ol{{margin:0 0 14px;padding-left:22px}}
.doc-md li{{margin:4px 0}}
.doc-md blockquote{{margin:14px 0;padding:10px 14px;border-left:3px solid var(--dsw-alias-state-business-primary);
  background:var(--dsw-alias-bg-subtle);border-radius:var(--dsw-radius-xs);color:var(--dsw-alias-label-secondary)}}
.doc-md code{{padding:1px 5px;border-radius:var(--dsw-radius-xs);background:var(--dsw-alias-bg-subtle);font-size:13px}}
.doc-md a{{color:var(--dsw-alias-state-business-primary);text-decoration:none}}
.doc-md a:hover{{color:var(--dsw-alias-label-primary)}}
.doc-empty{{padding:36px 0;color:var(--dsw-alias-label-tertiary);font-size:13px}}
.btn{{display:inline-block;margin-top:24px;font-size:13px;text-decoration:none;color:inherit;
  border:1px solid var(--dsw-alias-border-l2);border-radius:var(--dsw-radius-sm);padding:6px 14px;
  transition:background var(--dsw-duration) var(--dsw-ease)}}
.btn:hover{{background:var(--dsw-alias-interactive-bg-hover);
  border-color:var(--dsw-alias-state-business-primary);color:var(--dsw-alias-state-business-primary)}}
</style><link rel="stylesheet" href="{static_base}/static/veknow-page.css?v={ASSET_VERSION}"></head>
<body class="{body_class}">
<h1>{html_lib.escape(title)}</h1>
<div class="meta">{''.join(meta_bits)}</div>
{viewer}
{download}
</body></html>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-cache"})
