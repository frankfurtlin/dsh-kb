"""独立子页共用的 veKnow 风格外壳：侧栏 + 顶栏 + 页头。

图谱、LLM Wiki 与节点详情页以前各自只有一条 `<div class="nav">`。现在统一套一层
与主面板/体验复刻站一致的 app 外壳，页面自己只负责正文。只做 HTML 编排，不取数、
不写库，也不改变任何接口和数据结构。
"""

from __future__ import annotations

import html

from app.config import APP_VERSION, ASSET_VERSION

# 首屏前定主题（localStorage 优先，媒体查询兜底）
_THEME_BOOT_JS = """<script>
(function () {
  try {
    var saved = localStorage.getItem('bl_theme');
    var dark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    document.documentElement.setAttribute('data-theme', saved || (dark ? 'dark' : 'light'));
  } catch (error) {}
})();
</script>"""

# 主界面内嵌视图：只隐藏子页自己的导航外壳，并让子页内链接继续带 embed=1。
# 直接打开独立页时不会加 vk-embedded，仍显示完整外壳。
_EMBED_BOOT_JS = """<script>
(function () {
  try {
    var embedded = /(?:^|[?&])embed=1(?:&|$)/.test(location.search) || window.name === 'kb-explore';
    if (!embedded) return;
    document.documentElement.classList.add('vk-embedded');
    document.addEventListener('click', function (event) {
      try {
        var link = event.target && event.target.closest ? event.target.closest('a[href]') : null;
        if (!link || event.defaultPrevented || event.button || event.metaKey ||
            event.ctrlKey || event.shiftKey || event.altKey) return;
        if (link.target && link.target !== '_self') return;
        var raw = link.getAttribute('href');
        if (!raw || raw.charAt(0) === '#' || /^(mailto:|tel:|javascript:)/.test(raw)) return;
        var url = new URL(raw, location.href);
        if (url.origin !== location.origin) return;
        url.searchParams.set('embed', '1');
        link.setAttribute('href', url.pathname + url.search + url.hash);
      } catch (error) {}
    }, true);
  } catch (error) {}
})();
</script>"""


def esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def page_head_html(eyebrow: str, title: str, desc: str, actions: str = "") -> str:
    """页头：eyebrow + 标题 + 说明，右侧可放按钮组。"""
    desc_html = f'<p class="vk-page-desc">{esc(desc)}</p>' if desc else ""
    actions_html = f'<div class="vk-page-actions">{actions}</div>' if actions else ""
    return (
        '<div class="vk-pagehead">'
        f'<div class="vk-pagehead-main"><div class="vk-eyebrow">{esc(eyebrow)}</div>'
        f'<h1 class="vk-page-title">{esc(title)}</h1>{desc_html}</div>'
        f"{actions_html}</div>"
    )


def _book_svg(size: int = 16) -> str:
    return (
        f'<svg viewBox="0 0 16 16" width="{size}" height="{size}" fill="none" '
        'stroke="currentColor" stroke-width="1.3" stroke-linecap="round" '
        'stroke-linejoin="round" aria-hidden="true">'
        '<path d="M2.6 3.2h4.1c.8 0 1.3.5 1.3 1.2v8.4c0-.6-.5-1-1.3-1H2.6z"/>'
        '<path d="M13.4 3.2H9.3c-.8 0-1.3.5-1.3 1.2v8.4c0-.6.5-1 1.3-1h4.1z"/>'
        "</svg>"
    )


def _icons() -> dict[str, str]:
    base = (
        'viewBox="0 0 16 16" width="15" height="15" fill="none" stroke="currentColor" '
        'stroke-width="1.25" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"'
    )
    return {
        "kb": f'<svg {base}><rect x="2.2" y="2.5" width="11.6" height="11" rx="1.6"/>'
              '<path d="M2.2 6.3h11.6M2.2 9.9h11.6"/></svg>',
        "graph": f'<svg {base}><circle cx="3.4" cy="8" r="1.7"/><circle cx="12.4" cy="3.6" r="1.7"/>'
                 '<circle cx="12.4" cy="12.4" r="1.7"/><path d="M5 7.4 10.8 4.1M5 8.6l5.8 3.2"/></svg>',
        "wiki": _book_svg(15),
        "trace": f'<svg {base}><circle cx="7" cy="7" r="4"/><path d="m10.1 10.1 3.3 3.3"/></svg>',
    }


def render_page(
    *,
    title: str,
    prefix: str,
    active: str,
    content: str,
    page_head: str = "",
    description: str = "",
    crumb: list[tuple[str, str | None]] | None = None,
    inline_css: str = "",
    scripts: str = "",
    view_value: str = "",
    view_label: str = "当前视图",
    counts: dict[str, int] | None = None,
    footer_note: str = "图谱与 Wiki 均由报告库确定性编译",
    top_note: str = "本地知识库",
    document_title: str | None = None,
) -> str:
    """把页面正文包进统一的侧栏/顶栏外壳。"""
    counts = counts or {}
    prefix = prefix.rstrip("/")
    icons = _icons()
    crumbs = crumb or [("知识库", f"{prefix}/")]
    crumb_html = '<span class="vk-crumb-sep">/</span>'.join(
        f'<a href="{esc(href)}">{esc(label)}</a>' if href else f"<strong>{esc(label)}</strong>"
        for label, href in crumbs
    )

    def nav_item(key: str, label: str, href: str) -> str:
        count = counts.get(key)
        count_html = f'<span class="vk-nav-count">{esc(count)}</span>' if count is not None else ""
        current = ' aria-current="page"' if key == active else ""
        return (
            f'<a class="vk-nav-item" href="{esc(href)}"{current}>{icons.get(key, "")}'
            f'<span class="vk-nav-text">{esc(label)}</span>{count_html}</a>'
        )

    nav_html = "".join(
        [
            nav_item("kb", "知识库", f"{prefix}/"),
            nav_item("graph", "知识图谱", f"{prefix}/graph/"),
            nav_item("wiki", "LLM Wiki", f"{prefix}/wiki/"),
            nav_item("trace", "检索追溯", f"{prefix}/trace"),
        ]
    )
    view_html = (
        f'<div class="vk-project"><div class="vk-project-label">{esc(view_label)}</div>'
        f'<div class="vk-project-value"><span class="vk-project-dot"></span>'
        f'<span>{esc(view_value)}</span></div></div>'
        if view_value
        else ""
    )
    page_title = document_title or title
    desc_meta = f'<meta name="description" content="{esc(description)}" />' if description else ""
    style_link = (
        f'<link rel="stylesheet" href="{prefix}/static/veknow-page.css?v={ASSET_VERSION}" />'
        f'<link rel="stylesheet" href="{prefix}/static/veknow-shell.css?v={ASSET_VERSION}" />'
        f'<link rel="stylesheet" href="{prefix}/static/source-preview.css?v={ASSET_VERSION}" />'
    )
    inline_style = f"<style>{inline_css}</style>" if inline_css else ""
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
{desc_meta}
<title>{esc(page_title)}</title>
<link rel="icon" type="image/svg+xml" href="{prefix}/static/icon-book.svg?v={ASSET_VERSION}" />
<link rel="stylesheet" href="{prefix}/static/tokens.css?v={ASSET_VERSION}" />
{_THEME_BOOT_JS}
{_EMBED_BOOT_JS}
{inline_style}
{style_link}
</head>
<body class="vk-page">
<div class="vk-app">
  <aside class="vk-sidebar" aria-label="知识库导航">
    <a class="vk-brand" href="{prefix}/" aria-label="返回知识库主面板">
      <span class="vk-brand-mark">{_book_svg(16)}</span>
      <span class="vk-brand-text"><span class="vk-brand-name">知识库</span>
        <span class="vk-brand-sub">KNOWLEDGE BASE</span></span>
    </a>
    {view_html}
    <nav class="vk-nav" aria-label="知识库视图">
      <div class="vk-nav-label">浏览</div>
      {nav_html}
    </nav>
    <div class="vk-sidebar-foot">
      <div class="vk-engine"><span class="vk-engine-dot"></span><span>v{esc(APP_VERSION)} · LOCAL INDEX</span></div>
      <div class="vk-foot-note">{esc(footer_note)}</div>
    </div>
  </aside>
  <div class="vk-main">
    <header class="vk-topbar">
      <div class="vk-crumb">{crumb_html}</div>
      <div class="vk-top-actions"><span class="vk-top-pill"><span class="vk-top-dot"></span>{esc(top_note)}</span></div>
    </header>
    <main class="vk-view">
      {page_head}
      {content}
    </main>
  </div>
</div>
<script src="{prefix}/static/source-preview.js?v={ASSET_VERSION}"
        data-api="{prefix}/api/kb/source" data-base="{prefix}/"></script>
{scripts}
</body>
</html>"""
