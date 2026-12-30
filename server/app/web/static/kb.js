/* dsh-kb — kb.js
 * 知识库界面：左导航（视图 / 分类 / 时间）+ 主区（搜索、排序、分页、卡片）+ 详情抽屉。
 *
 * 后端契约（见 server/app/api/routes/kb.py）：
 *   GET  api/kb/tree          树与计数
 *   GET  api/kb               列表（q/category/series/date_from/date_to/view/sort/offset/limit/refresh）
 *   GET  api/kb/report/<path> 单篇详情（含 preview 摘要正文）
 *   POST api/kb/state         {path, read?, starred?}
 * 鉴权由 DSH 反代负责，本页没有登录概念（core.js 的 safeFetch 统一处理 401）。
 */

var kbState = {
  q: '',
  category: '',
  channel: '',
  credibility: '',
  series: '',
  tag: '',
  date: '',
  dateFrom: '',
  dateTo: '',
  view: 'all',
  sort: 'date_desc',
  mode: 'hybrid',
  offset: 0,
  limit: 20,
};

var _kbTree = null;
var _kbItems = [];
var _kbTotal = 0;
var _kbTimer = null;
var _kbDrawerPath = '';
var _kbDrawerReturnFocus = null;
var _kbLastClosedPath = '';
var _kbEmbedAvailable = false;
var _kbGlobalTotal = 0;
var _kbExplore = null;
var _kbExploreScroll = 0;
var _kbSearchMode = '';
var _kbPublicBase = '';
var _kbPublicPaths = {};
var _kbSelectMode = false;
var _kbSelected = {};
var _kbHist = [];
var _kbSaved = [];
var KB_HIST_KEY = 'kb:search-history';
var KB_SAVED_KEY = 'kb:saved-filters';

var KB_CAT_SLUG = {
  '市场全景': 'market',
  '个股分析': 'stock',
  '策略研究': 'strategy',
  '话题精读': 'essay',
  'Minecraft 版本': 'mc',
  '旅行影像': 'travel',
  '影像收录': 'photo',
  '技术演示': 'tech',
  '其他': 'other',
};

function kbCatSlug(cat) { return KB_CAT_SLUG[cat] || 'other'; }

var KB_CRED_LEVELS = ['high', 'medium', 'low', 'unknown'];
var KB_CREDIBILITY = {
  high: { label: '高', short: '高可信', hint: '高：一手/官方，或已经核对；可直接作为事实引用' },
  medium: { label: '中', short: '中可信', hint: '中：有出处的转述或专业分析；引用前需回查原文' },
  low: { label: '低', short: '低可信', hint: '低：观点、社区、AI 生成或来源不明；只作线索' },
  unknown: { label: '未标', short: '未标', hint: '未标：还没有人工判断' }
};

function kbCredValue(value) {
  return KB_CREDIBILITY[value] ? value : 'unknown';
}

function kbCredLabel(value) { return KB_CREDIBILITY[kbCredValue(value)].label; }
function kbCredShort(value) { return KB_CREDIBILITY[kbCredValue(value)].short; }
function kbCredHint(value) { return KB_CREDIBILITY[kbCredValue(value)].hint; }

function kbFmtSize(n) {
  if (n === null || n === undefined) return '';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  return (n / 1024 / 1024).toFixed(1) + ' MB';
}

function kbFmtDate(iso) {
  if (!iso) return '';
  return iso.replace(/-/g, '.');
}

function kbEl(id) { return document.getElementById(id); }

function kbQuery() {
  var params = new URLSearchParams();
  if (kbState.q) params.set('q', kbState.q);
  if (kbState.category) params.set('category', kbState.category);
  if (kbState.channel) params.set('channel', kbState.channel);
  if (kbState.credibility) params.set('credibility', kbState.credibility);
  if (kbState.series) params.set('series', kbState.series);
  if (kbState.tag) params.set('tag', kbState.tag);
  if (kbState.date) {
    params.set('date_from', kbState.date);
    params.set('date_to', kbState.date);
  } else {
    if (kbState.dateFrom) params.set('date_from', kbState.dateFrom);
    if (kbState.dateTo) params.set('date_to', kbState.dateTo);
  }
  if (kbState.view !== 'all') params.set('view', kbState.view);
  if (kbState.sort !== 'date_desc') params.set('sort', kbState.sort);
  if (kbState.offset) params.set('offset', String(kbState.offset));
  params.set('limit', String(kbState.limit));
  return params.toString();
}

function kbHighlight(text, q) {
  var safe = esc(text || '');
  if (!q) return safe;
  var needle = String(q).trim();
  if (!needle) return safe;
  var pattern = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
  return safe.replace(pattern, function (hit) { return '<mark>' + hit + '</mark>'; });
}

// ---------- 初始化 ----------

function kbInit() {
  initOfflineWatch();
  kbBindSearch();
  kbBindKeys();
  kbLoadEmbedStatus();
  kbLoadPublicState();
  kbSyncDateInputs();
  kbLoadHistory();
  kbLoadSaved();
  kbBindHistory();
  kbRenderSaved();
  kbRenderSort();
  kbRenderMode();
  kbLoadTree();
  kbLoad();
  kbReviewNudge();
  kbModalsInit();
  kbBindExplore();
  kbBindAskBridge();
  var askInput = kbEl('kb-ask-input');
  if (askInput) askInput.addEventListener('input', kbAskGrow);
  kbAskScopeSync();
  kbAskInit();
  kbAskApplyUrlParams();
}

// ---------- 知识图谱 / LLM Wiki：主界面内嵌视图 ----------
// 主侧栏（视图 / 时间 / 分类 / 来源 / 标签 / 保存）保持原样，只把中间主区切到内嵌页面。
// 子页面带 embed=1 时不画自己的侧栏/顶栏，内部链接由页面脚本继续带 embed=1。

function kbExploreConfig(kind) {
  if (kind === 'graph') return { label: '知识图谱', href: 'graph/' };
  if (kind === 'wiki') return { label: 'LLM Wiki', href: 'wiki/' };
  return null;
}

function kbBindExplore() {
  document.addEventListener('click', function (event) {
    if (event.defaultPrevented || (event.button && event.button !== 0)) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    var link = event.target && event.target.closest ? event.target.closest('a[href]') : null;
    if (!link || link.hasAttribute('download')) return;
    if (link.target && link.target !== '_self') return;
    var raw = link.getAttribute('href') || '';
    if (!raw || raw.charAt(0) === '#') return;
    var url;
    try { url = new URL(raw, location.href); } catch (error) { return; }
    if (url.origin !== location.origin) return;
    var base = location.pathname;
    if (base.charAt(base.length - 1) !== '/') base = base.replace(/[^/]*$/, '');
    var kind = '';
    if (url.pathname.indexOf(base + 'graph/') === 0 || url.pathname === base + 'graph') kind = 'graph';
    else if (url.pathname.indexOf(base + 'wiki/') === 0 || url.pathname === base + 'wiki') kind = 'wiki';
    if (!kind) return;
    event.preventDefault();
    var target = url.pathname + url.search;
    target += (target.indexOf('?') >= 0 ? '&' : '?') + 'embed=1' + url.hash;
    kbOpenExplore(kind, target);
  }, true);

  var side = kbEl('kb-side');
  if (side) {
    side.addEventListener('click', function (event) {
      if (!_kbExplore) return;
      var control = event.target && event.target.closest ? event.target.closest('button, a') : null;
      if (!control) return;
      if (control.closest('.kb-explore')) return;
      if (control.closest('.kb-brand') || control.closest('.kb-side-head')) return;
      kbCloseExplore();
    });
  }

  if (window.MutationObserver) {
    new MutationObserver(function () {
      if (!_kbExplore) return;
      var frame = kbEl('kb-explore-frame');
      if (frame && frame.contentWindow) {
        try { frame.contentWindow.location.reload(); } catch (error) { /* iframe 在加载中 */ }
      }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }
}

function kbOpenExplore(kind, url) {
  var cfg = kbExploreConfig(kind);
  if (!cfg) return;
  var main = kbEl('kb-main');
  var view = kbEl('kb-explore-view');
  var frame = kbEl('kb-explore-frame');
  var app = document.querySelector('.kb-app');
  if (!main || !view || !frame) {
    window.location.href = url || cfg.href;
    return;
  }
  if (!_kbExplore) _kbExploreScroll = main.scrollTop || 0;
  _kbExplore = { kind: kind, label: cfg.label };
  if (app) app.classList.add('is-exploring');
  main.classList.add('is-exploring');
  view.classList.remove('bl-hidden');
  var back = kbEl('kb-explore-back');
  if (back) back.classList.remove('bl-hidden');
  if (document.body.classList.contains('is-filter-open') && typeof kbToggleFilters === 'function') kbToggleFilters(false);
  var target = url;
  if (!target) {
    var resolved = new URL(cfg.href, location.href);
    resolved.searchParams.set('embed', '1');
    target = resolved.pathname + resolved.search;
  }
  if (frame.getAttribute('src') !== target) frame.setAttribute('src', target);
  frame.title = cfg.label;
  kbRenderPageHead();
  main.scrollTop = 0;
}

function kbCloseExplore() {
  if (!_kbExplore) return;
  _kbExplore = null;
  var main = kbEl('kb-main');
  var view = kbEl('kb-explore-view');
  var frame = kbEl('kb-explore-frame');
  var app = document.querySelector('.kb-app');
  if (app) app.classList.remove('is-exploring');
  if (main) main.classList.remove('is-exploring');
  if (view) view.classList.add('bl-hidden');
  var back = kbEl('kb-explore-back');
  if (back) back.classList.add('bl-hidden');
  if (frame) frame.setAttribute('src', 'about:blank');
  kbRenderPageHead();
  if (main) main.scrollTop = _kbExploreScroll || 0;
}

async function kbLoadEmbedStatus() {
  var data = await safeFetch(API + '/kb/embed/stats');
  if (!data) return;
  _kbEmbedAvailable = !!data.available && (data.stats || {}).embedded > 0;
  kbRenderMode();
}

function kbRenderMode() {
  ['hybrid', 'lexical', 'semantic'].forEach(function (mode) {
    var btn = kbEl('kb-mode-' + mode);
    if (!btn) return;
    var on = kbState.mode === mode;
    btn.classList.toggle('is-on', on);
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    btn.setAttribute('aria-checked', on ? 'true' : 'false');
    btn.disabled = (mode === 'hybrid' || mode === 'semantic') && !_kbEmbedAvailable;
  });
}

function kbSetMode(mode) {
  if ((mode === 'hybrid' || mode === 'semantic') && !_kbEmbedAvailable) { showToast('语义索引还在生成中，先用关键词检索'); return; }
  if (kbState.mode === mode) return;
  kbState.mode = mode;
  kbState.offset = 0;
  kbRenderMode();
  kbLoad();
}

function kbBindSearch() {
  var input = kbEl('kb-search');
  if (!input) return;
  input.addEventListener('input', function (event) {
    kbOnSearch(event.target.value);
  });
}


// ---------- P2：相对时间 / 撤销提示 / 快捷键 ----------

function kbAgo(ts) {
  if (!ts || isNaN(ts)) return '';
  var diff = Math.max(0, Math.round((Date.now() - ts) / 1000));
  if (diff < 60) return '刚刚';
  if (diff < 3600) return Math.round(diff / 60) + ' 分钟前';
  if (diff < 86400) return Math.round(diff / 3600) + ' 小时前';
  return Math.round(diff / 86400) + ' 天前';
}

function kbUndoToast(message, undoFn) {
  var el = document.createElement('div');
  el.className = 'kb-undo kb-vk';
  el.setAttribute('role', 'status');
  var text = document.createElement('span');
  text.textContent = message;
  var btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'kb-undo-btn';
  btn.textContent = '撤销';
  btn.addEventListener('click', async function () {
    btn.disabled = true;
    try { await undoFn(); } finally { el.remove(); }
  });
  el.appendChild(text);
  el.appendChild(btn);
  document.body.appendChild(el);
  window.setTimeout(function () { if (el.parentNode) el.remove(); }, 9000);
}

var _kbCursor = -1;

function kbMoveCursor(delta) {
  if (!_kbItems.length) return;
  _kbCursor = Math.max(0, Math.min(_kbItems.length - 1, _kbCursor + delta));
  var cards = document.querySelectorAll('#kb-list .kb-item');
  for (var i = 0; i < cards.length; i++) cards[i].classList.toggle('is-cursor', i === _kbCursor);
  if (cards[_kbCursor] && cards[_kbCursor].scrollIntoView) cards[_kbCursor].scrollIntoView({ block: 'nearest' });
}

function kbCursorAction(kind) {
  if (_kbCursor < 0) { kbMoveCursor(1); return; }
  if (!_kbItems[_kbCursor]) return;
  if (kind === 'open') kbOpenDrawer(_kbCursor);
  else if (kind === 'star') kbToggleStar(null, _kbCursor);
}

function kbIsTyping(target) {
  var el = target || document.activeElement;
  if (!el) return false;
  var tag = String(el.tagName || '').toUpperCase();
  return tag === 'INPUT' || tag === 'TEXTAREA' || el.isContentEditable === true;
}

function kbShowShortcutHelp() {
  if (kbEl('kb-help')) return;
  var rows = [
    ['⌘K / Ctrl+K', '命令面板（搜索 / 跳转 / 动作）'],
    ['/', '聚焦搜索框'],
    ['⌘↵ / Ctrl+↵', '拿搜索词去问 AI'],
    ['J / K', '下一条 / 上一条'],
    ['O 或 Enter', '打开当前条详情'],
    ['S', '收藏 / 取消收藏当前条'],
    ['Esc', '关闭抽屉、菜单或帮助'],
    ['?', '打开本帮助'],
  ];
  var wrap = document.createElement('div');
  wrap.id = 'kb-help';
  wrap.className = 'kb-help kb-vk';
  wrap.setAttribute('role', 'dialog');
  wrap.setAttribute('aria-modal', 'true');
  wrap.setAttribute('aria-label', '键盘快捷键');
  wrap.innerHTML = '<div class="kb-help-card" tabindex="-1">' +
    '<div class="kb-help-head"><strong>键盘快捷键</strong>' +
    '<button type="button" class="kb-iconbtn" onclick="kbCloseShortcutHelp()" aria-label="关闭帮助">✕</button></div>' +
    '<dl>' + rows.map(function (row) {
      return '<div class="kb-help-row"><dt>' + row[0] + '</dt><dd>' + row[1] + '</dd></div>';
    }).join('') + '</dl><p class="kb-help-foot">按 Esc 关闭</p></div>';
  wrap.addEventListener('click', function (event) { if (event.target === wrap) kbCloseShortcutHelp(); });
  document.body.appendChild(wrap);
  var card = wrap.querySelector('.kb-help-card');
  if (card && card.focus) card.focus();
}

function kbCloseShortcutHelp() {
  var el = kbEl('kb-help');
  if (el) el.remove();
}

function kbBindKeys() {
  document.addEventListener('keydown', kbTrapDrawerKeys);
  document.addEventListener('keydown', function (event) {
    var meta = event.metaKey || event.ctrlKey;
    if (meta && String(event.key).toLowerCase() === 'k') {
      event.preventDefault();
      kbPaletteOpen('');
      return;
    }
    // ⌘↵：同一个输入框，Enter 是搜索，⌘↵ 是拿去问模型。
    if (meta && event.key === 'Enter') {
      event.preventDefault();
      kbAskOpen();
      return;
    }
    if (event.key === 'Escape') {
      var palette = kbEl('kb-palette');
      if (palette && !palette.classList.contains('bl-hidden')) { kbPaletteClose(); return; }
      if (kbEl('kb-help')) { kbCloseShortcutHelp(); return; }
      if (kbMenuIsOpen()) { kbMenuClose(); return; }
      if (document.body.classList.contains('is-filter-open')) { kbToggleFilters(false); return; }
      // 抽屉在最上层（z-index 100），先关它，再关下面的模态层
      var topDrawer = kbEl('kb-drawer');
      if (topDrawer && !topDrawer.classList.contains('bl-hidden')) { kbCloseDrawer(); return; }
      if (kbModalsOpen()) { kbModalsClose(); return; }
      var overlays = [
        ['kb-ai-panel', function () { kbAiClose(); kbEl('kb-ai-btn') && kbEl('kb-ai-btn').focus(); }],
        ['kb-clip-panel', function () { kbEl('kb-clip-panel').classList.add('bl-hidden'); }],
        ['kb-ingest-panel', function () { kbEl('kb-ingest-panel').classList.add('bl-hidden'); }],
      ];
      // 宽屏右栏是一直开着的，Esc 不该把它收掉；窄屏它是浮层，才跟着 Esc 关
      if (window.matchMedia('(max-width: 1180px)').matches) {
        var askRail = kbEl('kb-rail');
        if (askRail && askRail.classList.contains('is-open')) { kbAskClose(); return; }
      }
      for (var i = 0; i < overlays.length; i++) {
        var node = kbEl(overlays[i][0]);
        if (node && !node.classList.contains('bl-hidden')) { overlays[i][1](); return; }
      }
      var drawer = kbEl('kb-drawer');
      if (drawer && !drawer.classList.contains('bl-hidden')) { kbCloseDrawer(); return; }
      var search = kbEl('kb-search');
      if (search && document.activeElement === search && kbState.q) { kbClearSearch(); }
      return;
    }
    if (kbIsTyping(event.target) || event.metaKey || event.ctrlKey || event.altKey) return;
    var key = event.key;
    if (key === '?') { event.preventDefault(); kbShowShortcutHelp(); return; }
    if (key === '/') {
      event.preventDefault();
      var box = kbEl('kb-search');
      if (box) box.focus();
      return;
    }
    if (key === 'j' || key === 'k') {
      event.preventDefault();
      kbMoveCursor(key === 'j' ? 1 : -1);
      return;
    }
    if (key === 'o' || key === 'Enter') {
      if (_kbCursor >= 0 && !kbEl('kb-help')) { event.preventDefault(); kbCursorAction('open'); }
      return;
    }
    if (key === 's' && _kbCursor >= 0) {
      event.preventDefault();
      kbCursorAction('star');
    }
  });
}

// ---------- 左导航（树 / 计数） ----------

function kbTreeParams() {
  var params = new URLSearchParams();
  if (kbState.q) params.set('q', kbState.q);
  if (kbState.category) params.set('category', kbState.category);
  if (kbState.channel) params.set('channel', kbState.channel);
  if (kbState.credibility) params.set('credibility', kbState.credibility);
  if (kbState.view !== 'all') params.set('view', kbState.view);
  if (kbState.date) {
    params.set('date_from', kbState.date);
    params.set('date_to', kbState.date);
  } else {
    if (kbState.dateFrom) params.set('date_from', kbState.dateFrom);
    if (kbState.dateTo) params.set('date_to', kbState.dateTo);
  }
  return params;
}

async function kbLoadTree(force) {
  var params = kbTreeParams();
  if (force) params.set('refresh', '1');
  var query = params.toString();
  var url = API + '/kb/tree' + (query ? '?' + query : '');
  var data = await safeFetch(url);
  if (!data) return;
  _kbTree = data;
  if (!kbState.q) _kbGlobalTotal = data.total || 0;
  kbRenderCounts();
  kbRenderCats();
  kbRenderTags();
  kbRenderTimeline();
  kbRenderSeries();
  kbRenderChannels();
  kbRenderCredibility();
  if (typeof kbAiSyncBadge === 'function' && !window._kbAiBadgeDone) {
    window._kbAiBadgeDone = true;
    kbAiSyncBadge();
  }
  var hint = kbEl('kb-side-hint');
  if (hint) {
    var bits = [];
    if (data.new_recent) bits.push('24h +' + data.new_recent);
    if (data.synced_at) bits.push('索引于 ' + kbAgo(Date.parse(data.synced_at)));
    hint.textContent = bits.join(' · ');
  }
}

function kbVisibleTotal() {
  // 语义检索的命中数（含文章/节点）可能大于纯词法的 tree.total；搜索时以结果数为准，
  // 否则侧栏「全部 1」会和列表「1–20 / 826」互相打架。
  var tree = _kbTree || { total: 0 };
  if (!kbState.q) return tree.total || 0;
  return Math.max(tree.total || 0, _kbTotal || 0);
}

function kbRenderCounts() {
  var tree = _kbTree || { total: 0, unread: 0, starred: 0 };
  var visible = kbVisibleTotal();
  var map = {
    all: visible,
    unread: kbState.q ? '—' : tree.unread,
    starred: kbState.q ? '—' : tree.starred,
    later: kbState.q ? '—' : (tree.later || 0),
    public: tree.public || 0,
  };
  Object.keys(map).forEach(function (view) {
    var node = kbEl('count-' + view);
    if (node) node.textContent = map[view];
    var btn = document.querySelector('.kb-navitem[data-view="' + view + '"]');
    if (!btn) return;
    btn.setAttribute('aria-pressed', kbState.view === view ? 'true' : 'false');
    if (view === 'all') btn.title = kbState.q ? '搜索结果（含报告、LLM Wiki 文章与图谱节点）' : '';
  });
  var allLabel = document.querySelector('.kb-navitem[data-view="all"] .kb-navlabel');
  if (allLabel) allLabel.textContent = kbState.q ? '搜索结果' : '全部';
  var subtotal = kbEl('kb-subtotal');
  if (subtotal) {
    // 与 veKnow 侧栏「当前项目」卡一致的读法：视图 · 数量。搜索态用结果数，不写「篇」。
    var viewLabel = kbState.q ? '搜索结果'
      : kbState.category ? kbState.category
      : ({ unread: '未读', starred: '星标', later: '稍后读', public: '公开' }[kbState.view] || '全部');
    subtotal.textContent = visible
      ? viewLabel + ' · ' + visible + (kbState.q ? ' 条结果' : ' 篇报告')
      : viewLabel + ' · 暂无报告';
  }
  kbRenderPageHead();
}

function kbPageTitle() {
  if (kbState.q) return '搜索结果';
  if (kbState.category) return kbState.category;
  if (kbState.view === 'unread') return '未读';
  if (kbState.view === 'starred') return '收藏';
  if (kbState.view === 'later') return '稍后读';
  if (kbState.view === 'public') return '公开';
  return '全部报告';
}

/** 主区页头：标题 / 面包屑 / 结果区间，全部由现有状态算出，不新增数据。 */
function kbRenderPageHead() {
  var title = kbEl('kb-page-title');
  if (title) title.textContent = kbPageTitle();
  var eyebrow = kbEl('kb-page-eyebrow');
  if (eyebrow) eyebrow.textContent = kbState.q ? 'SEARCH' : 'LIBRARY';
  var crumb = kbEl('kb-crumb-current');
  if (crumb) crumb.textContent = _kbExplore ? _kbExplore.label : kbPageTitle();
  var desc = kbEl('kb-page-desc');
  if (desc) {
    if (kbState.q) desc.textContent = '跨报告、LLM Wiki 与图谱条目的检索结果';
    else if (kbState.category) desc.textContent = '当前分类下按时间浏览的报告';
    else desc.textContent = '按时间浏览、筛选与检索你的报告与素材';
  }
}

var _kbCatsExpanded = false;

function kbToggleCats() {
  _kbCatsExpanded = !_kbCatsExpanded;
  kbRenderCats();
}

function kbRenderCats() {
  var box = kbEl('kb-cats');
  if (!box) return;
  var tree = _kbTree || { categories: [], series: [] };
  var allCount = kbState.q ? (_kbGlobalTotal || tree.total || 0) : kbVisibleTotal();
  var allTitle = kbState.q ? '全库报告数（不随搜索变化）' : '';
  var html = '<button type="button" class="kb-cat" data-cat="" title="' + allTitle + '" aria-pressed="' +
    (kbState.category ? 'false' : 'true') + '" onclick="kbSetCategory(\'\')">' +
    '<span class="kb-cat-name">全部分类</span><span class="kb-cat-n">' + allCount + '</span></button>';
  // 分类会随着 AI 分类长出来（现在 13 个）。超过 8 个就折叠：侧栏不该因为数据增长而变长。
  var cats = tree.categories || [];
  var LIMIT = 8;
  var collapsed = !_kbCatsExpanded && cats.length > LIMIT;
  var shown = collapsed ? cats.slice(0, LIMIT) : cats;
  if (collapsed && kbState.category) {
    var picked = cats.filter(function (c) { return c.name === kbState.category; })[0];
    if (picked && shown.indexOf(picked) < 0) shown = shown.concat([picked]);
  }
  shown.forEach(function (cat) {
    var active = kbState.category === cat.name;
    html += '<button type="button" class="kb-cat kb-cat-' + kbCatSlug(cat.name) + '" ' +
      'data-cat="' + escAttr(cat.name) + '" aria-pressed="' + (active ? 'true' : 'false') + '" ' +
      'title="' + (kbState.q ? '全库该分类数（不随搜索变化）' : '') + '" ' +
      'onclick="kbSetCategory(this.dataset.cat)">' +
      '<span class="kb-cat-name">' + esc(cat.name) + '</span>' +
      '<span class="kb-cat-n">' + (kbState.q ? '—' : cat.count) + '</span></button>';
  });
  if (cats.length > LIMIT) {
    html += '<button type="button" class="kb-more-link" onclick="kbToggleCats()">' +
      (_kbCatsExpanded ? '收起' : '还有 ' + (cats.length - shown.length) + ' 个') + '</button>';
  }
  box.innerHTML = html;
}

function kbRenderTags() {
  var box = kbEl('kb-tags');
  if (!box) return;
  var tags = ((_kbTree || {}).tags || []).slice(0, 15);
  if (!tags.length) {
    box.innerHTML = '<span class="kb-tags-empty">还没有标签（等 AI 抽取出标签后出现）</span>';
    return;
  }
  box.innerHTML = tags.map(function (row) {
    var on = kbState.tag === row.name;
    return '<button type="button" class="kb-tag-chip' + (on ? ' is-on' : '') + '"' +
      ' data-tag="' + escAttr(row.name) + '" aria-pressed="' + (on ? 'true' : 'false') + '"' +
      ' onclick="kbSetTag(this.dataset.tag)" title="按标签筛选：' + escAttr(row.name) + '">' +
      '#' + esc(row.name) + '<span class="kb-tag-n">' + row.reports + '</span></button>';
  }).join('');
}

function kbRenderChannels() {
  var box = kbEl('kb-channels');
  var fold = kbEl('kb-channels-fold');
  if (!box) return;
  var rows = (_kbTree || {}).channels || [];
  // 没有渠道数据时整段不出现（旧库、或全是手工写的内容）
  var section = fold ? fold.parentElement : null;
  if (section) section.classList.toggle('bl-hidden', !rows.length);
  if (!rows.length) {
    box.innerHTML = '';
    return;
  }
  box.innerHTML = rows.map(function (row) {
    var on = kbState.channel === row.name;
    return '<button type="button" class="kb-channel-chip' + (on ? ' is-on' : '') + '"' +
      ' data-channel="' + escAttr(row.name) + '" aria-pressed="' + (on ? 'true' : 'false') + '"' +
      ' onclick="kbSetChannel(this.dataset.channel)">' + esc(row.name) +
      '<span class="kb-channel-n">' + row.count + '</span></button>';
  }).join('');
}

function kbSetChannel(name) {
  var next = String(name || '');
  if (kbState.channel === next) next = '';
  kbState.channel = next;
  kbState.offset = 0;
  kbRenderChannels();
  kbRenderFilterbar();
  kbLoadTree();
  kbLoad();
}

function kbRenderCredibility() {
  var box = kbEl('kb-credibility');
  if (!box) return;
  var counts = {};
  ((_kbTree || {}).credibilities || []).forEach(function (row) {
    counts[row.name] = row.count;
  });
  box.innerHTML = KB_CRED_LEVELS.map(function (level) {
    var meta = KB_CREDIBILITY[level];
    var on = kbState.credibility === level;
    return '<button type="button" class="kb-trust-chip kb-trust-' + level + (on ? ' is-on' : '') + '"' +
      ' data-credibility="' + level + '" aria-pressed="' + (on ? 'true' : 'false') + '"' +
      ' title="' + escAttr(meta.hint) + '" onclick="kbSetCredibility(this.dataset.credibility)">' +
      '<span class="kb-trust-dot" aria-hidden="true"></span>' + esc(meta.label) +
      '<span class="kb-channel-n">' + (counts[level] || 0) + '</span></button>';
  }).join('');
}

function kbSetCredibility(level) {
  var next = String(level || '');
  if (kbState.credibility === next) next = '';
  kbState.credibility = next;
  kbState.offset = 0;
  kbRenderCredibility();
  kbRenderFilterbar();
  kbLoadTree();
  kbLoad();
}

function kbSetTag(name) {
  var next = String(name || '');
  if (kbState.tag === next) next = '';
  kbState.tag = next;
  kbState.offset = 0;
  kbRenderFilterbar();
  kbLoadTree();
  kbLoad();
}

// ---------- 列表 ----------

async function kbLoad(force) {
  var list = kbEl('kb-list');
  if (list) list.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>加载知识库…</div>';
  var searching = !!kbState.q;
  var semanticMode = searching && (kbState.mode === 'hybrid' || kbState.mode === 'semantic');
  var url = semanticMode
    ? API + '/kb/search?' + kbQuery() + '&mode=' + encodeURIComponent(kbState.mode)
    : API + '/kb?' + kbQuery() + (force ? '&refresh=1' : '');
  var data = await safeFetch(url);
  if (data === null) return;
  _kbItems = data.items || [];
  _kbTotal = data.total || 0;
  _kbSearchMode = data.mode || '';
  kbRenderList();
  kbRenderBatchbar();
  kbRenderFilterbar();
  kbRenderPager();
  kbRenderCounts();
  kbRenderCats();
  var result = kbEl('kb-result');
  if (result) result.textContent = kbResultLabel();
  if (kbState.q) kbPushHistory(kbState.q);
}

function kbResultLabel() {
  if (!_kbTotal) return '没有结果';
  var from = kbState.offset + 1;
  var to = Math.min(kbState.offset + _kbItems.length, _kbTotal);
  var suffix = '';
  if (kbState.q) {
    if (_kbSearchMode === 'semantic') suffix = ' 篇语义相关';
    else if (_kbSearchMode === 'hybrid') suffix = ' 篇含关键词';
    else suffix = ' 篇匹配';
  }
  return from + '–' + to + ' / ' + _kbTotal + suffix;
}

function kbRenderList() {
  var list = kbEl('kb-list');
  if (!list) return;
  if (!_kbItems.length) {
    list.innerHTML = '<div class="kb-empty"><strong>没有匹配的报告</strong>' +
      '<span>试试清空搜索词、切换分类，或清除日期筛选。</span>' +
      '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbResetFilters()">重置筛选</button></div>';
    return;
  }
  list.innerHTML = _kbItems.map(kbCard).join('');
}

function kbTagChips(tags, cls) {
  var list = (tags || []).filter(Boolean).slice(0, 4);
  if (!list.length) return '';
  return '<div class="' + (cls || 'kb-item-tags') + '">' + list.map(function (tag) {
    return '<button type="button" class="kb-tag" data-tag="' + escAttr(tag) + '"' +
      ' onclick="kbSetTag(this.dataset.tag)" title="按标签筛选">#' + esc(tag) + '</button>';
  }).join('') + '</div>';
}

function kbDocCard(item) {
  var isArticle = item.kind === 'article';
  var kindLabel = isArticle ? 'LLM Wiki' : '图谱节点';
  var meta = isArticle
    ? ((item.source_count || 0) + ' 篇来源' + (item.series ? ' · ' + item.series : ''))
    : ((item.entity_type || '节点') + ' · ' + (item.report_count || 0) + ' 篇报告提及');
  var summary = item.summary || item.snippet || '';
  var summaryBlock = summary
    ? '<p class="kb-item-summary">' + kbHighlight(summary, kbState.q) + '</p>'
    : '';
  return '<article class="kb-item kb-item-doc" data-kind="' + escAttr(item.kind) + '">' +
    '<div class="kb-item-head">' +
      '<h3 class="kb-item-title"><a class="kb-item-open" href="' + escAttr(item.url || ('wiki/' + item.slug)) + '">' +
        kbHighlight(item.title, kbState.q) + '</a></h3>' +
    '</div>' +
    summaryBlock +
    '<div class="kb-item-foot">' +
      '<div class="kb-item-top">' +
        '<span class="kb-badge ' + (isArticle ? 'kb-badge-wiki' : 'kb-badge-graph') + '">' + kindLabel + '</span>' +
        '<span class="kb-item-series">' + esc(meta) + '</span>' +
      '</div>' +
      '<span class="kb-item-spacer"></span>' +
      (item.date ? '<time class="kb-item-date">' + kbFmtDate(item.date) + '</time>' : '') +
    '</div>' +
  '</article>';
}

/** 卡片空白处点一下也能开详情；点到链接/按钮/勾选框时交给元素自己处理。 */
function kbCardClick(event, index) {
  if (!event || !event.target || !event.target.closest) return;
  if (event.target.closest('a, button, input, label, select')) return;
  var selection = window.getSelection ? String(window.getSelection()) : '';
  if (selection) return;   // 正在选文字，不要弹抽屉
  kbOpenDrawer(index);
}

function kbCard(item, index) {
  if (item.kind === 'article' || item.kind === 'node') return kbDocCard(item);
  var searching = !!kbState.q;
  // 列表只留一行摘要：搜索时是命中片段，平时取第一条 AI 要点（没有要点退回摘要）。
  // 完整要点、摘要和实体仍在详情抽屉里；列表要的是扫读速度与清晰的行分隔。
  var summary = searching
    ? ((item.match === 'body' && item.snippet) ? item.snippet : (item.snippet || item.summary || ''))
    : (item.summary_ai || item.summary || '');
  var hasAi = !!item.summary_ai;
  var points = (!searching && Array.isArray(item.key_points)) ? item.key_points : [];
  var excerpt = searching ? summary : (points[0] || summary);
  var summaryBlock = excerpt
    ? '<p class="kb-item-summary">' + kbHighlight(excerpt, kbState.q) + '</p>'
    : '';
  var selected = !!_kbSelected[item.path];
  var check = _kbSelectMode
    ? '<input type="checkbox" class="kb-check" data-path="' + escAttr(item.path) + '"' +
      (selected ? ' checked' : '') + ' aria-label="选择这篇报告" onchange="kbToggleSelect(this)">'
    : '';
  return '<article class="kb-item' + (item.read ? '' : ' is-unread') + (_kbSelectMode ? ' is-selecting' : '') +
    (selected ? ' is-selected' : '') + '" data-path="' + escAttr(item.path) + '"' +
    ' onclick="kbCardClick(event, ' + index + ')">' +
    '<div class="kb-item-head">' + check +
      '<h3 class="kb-item-title">' +
        '<button type="button" class="kb-item-open" onclick="kbOpenDrawer(' + index + ')">' +
          kbHighlight(item.title, kbState.q) + '</button>' +
      '</h3>' +
      '<div class="kb-item-actions">' +
        '<button type="button" class="kb-star' + (item.starred ? ' is-on' : '') + '" ' +
          'aria-pressed="' + (item.starred ? 'true' : 'false') + '" aria-label="' + (item.starred ? '取消收藏' : '收藏') + '" ' +
          'title="' + (item.starred ? '取消收藏' : '收藏') + '" ' +
          'onclick="kbToggleStar(event, ' + index + ')">' +
          '<span class="kb-star-glyph">' + (item.starred ? '★' : '☆') + '</span>' +
          '<span class="kb-star-text">' + (item.starred ? '已收藏' : '收藏') + '</span></button>' +
        '<a class="kb-item-raw" href="' + escAttr(item.url || ('reports/' + item.path)) +
          '" target="_blank" rel="noopener" title="在新标签页打开原文" aria-label="在新标签页打开原文">' +
          '<span class="kb-sr">打开原文</span>' +
          '<svg viewBox="0 0 12 12" width="13" height="13" aria-hidden="true" fill="none" ' +
          'stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">' +
          '<path d="M4 2h6v6M10 2 2.5 9.5"/></svg></a>' +
      '</div>' +
    '</div>' +
    summaryBlock +
    '<div class="kb-item-foot">' +
      '<div class="kb-item-top">' +
        '<span class="kb-badge kb-badge-' + kbCatSlug(item.category) + '">' + esc(item.category) + '</span>' +
        (item.series ? '<span class="kb-item-series">' + esc(item.series) + '</span>' : '') +
        (item.channel ? '<span class="kb-badge kb-badge-channel" title="来源渠道">' + esc(item.channel) + '</span>' : '') +
        (item.source_credibility && item.source_credibility !== 'unknown'
          ? '<span class="kb-badge kb-badge-cred kb-badge-cred-' + kbCredValue(item.source_credibility) +
            '" title="' + escAttr(kbCredHint(item.source_credibility)) + '">' +
            esc(kbCredShort(item.source_credibility)) + '</span>'
          : '') +
        (hasAi ? '<span class="kb-ai-mark" title="AI 已生成结构化摘要">AI</span>' : '') +
        (item.match === 'semantic' ? '<span class="kb-semantic-mark" title="语义相似命中">语义</span>' : '') +
        (item.public ? '<span class="kb-pub-mark" title="已公开：拿到链接的人无需账号即可阅读">公开</span>' : '') +
      '</div>' +
      (searching ? '' : kbTagChips(item.tags)) +
      '<span class="kb-item-spacer"></span>' +
      (item.date ? '<time class="kb-item-date">' + kbFmtDate(item.date) + '</time>' : '') +
      '<span class="kb-item-size">' + kbFmtSize(item.size) + '</span>' +
      '<span class="kb-item-state' + (item.read ? ' is-read' : ' is-unread-state') + '">' +
        (item.read ? '已读' : '未读') + '</span>' +
    '</div>' +
  '</article>';
}

// ---------- 筛选/排序/视图 ----------

function kbSetCategory(cat) {
  kbState.category = kbState.category === cat ? '' : (cat || '');
  kbState.series = '';
  kbState.offset = 0;
  kbRenderCats();
  kbRenderSeries();
  kbLoad();
}

function kbSetSeries(series) {
  kbState.series = kbState.series === series ? '' : (series || '');
  kbState.offset = 0;
  kbRenderCats();
  kbRenderSeries();
  kbLoad();
}

function kbSyncDateInputs() {
  var from = kbEl('kb-from');
  var to = kbEl('kb-to');
  if (from) from.value = kbState.dateFrom;
  if (to) to.value = kbState.dateTo;
}

function kbSetDate(date) {
  var next = kbState.date === date ? '' : (date || '');
  kbState.date = next;
  kbState.dateFrom = next;
  kbState.dateTo = next;
  kbSyncDateInputs();
  kbState.offset = 0;
  kbRenderFilterbar();
  kbLoadTree();
  kbLoad();
}

// 自定义日期区间：两个日期输入框 + 「应用」。只填一边也允许（半开区间）。
function kbApplyDateRange() {
  var fromEl = kbEl('kb-from');
  var toEl = kbEl('kb-to');
  var from = fromEl ? fromEl.value : '';
  var to = toEl ? toEl.value : '';
  if (from && to && from > to) {
    showToast('起始日期不能晚于截止日期', 'error');
    return;
  }
  kbState.date = '';
  kbState.dateFrom = from;
  kbState.dateTo = to;
  kbState.offset = 0;
  kbRenderFilterbar();
  kbLoadTree();
  kbLoad();
}

function kbClearDateRange() {
  kbState.date = '';
  kbState.dateFrom = '';
  kbState.dateTo = '';
  kbSyncDateInputs();
  kbState.offset = 0;
  kbRenderFilterbar();
  kbLoadTree();
  kbLoad();
}

function kbSetView(view) {
  kbState.view = view;
  kbState.offset = 0;
  kbLoadTree();
  kbLoad();
}

function kbSetSort(sort) {
  kbState.sort = sort || 'date_desc';
  kbState.offset = 0;
  kbRenderSort();
  kbLoad();
}

/** 排序从工具栏的下拉挪进了「更多」菜单：菜单项要自己标出当前值。 */
function kbRenderSort() {
  ['date_desc', 'date_asc', 'title', 'updated'].forEach(function (key) {
    var btn = kbEl('kb-sort-' + key.replace('_', '-'));
    if (!btn) return;
    var on = kbState.sort === key;
    btn.classList.toggle('is-on', on);
    btn.setAttribute('aria-checked', on ? 'true' : 'false');
  });
}

function kbOnSearch(value) {
  kbState.q = value.trim();
  var clear = kbEl('kb-search-clear');
  if (clear) clear.classList.toggle('bl-hidden', !kbState.q);
  if (!kbState.q) kbRenderHistory();
  clearTimeout(_kbTimer);
  _kbTimer = setTimeout(function () {
    kbState.offset = 0;
    kbLoadTree();
    kbLoad();
  }, 250);
}

function kbClearSearch() {
  var input = kbEl('kb-search');
  if (input) { input.value = ''; input.focus(); }
  kbOnSearch('');
}

function kbResetFilters() {
  kbState.q = '';
  kbState.category = '';
  kbState.channel = '';
  kbState.credibility = '';
  kbState.series = '';
  kbState.tag = '';
  kbState.date = '';
  kbState.dateFrom = '';
  kbState.dateTo = '';
  kbSyncDateInputs();
  kbState.view = 'all';
  kbState.sort = 'date_desc';
  kbState.offset = 0;
  var input = kbEl('kb-search');
  if (input) input.value = '';
  kbRenderSort();
  kbRenderCounts();
  kbRenderCats();
  kbRenderTags();
  kbRenderTimeline();
  kbRenderSeries();
  kbRenderChannels();
  kbRenderCredibility();
  if (typeof kbAiSyncBadge === 'function' && !window._kbAiBadgeDone) {
    window._kbAiBadgeDone = true;
    kbAiSyncBadge();
  }
  kbLoad();
}

function kbResetDates() { kbSetDate(''); }

function kbRefresh() {
  kbLoadTree(true);
  kbLoad(true);
  showToast('已重新扫描 reports/', 'info');
}

function kbRenderFilterbar() {
  var bar = kbEl('kb-filterbar');
  if (!bar) return;
  var chips = [];
  if (kbState.q) chips.push(['搜索：' + kbState.q, 'kbResetSearch']);
  if (kbState.category) chips.push([kbState.category, 'kbClearCategory']);
  if (kbState.channel) chips.push(['来源：' + kbState.channel, 'kbClearChannel']);
  if (kbState.credibility) chips.push(['可信度：' + kbCredLabel(kbState.credibility), 'kbClearCredibility']);
  if (kbState.series) chips.push([kbState.series, 'kbClearSeries']);
  if (kbState.tag) chips.push(['标签：#' + kbState.tag, 'kbClearTag']);
  if (kbState.date) chips.push(['日期：' + kbFmtDate(kbState.date), 'kbResetDates']);
  else if (kbState.dateFrom || kbState.dateTo) {
    var rangeLabel = (kbState.dateFrom ? kbFmtDate(kbState.dateFrom) : '最早') + ' → ' +
      (kbState.dateTo ? kbFmtDate(kbState.dateTo) : '最新');
    chips.push(['日期：' + rangeLabel, 'kbClearDateRange']);
  }
  if (kbState.view !== 'all') chips.push([{ unread: '仅未读', starred: '仅收藏', later: '仅稍后读', public: '仅公开' }[kbState.view] || kbState.view, 'kbClearView']);
  if (!chips.length) {
    bar.classList.add('bl-hidden');
    bar.innerHTML = '';
    if (typeof kbAskScopeSync === 'function') kbAskScopeSync();
    return;
  }
  bar.classList.remove('bl-hidden');
  bar.innerHTML = chips.map(function (chip) {
    return '<button type="button" class="kb-chip" onclick="' + chip[1] + '()">' + esc(chip[0]) +
      '<span aria-hidden="true">✕</span></button>';
  }).join('') + '<button type="button" class="kb-chip kb-chip-clear" onclick="kbResetFilters()">清除全部</button>';
  if (typeof kbAskScopeSync === 'function') kbAskScopeSync();
}

function kbResetSearch() { kbClearSearch(); }
function kbClearCategory() { kbSetCategory(''); }
function kbClearChannel() { kbSetChannel(''); }
function kbClearCredibility() { kbSetCredibility(''); }
function kbClearSeries() { kbSetSeries(''); }
function kbClearTag() { kbSetTag(''); }
function kbClearView() { kbSetView('all'); }

// ---------- 分页 ----------

function kbRenderPager() {
  var pager = kbEl('kb-pager');
  if (!pager) return;
  if (_kbTotal <= kbState.limit) {
    pager.classList.add('bl-hidden');
    return;
  }
  pager.classList.remove('bl-hidden');
  var info = kbEl('kb-pager-info');
  var page = Math.floor(kbState.offset / kbState.limit) + 1;
  var pages = Math.max(1, Math.ceil(_kbTotal / kbState.limit));
  if (info) info.textContent = '第 ' + page + ' / ' + pages + ' 页';
  var prev = kbEl('kb-prev');
  var next = kbEl('kb-next');
  if (prev) prev.disabled = kbState.offset <= 0;
  if (next) next.disabled = kbState.offset + kbState.limit >= _kbTotal;
}

function kbPrevPage() {
  if (kbState.offset <= 0) return;
  kbState.offset = Math.max(0, kbState.offset - kbState.limit);
  kbLoad();
  kbScrollTop();
}

function kbNextPage() {
  if (kbState.offset + kbState.limit >= _kbTotal) return;
  kbState.offset += kbState.limit;
  kbLoad();
  kbScrollTop();
}

function kbScrollTop() {
  var main = kbEl('kb-main');
  if (main) main.scrollTop = 0;
}

// ---------- P6：公开分享（匿名只读外链） ----------

async function kbLoadPublicState() {
  var data = await safeFetch(API + '/kb/public');
  if (!data) return;
  _kbPublicBase = data.base || '';
  _kbPublicPaths = {};
  (data.paths || []).forEach(function (path) { _kbPublicPaths[path] = true; });
  _kbItems.forEach(function (item) {
    if (_kbPublicPaths[item.path]) item.public = true;
  });
}

function kbPublicUrl(path) {
  return (_kbPublicBase || '') + '/reports/' + path.split('/').map(encodeURIComponent).join('/');
}

async function kbDrawerTogglePublic() {
  var item = kbFindItem(_kbDrawerPath);
  if (!item) return;
  var next = !item.public;
  var data = await safeFetch(API + '/kb/public', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path: item.path, public: next }),
  });
  if (!data || data.ok === false) {
    showToast((data && data.error) || '公开状态没有保存成功', 'error');
    return;
  }
  item.public = data.public;
  if (data.public) _kbPublicPaths[item.path] = true;
  else delete _kbPublicPaths[item.path];
  if (_kbTree) _kbTree.public = Math.max(0, (_kbTree.public || 0) + (data.public ? 1 : -1));
  kbRenderCounts();
  kbFillDrawer(item, { preview: item.preview });
  kbRenderList();
  showToast(data.public ? '已公开 · 点「复制链接」发出去' : '已取消公开', data.public ? 'success' : 'info');
}

function kbCopyPublicLink() {
  var item = kbFindItem(_kbDrawerPath);
  if (!item) return;
  var url = kbPublicUrl(item.path);
  function copied() { showToast('公开链接已复制', 'success'); }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(url).then(copied, function () { window.prompt('复制公开链接：', url); });
  } else {
    window.prompt('复制公开链接：', url);
  }
}

async function kbTogglePublic(event, index) {
  if (event) event.stopPropagation();
  var item = _kbItems[index];
  if (!item) return;
  _kbDrawerPath = item.path;
  await kbDrawerTogglePublic();
}

// ---------- 状态（已读 / 收藏） ----------

async function kbSetState(path, patch) {
  var data = await safeFetch(API + '/kb/state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(Object.assign({ path: path }, patch)),
  });
  if (!data || data.ok === false) return null;
  return data;
}

var _kbExtraItems = {};

function kbFindItem(path) {
  for (var i = 0; i < _kbItems.length; i++) {
    if (_kbItems[i].path === path) return _kbItems[i];
  }
  // 回顾 / 命令面板里的条目不在当前列表 _kbItems 里，抽屉的收藏/已读/公开都靠这里兜底。
  return _kbExtraItems[path] || null;
}

async function kbToggleStar(event, index) {
  if (event) event.stopPropagation();
  var item = _kbItems[index];
  if (!item) return;
  var next = !item.starred;
  var data = await kbSetState(item.path, { starred: next });
  if (!data) return;
  item.starred = data.starred;
  if (_kbTree) {
    _kbTree.starred = Math.max(0, (_kbTree.starred || 0) + (data.starred ? 1 : -1));
    kbRenderCounts();
  }
  var card = document.querySelector('.kb-item[data-path="' + CSS.escape(item.path) + '"]');
  if (card) {
    var btn = card.querySelector('.kb-star');
    if (btn) {
      btn.classList.toggle('is-on', data.starred);
      btn.setAttribute('aria-pressed', data.starred ? 'true' : 'false');
      btn.setAttribute('aria-label', data.starred ? '取消收藏' : '收藏');
      btn.setAttribute('title', data.starred ? '取消收藏' : '收藏');
      var glyph = btn.querySelector('.kb-star-glyph');
      var label = btn.querySelector('.kb-star-text');
      if (glyph) glyph.textContent = data.starred ? '★' : '☆';
      if (label) label.textContent = data.starred ? '已收藏' : '收藏';
      if (!glyph) btn.textContent = data.starred ? '★' : '☆';
    }
  }
  if (kbState.view === 'starred' && !data.starred) kbLoad();
  showToast(data.starred ? '已加入收藏' : '已取消收藏', 'success');
}

function kbMarkRead(item, path) {
  if (!item || item.read) return Promise.resolve();
  item.read = true;
  if (_kbTree && _kbTree.unread > 0) {
    _kbTree.unread -= 1;
    kbRenderCounts();
  }
  var card = document.querySelector('.kb-item[data-path="' + CSS.escape(path) + '"]');
  if (card) {
    card.classList.remove('is-unread');
    var state = card.querySelector('.kb-item-state');
    if (state) state.textContent = '已读';
  }
  return kbSetState(path, { read: true });
}

// ---------- 详情抽屉 ----------

function kbOpenDrawer(index) {
  kbOpenItem(_kbItems[index]);
}

function kbOpenItem(item) {
  if (!item) return;
  _kbExtraItems[item.path] = item;
  _kbDrawerPath = item.path;
  var drawer = kbEl('kb-drawer');
  if (!drawer) return;
  drawer.classList.remove('bl-hidden');
  if (document.activeElement && document.activeElement !== document.body) {
    _kbDrawerReturnFocus = document.activeElement;
  }
  kbFillDrawer(item);
  kbLoadDetail(item.path);
  var wasRead = !!item.read;
  kbMarkRead(item, item.path).then(function () {
    if (!wasRead) {
      kbUndoToast('已标记为已读：' + item.title, function () {
        return kbSetState(item.path, { read: false });
      });
    }
  });
  var panel = drawer.querySelector('.kb-drawer-panel');
  if (panel) panel.focus();
}

function kbFillDrawer(item, detail) {
  var kicker = kbEl('kb-drawer-kicker');
  var title = kbEl('kb-drawer-title');
  var meta = kbEl('kb-drawer-meta');
  var actions = kbEl('kb-drawer-actions');
  var body = kbEl('kb-drawer-body');
  if (kicker) {
    var byAi = !!item.category_ai;
    var kickerTitle = byAi ? 'AI 分类' : '规则分类';
    if (byAi && item.category_rule && item.category_rule !== item.category_ai) {
      kickerTitle += '（规则原判为 ' + item.category_rule + '）';
    }
    kicker.innerHTML = '<span class="kb-badge kb-badge-' + kbCatSlug(item.category) + '" title="' + escAttr(kickerTitle) + '">' +
      esc(item.category) + '</span>' + (item.series ? '<span class="kb-item-series">' + esc(item.series) + '</span>' : '');
  }
  if (title) title.textContent = item.title;
  if (meta) {
    var metaParts = [];
    if (item.date) metaParts.push('<span>' + kbFmtDate(item.date) + '</span>');
    metaParts.push('<span>' + kbFmtSize(item.size) + '</span>');
    metaParts.push('<span>' + esc(item.doc_kind === 'doc'
      ? ('投喂 · ' + (item.source || 'ingest'))
      : item.path) + '</span>');
    if (item.created_at) metaParts.push('<span title="首次进入索引">入库 ' + kbFmtDate(String(item.created_at).slice(0, 10)) + '</span>');
    if (item.updated_at && String(item.updated_at).slice(0, 10) !== String(item.created_at || '').slice(0, 10)) {
      metaParts.push('<span title="最近一次索引更新">更新 ' + kbFmtDate(String(item.updated_at).slice(0, 10)) + '</span>');
    }

    meta.innerHTML = metaParts.join('');
  }
  var source = detail || item;
  if (actions) {
    var isPublic = !!item.public;
    var isDoc = item.doc_kind === 'doc';
    // v1.0 起报告都是 doc/<uid>，所以「公开」不能再按 doc/报告 二选一：
    // HTML 正文（有 blob 且是 .html/.htm）才可公开；PDF/Word 这类只给下载。
    var canPublish = !isDoc || (!!item.blob_sha && /\.html?$/i.test(item.path || ''));
    var publishBtns = canPublish
      ? '<button type="button" class="kb-btn kb-btn-ghost' + (isPublic ? ' is-on' : '') + '" id="kb-drawer-public" ' +
        'aria-pressed="' + (isPublic ? 'true' : 'false') + '" onclick="kbDrawerTogglePublic()" ' +
        'title="公开后可用外链分享，无需 DSH 账号">' + (isPublic ? '◉ 已公开' : '◌ 公开') + '</button>' +
        (isPublic ? '<button type="button" class="kb-btn kb-btn-ghost" id="kb-drawer-copy" onclick="kbCopyPublicLink()">复制链接</button>' : '')
      : '';
    var moreItems = '';
    if (isDoc && item.blob_sha) {
      moreItems += '<a class="kb-menu-item" role="menuitem" href="' +
        escAttr(API + '/kb/blob/' + item.blob_sha + '?download=1') +
        '" target="_blank" rel="noopener">下载原件</a>';
    }
    if (isPublic) {
      moreItems += '<button type="button" role="menuitem" class="kb-menu-item" id="kb-drawer-copy" ' +
        'onclick="kbCopyPublicLink()">复制公开链接</button>';
    }
    if (item.series) {
      moreItems += '<button type="button" role="menuitem" class="kb-menu-item" onclick="kbDrawerDiff()">对比上一期</button>';
    }
    moreItems += '<button type="button" role="menuitem" class="kb-menu-item" onclick="kbDrawerMarkRead()">' +
      (item.read ? '标记为未读' : '标记为已读') + '</button>';

    actions.innerHTML =
      '<a class="kb-btn kb-btn-primary" href="' + escAttr(item.url || ('reports/' + item.path)) + '" target="_blank" rel="noopener">打开原文 ↗</a>' +
      '<button type="button" class="kb-btn kb-btn-ghost' + (item.starred ? ' is-on' : '') + '" id="kb-drawer-star" aria-pressed="' +
        (item.starred ? 'true' : 'false') + '" onclick="kbDrawerToggleStar()">' +
        (item.starred ? '★ 已收藏' : '☆ 收藏') + '</button>' +
      '<button type="button" class="kb-btn kb-btn-ghost' + (item.later ? ' is-on' : '') + '" id="kb-drawer-later" ' +
        'aria-pressed="' + (item.later ? 'true' : 'false') + '" onclick="kbDrawerToggleLater()" ' +
        'title="看过了，但想晚点再回来读">' + (item.later ? '◉ 稍后读' : '◷ 稍后读') + '</button>' +
      publishBtns +
      // 次要操作收进 ⋯：抽屉里挂 7 个按钮只会让人挑花眼
      '<div class="kb-menu-wrap kb-drawer-more">' +
        '<button type="button" class="kb-iconbtn" id="kb-drawer-btn" aria-haspopup="menu" aria-expanded="false" ' +
          'aria-label="更多操作" title="更多操作" onclick="kbMenuToggle(\'drawer\')">⋯</button>' +
        '<div class="kb-menu bl-hidden" id="kb-menu-drawer" role="menu" aria-label="更多操作">' + moreItems + '</div>' +
      '</div>';
  }
  if (body) {
    body.innerHTML = kbDrawerBodyHtml(item, source);
  }
}

async function kbLoadDetail(path) {
  // 每段单独 encodeURIComponent 就够了；外层再套 encodeURI 会把 % 变成 %25，
  // 中文文件名（如 20221214/blog-Git基本操作.html）就会 404。
  var data = await safeFetch(API + '/kb/report/' + path.split('/').map(encodeURIComponent).join('/'));
  if (!data || !data.item) return;
  var item = kbFindItem(path);
  if (item) {
    item.summary = data.item.summary || item.summary;
    item.preview = data.item.preview || '';
  }
  if (_kbDrawerPath === path) kbFillDrawer(item || data.item, data.item);
}

/** 抽屉里的「对比上一期」：先关抽屉，否则模态会被压在抽屉下面。 */
function kbDrawerDiff() {
  var path = _kbDrawerPath;
  kbMenuClose();
  kbCloseDrawer();
  if (path) kbDiffOpen(path);
}

async function kbDrawerToggleLater() {
  var item = kbFindItem(_kbDrawerPath);
  if (!item) return;
  var next = !item.later;
  var data = await kbSetState(item.path, { later: next });
  if (!data) { showToast('稍后读状态没有保存成功', 'error'); return; }
  item.later = next;
  if (_kbTree) _kbTree.later = Math.max(0, (_kbTree.later || 0) + (next ? 1 : -1));
  kbRenderCounts();
  kbFillDrawer(item, { preview: item.preview });
  if (kbState.view === 'later' && !next) kbLoad();
  showToast(next ? '已加入稍后读' : '已移出稍后读', 'success');
}

async function kbDrawerToggleStar() {
  var item = kbFindItem(_kbDrawerPath);
  if (!item) return;
  var data = await kbSetState(item.path, { starred: !item.starred });
  if (!data) return;
  item.starred = data.starred;
  if (_kbTree) _kbTree.starred = Math.max(0, (_kbTree.starred || 0) + (data.starred ? 1 : -1));
  kbRenderCounts();
  kbFillDrawer(item, { preview: item.preview });
  kbLoad();
}

async function kbDrawerMarkRead() {
  var item = kbFindItem(_kbDrawerPath);
  if (!item) return;
  var next = !item.read;
  item.read = next;
  if (_kbTree) _kbTree.unread = Math.max(0, (_kbTree.unread || 0) + (next ? -1 : 1));
  kbRenderCounts();
  kbFillDrawer(item, { preview: item.preview });
  await kbSetState(item.path, { read: next });
  kbLoad();
}

function kbCloseDrawer() {
  var drawer = kbEl('kb-drawer');
  if (drawer) drawer.classList.add('bl-hidden');
  _kbLastClosedPath = _kbDrawerPath;
  _kbDrawerPath = '';
  // 焦点归还：优先回到打开抽屉的那张卡片，其次回到之前聚焦的元素。
  var card = _kbDrawerReturnFocus && document.contains(_kbDrawerReturnFocus)
    ? _kbDrawerReturnFocus
    : null;
  if (!card) {
    var path = _kbLastClosedPath;
    var idx = _kbItems.findIndex(function (item) { return item.path === path; });
    card = idx >= 0 ? document.querySelectorAll('.kb-item-open')[idx] : null;
  }
  _kbDrawerReturnFocus = null;
  if (card && typeof card.focus === 'function') card.focus();
}

// P1-1：抽屉打开时把 Tab / Shift+Tab 限制在抽屉内，并支持 Esc 关闭
function kbTrapDrawerKeys(event) {
  var drawer = kbEl('kb-drawer');
  if (!drawer || drawer.classList.contains('bl-hidden')) return;
  if (event.key === 'Escape') {
    event.preventDefault();
    // 抽屉在最上层：吃掉这次 Esc，别再让全局处理器把下面的模态层也关了。
    // 但抽屉里开着菜单时，先关菜单——否则按 Esc 会把整个抽屉关掉。
    event.stopImmediatePropagation();
    if (kbMenuIsOpen()) { kbMenuClose(); return; }
    kbCloseDrawer();
    return;
  }
  if (event.key !== 'Tab') return;
  var focusables = Array.prototype.slice.call(drawer.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
  )).filter(function (el) { return el.offsetParent !== null; });
  if (!focusables.length) return;
  var first = focusables[0], last = focusables[focusables.length - 1];
  if (event.shiftKey && (document.activeElement === first || document.activeElement === drawer)) {
    event.preventDefault(); last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault(); first.focus();
  }
}


function kbDrawerSourceHtml(item) {
  var cred = kbCredValue(item.source_credibility);
  var scope = item.source_scope || '';
  var facts = [];
  if (item.channel) facts.push('<span class="kb-source-fact">渠道：' + esc(item.channel) + '</span>');
  else if (item.source) facts.push('<span class="kb-source-fact">入库方式：' + esc(item.source) + '</span>');
  var rawUrl = String(item.source_url || '');
  if (/^https?:\/\//i.test(rawUrl)) {
    facts.push('<a class="kb-source-fact kb-source-link" href="' + escAttr(rawUrl) +
      '" target="_blank" rel="noopener">原始链接 ↗</a>');
  }
  var options = KB_CRED_LEVELS.map(function (level) {
    return '<option value="' + level + '"' + (level === cred ? ' selected' : '') + '>' +
      esc(KB_CREDIBILITY[level].label) + '</option>';
  }).join('');
  return '<section class="kb-source-meta" aria-label="来源可信度与适用范围">' +
    '<div class="kb-source-meta-head">' +
      '<span class="kb-source-meta-title">来源可信度</span>' +
      '<span class="kb-trust-tag kb-trust-' + cred + '" id="kb-source-cred-tag" title="' +
        escAttr(kbCredHint(cred)) + '">' + esc(kbCredLabel(cred)) + '</span>' +
    '</div>' +
    (facts.length ? '<div class="kb-source-facts">' + facts.join('') + '</div>' : '') +
    '<div class="kb-source-edit">' +
      '<label class="kb-source-field" for="kb-drawer-credibility"><span>等级</span>' +
        '<select id="kb-drawer-credibility" class="kb-source-select">' + options + '</select></label>' +
      '<label class="kb-source-field kb-source-field-scope" for="kb-drawer-scope"><span>适用范围</span>' +
        '<input id="kb-drawer-scope" class="kb-source-input" type="text" maxlength="160" value="' +
          escAttr(scope) + '" placeholder="如：仅 2026-01 A 股；作者观点"></label>' +
      '<button type="button" class="kb-btn kb-btn-ghost kb-source-save" id="kb-source-save" ' +
        'onclick="kbSaveSourceMeta()">保存</button>' +
    '</div>' +
    '<p class="kb-source-hint">高：一手/官方或已核对 · 中：转述/分析 · 低：观点/社区 · 未标：尚未判断</p>' +
    '<p class="kb-source-hint kb-source-error" id="kb-source-error" role="status" aria-live="polite"></p>' +
  '</section>';
}

async function kbSaveSourceMeta() {
  var path = _kbDrawerPath;
  if (!path) return;
  var credEl = kbEl('kb-drawer-credibility');
  var scopeEl = kbEl('kb-drawer-scope');
  var save = kbEl('kb-source-save');
  var errEl = kbEl('kb-source-error');
  if (!credEl || !scopeEl) return;
  if (save) { save.disabled = true; save.textContent = '保存中…'; }
  if (errEl) errEl.textContent = '';
  var data = await safeFetch(API + '/kb/source-meta', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      path: path,
      source_credibility: credEl.value,
      source_scope: scopeEl.value
    })
  });
  if (save) { save.disabled = false; save.textContent = '保存'; }
  if (!data || !data.ok) {
    if (errEl) errEl.textContent = '没有保存成功，请重试。';
    return;
  }
  var target = kbFindItem(path);
  if (target) {
    target.source_credibility = data.source_credibility;
    target.source_scope = data.source_scope;
  }
  var extra = _kbExtraItems[path];
  if (extra) {
    extra.source_credibility = data.source_credibility;
    extra.source_scope = data.source_scope;
  }
  credEl.value = data.source_credibility;
  scopeEl.value = data.source_scope;
  var tag = kbEl('kb-source-cred-tag');
  if (tag) {
    tag.className = 'kb-trust-tag kb-trust-' + data.source_credibility;
    tag.textContent = kbCredLabel(data.source_credibility);
    tag.title = kbCredHint(data.source_credibility);
  }
  showToast('来源可信度已保存', 'success');
  kbLoadTree();
  kbLoad();
}

function kbDrawerBodyHtml(item, source) {
  var trustItem = (source && source.path) ? source : item;
  var parts = [kbDrawerSourceHtml(trustItem)];
  var hasAi = !!(item.summary_ai);
  if (hasAi) {
    parts.push('<div class="kb-ai-block">' +
      '<div class="kb-ai-head"><span class="kb-ai-mark">AI</span><span>结构化摘要</span></div>' +
      '<p class="kb-drawer-summary">' + kbHighlight(item.summary_ai, kbState.q) + '</p>');
    var points = item.key_points || [];
    if (points.length) {
      parts.push('<ul class="kb-points">' + points.map(function (point) {
        return '<li>' + esc(point) + '</li>';
      }).join('') + '</ul>');
    }
    parts.push('</div>');
    if ((item.tags || []).length) parts.push(kbTagChips(item.tags, 'kb-drawer-tags'));
    var entities = (item.entities || []).slice(0, 12);
    if (entities.length) {
      parts.push('<div class="kb-entities">' + entities.map(function (entity) {
        return '<span class="kb-entity"><i>' + esc(entity.type || '主题') + '</i>' + esc(entity.name) + '</span>';
      }).join('') + '</div>');
    }
    parts.push('<p class="kb-drawer-hint">以上由 AI 从正文抽取；原文信息以此为准。</p>');
  } else {
    var text = (source && source.preview) || (source && source.snippet) || item.snippet || item.summary || '';
    parts.push('<p class="kb-drawer-summary">' + kbHighlight(text, kbState.q) + '</p>');
    parts.push('<p class="kb-drawer-hint">还没有 AI 摘要。</p>' +
      '<button type="button" class="kb-btn kb-btn-ghost" id="kb-drawer-enrich" ' +
      'onclick="kbEnrichOne()">生成 AI 摘要</button>');
  }
  return parts.join('');
}

async function kbEnrichOne() {
  var item = kbFindItem(_kbDrawerPath);
  if (!item) return;
  var button = kbEl('kb-drawer-enrich');
  if (button) { button.disabled = true; button.textContent = '生成中…'; }
  var data = await safeFetch(API + '/kb/enrich', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ path: item.path })
  });
  if (!data || !data.ok) {
    if (button) { button.disabled = false; button.textContent = '生成 AI 摘要'; }
    showToast((data && data.error) || 'AI 摘要生成失败');
    return;
  }
  await kbLoadDetail(item.path);
  showToast('AI 摘要已生成');
  kbLoad();
}

// ---------- P3：AI 问答（RAG） ----------

var KB_QA_SESSION_KEY = 'kb:qa-session';
var KB_QA_THREAD_KEY = 'kb:qa-thread';
var _kbQaSession = '';
var _kbAskThread = [];
var _kbAskCand = null;
var _kbAskEpoch = 0;
var _kbAskAbort = null;
var _kbAskTimer = null;
var _kbAskStartedAt = 0;
var _kbAskLast = null;
var _kbAskQuestion = '';

function kbQaNewId() {
  try {
    if (window.crypto && window.crypto.randomUUID) return 's-' + window.crypto.randomUUID();
  } catch (error) {}
  return 's-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
}

function kbQaSessionLoad() {
  try {
    var raw = window.localStorage.getItem(KB_QA_SESSION_KEY);
    if (raw && typeof raw === 'string') return raw.slice(0, 80);
  } catch (error) {}
  return '';
}

function kbQaSessionEnsure() {
  if (!_kbQaSession) _kbQaSession = kbQaSessionLoad() || kbQaNewId();
  try { window.localStorage.setItem(KB_QA_SESSION_KEY, _kbQaSession); } catch (error) {}
  return _kbQaSession;
}

function kbQaSessionSet(sessionId) {
  _kbQaSession = String(sessionId || '').slice(0, 80) || kbQaNewId();
  try { window.localStorage.setItem(KB_QA_SESSION_KEY, _kbQaSession); } catch (error) {}
}

/** 后端 / 本地缓存的一轮问答统一成内部结构，渲染只认这一种。 */
function kbAskTurnFromData(item) {
  item = item || {};
  var trace = item.trace && typeof item.trace === 'object' ? item.trace : null;
  var check = item.citation_check && typeof item.citation_check === 'object'
    ? item.citation_check
    : ((trace && trace.citation_check) || null);
  var cacheKind = String(item.cache_kind || item.cached_cache_kind || '');
  return {
    id: item.id !== undefined && item.id !== null && Number(item.id) > 0 ? Number(item.id) : null,
    question: String(item.question || ''),
    answer: String(item.answer || ''),
    scope: item.scope || 'all',
    filters: item.filters && typeof item.filters === 'object' ? item.filters : {},
    citations: Array.isArray(item.citations) ? item.citations : [],
    related: Array.isArray(item.related) ? item.related : [],
    assembly: item.assembly && typeof item.assembly === 'object' ? item.assembly : null,
    trace: trace,
    citation_check: check,
    model: String(item.model || ''),
    cached: !!item.cached || cacheKind === 'cache' || cacheKind === 'faq' || cacheKind === 'qa_card',
    cache_kind: cacheKind,
    feedback: Number(item.feedback || 0),
    created_at: String(item.created_at || ''),
    empty: !!item.empty || !!item.empty_reason ||
      !!(trace && (trace.empty || trace.source === 'empty')),
    empty_reason: String(item.empty_reason || ''),
    pending: !!item.pending,
    error: String(item.error || ''),
  };
}

function kbAskCompactCitation(cite) {
  if (!cite || typeof cite !== 'object') return null;
  var out = {
    n: cite.n,
    title: cite.title,
    path: cite.path,
    kind: cite.kind,
    date: cite.date,
    stale: !!cite.stale,
    summary: cite.summary ? String(cite.summary).slice(0, 280) : '',
  };
  if (cite.block && cite.block.ord !== undefined) out.block = { ord: cite.block.ord };
  return out;
}

/** 只把最近 20 轮写进 localStorage，答案与引用都截断，避免撑爆配额。 */
function kbAskThreadSave() {
  if (!_kbQaSession) return;
  var turns = _kbAskThread.filter(function (turn) { return !turn.pending; }).slice(-20).map(function (turn) {
    return {
      id: turn.id,
      question: String(turn.question || '').slice(0, 2000),
      answer: String(turn.answer || '').slice(0, 12000),
      scope: turn.scope,
      filters: turn.filters || {},
      citations: (turn.citations || []).slice(0, 20).map(kbAskCompactCitation).filter(Boolean),
      related: (turn.related || []).slice(0, 10),
      assembly: turn.assembly || null,
      trace: turn.trace || null,
      citation_check: turn.citation_check || null,
      model: turn.model || '',
      cached: !!turn.cached,
      cache_kind: turn.cache_kind || '',
      feedback: Number(turn.feedback || 0),
      created_at: turn.created_at || '',
      empty: !!turn.empty,
      empty_reason: turn.empty_reason || '',
    };
  });
  kbWriteStore(KB_QA_THREAD_KEY, { session_id: _kbQaSession, turns: turns });
}

function kbAskSyncLast() {
  var latest = _kbAskThread.length ? _kbAskThread[_kbAskThread.length - 1] : null;
  if (!latest) { _kbAskLast = null; _kbAskQuestion = ''; return; }
  _kbAskQuestion = latest.question || '';
  _kbAskLast = {
    question: latest.question || '',
    scope: latest.scope || 'all',
    answer: latest.answer || '',
    sources: latest.citations || [],
    citations: latest.citations || [],
    assembly: latest.assembly || null,
    trace: latest.trace || null,
    citation_check: latest.citation_check || null,
    turn_id: latest.id || null,
    cached: !!latest.cached,
    cache_kind: latest.cache_kind || '',
    empty: !!latest.empty,
    empty_reason: latest.empty_reason || '',
    model: latest.model || '',
    filters: latest.filters || {},
  };
}

async function kbAskRestoreFromServer() {
  if (!_kbQaSession) return;
  var sessionId = _kbQaSession;
  var epoch = _kbAskEpoch;
  var hadTurns = _kbAskThread.length;
  try {
    var response = await fetch(API + '/kb/qa/turns?session_id=' + encodeURIComponent(sessionId) + '&limit=100');
    if (!response.ok) return;
    var data = await response.json();
    if (!data || !data.ok || !Array.isArray(data.turns) || !data.turns.length) return;
    if (sessionId !== _kbQaSession || epoch !== _kbAskEpoch) return;
    if (_kbAskThread.length !== hadTurns) return;
    if (_kbAskThread.some(function (turn) { return turn.pending; })) return;
    _kbAskThread = data.turns.map(kbAskTurnFromData);
    kbAskSyncLast();
    kbAskRenderThread();
    kbAskThreadSave();
  } catch (error) { /* 后台恢复失败不影响当前线程 */ }
}

function kbAskInit() {
  var hadSession = !!kbQaSessionLoad();
  kbQaSessionEnsure();
  var cached = null;
  try {
    var raw = window.localStorage.getItem(KB_QA_THREAD_KEY);
    cached = raw ? JSON.parse(raw) : null;
  } catch (error) { cached = null; }
  var restored = false;
  if (cached && cached.session_id === _kbQaSession && Array.isArray(cached.turns) && cached.turns.length) {
    _kbAskThread = cached.turns.map(kbAskTurnFromData);
    kbAskSyncLast();
    kbAskRenderThread();
    restored = true;
  }
  if (restored || hadSession) kbAskRestoreFromServer();
  kbAskUpdateThreadBar();
}

function kbAskUpdateThreadBar() {
  var state = kbEl('kb-ask-thread-state');
  if (!state) return;
  if (!_kbAskThread.length) { state.textContent = ''; return; }
  if (_kbAskThread.some(function (turn) { return turn.pending; })) {
    state.textContent = '正在生成…';
    return;
  }
  state.textContent = '当前对话 ' + _kbAskThread.length + ' 轮';
}

function kbAskSetScope(scope) {
  if (!KB_ASK_SCOPES[scope]) return false;
  var select = kbEl('kb-ask-scope');
  if (!select) return false;
  select.value = scope;
  kbAskScopeSync();
  return true;
}

function kbBindAskBridge() {
  window.addEventListener('message', function (event) {
    if (event.origin !== window.location.origin) return;
    var data = event.data;
    if (!data || data.type !== 'kb-ask') return;
    kbAskOpenFromBridge(String(data.question || ''), data.scope ? String(data.scope) : 'graph');
  });
}

function kbAskOpenFromBridge(question, scope) {
  if (_kbExplore) kbCloseExplore();
  kbAskOpen();
  if (scope) kbAskSetScope(scope);
  var input = kbEl('kb-ask-input');
  if (input && typeof question === 'string' && question) {
    input.value = question;
    kbAskGrow();
  }
  if (input) {
    input.focus();
    try { input.setSelectionRange(input.value.length, input.value.length); } catch (error) {}
  }
  var hint = kbEl('kb-ask-hint');
  if (hint && question) hint.textContent = '已从图谱带入问题 · 确认后点「提问」发送';
}

function kbAskApplyUrlParams() {
  var params;
  try { params = new URLSearchParams(window.location.search); } catch (error) { return; }
  var scope = params.get('scope') ? String(params.get('scope')) : '';
  var ask = params.get('ask') ? String(params.get('ask')) : '';
  if (!scope && !ask) return;
  kbAskOpen();
  if (scope) kbAskSetScope(scope);
  if (!ask) return;
  var input = kbEl('kb-ask-input');
  if (input) {
    input.value = ask;
    kbAskGrow();
    input.focus();
    try { input.setSelectionRange(input.value.length, input.value.length); } catch (error) {}
  }
  var hint = kbEl('kb-ask-hint');
  if (hint) hint.textContent = '已从链接带入问题 · 确认后点「提问」发送';
}

function kbAskNewChat() {
  _kbAskEpoch += 1;
  if (_kbAskAbort) _kbAskAbort.abort();
  kbAskResetControls();
  _kbAskThread = [];
  _kbAskCand = null;
  _kbAskLast = null;
  _kbAskQuestion = '';
  kbQaSessionSet(kbQaNewId());
  kbAskThreadSave();
  var result = kbEl('kb-ask-result');
  if (result) { result.classList.add('bl-hidden'); result.innerHTML = ''; }
  var hints = kbEl('kb-ask-hints');
  if (hints) hints.classList.remove('bl-hidden');
  var input = kbEl('kb-ask-input');
  if (input) input.value = '';
  var hint = kbEl('kb-ask-hint');
  if (hint) hint.textContent = '';
  kbAskUpdateThreadBar();
  if (input) input.focus();
}

function kbAskCacheLabel(turn) {
  var kind = String((turn && turn.cache_kind) || '');
  var source = turn && turn.trace && turn.trace.source ? String(turn.trace.source) : '';
  if (kind === 'faq' || kind === 'qa_card' || source === 'qa_card') return '问答卡命中';
  if ((turn && turn.cached) || kind === 'cache' || source === 'cache') return '缓存命中';
  return '';
}

function kbAskSourceBadgeHtml(turn) {
  var label = kbAskCacheLabel(turn);
  if (!label) return '';
  var cls = label.indexOf('问答卡') === 0 ? 'is-card' : 'is-cache';
  return '<div class="kb-ask-answer-meta"><span class="kb-ask-badge ' + cls + '">' +
    esc(label) + '</span><span class="kb-ask-badge-hint">未调用模型</span></div>';
}

function kbAskCitationCheckOf(turn) {
  var check = turn.citation_check || (turn.trace && turn.trace.citation_check) || null;
  if (check && typeof check === 'object') {
    return {
      cited: Array.isArray(check.cited) ? check.cited.map(Number) : [],
      invalid: Array.isArray(check.invalid) ? check.invalid.map(Number) : [],
    };
  }
  var cited = [];
  var re = /\[(\d+)\]/g;
  var match;
  var answer = String(turn.answer || '');
  while ((match = re.exec(answer))) {
    var n = Number(match[1]);
    if (cited.indexOf(n) < 0) cited.push(n);
  }
  var total = (turn.citations || []).length;
  var invalid = cited.filter(function (value) { return value < 1 || value > total; });
  return { cited: cited, invalid: invalid };
}

function kbAskCitationWarnHtml(turn) {
  if (turn.pending || turn.empty) return '';
  var check = kbAskCitationCheckOf(turn);
  if (check.invalid.length) {
    var labels = check.invalid.map(function (value) { return '[' + value + ']'; }).join('、');
    return '<p class="kb-ask-warn" role="note">引用校验提示：编号 ' + esc(labels) +
      ' 没有对应来源，请核对答案或重新生成。</p>';
  }
  var hasAnswer = String(turn.answer || '').trim().length > 0;
  if (hasAnswer && check.cited.length === 0) {
    return '<p class="kb-ask-warn" role="note">引用校验提示：回答没有标注来源编号，请回查原文或重新生成。</p>';
  }
  return '';
}

function kbAskTraceHtml(turn) {
  var trace = turn.trace;
  var steps = trace && Array.isArray(trace.steps) ? trace.steps : [];
  if (!trace || (!steps.length && !trace.source)) return '';
  var sourceLabel = '';
  if (trace.empty || trace.source === 'empty') sourceLabel = '证据不足，未生成结论';
  else if (trace.source === 'cache') sourceLabel = '缓存命中';
  else if (trace.source === 'qa_card') sourceLabel = '问答卡命中';
  else if (trace.source === 'model') sourceLabel = '模型作答';
  var head = '检索轨迹' + (steps.length ? ' · ' + steps.length + ' 步' : '') +
    (sourceLabel ? ' · ' + sourceLabel : '');
  var rows = steps.map(function (step, index) {
    step = step || {};
    return '<li class="kb-ask-trace-step"><span class="kb-ask-trace-index">' + (index + 1) + '</span>' +
      '<span class="kb-ask-trace-label">' + esc(step.label || '步骤') + '</span>' +
      (step.detail ? '<span class="kb-ask-trace-detail">' + esc(step.detail) + '</span>' : '') +
      '</li>';
  }).join('');
  return '<details class="kb-ask-trace"><summary>' + esc(head) + '</summary>' +
    (rows ? '<ol class="kb-ask-trace-steps">' + rows + '</ol>'
      : '<p class="kb-ask-trace-empty">（没有步骤明细）</p>') +
    '</details>';
}

function kbAskEmptyHtml(turn, index) {
  if (!turn.empty) return '';
  var reason = turn.empty_reason === 'no_evidence' ? '证据不足，未生成结论。' : '';
  var idxArg = typeof index === 'number' && isFinite(index) ? '(' + Number(index) + ')' : '()';
  return '<div class="kb-ask-empty" role="note">' +
    '<p class="kb-ask-empty-title">没有足够证据回答这个问题</p>' +
    (reason ? '<p class="kb-ask-empty-text">' + esc(reason) +
      '可以扩大检索范围、清除当前筛选，或去召回测试看看检索本身命中了什么。</p>' : '') +
    '<div class="kb-ask-exits">' +
      '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskExitExpand' + idxArg + '">扩大范围</button>' +
      '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskExitClearFilters' + idxArg + '">清除当前筛选</button>' +
      '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskExitRecall' + idxArg + '">去召回测试</button>' +
    '</div></div>';
}

function kbAskExitIndex(index) {
  if (typeof index === 'number' && isFinite(index) && index >= 0 && index < _kbAskThread.length) {
    return index;
  }
  return _kbAskThread.length - 1;
}

function kbAskExitExpand(index) {
  if (_kbAskAbort) { showToast('正在生成，先停止或稍后重试'); return; }
  var targetIndex = kbAskExitIndex(index);
  var last = _kbAskThread[targetIndex];
  if (!last || !last.question) return;
  kbAskSetScope('all');
  kbAskRun({ question: last.question, scope: 'all', refresh: true, replaceIndex: targetIndex });
}

function kbAskExitClearFilters(index) {
  if (_kbAskAbort) { showToast('正在生成，先停止或稍后重试'); return; }
  var targetIndex = kbAskExitIndex(index);
  var last = _kbAskThread[targetIndex];
  if (!last || !last.question) return;
  kbResetFilters();
  kbAskSetScope('all');
  kbAskRun({ question: last.question, scope: 'all', refresh: true, replaceIndex: targetIndex });
}

function kbAskExitRecall(index) {
  var targetIndex = kbAskExitIndex(index);
  var last = _kbAskThread[targetIndex];
  kbRecallOpen(last ? last.question : '');
}

function kbAskFindTurnById(turnId) {
  var id = Number(turnId);
  for (var i = 0; i < _kbAskThread.length; i++) {
    if (Number(_kbAskThread[i].id) === id) return _kbAskThread[i];
  }
  return null;
}

function kbAskUpdateFeedbackButtons(turn) {
  if (!turn || !turn.id) return;
  var id = String(turn.id);
  var nodes = document.querySelectorAll('#kb-ask-result .kb-ask-fb');
  for (var i = 0; i < nodes.length; i++) {
    var node = nodes[i];
    if (node.getAttribute('data-turn-id') !== id) continue;
    var value = Number(node.getAttribute('data-feedback'));
    var on = Number(turn.feedback || 0) === value;
    node.classList.toggle('is-on', on);
    node.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
}

async function kbAskFeedback(turnId, value, btn) {
  var turn = kbAskFindTurnById(turnId);
  if (!turn || !turn.id) { showToast('这条回答还没有保存，暂时不能反馈'); return; }
  var next = Number(turn.feedback || 0) === Number(value) ? 0 : Number(value);
  var nodes = document.querySelectorAll('#kb-ask-result .kb-ask-fb[data-turn-id="' + String(turn.id) + '"]');
  for (var i = 0; i < nodes.length; i++) nodes[i].disabled = true;
  var data = await safeFetch(API + '/kb/qa/feedback', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ turn_id: Number(turn.id), value: next }),
  });
  for (var j = 0; j < nodes.length; j++) nodes[j].disabled = false;
  if (!data) return;
  if (data.ok === false) { showToast(data.error || '反馈保存失败', 'error'); return; }
  turn.feedback = data.feedback !== undefined && data.feedback !== null ? Number(data.feedback) : next;
  kbAskSyncLast();
  kbAskUpdateFeedbackButtons(turn);
  kbAskThreadSave();
  if (turn.feedback) showToast(turn.feedback > 0 ? '已标记有用' : '已标记没用', 'success');
  else showToast('已取消反馈');
}

function kbAskFeedbackHtml(turn) {
  var tid = turn.id ? Number(turn.id) : 0;
  var feedback = Number(turn.feedback || 0);
  var up = feedback === 1;
  var down = feedback === -1;
  var disabled = tid ? '' : ' disabled aria-disabled="true"';
  var title = tid ? '' : ' title="这条回答尚未保存，暂时不能反馈"';
  var suffix = tid ? '' : '（回答未保存，暂不可用）';
  return '<div class="kb-ask-feedback" role="group" aria-label="回答反馈">' +
    '<span class="kb-ask-feedback-label">这个回答</span>' +
    '<button type="button" class="kb-ask-fb' + (up ? ' is-on' : '') + '" data-feedback="1"' +
      ' data-turn-id="' + (tid || '') + '" aria-pressed="' + (up ? 'true' : 'false') + '"' +
      ' aria-label="回答有用' + escAttr(suffix) + '"' + disabled + title +
      ' onclick="kbAskFeedback(' + (tid || 'null') + ', 1, this)">有用</button>' +
    '<button type="button" class="kb-ask-fb' + (down ? ' is-on' : '') + '" data-feedback="-1"' +
      ' data-turn-id="' + (tid || '') + '" aria-pressed="' + (down ? 'true' : 'false') + '"' +
      ' aria-label="回答没用' + escAttr(suffix) + '"' + disabled + title +
      ' onclick="kbAskFeedback(' + (tid || 'null') + ', -1, this)">没用</button>' +
    '</div>';
}

function kbAskAnswerBodyHtml(turn, index, latest) {
  if (turn.pending) {
    var pending = '';
    if (latest && _kbAskCand && _kbAskCand.index === index && _kbAskCand.html) pending += _kbAskCand.html;
    if (turn.answer) {
      pending += kbAskFormat(turn.answer, turn.citations, turn.question) +
        '<span class="kb-caret" aria-hidden="true"></span>';
    } else {
      pending += '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>' +
        '模型组织答案中（可随时停止）</div>';
    }
    return pending;
  }
  var answer = turn.answer || '';
  if (!answer && !turn.empty) return '';
  if (!answer && turn.empty) answer = '证据不足，未生成结论。';
  return kbAskFormat(answer, turn.citations, turn.question);
}

function kbAskThreadHtml() {
  var lastIndex = _kbAskThread.length - 1;
  return '<div class="kb-ask-thread" id="kb-ask-thread">' + _kbAskThread.map(function (turn, index) {
    var latest = index === lastIndex;
    var html = '<article class="kb-ask-turn' + (latest ? ' kb-ask-turn-latest' : '') + '"' +
      (turn.id ? ' data-turn-id="' + Number(turn.id) + '"' : '') + '>';
    html += '<div class="kb-ask-q"><span class="kb-ask-q-label">问</span>' +
      '<span class="kb-ask-q-text">' + esc(turn.question || '') + '</span></div>';
    var answerClass = latest ? 'kb-ask-answer' : 'kb-ask-turn-answer';
    var answerId = latest ? ' id="kb-ask-answer-latest"' : '';
    html += '<div class="' + answerClass + '"' + answerId + '>' +
      kbAskAnswerBodyHtml(turn, index, latest) + '</div>';
  if (!turn.pending) {
      html += kbAskSourceBadgeHtml(turn);
      var hasContent = !!(turn.answer || turn.empty || turn.error || (turn.question || '').trim());
      if (latest) {
        if (hasContent) html += kbAskActionsHtml(turn, index);
      } else {
        html += kbAskTurnActionsHtml(index);
      }
      html += kbAskFeedbackHtml(turn);
      html += kbAskTraceHtml(turn);
      html += kbAskCitationWarnHtml(turn);
      html += kbAskAssemblyHtml(turn.assembly, turn.scope, turn.citations, !latest);
      html += kbAskCiteList(turn.citations, true, turn.question);
      html += kbAskRelatedList(turn.related, turn.question);
      if (turn.empty) html += kbAskEmptyHtml(turn, index);
      if (turn.error) html += '<p class="kb-ask-error">' + esc(turn.error) + '</p>';
    }
    html += '</article>';
    return html;
  }).join('') + '</div>';
}

function kbAskScrollToEnd() {
  var result = kbEl('kb-ask-result');
  if (result) result.scrollTop = result.scrollHeight;
}

function kbAskRenderThread() {
  var result = kbEl('kb-ask-result');
  if (!result) return;
  if (!_kbAskThread.length) {
    result.classList.add('bl-hidden');
    result.innerHTML = '';
    var hints = kbEl('kb-ask-hints');
    if (hints) hints.classList.remove('bl-hidden');
    kbAskUpdateThreadBar();
    return;
  }
  var hintList = kbEl('kb-ask-hints');
  if (hintList) hintList.classList.add('bl-hidden');
  result.classList.remove('bl-hidden');
  result.innerHTML = kbAskThreadHtml();
  kbAskUpdateThreadBar();
  kbAskScrollToEnd();
}

function kbAskUpdateLiveAnswer() {
  var pendingIndex = -1;
  for (var i = 0; i < _kbAskThread.length; i++) {
    if (_kbAskThread[i] && _kbAskThread[i].pending) { pendingIndex = i; break; }
  }
  if (pendingIndex < 0) return;
  var turn = _kbAskThread[pendingIndex];
  var isLatest = pendingIndex === _kbAskThread.length - 1;
  var node = isLatest ? kbEl('kb-ask-answer-latest') : null;
  if (!node) {
    // 旧空态轮被重新生成时不在线程末尾，也要按索引找到它自己的答案容器。
    var turnNodes = document.querySelectorAll('#kb-ask-result .kb-ask-turn');
    var article = turnNodes[pendingIndex] || null;
    node = article ? article.querySelector('.kb-ask-answer, .kb-ask-turn-answer') : null;
  }
  if (!node) { kbAskRenderThread(); return; }
  if (!turn.answer) return;
  node.innerHTML = kbAskFormat(turn.answer, turn.citations, turn.question) +
    '<span class="kb-caret" aria-hidden="true"></span>';
  if (isLatest) kbAskScrollToEnd();
}

function kbAskOpen(prefill) {
  var panel = kbEl('kb-ask');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  var app = document.querySelector('.kb-app');
  if (app) app.classList.remove('rail-off');
  var rail = kbEl('kb-rail');
  if (rail) rail.classList.add('is-open');   // 窄屏下右栏是浮层
  document.body.classList.add('rail-open');
  var btn = kbEl('kb-ask-btn');
  if (btn) btn.setAttribute('aria-expanded', 'true');
  var input = kbEl('kb-ask-input');
  if (input && typeof prefill === 'string' && prefill) input.value = prefill;
  if (input) { input.focus(); input.select(); }
}

// 点抽屉外面收起（伪元素背板点不到，用 document 代理）
document.addEventListener('click', function (event) {
  if (!document.body.classList.contains('is-filter-open')) return;
  var side = kbEl('kb-side');
  var btn = kbEl('kb-filter-btn');
  if (!side) return;
  if (side.contains(event.target) || (btn && btn.contains(event.target))) return;
  kbToggleFilters(false);
});

/** 窄屏：侧栏是抽屉式的筛选面板，默认收起。 */
function kbToggleFilters(force) {
  var open = typeof force === 'boolean' ? force : !document.body.classList.contains('is-filter-open');
  document.body.classList.toggle('is-filter-open', open);
  var btn = kbEl('kb-filter-btn');
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}

// ---------- 顶部菜单（添加 / 更多） ----------
// 工具栏从 11 个控件收到 4 个：搜索、问 AI、添加、更多。低频率动作进这里，不占常驻位置。

function kbMenuIsOpen() {
  var panels = document.querySelectorAll('.kb-menu');
  for (var i = 0; i < panels.length; i++) {
    if (!panels[i].classList.contains('bl-hidden')) return true;
  }
  return false;
}

function kbMenuClose() {
  ['add', 'more', 'drawer'].forEach(function (name) {
    var panel = kbEl('kb-menu-' + name);
    var btn = kbEl('kb-' + name + '-btn');
    if (panel) panel.classList.add('bl-hidden');
    if (btn) btn.setAttribute('aria-expanded', 'false');
  });
}

function kbMenuToggle(name) {
  var panel = kbEl('kb-menu-' + name);
  var btn = kbEl('kb-' + name + '-btn');
  if (!panel || !btn) return;
  var willOpen = panel.classList.contains('bl-hidden');
  kbMenuClose();
  if (!willOpen) return;
  panel.classList.remove('bl-hidden');
  btn.setAttribute('aria-expanded', 'true');
  // 菜单贴着视口右缘展开：打开后如果左边溢出就翻到左边（窄屏时尤其明显）。
  panel.classList.toggle('is-flip', panel.getBoundingClientRect().left < 8);
}

document.addEventListener('click', function (event) {
  if (!kbMenuIsOpen()) return;
  var target = event.target;
  if (target && target.closest && target.closest('.kb-menu, #kb-add-btn, #kb-more-btn, #kb-drawer-btn')) return;
  kbMenuClose();
});

/** 右栏常开：按钮只负责「打开并聚焦」，收起走面板自己的 ✕。 */
// ---------- 模态层：回顾 / 周报 / 整理 / 对比 / 剪藏 / 投喂 / 模型 ----------
// 统一用 .kb-modal-panel 包在 #kb-modals 里；打开一个自动关掉其它，Esc / 点遮罩关闭。
var _kbModalObserver = null;

function kbModalsInit() {
  var layer = kbEl('kb-modals');
  if (!layer || _kbModalObserver) return;
  var panels = Array.prototype.slice.call(layer.querySelectorAll('.kb-modal-panel'));
  if (!panels.length) return;
  var sync = function () {
    var anyOpen = panels.some(function (panel) { return !panel.classList.contains('bl-hidden'); });
    layer.classList.toggle('bl-hidden', !anyOpen);
  };
  _kbModalObserver = new MutationObserver(function (records) {
    records.forEach(function (record) {
      var panel = record.target;
      if (panel.classList.contains('bl-hidden')) return;
      panels.forEach(function (other) { if (other !== panel) other.classList.add('bl-hidden'); });
      var stack = layer.querySelector('.kb-modal-stack');
      if (stack) stack.scrollTop = 0;
      var focusTarget = panel.querySelector('input:not([type="hidden"]), textarea, select, button');
      if (focusTarget) setTimeout(function () { try { focusTarget.focus(); } catch (err) {} }, 30);
    });
    sync();
  });
  panels.forEach(function (panel) {
    _kbModalObserver.observe(panel, { attributes: true, attributeFilter: ['class'] });
  });
  sync();
}

function kbModalsClose() {
  var layer = kbEl('kb-modals');
  if (!layer) return;
  Array.prototype.forEach.call(layer.querySelectorAll('.kb-modal-panel'), function (panel) {
    panel.classList.add('bl-hidden');
  });
  layer.classList.add('bl-hidden');
}

function kbModalsOpen() {
  var layer = kbEl('kb-modals');
  if (!layer) return false;
  return !layer.classList.contains('bl-hidden');
}

function kbAskToggle() {
  var panel = kbEl('kb-ask');
  if (!panel) return;
  var app = document.querySelector('.kb-app');
  var rail = kbEl('kb-rail');
  var hidden = panel.classList.contains('bl-hidden') ||
    (app && app.classList.contains('rail-off')) ||
    (rail && !rail.classList.contains('is-open') && window.matchMedia('(max-width: 1180px)').matches);
  if (hidden) kbAskOpen();
  else { var input = kbEl('kb-ask-input'); if (input) input.focus(); }
}

function kbAskClose() {
  var panel = kbEl('kb-ask');
  if (panel) panel.classList.add('bl-hidden');
  var app = document.querySelector('.kb-app');
  if (app) app.classList.add('rail-off');
  var rail = kbEl('kb-rail');
  if (rail) rail.classList.remove('is-open');
  document.body.classList.remove('rail-open');
  var btn = kbEl('kb-ask-btn');
  if (btn) btn.setAttribute('aria-expanded', 'false');
}

function kbAskRender(html) {
  var result = kbEl('kb-ask-result');
  if (!result) return;
  result.classList.remove('bl-hidden');
  result.innerHTML = html;
}

// ---------- 问答范围 / 证据装配 ----------
var KB_ASK_SCOPES = {
  all: { label: '全部知识', desc: '报告 + Wiki + 图谱' },
  current: { label: '当前筛选', desc: '按左侧筛选限定报告' },
  reports: { label: '仅报告', desc: '所有报告原文' },
  wiki: { label: '仅 Wiki', desc: 'LLM Wiki 文章' },
  graph: { label: '仅图谱', desc: '图谱节点与页面' },
};

function kbAskScopeValue() {
  var select = kbEl('kb-ask-scope');
  var value = select ? select.value : 'all';
  return KB_ASK_SCOPES[value] ? value : 'all';
}

function kbAskScopeLabel(scope) {
  return (KB_ASK_SCOPES[scope] || KB_ASK_SCOPES.all).label;
}

function kbAskKindLabel(kind) {
  if (kind === 'article') return 'Wiki';
  if (kind === 'node') return '图谱';
  if (kind === 'report') return '报告';
  return '';
}

function kbAskFilters() {
  return {
    category: kbState.category || '',
    series: kbState.series || '',
    date_from: kbState.date || kbState.dateFrom || '',
    date_to: kbState.date || kbState.dateTo || '',
    view: kbState.view || 'all',
    tag: kbState.tag || '',
    channel: kbState.channel || '',
    credibility: kbState.credibility || '',
  };
}

function kbAskFilterLabels(filters) {
  filters = filters || {};
  var labels = [];
  if (filters.category) labels.push(filters.category);
  if (filters.channel) labels.push('来源：' + filters.channel);
  if (filters.credibility) labels.push('可信度：' + kbCredLabel(filters.credibility));
  if (filters.series) labels.push('系列：' + filters.series);
  if (filters.tag) labels.push('#' + filters.tag);
  if (filters.date_from && filters.date_to && filters.date_from === filters.date_to) {
    labels.push('日期：' + kbFmtDate(filters.date_from));
  } else if (filters.date_from || filters.date_to) {
    labels.push('日期：' + (filters.date_from ? kbFmtDate(filters.date_from) : '最早') +
      ' → ' + (filters.date_to ? kbFmtDate(filters.date_to) : '最新'));
  }
  var viewLabel = { unread: '仅未读', starred: '仅收藏', later: '仅稍后读', public: '仅公开' }[filters.view];
  if (viewLabel) labels.push(viewLabel);
  return labels;
}

function kbAskScopeSync() {
  var state = kbEl('kb-ask-scope-state');
  if (!state) return;
  var scope = kbAskScopeValue();
  var text = (KB_ASK_SCOPES[scope] || KB_ASK_SCOPES.all).desc;
  if (scope === 'current') {
    var labels = kbAskFilterLabels(kbAskFilters());
    text = labels.length
      ? '按当前筛选：' + labels.slice(0, 2).join(' · ') + (labels.length > 2 ? ' 等 ' + labels.length + ' 项' : '')
      : '无筛选 · 全部报告';
  }
  state.textContent = text;
  state.title = scope === 'current' ? '按左侧分类 / 来源 / 可信度 / 标签 / 日期 / 视图筛选报告；不含搜索框文本' : '';
}

/** 问答范围转成查询参数：仅 current 带筛选字段，其余只传 scope。 */
function kbAskScopeQuery(scope, includeScope) {
  var params = [];
  if (includeScope) params.push('scope=' + encodeURIComponent(scope));
  if (scope === 'current') {
    var filters = kbAskFilters();
    Object.keys(filters).sort().forEach(function (key) {
      var value = filters[key];
      if (!value || (key === 'view' && value === 'all')) return;
      params.push(encodeURIComponent(key) + '=' + encodeURIComponent(value));
    });
  }
  return params.join('&');
}

function kbAskSourceAttrs(path, ord, q) {
  var attrs = ' data-kb-source data-path="' + escAttr(path || '') + '"';
  if (ord !== undefined && ord !== null && ord !== '' && !isNaN(Number(ord))) {
    attrs += ' data-ord="' + Number(ord) + '"';
  }
  attrs += ' data-q="' + escAttr(q || '') + '"';
  return attrs;
}

function kbAskCiteAttrs(cite, question) {
  if (!cite || !cite.path) return '';
  return kbAskSourceAttrs(cite.path, cite.block ? cite.block.ord : '', question);
}

function kbAskCiteHtml(number, citations, question) {
  var cite = null;
  (citations || []).some(function (item) {
    if (Number(item.n) === Number(number)) { cite = item; return true; }
    return false;
  });
  if (!cite || !cite.path) return '<span class="kb-cite-n">[' + esc(number) + ']</span>';
  return '<button type="button" class="kb-cite-jump"' + kbAskCiteAttrs(cite, question) +
    ' title="查看来源 [' + escAttr(number) + ']：' + escAttr(cite.title || '') + '">[' +
    esc(number) + ']</button>';
}

function kbAskModeLabel(mode) {
  return {
    auto: '自动',
    hybrid: '混合排序',
    semantic: '语义探索',
    lexical: '词法检索',
    block: '块级反查',
  }[mode] || mode || '检索';
}

function kbAskAssemblyHtml(assembly, fallbackScope, fallbackCitations, history) {
  assembly = assembly || {};
  var scope = assembly.scope || fallbackScope || 'all';
  var kinds = assembly.kinds || {};
  var parts = [];
  parts.push('<span class="kb-assembly-item"><b>范围</b>' + esc(kbAskScopeLabel(scope)) + '</span>');
  if (assembly.mode) parts.push('<span class="kb-assembly-item"><b>检索</b>' + esc(kbAskModeLabel(assembly.mode)) + '</span>');
  if (assembly.candidate_total !== undefined && assembly.candidate_total !== null) {
    parts.push('<span class="kb-assembly-item"><b>候选</b>' + Number(assembly.candidate_total) + '</span>');
  }
  var included = assembly.included !== undefined && assembly.included !== null
    ? Number(assembly.included) : (fallbackCitations || []).length;
  parts.push('<span class="kb-assembly-item"><b>引用</b>' + included + '</span>');
  if (assembly.omitted !== undefined && assembly.omitted !== null) {
    parts.push('<span class="kb-assembly-item" title="候选超过引用上限或分数较低，未进入答案上下文"><b>未引用</b>' +
      Number(assembly.omitted) + '</span>');
  }
  var kindBits = [];
  if (Number(kinds.report || 0)) kindBits.push('报告 ' + Number(kinds.report));
  if (Number(kinds.article || 0)) kindBits.push('Wiki ' + Number(kinds.article));
  if (Number(kinds.node || 0)) kindBits.push('图谱 ' + Number(kinds.node));
  if (kindBits.length) parts.push('<span class="kb-assembly-item kb-assembly-kinds">' + esc(kindBits.join(' · ')) + '</span>');
  if (Number(assembly.stale || 0) > 0) {
    parts.push('<span class="kb-assembly-item kb-assembly-stale">已过期 ' + Number(assembly.stale) + '</span>');
  }
  var filterLabels = kbAskFilterLabels(assembly.filters || {});
  if (scope === 'current' && filterLabels.length) {
    parts.push('<span class="kb-assembly-item kb-assembly-filter"><b>筛选</b>' + esc(filterLabels.join(' / ')) + '</span>');
  }
  return '<div class="' + (history ? 'kb-ask-turn-assembly' : 'kb-ask-assembly') +
    '" role="note" aria-label="证据装配说明">' +
    '<div class="kb-ask-assembly-title">证据装配</div>' +
    '<div class="kb-ask-assembly-row">' + parts.join('') + '</div></div>';
}

function kbAskTurnSavable(turn) {
  return !!turn && !turn.pending && !turn.empty && !turn.error &&
    !!(turn.answer || '').trim() && !!(turn.question || '').trim();
}

function kbAskActionsHtml(turn, index) {
  if (!kbAskTurnSavable(turn)) {
    var idx = typeof index === 'number' ? index : (_kbAskThread.length - 1);
    return '<div class="kb-ask-actions">' +
      '<button type="button" class="kb-btn kb-btn-ghost" id="kb-ask-retry" onclick="kbAskRetry()">重新生成</button>' +
      '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskUseQuestion(' + Number(idx) +
        ')">复制入输入</button>' +
      '</div>';
  }
  return '<div class="kb-ask-actions">' +
    '<button type="button" class="kb-btn kb-btn-ghost" id="kb-ask-copy" onclick="kbAskCopy()">复制答案</button>' +
    '<button type="button" class="kb-btn kb-btn-ghost" id="kb-ask-retry" onclick="kbAskRetry()">重新生成</button>' +
    '<button type="button" class="kb-btn kb-btn-ghost" id="kb-ask-save-wiki" onclick="kbAskSaveWiki()">存为 Wiki 页</button>' +
    '<button type="button" class="kb-btn kb-btn-ghost" id="kb-ask-save-card" onclick="kbAskSaveCard()">存为问答卡</button>' +
    '</div>';
}

function kbAskTurnActionsHtml(index) {
  var turn = _kbAskThread[index];
  if (!turn) return '';
  if (!kbAskTurnSavable(turn)) {
    return '<div class="kb-ask-turn-actions">' +
      '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskRetryAt(' + Number(index) +
        ')">重新生成</button>' +
      '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskUseQuestion(' + Number(index) +
        ')">复制入输入</button>' +
      '</div>';
  }
  return '<div class="kb-ask-turn-actions">' +
    '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskCopyAt(' + Number(index) + ')">复制答案</button>' +
    '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskSaveWikiAt(' + Number(index) +
      ', this)">存为 Wiki 页</button>' +
    '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbAskSaveCardAt(' + Number(index) +
      ', this)">存为问答卡</button>' +
    '</div>';
}

async function kbAskCopy() {
  var turn = _kbAskThread.length ? _kbAskThread[_kbAskThread.length - 1] : null;
  if (!turn || !(turn.answer || '').trim()) { showToast('还没有可复制的答案'); return; }
  await kbCopyText(turn.answer, '答案已复制');
}

async function kbAskCopyAt(index) {
  var turn = _kbAskThread[index];
  if (!turn || !(turn.answer || '').trim()) { showToast('还没有可复制的答案'); return; }
  await kbCopyText(turn.answer, '答案已复制');
}

function kbAskRetry() {
  kbAskRetryAt(_kbAskThread.length - 1);
}

function kbAskRetryAt(index) {
  if (_kbAskAbort) { showToast('正在生成，先停止或稍后重试'); return; }
  var turn = _kbAskThread[index];
  if (!turn || !(turn.question || '').trim()) { showToast('还没有可重新生成的问题'); return; }
  var question = turn.question;
  var input = kbEl('kb-ask-input');
  if (input) input.value = question;
  kbAskRun({
    question: question,
    scope: kbAskScopeValue(),
    refresh: true,
    replaceIndex: index,
  });
}

function kbAskUseQuestion(index) {
  if (typeof index !== 'number' || !_kbAskThread[index]) index = _kbAskThread.length - 1;
  var turn = _kbAskThread[index];
  if (!turn || !(turn.question || '').trim()) { showToast('这一轮没有可填入的问题'); return; }
  var input = kbEl('kb-ask-input');
  if (!input) return;
  input.value = turn.question;
  kbAskGrow();
  input.focus();
  try { input.setSelectionRange(input.value.length, input.value.length); } catch (error) {}
  showToast('已把这一轮的问题填入输入框');
}

function kbAskResetControls() {
  var btn = kbEl('kb-ask-submit');
  var cancel = kbEl('kb-ask-cancel');
  var hint = kbEl('kb-ask-hint');
  if (btn) { btn.disabled = false; btn.textContent = '提问'; }
  if (cancel) cancel.classList.add('bl-hidden');
  if (hint) hint.textContent = '';
  if (_kbAskTimer) { clearInterval(_kbAskTimer); _kbAskTimer = null; }
  _kbAskAbort = null;
}

function kbAskCancel() {
  _kbAskEpoch += 1;
  if (_kbAskAbort) _kbAskAbort.abort();
  var turn = _kbAskThread.length ? _kbAskThread[_kbAskThread.length - 1] : null;
  if (turn && turn.pending) {
    turn.pending = false;
    turn.error = '已停止生成。';
  }
  kbAskResetControls();
  kbAskSyncLast();
  kbAskRenderThread();
  var hint = kbEl('kb-ask-hint');
  if (hint) hint.textContent = '已停止生成';
}

/** 把这次问答存成 Wiki 页：探索结果回流成知识，而不是留在聊天里。 */
async function kbAskSaveWiki() {
  var turn = _kbAskThread.length ? _kbAskThread[_kbAskThread.length - 1] : null;
  await kbAskSaveWikiTurn(turn, kbEl('kb-ask-save-wiki'));
}

async function kbAskSaveWikiAt(index, btn) {
  await kbAskSaveWikiTurn(_kbAskThread[index], btn);
}

async function kbAskSaveWikiTurn(turn, btn) {
  if (!kbAskTurnSavable(turn)) { showToast('还没有可保存的答案'); return; }
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  var data = await safeFetch(API + '/wiki/answer', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({
      question: turn.question || '',
      answer: turn.answer,
      sources: (turn.citations || []).map(function (item) {
        return { path: item.path, title: item.title };
      }),
    }),
  });
  if (btn) { btn.disabled = false; btn.textContent = '存为 Wiki 页'; }
  if (!data) return;
  if (data.ok === false) { showToast(data.error || '保存失败', 'error'); return; }
  showToast('已存为 Wiki 页：' + data.title, 'success');
  if (btn && btn.id === 'kb-ask-save-wiki') {
    btn.outerHTML = '<a class="kb-btn kb-btn-ghost" href="wiki/' + encodeURIComponent(data.slug) +
      '" target="_blank" rel="noopener">打开 Wiki 页 ↗</a>';
  } else if (btn) {
    btn.textContent = '已存为 Wiki';
    btn.disabled = true;
  }
}

async function kbAskSaveCard() {
  var turn = _kbAskThread.length ? _kbAskThread[_kbAskThread.length - 1] : null;
  await kbAskSaveCardTurn(turn, kbEl('kb-ask-save-card'));
}

async function kbAskSaveCardAt(index, btn) {
  await kbAskSaveCardTurn(_kbAskThread[index], btn);
}

async function kbAskSaveCardTurn(turn, btn) {
  if (!kbAskTurnSavable(turn)) {
    showToast('还没有可保存为问答卡的答案');
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
  var body;
  if (turn.id) {
    body = { turn_id: Number(turn.id) };
  } else {
    body = {
      question: turn.question,
      answer: turn.answer,
      scope: turn.scope || 'all',
      filters: turn.filters || {},
      citations: turn.citations || [],
      assembly: turn.assembly || null,
      trace: turn.trace || null,
      citation_check: turn.citation_check || null,
    };
  }
  var data = await safeFetch(API + '/kb/qa/cards', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (btn) { btn.disabled = false; btn.textContent = '存为问答卡'; }
  if (!data) return;
  if (data.ok === false) { showToast(data.error || '保存问答卡失败', 'error'); return; }
  showToast('已存为问答卡', 'success');
  if (btn) {
    btn.textContent = '已存为问答卡';
    btn.disabled = true;
  }
  var cardsPanel = kbEl('kb-qa-cards');
  if (cardsPanel && !cardsPanel.classList.contains('bl-hidden')) kbQaCardsLoad();
}

// ---------- 对话历史 / 问答卡模态 ----------

var _kbQaSessions = [];
var _kbQaCards = [];

function kbQaShortTime(value) {
  var text = String(value || '');
  if (!text) return '';
  return text.replace('T', ' ').slice(0, 16);
}

function kbQaSummary(text, limit) {
  var flat = String(text || '').replace(/\s+/g, ' ').trim();
  if (!flat) return '';
  return flat.length > limit ? flat.slice(0, limit) + '…' : flat;
}

function kbQaHistoryOpen() {
  var panel = kbEl('kb-qa-history');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  kbQaHistoryLoad();
}

function kbQaHistoryClose() {
  var panel = kbEl('kb-qa-history');
  if (panel) panel.classList.add('bl-hidden');
}

var _kbQaHistorySeq = 0;

async function kbQaHistoryLoad() {
  var body = kbEl('kb-qa-history-body');
  var hint = kbEl('kb-qa-history-hint');
  if (!body) return;
  var seq = ++_kbQaHistorySeq;
  body.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>正在读取对话历史…</div>';
  if (hint) hint.textContent = '';
  var data = await safeFetch(API + '/kb/qa/sessions?limit=30');
  if (seq !== _kbQaHistorySeq) return;
  if (!data || data.ok === false) {
    body.innerHTML = '<p class="kb-ask-error">' + esc((data && data.error) || '读取对话历史失败') + '</p>';
    if (hint) hint.textContent = '读取失败';
    return;
  }
  var sessions = Array.isArray(data.sessions) ? data.sessions : [];
  _kbQaSessions = sessions;
  if (!sessions.length) {
    body.innerHTML = '<div class="kb-empty-card"><strong>还没有历史会话</strong>' +
      '<p>提问后会在这里留档；「新对话」会开启新的会话，旧会话仍可恢复。</p></div>';
    if (hint) hint.textContent = '最近 30 个会话';
    return;
  }
  body.innerHTML = sessions.map(function (session, index) {
    var title = session.title || '未命名会话';
    var preview = session.preview || '';
    var current = session.session_id === _kbQaSession;
    return '<button type="button" class="kb-qa-session' + (current ? ' is-current' : '') +
      '" onclick="kbQaHistoryPick(' + index + ')">' +
      '<span class="kb-qa-session-head"><span class="kb-qa-session-title">' + esc(title) + '</span>' +
      (current ? '<span class="kb-qa-badge">当前</span>' : '') + '</span>' +
      (preview ? '<span class="kb-qa-session-preview">' + esc(preview) + '</span>' : '') +
      '<span class="kb-qa-session-meta">' + Number(session.turns || 0) + ' 轮 · ' +
      esc(kbQaShortTime(session.updated_at)) + '</span>' +
      '</button>';
  }).join('');
  if (hint) hint.textContent = '最近 ' + sessions.length + ' 个会话 · 点击恢复';
}

async function kbQaHistoryPick(index) {
  var session = _kbQaSessions[index];
  if (!session) return;
  var hint = kbEl('kb-qa-history-hint');
  if (hint) hint.textContent = '正在载入会话…';
  var data = await safeFetch(API + '/kb/qa/turns?session_id=' +
    encodeURIComponent(session.session_id || '') + '&limit=100');
  if (!data || data.ok === false) {
    if (hint) hint.textContent = '载入失败';
    return;
  }
  var turns = Array.isArray(data.turns) ? data.turns : [];
  if (!turns.length) {
    if (hint) hint.textContent = '这个会话没有可恢复的回答';
    return;
  }
  _kbAskEpoch += 1;
  if (_kbAskAbort) _kbAskAbort.abort();
  kbAskResetControls();
  _kbAskThread = turns.map(kbAskTurnFromData);
  kbQaSessionSet(session.session_id || kbQaNewId());
  kbAskSyncLast();
  kbAskThreadSave();
  kbAskRenderThread();
  var last = _kbAskThread[_kbAskThread.length - 1];
  if (last && last.scope && KB_ASK_SCOPES[last.scope]) kbAskSetScope(last.scope);
  var modal = kbEl('kb-qa-history');
  if (modal) modal.classList.add('bl-hidden');
  showToast('已恢复会话', 'success');
}

function kbQaCardsOpen() {
  var panel = kbEl('kb-qa-cards');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  kbQaCardsLoad();
}

function kbQaCardsClose() {
  var panel = kbEl('kb-qa-cards');
  if (panel) panel.classList.add('bl-hidden');
}

var _kbQaCardsSeq = 0;

async function kbQaCardsLoad() {
  var body = kbEl('kb-qa-cards-body');
  var hint = kbEl('kb-qa-cards-hint');
  if (!body) return;
  var seq = ++_kbQaCardsSeq;
  body.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>正在读取问答卡…</div>';
  if (hint) hint.textContent = '';
  var data = await safeFetch(API + '/kb/qa/cards?limit=100');
  if (seq !== _kbQaCardsSeq) return;
  if (!data || data.ok === false) {
    body.innerHTML = '<p class="kb-ask-error">' + esc((data && data.error) || '读取问答卡失败') + '</p>';
    if (hint) hint.textContent = '读取失败';
    return;
  }
  var items = Array.isArray(data.items) ? data.items : [];
  _kbQaCards = items;
  var stats = data.stats || {};
  var faqCount = stats.faq !== undefined ? Number(stats.faq) : items.length;
  var cacheCount = stats.cache !== undefined ? Number(stats.cache) : 0;
  var freshCount = stats.fresh_cache !== undefined ? Number(stats.fresh_cache) : 0;
  var html = '<div class="kb-qa-stats">' +
    '<span class="kb-qa-stat"><b>' + faqCount + '</b> FAQ</span>' +
    '<span class="kb-qa-stat"><b>' + cacheCount + '</b> 缓存</span>' +
    '<span class="kb-qa-stat"><b>' + freshCount + '</b> 新鲜缓存</span></div>';
  if (!items.length) {
    html += '<div class="kb-empty-card"><strong>还没有问答卡</strong>' +
      '<p>在回答下方点「存为问答卡」，常被问到的问题会沉淀成 FAQ。</p></div>';
  } else {
    html += '<div class="kb-qa-list">' + items.map(function (item, index) {
      var stale = !!item.stale;
      var question = item.question || '';
      return '<article class="kb-qa-item">' +
        '<div class="kb-qa-item-head"><span class="kb-qa-question">' + esc(question) + '</span>' +
        (stale ? '<span class="kb-qa-badge is-stale" title="知识库内容已变化，这张卡不再命中">已过期</span>' : '') +
        '</div>' +
        '<p class="kb-qa-answer">' + esc(kbQaSummary(item.answer, 180)) + '</p>' +
        '<div class="kb-qa-meta">' +
          '<span>命中 ' + Number(item.hits || 0) + ' 次</span>' +
          '<span>引用 ' + Number(item.citations_count || 0) + ' 条</span>' +
          (item.scope ? '<span>范围 ' + esc(kbAskScopeLabel(item.scope)) + '</span>' : '') +
          '<span>创建 ' + esc(kbQaShortTime(item.created_at)) + '</span>' +
          '<span>更新 ' + esc(kbQaShortTime(item.updated_at)) + '</span>' +
        '</div>' +
        '<div class="kb-qa-item-actions"><button type="button" class="kb-btn kb-btn-ghost"' +
          ' onclick="kbQaCardDelete(' + index + ', this)" aria-label="删除问答卡：' +
          escAttr(kbQaSummary(question, 60)) + '">删除</button></div>' +
        '</article>';
    }).join('') + '</div>';
  }
  body.innerHTML = html;
  if (hint) {
    hint.textContent = '只列 FAQ · 缓存随知识变化自动失效 · ' +
      new Date().toLocaleTimeString('zh-CN', { hour12: false });
  }
}

async function kbQaCardDelete(index, btn) {
  var item = _kbQaCards[index];
  if (!item || !item.id) return;
  if (btn) { btn.disabled = true; btn.textContent = '删除中…'; }
  var data = await safeFetch(API + '/kb/qa/cards/' + encodeURIComponent(String(item.id)), { method: 'DELETE' });
  if (!data) {
    if (btn) { btn.disabled = false; btn.textContent = '删除'; }
    return;
  }
  if (data.ok === false) {
    showToast(data.error || '删除问答卡失败', 'error');
    if (btn) { btn.disabled = false; btn.textContent = '删除'; }
    return;
  }
  showToast('已删除问答卡', 'success');
  kbQaCardsLoad();
}

/** 空态示例问题：点一下直接问。 */
function kbAskGrow() {
  var input = kbEl('kb-ask-input');
  if (!input) return;
  input.style.height = 'auto';
  input.style.height = Math.min(140, Math.max(62, input.scrollHeight)) + 'px';
}

function kbAskQuick(question) {
  var input = kbEl('kb-ask-input');
  if (input) input.value = question;
  kbAskSubmit();
}

/** 只看证据：不调模型，列命中段落 + 出处。范围与问答范围一致。 */
async function kbAskEvidence(question) {
  var hint = kbEl('kb-ask-hint');
  var scope = kbAskScopeValue();
  kbAskRender('<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>正在取原文段落…</div>');
  if (hint) hint.textContent = '';
  var scopeQuery = kbAskScopeQuery(scope, true);
  var url = API + '/kb/evidence?q=' + encodeURIComponent(question) + '&limit=8' +
    (scopeQuery ? '&' + scopeQuery : '');
  var data = await safeFetch(url);
  if (!data || data.ok === false) {
    kbAskRender('<p class="kb-ask-error">' + esc((data && data.error) || '没取到证据') + '</p>');
    return;
  }
  var rows = data.evidence || [];
  var assemblyHtml = data.assembly ? kbAskAssemblyHtml(data.assembly, scope, rows) : '';
  if (!rows.length) {
    kbAskRender(assemblyHtml + '<p class="kb-ask-error">没有找到相关原文段落，换个说法或换一个检索范围再试。</p>');
    return;
  }
  var html = '<div class="kb-evidence-head">命中 ' + rows.length + ' 段（未生成结论）</div>' + assemblyHtml;
  html += rows.map(function (row, index) {
    var attrs = kbAskSourceAttrs(row.path, row.ord, question);
    var kind = row.kind && row.kind !== 'report'
      ? '<span class="kb-kind-tag">' + esc(kbAskKindLabel(row.kind)) + '</span>'
      : '';
    return '<article class="kb-evidence">' +
      '<div class="kb-evidence-meta"><span class="kb-evidence-n">[' + (index + 1) + ']</span>' +
      '<button type="button" class="kb-linkbtn"' + attrs + '>' + esc(row.title) + '</button>' +
      kind +
      '<span class="kb-evidence-date">' + kbFmtDate(row.date || '') + '</span></div>' +
      (row.heading ? '<div class="kb-evidence-h">' + esc(row.heading) + '</div>' : '') +
      '<p class="kb-evidence-text">' + esc(row.text) + '</p></article>';
  }).join('');
  kbAskRender(html);
  if (hint) {
    var candidates = data.assembly && data.assembly.candidate_total !== undefined
      ? data.assembly.candidate_total : data.candidates;
    hint.textContent = '范围 ' + kbAskScopeLabel(scope) + ' · 共 ' + (candidates || 0) + ' 条候选 · 按检索词命中排序';
  }
}

async function kbAskSubmit() {
  var input = kbEl('kb-ask-input');
  var question = input ? input.value.trim() : '';
  var scope = kbAskScopeValue();
  if (!question) { showToast('先写下你的问题'); if (input) input.focus(); return; }
  var onlyEvidence = kbEl('kb-ask-evidence');
  if (onlyEvidence && onlyEvidence.checked) {
    var hints = kbEl('kb-ask-hints');
    if (hints) hints.classList.add('bl-hidden');
    _kbAskQuestion = question;
    kbAskEvidence(question);
    return;
  }
  await kbAskRun({ question: question, scope: scope, refresh: false, replaceIndex: -1 });
}

/** 一次问答：维护线程、消费流式事件、失败时退回非流式接口。 */
async function kbAskRun(options) {
  options = options || {};
  var input = kbEl('kb-ask-input');
  var question = String(options.question || '').trim();
  var scope = options.scope || kbAskScopeValue();
  var replaceIndex = typeof options.replaceIndex === 'number' ? options.replaceIndex : -1;
  if (!question) { showToast('先写下你的问题'); if (input) input.focus(); return; }
  _kbAskThread.forEach(function (oldTurn) {
    // 上一问还没答完就继续提问：把旧等待轮收成「已中断」，避免留下永久 pending。
    if (oldTurn && oldTurn.pending) {
      oldTurn.pending = false;
      oldTurn.error = '已开始新的提问，这一轮被中断。';
    }
  });
  if (_kbAskAbort) _kbAskAbort.abort();
  var epoch = ++_kbAskEpoch;
  _kbAskQuestion = question;
  var hints = kbEl('kb-ask-hints');
  if (hints) hints.classList.add('bl-hidden');
  var submit = kbEl('kb-ask-submit');
  var cancel = kbEl('kb-ask-cancel');
  var hint = kbEl('kb-ask-hint');
  if (submit) { submit.disabled = true; submit.textContent = '生成中…'; }
  if (cancel) cancel.classList.remove('bl-hidden');
  _kbAskStartedAt = Date.now();
  if (hint) hint.textContent = '已提交 · 范围 ' + kbAskScopeLabel(scope) + ' · 正在检索候选…';
  if (_kbAskTimer) clearInterval(_kbAskTimer);
  _kbAskTimer = setInterval(function () {
    var seconds = Math.round((Date.now() - _kbAskStartedAt) / 1000);
    if (hint && _kbAskAbort && epoch === _kbAskEpoch) {
      hint.textContent = '已用 ' + seconds + ' 秒 · 正在组织答案（通常 10–20 秒）';
    }
  }, 1000);
  _kbAskCand = null;
  var existing = replaceIndex >= 0 && replaceIndex < _kbAskThread.length ? _kbAskThread[replaceIndex] : null;
  var replaceTurnId = existing && existing.id ? Number(existing.id) : null;
  var turn = kbAskTurnFromData({});
  turn.question = question;
  turn.scope = scope;
  turn.filters = scope === 'current' ? kbAskFilters() : {};
  turn.pending = true;
  turn.created_at = existing ? existing.created_at : '';
  if (replaceTurnId) turn.id = replaceTurnId;
  var turnIndex;
  if (existing) {
    turnIndex = replaceIndex;
    _kbAskThread[turnIndex] = turn;
  } else {
    turnIndex = _kbAskThread.length;
    _kbAskThread.push(turn);
  }
  kbAskSyncLast();
  kbAskRenderThread();

  // P1-2：检索本身很快，先给候选人反馈，再等模型组织答案。
  var scopeQuery = kbAskScopeQuery(scope, true);
  var searchUrl = API + '/kb/search?q=' + encodeURIComponent(question) + '&mode=semantic&limit=6' +
    (scopeQuery ? '&' + scopeQuery : '');
  var searchData = await safeFetch(searchUrl);
  if (epoch !== _kbAskEpoch) return;
  if (searchData && (searchData.items || []).length) {
    var candidates = searchData.items.slice(0, 4);
    var list = candidates.map(function (item) {
      var kind = item.kind === 'article' ? 'Wiki' : (item.kind === 'node' ? '图谱' : '报告');
      return '<li><button type="button" class="kb-linkbtn"' +
        kbAskSourceAttrs(item.path, '', question) + '>' + esc(item.title) + '</button>' +
        '<span class="kb-kind-tag">' + kind + '</span></li>';
    }).join('');
    _kbAskCand = {
      index: turnIndex,
      html: '<div class="kb-ask-cand"><div class="kb-ask-cand-head">已找到 ' +
        Number(searchData.total || candidates.length) + ' 条候选来源，正在据此组织答案…</div><ul>' +
        list + '</ul></div>',
    };
    kbAskRenderThread();
  }

  var controller = new AbortController();
  _kbAskAbort = controller;
  var startedAt = Date.now();
  var firstByteAt = 0;
  var payloadError = '';
  var streamOk = false;
  var requestBody = {
    question: question,
    scope: scope,
    session_id: kbQaSessionEnsure(),
    refresh: !!options.refresh,
  };
  if (replaceTurnId) requestBody.replace_turn_id = replaceTurnId;
  if (scope === 'current') requestBody.filters = turn.filters;

  try {
    var response = await fetch(API + '/kb/ask/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(requestBody),
      signal: controller.signal,
    });
    if (!response.ok || !response.body) {
      var failData = await response.json().catch(function () { return null; });
      payloadError = (failData && failData.error) || ('HTTP ' + response.status);
    } else {
      var reader = response.body.getReader();
      var decoder = new TextDecoder();
      var buffer = '';
      while (true) {
        var chunk = await reader.read();
        if (chunk.done) break;
        buffer += decoder.decode(chunk.value, { stream: true });
        var frameEnd;
        while ((frameEnd = buffer.indexOf('\n\n')) >= 0) {
          var frame = buffer.slice(0, frameEnd);
          buffer = buffer.slice(frameEnd + 2);
          var eventName = 'message';
          var raw = '';
          frame.split('\n').forEach(function (line) {
            if (line.indexOf('event: ') === 0) eventName = line.slice(7).trim();
            else if (line.indexOf('data: ') === 0) raw += line.slice(6);
          });
          if (!raw) continue;
          var payload = null;
          try { payload = JSON.parse(raw); } catch (parseError) { continue; }
          if (eventName === 'citations') {
            turn.citations = payload.citations || [];
            turn.related = payload.related || [];
            if (payload.assembly) turn.assembly = payload.assembly;
            if (payload.trace) turn.trace = payload.trace;
            if (payload.cached !== undefined) turn.cached = !!payload.cached;
            if (payload.cache_kind !== undefined) turn.cache_kind = String(payload.cache_kind || '');
            if (payload.model) turn.model = String(payload.model);
            if (hint) hint.textContent = '已锁定 ' + turn.citations.length + ' 篇来源 · 正在组织答案…';
          } else if (eventName === 'thinking') {
            if (hint) {
              hint.textContent = '已用 ' + secondsSince(startedAt) + ' 秒 · 模型正在思考（已 ' +
                (payload.chars || 0) + ' 字，答案马上开始输出）';
            }
          } else if (eventName === 'delta') {
            if (!firstByteAt) firstByteAt = Date.now();
            turn.answer += payload.text || '';
            if (hint) {
              hint.textContent = '已用 ' + secondsSince(startedAt) + ' 秒 · 正在接收答案（首字 ' +
                (firstByteAt ? ((firstByteAt - startedAt) / 1000).toFixed(1) : '—') + ' 秒）';
            }
            kbAskUpdateLiveAnswer();
          } else if (eventName === 'done') {
            turn.answer = payload.answer || turn.answer;
            if (payload.trace) turn.trace = payload.trace;
            if (payload.citation_check) turn.citation_check = payload.citation_check;
            if (payload.turn_id !== undefined && payload.turn_id !== null) turn.id = Number(payload.turn_id) || null;
            if (payload.cached !== undefined) turn.cached = !!payload.cached;
            if (payload.cache_kind !== undefined) turn.cache_kind = String(payload.cache_kind || '');
            if (payload.model) turn.model = String(payload.model);
            if (payload.assembly) turn.assembly = payload.assembly;
            if (Array.isArray(payload.citations)) turn.citations = payload.citations;
            if (Array.isArray(payload.related)) turn.related = payload.related;
            streamOk = true;
          } else if (eventName === 'empty') {
            turn.answer = payload.answer || '';
            turn.empty = true;
            turn.empty_reason = String(payload.empty_reason || 'no_evidence');
            if (payload.trace) turn.trace = payload.trace;
            if (payload.citation_check) turn.citation_check = payload.citation_check;
            if (payload.turn_id !== undefined && payload.turn_id !== null) turn.id = Number(payload.turn_id) || null;
            if (payload.assembly) turn.assembly = payload.assembly;
            if (payload.model) turn.model = String(payload.model);
            streamOk = true;
          } else if (eventName === 'error') {
            payloadError = payload.error || '问答失败';
          }
        }
      }
    }
  } catch (error) {
    if (error && error.name === 'AbortError') return;
    if (epoch !== _kbAskEpoch) return;
    payloadError = (error && error.message) || '请求失败';
  }
  if (controller.signal.aborted || epoch !== _kbAskEpoch) return;

  // 流式失败（例如桥未更新）时退回一次性接口，保证功能不退化。
  if (!streamOk && !turn.answer) {
    try {
      var fallback = await fetch(API + '/kb/ask', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody),
        signal: controller.signal,
      });
      var data = await fallback.json().catch(function () { return null; });
      if (controller.signal.aborted || epoch !== _kbAskEpoch) return;
      if (data && data.ok) {
        turn.answer = data.answer || '';
        turn.citations = data.citations || [];
        turn.related = data.related || [];
        if (data.assembly) turn.assembly = data.assembly;
        if (data.trace) turn.trace = data.trace;
        if (data.citation_check) turn.citation_check = data.citation_check;
        if (data.turn_id !== undefined && data.turn_id !== null) turn.id = Number(data.turn_id) || null;
        turn.cached = !!data.cached;
        turn.cache_kind = String(data.cache_kind || '');
        turn.empty = !!data.empty;
        turn.empty_reason = String(data.empty_reason || '');
        turn.model = String(data.model || turn.model);
        streamOk = true;
      } else if (data && data.error) {
        payloadError = data.error;
      }
    } catch (fallbackError) {
      if (fallbackError && fallbackError.name === 'AbortError') return;
    }
  }

  kbAskResetControls();
  _kbAskCand = null;
  turn.pending = false;
  var seconds = secondsSince(startedAt);
  var hint2 = kbEl('kb-ask-hint');
  if (!streamOk) {
    turn.error = payloadError || '问答失败';
    if (hint2) hint2.textContent = '请求失败（已用 ' + seconds + ' 秒）';
  } else if (hint2) {
    var finalScope = (turn.assembly && turn.assembly.scope) || turn.scope;
    if (turn.empty) {
      hint2.textContent = '证据不足 · 范围 ' + kbAskScopeLabel(finalScope) +
        ' · 可以扩大范围或去召回测试看看';
    } else if (kbAskCacheLabel(turn)) {
      hint2.textContent = kbAskCacheLabel(turn) + ' · 范围 ' + kbAskScopeLabel(finalScope) +
        ' · 未调用模型';
    } else {
      hint2.textContent = '用时 ' + seconds + ' 秒 · 首字 ' +
        (firstByteAt ? ((firstByteAt - startedAt) / 1000).toFixed(1) : '—') +
        ' 秒 · 范围 ' + kbAskScopeLabel(finalScope) + ' · 答案只依据引用的来源';
    }
  }
  kbAskSyncLast();
  kbAskThreadSave();
  kbAskRenderThread();
}

function secondsSince(start) {
  return Math.max(1, Math.round((Date.now() - start) / 1000));
}

function kbAskCiteList(citations, final, question) {
  if (!citations || !citations.length) return '';
  var head = final ? '来源' : '来源（已确定，答案生成中）';
  return '<div class="kb-ask-cites"><div class="kb-ask-cites-head">' + head + '</div><ul>' +
    citations.map(function (cite) {
      // 点标题打开统一来源片段抽屉；有块锚点时保留「定位原文」的直达入口。
      var ord = cite.block ? Number(cite.block.ord) : NaN;
      var locate = cite.block
        ? '<button type="button" class="kb-linkbtn kb-cite-loc"' +
          ' data-kb-trace-path="' + escAttr(cite.path || '') + '"' +
          ' data-kb-trace-ord="' + escAttr(isFinite(ord) ? ord : 0) + '"' +
          ' onclick="kbTraceOpenFromButton(this)">定位原文</button>'
        : '';
      var kindLabel = cite.kind && cite.kind !== 'report' ? kbAskKindLabel(cite.kind) : '';
      return '<li><span class="kb-cite-n">[' + esc(cite.n) + ']</span>' +
        '<button type="button" class="kb-linkbtn"' + kbAskCiteAttrs(cite, question) + '>' +
        esc(cite.title) + '</button>' +
        (kindLabel ? '<span class="kb-kind-tag">' + esc(kindLabel) + '</span>' : '') +
        (cite.stale ? '<span class="kb-kind-tag kb-kind-stale">已过期</span>' : '') +
        (cite.date ? ' <time>' + kbFmtDate(cite.date) + '</time>' : '') + locate + '</li>';
    }).join('') + '</ul></div>';
}

// 侧栏「追溯」：把当前搜索词带进追溯页（原地跳转，返回链接回得到列表）。
function kbOpenTrace() {
  var q = kbState.q || (kbEl('kb-search') ? kbEl('kb-search').value.trim() : '');
  var url = 'trace' + (q ? '?q=' + encodeURIComponent(q) : '');
  if (window.top !== window) { window.location.href = url; return; }
  window.location.href = url;
}

// 从问答引用跳到追溯页：带上提问、目标文档与块序号。
function kbTraceOpen(path, ord) {
  var q = _kbAskQuestion || (kbEl('kb-ask-input') ? kbEl('kb-ask-input').value.trim() : '');
  var url = 'trace?q=' + encodeURIComponent(q) + '&path=' + encodeURIComponent(path) + '&ord=' + Number(ord);
  window.location.href = url;
}

function kbTraceOpenFromButton(btn) {
  if (!btn) return;
  var path = btn.getAttribute('data-kb-trace-path') || '';
  var ord = Number(btn.getAttribute('data-kb-trace-ord') || 0);
  if (!isFinite(ord)) ord = 0;
  kbTraceOpen(path, ord);
}

function kbAskRelatedList(related, question) {
  if (!related || !related.length) return '';
  return '<div class="kb-ask-related"><div class="kb-ask-cites-head">相关来源</div><ul>' +
    related.map(function (item) {
      var kindLabel = item.kind && item.kind !== 'report' ? kbAskKindLabel(item.kind) : '';
      return '<li><button type="button" class="kb-linkbtn"' +
        kbAskSourceAttrs(item.path, '', question || '') + '>' +
        esc(item.title) + '</button>' +
        (kindLabel ? '<span class="kb-kind-tag">' + esc(kindLabel) + '</span>' : '') +
        (item.date ? ' <time>' + kbFmtDate(item.date) + '</time>' : '') + '</li>';
    }).join('') + '</ul></div>';
}

// ---------- P5：周报 / 主题聚合 ----------

function kbDigestOpen() {
  var panel = kbEl('kb-digest');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  kbDigestLoad(false);
}

function kbDigestClose() {
  var panel = kbEl('kb-digest');
  if (panel) panel.classList.add('bl-hidden');
}

function kbDigestHint(text) {
  var hint = kbEl('kb-digest-hint');
  if (hint) hint.textContent = text || '';
}

function kbDigestRender(html) {
  var body = kbEl('kb-digest-body');
  if (body) body.innerHTML = html;
}

function kbDigestWait(elapsed) {
  var panel = kbEl('kb-digest');
  if (!panel || panel.classList.contains('bl-hidden')) return;   // 关掉就停止轮询
  var body = kbEl('kb-digest-body');
  if (elapsed > 150) {
    if (body) body.innerHTML = '<p class="kb-ask-error">生成超时了，稍后点「重新生成」再试。</p>';
    return;
  }
  if (body) {
    body.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>' +
      '正在生成周报…已等 ' + elapsed + ' 秒（模型读完素材要 1 分钟左右）</div>';
  }
  setTimeout(async function () {
    var data = await safeFetch(API + '/kb/digest?days=7');
    if (data && data.state === 'running') { kbDigestWait(elapsed + 2); return; }
    if (data && data.state === 'error') {
      kbDigestRender('<p class="kb-ask-error">' + esc(data.error || '周报生成失败') + '</p>');
      return;
    }
    kbDigestLoad(false);   // 缓存已就绪，走正常渲染
  }, 2000);
}

async function kbDigestLoad(refresh) {
  var body = kbEl('kb-digest-body');
  if (body) body.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>' +
    (refresh ? '正在重新统计并生成周报（约 20-40 秒）…' : '正在读取周报…') + '</div>';
  kbDigestHint('');
  var data = await safeFetch(API + '/kb/digest?days=7' + (refresh ? '&refresh=1' : ''));
  if (!data) {
    kbDigestRender('<p class="kb-ask-error">请求失败，请稍后重试。</p>');
    return;
  }
  if (!data.ok) {
    kbDigestRender('<p class="kb-ask-error">' + esc(data.error || '周报生成失败') + '</p>');
    return;
  }
  // 模型写一份周报要 60–90 秒：后端改成后台任务，这里按 2 秒轮询，别让请求吊着。
  if (data.state === 'running') {
    kbDigestWait(0);
    return;
  }
  if (!data.total) {
    kbDigestRender('<p class="kb-ask-error">最近 7 天还没有新报告。</p>');
    return;
  }
  var meta = ['窗口 ' + kbFmtDate(data.since) + ' → ' + kbFmtDate(data.until), data.total + ' 篇报告'];
  if (data.ai_enriched) meta.push(data.ai_enriched + ' 篇有 AI 摘要');
  meta.push(data.mode === 'ai' ? '模型整理' : '统计视图');
  if (data.generated_at_ts) {
    var generatedTs = Date.parse(data.generated_at_ts);
    if (!isNaN(generatedTs)) meta.push('生成于 ' + kbAgo(generatedTs));
  } else if (data.cached) {
    meta.push('今天已生成');
  }
  if (data.new_since) meta.push('窗口内新增 ' + data.new_since + ' 篇，可重新生成');
  else if (data.cached && data.mode === 'ai') meta.push('暂无新增，可直接复用');
  var html = '<p class="kb-digest-meta">' + esc(meta.join(' · ')) + '</p>';
  html += '<p class="kb-digest-overview">' + kbAskFormat(data.overview || '') + '</p>';
  var themes = data.themes || [];
  if (themes.length) {
    html += '<div class="kb-digest-themes">' + themes.map(function (theme, index) {
      var reports = theme.reports || [];
      var links = reports.map(function (item) {
        return '<button type="button" class="kb-linkbtn" onclick="kbOpenPath(\'' + escAttr(item.path) + '\')">' +
          esc(item.title) + '</button>';
      }).join('、');
      return '<article class="kb-theme">' +
        '<div class="kb-theme-head"><span class="kb-theme-index">' + (index + 1) + '</span>' +
        '<span class="kb-theme-name">' + esc(theme.name) + '</span></div>' +
        '<p class="kb-theme-summary">' + esc(theme.summary || '') + '</p>' +
        (links ? '<p class="kb-theme-reports">相关报告：' + links + '</p>' : '') +
        '</article>';
    }).join('') + '</div>';
  }
  var chips = function (rows, cls) {
    return (rows || []).map(function (row) {
      return '<span class="kb-digest-chip ' + cls + '">' + esc(row.name) + '<em>' + row.count + '</em></span>';
    }).join('');
  };
  var stats = '';
  if (data.categories && data.categories.length) {
    stats += '<div class="kb-digest-stat"><div class="kb-digest-stat-head">分类</div><div class="kb-digest-chips">' +
      chips(data.categories, 'is-cat') + '</div></div>';
  }
  if (data.tags && data.tags.length) {
    stats += '<div class="kb-digest-stat"><div class="kb-digest-stat-head">高频标签</div><div class="kb-digest-chips">' +
      chips(data.tags, 'is-tag') + '</div></div>';
  }
  if (data.series && data.series.length) {
    stats += '<div class="kb-digest-stat"><div class="kb-digest-stat-head">系列</div><div class="kb-digest-chips">' +
      chips(data.series, 'is-series') + '</div></div>';
  }
  if (stats) html += '<div class="kb-digest-stats">' + stats + '</div>';
  kbDigestRender(html);
  kbDigestHint('生成于 ' + (data.generated_at || '') + (data.cached ? '（缓存）' : '') + (data.model ? ' · ' + data.model : ''));
}

// 极简 Markdown 渲染：只处理换行、粗体 **x** 与 [n] 引用按钮，其余一律转义。
function kbAskFormat(text, citations, question) {
  var safe = esc(text);
  safe = safe.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  safe = safe.replace(/\[\s*(\d+)\s*\]/g, function (whole, number) {
    return kbAskCiteHtml(Number(number), citations, question || '');
  });
  return safe.split(/\n{2,}/).map(function (block) {
    var lines = block.split(/\n/).filter(function (line) { return line.trim(); });
    if (!lines.length) return '';
    if (lines.length === 1) return '<p>' + lines[0] + '</p>';
    return '<ul>' + lines.map(function (line) {
      return '<li>' + line.replace(/^[-*·]\s*/, '') + '</li>';
    }).join('') + '</ul>';
  }).join('');
}

// 从问答/引用里按路径打开抽屉（不在当前列表里也能看）。
async function kbOpenPath(path) {
  var index = _kbItems.findIndex(function (item) { return item.path === path; });
  if (index >= 0) { kbOpenDrawer(index); return; }
  var item = { path: path, title: path.split('/').pop(), category: '', series: '', date: '', size: 0, read: true, starred: false };
  _kbDrawerPath = path;
  var drawer = kbEl('kb-drawer');
  if (!drawer) return;
  drawer.classList.remove('bl-hidden');
  kbFillDrawer(item);
  kbLoadDetail(path);
}


// ---------- 召回测试 ----------
var _kbRecallSeq = 0;
var _kbRecallEvalSeq = 0;
var _kbRecallHistSeq = 0;
var _kbRecallCaseSeq = 0;
var _kbRecallPanel = '';
var _kbRecallBusy = false;
var _kbRecallHistory = [];
var _kbRecallCases = [];
var _kbRecallEvalResults = {};
var _kbRecallEvalSummary = null;

function kbRecallOpen(prefill) {
  var panel = kbEl('kb-recall');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  var input = kbEl('kb-recall-q');
  if (input && typeof prefill === 'string' && prefill) input.value = prefill;
  if (input) setTimeout(function () {
    if (!panel.classList.contains('bl-hidden')) input.focus();
  }, 40);
}

function kbRecallClose() {
  var panel = kbEl('kb-recall');
  if (panel) panel.classList.add('bl-hidden');
  _kbRecallSeq += 1;
  _kbRecallEvalSeq += 1;
  _kbRecallHistSeq += 1;
  _kbRecallCaseSeq += 1;
  kbRecallSetBusy(false);
}

function kbRecallMatchLabel(match) {
  return {
    title: '标题命中',
    body: '正文命中',
    phrase: '短语命中',
    semantic: '语义相近',
  }[match] || match || '';
}

function kbRecallScore(value) {
  var n = Number(value);
  return isFinite(n) ? n.toFixed(4) : '—';
}

function kbRecallFixed(value) {
  var n = Number(value);
  return isFinite(n) ? n.toFixed(2) : '—';
}

function kbRecallNumber(id, fallback, min, max) {
  var el = kbEl(id);
  var raw = el ? String(el.value).trim() : '';
  var n = raw === '' ? fallback : Number(raw);
  if (!isFinite(n)) n = fallback;
  n = Math.max(min, Math.min(max, n));
  if (el && String(el.value) !== String(n)) el.value = String(n);
  return n;
}

function kbRecallParams() {
  var input = kbEl('kb-recall-q');
  var modeEl = kbEl('kb-recall-mode');
  var limitEl = kbEl('kb-recall-limit');
  var scopeEl = kbEl('kb-recall-scope');
  var expectedEl = kbEl('kb-recall-expected');
  var mode = modeEl ? modeEl.value : 'auto';
  if (['auto', 'hybrid', 'semantic', 'lexical'].indexOf(mode) < 0) mode = 'auto';
  var limit = limitEl ? Number(limitEl.value) : 6;
  if (!isFinite(limit)) limit = 6;
  limit = Math.max(1, Math.min(50, Math.round(limit)));
  var scope = scopeEl ? scopeEl.value : 'all';
  if (['all', 'reports', 'wiki', 'graph'].indexOf(scope) < 0) scope = 'all';
  return {
    q: input ? input.value.trim() : '',
    mode: mode,
    limit: limit,
    scope: scope,
    semantic_weight: kbRecallNumber('kb-recall-sem-weight', 0.62, 0, 1),
    min_score: kbRecallNumber('kb-recall-min-score', 0, 0, 1),
    expected: expectedEl ? expectedEl.value.trim() : '',
  };
}

function kbRecallSetBusy(busy, label) {
  _kbRecallBusy = !!busy;
  ['kb-recall-run', 'kb-recall-save-case', 'kb-recall-eval', 'kb-recall-clear-history'].forEach(function (id) {
    var el = kbEl(id);
    if (el) el.disabled = !!busy;
  });
  var run = kbEl('kb-recall-run');
  if (run) run.textContent = busy && label === 'run' ? '召回中…' : '测试召回';
}

function kbRecallSetSelect(select, value, labelPrefix) {
  if (!select) return;
  var text = String(value === undefined || value === null ? '' : value);
  var exists = false;
  for (var i = 0; i < select.options.length; i++) {
    if (select.options[i].value === text) { exists = true; break; }
  }
  if (!exists && text) {
    var option = document.createElement('option');
    option.value = text;
    option.textContent = (labelPrefix || '') + text;
    select.appendChild(option);
  }
  if (text) select.value = text;
}

function kbRecallShowPanel(which) {
  _kbRecallPanel = which || '';
  ['history', 'cases'].forEach(function (name) {
    var panel = kbEl('kb-recall-' + name + '-panel');
    if (panel) panel.classList.toggle('bl-hidden', _kbRecallPanel !== name);
    var btn = kbEl('kb-recall-' + name + '-toggle');
    if (btn) btn.setAttribute('aria-expanded', _kbRecallPanel === name ? 'true' : 'false');
  });
}

function kbRecallTogglePanel(which) {
  if (_kbRecallPanel === which) {
    kbRecallShowPanel('');
    return;
  }
  kbRecallShowPanel(which);
  if (which === 'history') kbRecallLoadHistory();
  else if (which === 'cases') kbRecallLoadCases();
}

function kbRecallTopList(top) {
  if (Array.isArray(top)) return top;
  if (typeof top === 'string' && top) {
    try {
      var parsed = JSON.parse(top);
      return Array.isArray(parsed) ? parsed : [];
    } catch (error) { return []; }
  }
  return [];
}

async function kbRecallRun() {
  if (_kbRecallBusy) return;
  var input = kbEl('kb-recall-q');
  var params = kbRecallParams();
  if (!params.q) {
    showToast('先输入一个查询');
    if (input) input.focus();
    return;
  }
  var body = kbEl('kb-recall-body');
  var hint = kbEl('kb-recall-hint');
  var seq = ++_kbRecallSeq;
  if (body) body.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>正在召回…</div>';
  if (hint) hint.textContent = '';
  kbRecallSetBusy(true, 'run');
  var url = API + '/kb/recall?q=' + encodeURIComponent(params.q) +
    '&limit=' + encodeURIComponent(String(params.limit)) +
    '&mode=' + encodeURIComponent(params.mode) +
    '&scope=' + encodeURIComponent(params.scope) +
    '&semantic_weight=' + encodeURIComponent(String(params.semantic_weight)) +
    '&min_score=' + encodeURIComponent(String(params.min_score));
  var data = await safeFetch(url);
  if (seq !== _kbRecallSeq) return;
  kbRecallSetBusy(false);
  if (!body) return;
  if (data === null) {
    body.innerHTML = '<p class="kb-ask-error">召回请求失败，请检查服务后重试。</p>';
    if (hint) hint.textContent = '请求失败';
    return;
  }
  if (!data || data.ok === false) {
    body.innerHTML = '<p class="kb-ask-error">' + esc((data && data.error) || '召回失败，请稍后重试。') + '</p>';
    if (hint) hint.textContent = '请求失败';
    return;
  }
  var items = Array.isArray(data.items) ? data.items : [];
  var total = Number(data.total || 0);
  var returned = data.returned !== undefined && data.returned !== null ? Number(data.returned) : items.length;
  var filtered = data.filtered_out !== undefined && data.filtered_out !== null ? Number(data.filtered_out) : 0;
  var usedScope = data.scope || params.scope;
  var usedWeight = data.semantic_weight !== undefined && data.semantic_weight !== null
    ? Number(data.semantic_weight) : params.semantic_weight;
  var usedMin = data.min_score !== undefined && data.min_score !== null ? Number(data.min_score) : params.min_score;
  if (!items.length) {
    body.innerHTML = '<div class="kb-empty-card"><strong>没有召回结果</strong>' +
      '<p>换一个查询或试试「语义探索 / 纯关键词」模式；也确认向量与块索引已生成。' +
      (usedMin > 0 || filtered > 0 ? '当前最低分 ' + kbRecallFixed(usedMin) +
        (filtered > 0 ? '，过滤掉 ' + filtered + ' 条' : '') + '，可降低门槛后重试。' : '') +
      '</p></div>';
    if (hint) {
      hint.textContent = '模式 ' + kbAskModeLabel(data.mode || params.mode) + ' · 范围 ' +
        kbAskScopeLabel(usedScope) + ' · 权重 ' + kbRecallFixed(usedWeight) + ' · 最低分 ' +
        kbRecallFixed(usedMin) + ' · 共 ' + total + ' 条候选 · 返回 0 条' +
        (filtered > 0 ? ' · 阈值过滤 ' + filtered + ' 条' : '');
    }
    if (_kbRecallPanel === 'history') kbRecallLoadHistory();
    return;
  }
  var html = items.map(function (item, index) {
    var kind = item.kind === 'article' ? 'Wiki' : (item.kind === 'node' ? '图谱' : '报告');
    var block = item.block || null;
    var attrs = kbAskSourceAttrs(item.path, block ? block.ord : '', params.q);
    var scoreBits = [];
    var score = item.score !== undefined && item.score !== null ? Number(item.score) : (block && Number(block.score));
    if (score > 0) scoreBits.push('综合 ' + kbRecallScore(score));
    var semantic = item.semantic_score !== undefined && item.semantic_score !== null
      ? Number(item.semantic_score) : (block && Number(block.semantic));
    if (semantic > 0) scoreBits.push('语义 ' + kbRecallScore(semantic));
    var lexical = block && block.lexical !== undefined && block.lexical !== null
      ? Number(block.lexical) : (item.lexical !== undefined ? Number(item.lexical) : null);
    if (lexical !== null && lexical !== undefined && lexical > 0) scoreBits.push('词法 ' + kbRecallScore(lexical));
    var match = kbRecallMatchLabel((block && block.match) || item.match || '');
    var metaBits = [];
    if (item.date) metaBits.push(kbFmtDate(String(item.date)));
    if (match) metaBits.push(match);
    metaBits = metaBits.concat(scoreBits);
    var excerpt = '';
    if (block && (block.heading || block.text)) {
      excerpt = (block.heading ? '<div class="kb-recall-heading">' + esc(block.heading) + '</div>' : '') +
        (block.text ? '<p class="kb-recall-text">' + esc(block.text) + '</p>' : '');
    } else {
      var fallbackText = String(item.summary || item.snippet || '')
        .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\uFE0F]/gu, ' ')
        .replace(/\s+/g, ' ')
        .trim();
      if (fallbackText) excerpt = '<p class="kb-recall-text">' + esc(fallbackText) + '</p>';
    }
    return '<article class="kb-recall-item">' +
      '<div class="kb-recall-top"><span class="kb-recall-n">' + (index + 1) + '</span>' +
      '<button type="button" class="kb-linkbtn kb-recall-title"' + attrs + '>' + esc(item.title) + '</button>' +
      '<span class="kb-kind-tag">' + kind + '</span></div>' +
      (metaBits.length ? '<div class="kb-recall-meta">' + metaBits.map(function (bit) {
        return '<span>' + esc(bit) + '</span>';
      }).join('') + '</div>' : '') +
      excerpt + '</article>';
  }).join('');
  body.innerHTML = html;
  if (hint) {
    hint.textContent = '用时 ' + Number(data.elapsed_ms || 0) + ' ms · 模式 ' +
      kbAskModeLabel(data.mode || params.mode) + ' · 范围 ' + kbAskScopeLabel(usedScope) +
      ' · 权重 ' + kbRecallFixed(usedWeight) + ' · 最低分 ' + kbRecallFixed(usedMin) +
      ' · 共 ' + total + ' 条候选 · 返回 ' + returned + ' 条' +
      (filtered > 0 ? ' · 阈值过滤 ' + filtered + ' 条' : '');
  }
  if (_kbRecallPanel === 'history') kbRecallLoadHistory();
}

async function kbRecallLoadHistory() {
  var panel = kbEl('kb-recall-history-panel');
  if (!panel) return;
  var seq = ++_kbRecallHistSeq;
  panel.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>正在读取最近测试…</div>';
  var data = await safeFetch(API + '/kb/recall/history?limit=10');
  if (seq !== _kbRecallHistSeq) return;
  if (!data || data.ok === false) {
    _kbRecallHistory = [];
    panel.innerHTML = '<p class="kb-ask-error">' + esc((data && data.error) || '读取最近测试失败') + '</p>';
    return;
  }
  _kbRecallHistory = Array.isArray(data.items) ? data.items : [];
  kbRecallRenderHistory();
}

function kbRecallRenderHistory() {
  var panel = kbEl('kb-recall-history-panel');
  if (!panel) return;
  var items = _kbRecallHistory.slice(0, 10);
  if (!items.length) {
    panel.innerHTML = '<div class="kb-empty-card"><strong>还没有召回测试记录</strong>' +
      '<p>运行一次召回后会记在这里，最多保留最近 50 条。</p></div>';
    return;
  }
  panel.innerHTML = '<div class="kb-recall-panel-head">最近测试 · 点击恢复参数并重新运行</div>' +
    items.map(function (item, index) {
      var top = kbRecallTopList(item.top);
      var titles = top.map(function (row) { return row && row.title; }).filter(Boolean).slice(0, 3).join(' / ');
      var bits = [
        '模式 ' + kbAskModeLabel(item.mode || 'auto'),
        '范围 ' + kbAskScopeLabel(item.scope || 'all'),
        'Top ' + Number(item.limit || 6),
        '权重 ' + kbRecallFixed(item.semantic_weight),
        '最低分 ' + kbRecallFixed(item.min_score),
        '共 ' + Number(item.total || 0) + ' / 返回 ' + Number(item.returned || 0),
        '用时 ' + Number(item.elapsed_ms || 0) + ' ms',
        kbQaShortTime(item.created_at),
      ].filter(Boolean);
      return '<button type="button" class="kb-recall-hist" onclick="kbRecallRestoreHistory(' + index + ')">' +
        '<span class="kb-recall-hist-q">' + esc(item.q || '（空查询）') + '</span>' +
        '<span class="kb-recall-hist-meta">' + esc(bits.join(' · ')) + '</span>' +
        (titles ? '<span class="kb-recall-hist-top">命中：' + esc(titles) + '</span>' : '') +
        '</button>';
    }).join('');
}

function kbRecallRestoreHistory(index) {
  var item = _kbRecallHistory[index];
  if (!item || _kbRecallBusy) return;
  var input = kbEl('kb-recall-q');
  if (input) input.value = item.q || '';
  kbRecallSetSelect(kbEl('kb-recall-mode'), item.mode || 'auto');
  kbRecallSetSelect(kbEl('kb-recall-limit'), item.limit || 6, 'Top ');
  kbRecallSetSelect(kbEl('kb-recall-scope'), item.scope || 'all');
  var weightEl = kbEl('kb-recall-sem-weight');
  if (weightEl) weightEl.value = item.semantic_weight !== undefined && item.semantic_weight !== null
    ? String(item.semantic_weight) : '0.62';
  var minEl = kbEl('kb-recall-min-score');
  if (minEl) minEl.value = item.min_score !== undefined && item.min_score !== null
    ? String(item.min_score) : '0';
  var expectedEl = kbEl('kb-recall-expected');
  if (expectedEl) expectedEl.value = '';
  kbRecallRun();
}

async function kbRecallClearHistory() {
  if (_kbRecallBusy) return;
  kbRecallSetBusy(true, 'clear');
  var data = await safeFetch(API + '/kb/recall/history', { method: 'DELETE' });
  if (!_kbRecallBusy) return;
  kbRecallSetBusy(false);
  if (!data) return;
  if (data.ok === false) { showToast(data.error || '清空召回历史失败', 'error'); return; }
  _kbRecallHistory = [];
  kbRecallRenderHistory();
  showToast('已清空召回历史' + (data.cleared !== undefined ? '（' + Number(data.cleared) + ' 条）' : ''), 'success');
}

async function kbRecallLoadCases() {
  var panel = kbEl('kb-recall-cases-panel');
  if (!panel) return;
  var seq = ++_kbRecallCaseSeq;
  panel.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>正在读取评测题…</div>';
  var data = await safeFetch(API + '/kb/recall/cases?limit=50');
  if (seq !== _kbRecallCaseSeq) return;
  if (!data || data.ok === false) {
    _kbRecallCases = [];
    panel.innerHTML = '<p class="kb-ask-error">' + esc((data && data.error) || '读取评测题失败') + '</p>';
    return;
  }
  _kbRecallCases = Array.isArray(data.items) ? data.items : [];
  kbRecallRenderCases();
}

function kbRecallRenderCases() {
  var panel = kbEl('kb-recall-cases-panel');
  if (!panel) return;
  var html = '<div class="kb-recall-panel-head">评测题 · 勾选后运行评测；预期为空则只记录命中、不判通过</div>';
  if (_kbRecallEvalSummary) {
    var summary = _kbRecallEvalSummary || {};
    html += '<div class="kb-recall-eval-summary">评测完成：共 ' + Number(summary.total || 0) +
      ' 题 · 已标注 ' + Number(summary.labeled || 0) + ' 题 · 通过 ' + Number(summary.passed || 0) + ' 题</div>';
  }
  if (!_kbRecallCases.length) {
    html += '<div class="kb-empty-card"><strong>还没有保存的评测题</strong>' +
      '<p>填写查询与预期命中，点「保存为评测题」；评测只跑检索，不调用模型。</p></div>';
    panel.innerHTML = html;
    return;
  }
  html += _kbRecallCases.map(function (item, index) {
    var expected = item.expected || '';
    var bits = [
      '预期：' + (expected || '未标注'),
      '模式 ' + kbAskModeLabel(item.mode || 'auto'),
      '范围 ' + kbAskScopeLabel(item.scope || 'all'),
      'Top ' + Number(item.limit || 6),
      '权重 ' + kbRecallFixed(item.semantic_weight),
      '最低分 ' + kbRecallFixed(item.min_score),
    ];
    var result = _kbRecallEvalResults[item.id];
    var resultHtml = '';
    if (result) {
      var passed = result.passed;
      var label = passed === true ? '通过' : (passed === false ? '未通过' : '未标注');
      var cls = passed === true ? 'is-pass' : (passed === false ? 'is-fail' : 'is-unlabeled');
      var top = kbRecallTopList(result.top);
      var titles = top.map(function (row) { return row && row.title; }).filter(Boolean).slice(0, 3).join(' / ');
      resultHtml = '<div class="kb-recall-case-result">' +
        '<span class="kb-recall-case-badge ' + cls + '">' + label + '</span>' +
        '<span>用时 ' + Number(result.elapsed_ms || 0) + ' ms</span>' +
        (titles ? '<span class="kb-recall-case-top">' + esc(titles) + '</span>' : '') +
        '</div>';
    }
    return '<div class="kb-recall-case">' +
      '<label class="kb-recall-case-check"><input type="checkbox" data-case-id="' +
        escAttr(item.id) + '" checked aria-label="选择评测题：' + escAttr(kbQaSummary(item.q, 40)) + '"></label>' +
      '<div class="kb-recall-case-main">' +
        '<div class="kb-recall-case-q">' + esc(item.q || '') + '</div>' +
        '<div class="kb-recall-case-meta">' + esc(bits.join(' · ')) + '</div>' +
        resultHtml +
      '</div>' +
      '<button type="button" class="kb-btn kb-btn-ghost" onclick="kbRecallDeleteCase(' + index +
        ', this)">删除</button>' +
      '</div>';
  }).join('');
  panel.innerHTML = html;
}

async function kbRecallDeleteCase(index, btn) {
  var item = _kbRecallCases[index];
  if (!item || !item.id) return;
  if (btn) { btn.disabled = true; btn.textContent = '删除中…'; }
  var data = await safeFetch(API + '/kb/recall/cases/' + encodeURIComponent(String(item.id)), { method: 'DELETE' });
  if (!data) {
    if (btn) { btn.disabled = false; btn.textContent = '删除'; }
    return;
  }
  if (data.ok === false) {
    showToast(data.error || '删除评测题失败', 'error');
    if (btn) { btn.disabled = false; btn.textContent = '删除'; }
    return;
  }
  delete _kbRecallEvalResults[item.id];
  _kbRecallEvalSummary = null;
  showToast('已删除评测题', 'success');
  await kbRecallLoadCases();
}

async function kbRecallSaveCase() {
  if (_kbRecallBusy) return;
  var params = kbRecallParams();
  var input = kbEl('kb-recall-q');
  if (!params.q) {
    showToast('先输入一个查询再保存评测题');
    if (input) input.focus();
    return;
  }
  var seq = ++_kbRecallCaseSeq;
  kbRecallSetBusy(true, 'save');
  var data = await safeFetch(API + '/kb/recall/cases', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({
      q: params.q,
      expected: params.expected,
      mode: params.mode,
      scope: params.scope,
      limit: params.limit,
      semantic_weight: params.semantic_weight,
      min_score: params.min_score,
    }),
  });
  if (seq !== _kbRecallCaseSeq) return;
  kbRecallSetBusy(false);
  if (!data) return;
  if (data.ok === false) { showToast(data.error || '保存评测题失败', 'error'); return; }
  showToast('已保存评测题', 'success');
  var expectedEl = kbEl('kb-recall-expected');
  if (expectedEl) expectedEl.value = '';
  _kbRecallEvalSummary = null;
  kbRecallShowPanel('cases');
  await kbRecallLoadCases();
}

async function kbRecallEval() {
  if (_kbRecallBusy) return;
  var seq = ++_kbRecallEvalSeq;
  kbRecallSetBusy(true, 'eval');
  if (!_kbRecallCases.length) await kbRecallLoadCases();
  if (seq !== _kbRecallEvalSeq) return;
  if (!_kbRecallCases.length) {
    kbRecallSetBusy(false);
    showToast('还没有可运行的评测题');
    return;
  }
  var panel = kbEl('kb-recall-cases-panel');
  var visible = panel && !panel.classList.contains('bl-hidden');
  var ids = [];
  if (visible) {
    var boxes = panel.querySelectorAll('input[data-case-id]:checked');
    for (var i = 0; i < boxes.length; i++) {
      var id = Number(boxes[i].getAttribute('data-case-id'));
      if (isFinite(id)) ids.push(id);
    }
    if (!ids.length) {
      kbRecallSetBusy(false);
      showToast('先勾选要评测的题');
      return;
    }
  }
  var data = await safeFetch(API + '/kb/recall/eval', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(ids.length ? { ids: ids } : {}),
  });
  if (seq !== _kbRecallEvalSeq) return;
  kbRecallSetBusy(false);
  if (!data) return;
  if (data.ok === false) { showToast(data.error || '运行评测失败', 'error'); return; }
  var results = Array.isArray(data.results) ? data.results : [];
  results.forEach(function (result) {
    if (result && result.id !== undefined && result.id !== null) _kbRecallEvalResults[result.id] = result;
  });
  _kbRecallEvalSummary = data.summary || null;
  kbRecallShowPanel('cases');
  kbRecallRenderCases();
  showToast('评测完成', 'success');
  var hint = kbEl('kb-recall-hint');
  if (hint && data.summary) {
    hint.textContent = '评测：共 ' + Number(data.summary.total || 0) + ' 题 · 已标注 ' +
      Number(data.summary.labeled || 0) + ' 题 · 通过 ' + Number(data.summary.passed || 0) + ' 题';
  }
}

// ---------- 编译状态 + 编译操作 ----------
var _kbCompileSeq = 0;
var _kbCompileBusy = false;
var _kbCompileAiReady = false;
var KB_COMPILE_ACTIONS = {
  blocks: { label: '补块索引', title: '补齐缺少的正文块索引' },
  embed: { label: '补向量', title: '为待补报告生成向量' },
  graph: { label: '重建图谱', title: '按报告标签与实体重建知识图谱' },
  wiki: { label: '生成 Wiki', title: '生成下一篇 LLM Wiki 文章', ai: true },
  wiki_verify: { label: '回验 Wiki', title: '回验一篇 LLM Wiki 文章', ai: true },
};

function kbCompileOpen() {
  var panel = kbEl('kb-compile-status');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  kbCompileSyncActions();
  kbCompileLoad();
}

function kbCompileClose() {
  var panel = kbEl('kb-compile-status');
  if (panel) panel.classList.add('bl-hidden');
  _kbCompileSeq += 1;
}

function kbCompileFmt(value) {
  var n = Number(value);
  return isFinite(n) ? n.toLocaleString('zh-CN') : '—';
}

function kbCompileCard(title, badge, badgeClass, main, mainSub, metrics, note) {
  return '<section class="kb-ops-card">' +
    '<div class="kb-ops-card-head"><h3>' + esc(title) + '</h3>' +
    '<span class="kb-ops-badge ' + badgeClass + '">' + esc(badge) + '</span></div>' +
    '<div class="kb-ops-main">' + esc(main) + (mainSub ? '<span>' + esc(mainSub) + '</span>' : '') + '</div>' +
    '<div class="kb-ops-metrics">' + (metrics || []).map(function (row) {
      return '<div class="kb-ops-metric"><span>' + esc(row[0]) + '</span><strong>' + esc(row[1]) + '</strong></div>';
    }).join('') + '</div>' +
    (note ? '<p class="kb-ops-note">' + esc(note) + '</p>' : '') +
    '</section>';
}

function kbCompileActionLabel(action) {
  var meta = KB_COMPILE_ACTIONS[action];
  return meta ? meta.label : (action || '编译操作');
}

function kbCompileSyncActions() {
  var note = kbEl('kb-compile-actions-note');
  var buttons = document.querySelectorAll('#kb-compile-status [data-compile-action]');
  for (var i = 0; i < buttons.length; i++) {
    var button = buttons[i];
    var action = button.getAttribute('data-compile-action');
    var meta = KB_COMPILE_ACTIONS[action] || {};
    var blocked = _kbCompileBusy || (!!meta.ai && !_kbCompileAiReady);
    button.disabled = blocked;
    button.setAttribute('aria-disabled', blocked ? 'true' : 'false');
    if (_kbCompileBusy) button.title = '编译操作进行中…';
    else if (meta.ai && !_kbCompileAiReady) button.title = 'AI 桥未配置，无法执行 Wiki 操作';
    else button.title = meta.title || '';
  }
  if (!note) return;
  if (_kbCompileBusy) note.textContent = '编译操作进行中，完成后会刷新卡片与最近操作…';
  else if (!_kbCompileAiReady) note.textContent = 'AI 桥未配置：Wiki 动作已禁用，其余动作可用。';
  else note.textContent = '动作会真实改变索引或派生数据；长动作可能需要等待数十秒。';
}

function kbCompileResult(text, tone) {
  var box = kbEl('kb-compile-result');
  if (!box) return;
  box.className = 'kb-compile-result' + (tone ? ' is-' + tone : '');
  box.textContent = text || '';
}

function kbCompileRecentHtml(events) {
  if (!events.length) return '<p class="kb-compile-recent-empty">还没有编译操作记录</p>';
  return events.map(function (event) {
    var payload = event.payload || {};
    var ok = payload.ok !== false;
    var label = payload.label || kbCompileActionLabel(payload.action);
    var slice = kbAuditSlice(event.at);
    var time = slice.time || kbQaShortTime(event.at);
    return '<div class="kb-compile-op">' +
      '<span class="kb-ops-badge ' + (ok ? 'is-ok' : 'is-error') + '">' + (ok ? '完成' : '失败') + '</span>' +
      '<span class="kb-compile-op-label">' + esc(label) + '</span>' +
      '<time class="kb-compile-op-time">' + esc(time) + '</time>' +
      (payload.message ? '<span class="kb-compile-op-msg">' + esc(payload.message) + '</span>' : '') +
      '</div>';
  }).join('');
}

async function kbCompileLoadRecent(seq) {
  var box = kbEl('kb-compile-recent');
  if (!box) return;
  var data = await safeFetch(API + '/kb/events?kind=compile_action&limit=5');
  if (seq !== _kbCompileSeq) return;
  if (!data || data.ok === false) {
    box.innerHTML = '<p class="kb-ask-error">' +
      esc((data && data.error) || '读取最近编译操作失败') + '</p>';
    return;
  }
  var events = Array.isArray(data.events) ? data.events : [];
  box.innerHTML = kbCompileRecentHtml(events);
}

async function kbCompileLoad() {
  var body = kbEl('kb-compile-body');
  var hint = kbEl('kb-compile-hint');
  if (!body) return;
  var seq = ++_kbCompileSeq;
  body.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>正在检查编译状态…</div>';
  if (hint) hint.textContent = '';
  var results = await Promise.all([
    safeFetch(API + '/kb/trace/stats'),
    safeFetch(API + '/kb/embed/stats'),
    safeFetch(API + '/graph/stats'),
    safeFetch(API + '/wiki/stats'),
  ]);
  if (seq !== _kbCompileSeq) return;
  var trace = results[0] || {};
  var embed = results[1] || {};
  var graph = results[2] || {};
  var wiki = results[3] || {};
  var blocks = trace.blocks || {};
  var blockEmbed = trace.embed || {};
  var embedStats = embed.stats || {};
  var wikiMode = wiki.mode || 'disabled';
  _kbCompileAiReady = wikiMode === 'ai';
  var wikiStale = Number(wiki.stale || 0);
  var wikiPending = Number(wiki.pending_jobs || 0);
  var embedBadge = embed.available && embed.enabled ? '可用' : '未启用';
  var embedBadgeClass = embed.available && embed.enabled ? 'is-ok' : 'is-muted';
  var embedNote = embed.model ? '模型 ' + embed.model : (embed.error || '');
  var embedPending = Number(embedStats.pending || 0);
  if (embed.available && embed.enabled && embedPending > 0) {
    embedBadge = '补向量中';
    embedBadgeClass = 'is-warn';
  }
  var blockZero = (blocks.lowest || []).filter(function (item) { return Number(item.blocks || 0) === 0; }).length;
  var graphLive = graph.states && graph.states.live !== undefined ? graph.states.live : graph.pages;
  var wikiBadge = wikiMode !== 'ai' ? '未启用' : (wikiStale || wikiPending ? '需关注' : '可用');
  var wikiBadgeClass = wikiMode !== 'ai' ? 'is-muted' : (wikiStale || wikiPending ? 'is-warn' : 'is-ok');
  var wikiNote = [wiki.model, wiki.note].filter(Boolean).join(' · ');
  var cards = [
    kbCompileCard(
      '块索引',
      Number(blocks.blocks || 0) > 0 ? '已建立' : '待构建',
      Number(blocks.blocks || 0) > 0 ? 'is-ok' : 'is-muted',
      kbCompileFmt(blocks.blocks),
      ' / ' + kbCompileFmt(blocks.docs) + ' 篇报告',
      [['平均覆盖', kbCompileFmt(blocks.avg_per_doc) + ' 块/篇'],
       ['重索引覆盖', Math.round(Number(blocks.avg_coverage || 0) * 100) + '%'],
       ['空块页面', kbCompileFmt(blockZero) + ' 篇']],
      blockZero ? '有 ' + blockZero + ' 篇报告没有可用块，可稍后重新扫描或重建切片。' : '报告正文已切成可检索的段落块。'
    ),
    kbCompileCard(
      '向量',
      embedBadge,
      embedBadgeClass,
      kbCompileFmt(embedStats.embedded) + ' / ' + kbCompileFmt(embedStats.total),
      ' 篇报告已嵌入',
      [['待补', kbCompileFmt(embedPending) + ' 篇'],
       ['模型', embed.model || '—'],
       ['维度', embed.dim ? kbCompileFmt(embed.dim) : '—']],
      embedNote || '用于语义探索与混合排序。'
    ),
    kbCompileCard(
      '知识图谱',
      Number(graph.pages || 0) > 0 ? '已编译' : '待编译',
      Number(graph.pages || 0) > 0 ? 'is-ok' : 'is-muted',
      kbCompileFmt(graph.pages),
      ' 个页面 · ' + kbCompileFmt(graphLive) + ' 个 live',
      [['实体 / 主题', kbCompileFmt(graph.entities) + ' / ' + kbCompileFmt(graph.topics)],
       ['共现边', kbCompileFmt(graph.edges)],
       ['互链 / 来源', kbCompileFmt(graph.links) + ' / ' + kbCompileFmt(graph.sources)]],
      '节点与共现关系由报告标签与实体确定性编译。'
    ),
    kbCompileCard(
      'LLM Wiki',
      wikiBadge,
      wikiBadgeClass,
      kbCompileFmt(wiki.articles),
      ' 篇文章 · ' + kbCompileFmt(wiki.sources) + ' 条来源',
      [['AI 模式', wikiMode === 'ai' ? '可用' : '未启用'],
       ['过期 / 待生成', kbCompileFmt(wikiStale) + ' / ' + kbCompileFmt(wikiPending)],
       ['候选主题', kbCompileFmt(wiki.candidates)]],
      wikiNote || '由模型综合多篇报告写成的可追溯长文。'
    ),
  ].join('');
  var chain = '报告 ' + kbCompileFmt(embedStats.total) + ' → 切片 ' + kbCompileFmt(blocks.blocks) +
    ' → 图谱 ' + kbCompileFmt(graph.pages) + ' 节点 → Wiki ' + kbCompileFmt(wiki.articles) + ' 篇';
  body.innerHTML = '<div class="kb-ops-summary"><span class="kb-ops-summary-label">编译链</span>' +
    esc(chain) + '</div><div class="kb-ops-grid">' + cards + '</div>';
  kbCompileSyncActions();
  if (hint) hint.textContent = '状态检查 · ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });
  await kbCompileLoadRecent(seq);
}

/** 编译动作需要把后端的 4xx/503 中文错误显示在模态里，所以这里保留错误体。 */
async function kbCompilePost(action) {
  var response;
  try {
    response = await fetch(API + '/kb/compile/run', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: action }),
    });
  } catch (error) {
    var offline = (typeof navigator !== 'undefined' && navigator.onLine === false) ||
      (typeof TypeError !== 'undefined' && error instanceof TypeError);
    if (offline) updateOfflineBar(true);
    return { ok: false, error: offline ? '离线：恢复网络后再试' : ((error && error.message) || '请求失败'), network: true };
  }
  var data = null;
  try { data = await response.json(); } catch (error) { data = null; }
  if (response.status === 401) {
    showToast('DSH 会话已失效，请刷新页面后重试', 'error', 4000);
    return { ok: false, error: 'DSH 会话已失效，请刷新页面后重试' };
  }
  if (!response.ok) {
    return { ok: false, error: (data && data.error) || ('HTTP ' + response.status) };
  }
  if (!data) return { ok: false, error: '编译接口响应无法解析' };
  return data;
}

async function kbCompileRun(action) {
  if (_kbCompileBusy) return;
  var meta = KB_COMPILE_ACTIONS[action];
  if (!meta) return;
  if (meta.ai && !_kbCompileAiReady) {
    showToast('AI 桥未配置，无法执行 Wiki 操作', 'warning');
    return;
  }
  _kbCompileBusy = true;
  kbCompileSyncActions();
  kbCompileResult('正在执行「' + meta.label + '」… 长动作可能需要数十秒', 'busy');
  var data = await kbCompilePost(action);
  if (!(data && data.network)) await kbCompileLoad();
  _kbCompileBusy = false;
  kbCompileSyncActions();
  if (data && data.ok) {
    var label = data.label || meta.label;
    var message = data.message || '已完成';
    var elapsed = data.elapsed_ms !== undefined && data.elapsed_ms !== null
      ? ' · 用时 ' + Number(data.elapsed_ms) + ' ms' : '';
    kbCompileResult('已完成「' + label + '」：' + message + elapsed, 'ok');
    showToast('编译完成：' + label, 'success');
  } else {
    var error = (data && (data.error || data.message)) || '编译操作失败';
    kbCompileResult('执行失败：' + error, 'error');
    showToast(error, 'error');
  }
}

// ---------- 操作记录（只读时间线） ----------
var _kbAuditSeq = 0;

function kbAuditOpen() {
  var panel = kbEl('kb-audit');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  kbAuditLoad();
}

function kbAuditClose() {
  var panel = kbEl('kb-audit');
  if (panel) panel.classList.add('bl-hidden');
  _kbAuditSeq += 1;
}

function kbAuditSlice(at) {
  var m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?/.exec(String(at || ''));
  if (!m) return { date: '', time: at || '' };
  return {
    date: m[2] + '-' + m[3],
    time: m[4] + ':' + m[5] + (m[6] ? ':' + m[6] : ''),
  };
}

function kbAuditDescribe(event) {
  var kind = event.kind || '';
  var payload = event.payload || {};
  var out = { label: kind || '事件', text: '', tone: 'other', detail: '' };
  if (kind === 'ingest') {
    out.label = '入库';
    out.tone = 'ingest';
    out.text = payload.title ? '写入《' + payload.title + '》' : '写入一篇文档';
    out.detail = [payload.category, payload.mime, payload.source].filter(Boolean).join(' · ');
  } else if (kind === 'state') {
    out.label = payload.bulk ? '批量状态' : '状态';
    out.tone = 'state';
    var actions = [];
    if (payload.read !== undefined) actions.push(payload.read ? '标记已读' : '标为未读');
    if (payload.starred !== undefined) actions.push(payload.starred ? '收藏' : '取消收藏');
    if (payload.later !== undefined) actions.push(payload.later ? '稍后读' : '取消稍后读');
    out.text = actions.length ? actions.join('、') : '更新报告状态';
  } else if (kind === 'public') {
    out.label = '公开';
    out.tone = 'state';
    out.text = payload.public ? '公开报告' : '取消公开';
  } else if (kind === 'ai_enrich') {
    out.label = 'AI 摘要';
    out.tone = 'ai';
    out.text = '更新 AI 摘要与标签';
    var tags = Array.isArray(payload.tags) && payload.tags.length ? '标签：' + payload.tags.join('、') : '';
    var len = payload.summary_len ? '摘要 ' + payload.summary_len + ' 字' : '';
    out.detail = [tags, len].filter(Boolean).join(' · ');
  } else if (kind === 'classify' || kind === 'reclassify') {
    out.label = kind === 'classify' ? 'AI 分类' : '规则分类';
    out.tone = 'classify';
    var from = payload.from || {};
    var to = payload.to || {};
    var changes = [];
    if (from.category !== to.category) changes.push('分类「' + (from.category || '未分类') + '」→「' + (to.category || '未分类') + '」');
    if (from.series !== to.series) changes.push('系列「' + (from.series || '无') + '」→「' + (to.series || '无') + '」');
    out.text = changes.length ? changes.join('；') : '分类结果更新';
    out.detail = payload.reason || payload.source || '';
  } else if (kind === 'source_meta') {
    out.label = '来源可信度';
    out.tone = 'state';
    var before = payload.from || {};
    var after = payload.to || {};
    var sourceChanges = [];
    if ((before.source_credibility || 'unknown') !== (after.source_credibility || 'unknown')) {
      sourceChanges.push('可信度 ' + kbCredLabel(before.source_credibility) + ' → ' + kbCredLabel(after.source_credibility));
    }
    if ((before.source_scope || '') !== (after.source_scope || '')) sourceChanges.push('更新适用范围');
    out.text = sourceChanges.length ? sourceChanges.join('；') : '来源信息更新';
  } else if (kind === 'ai_error' || kind === 'classify_error') {
    out.label = 'AI 错误';
    out.tone = 'error';
    out.text = kind === 'ai_error' ? 'AI 摘要失败' : 'AI 分类失败';
    out.detail = payload.error || '';
  } else if (kind === 'remove') {
    out.label = '移除';
    out.tone = 'error';
    out.text = '报告已从索引移除';
    out.detail = payload.reason || '';
  } else if (kind === 'doc_update') {
    out.label = '文档更新';
    out.tone = 'doc';
    out.text = '文档内容更新';
    out.detail = payload.uid ? 'uid ' + payload.uid : '';
  } else if (kind === 'migrate') {
    out.label = '迁移';
    out.tone = 'doc';
    out.text = '迁移报告记录';
  } else if (kind === 'qa_ask') {
    out.label = '智能问答';
    out.tone = 'ai';
    out.text = payload.question ? '提问「' + payload.question + '」' : '发起一次问答';
    var qaBits = [];
    if (payload.scope) qaBits.push('范围 ' + kbAskScopeLabel(payload.scope));
    if (payload.mode) qaBits.push('模式 ' + kbAskModeLabel(payload.mode));
    if (payload.citations !== undefined && payload.citations !== null) {
      qaBits.push('引用 ' + Number(payload.citations || 0));
    }
    if (payload.cached) qaBits.push(payload.cache_kind === 'qa_card' ? '问答卡命中' : '缓存命中');
    if (payload.empty) qaBits.push('证据不足');
    if (payload.turn_id) qaBits.push('轮次 #' + payload.turn_id);
    out.detail = qaBits.join(' · ');
  } else if (kind === 'qa_feedback') {
    out.label = '回答反馈';
    out.tone = 'state';
    var feedbackValue = Number(payload.value || 0);
    out.text = feedbackValue > 0 ? '标记回答有用' : (feedbackValue < 0 ? '标记回答没用' : '取消回答反馈');
    out.detail = payload.question ? '问题：' + payload.question : '';
  } else if (kind === 'qa_card_save' || kind === 'qa_card_delete') {
    out.label = '问答卡';
    out.tone = 'state';
    out.text = kind === 'qa_card_save' ? '保存问答卡' : '删除问答卡';
    var cardBits = [];
    if (payload.question) cardBits.push('「' + payload.question + '」');
    if (payload.kind) cardBits.push('类型 ' + payload.kind);
    if (payload.id) cardBits.push('#' + payload.id);
    out.detail = cardBits.join(' · ');
  } else if (kind === 'recall_test') {
    out.label = '召回测试';
    out.tone = 'ai';
    out.text = payload.q ? '测试召回「' + payload.q + '」' : '运行召回测试';
    var recallBits = [];
    if (payload.mode) recallBits.push('模式 ' + kbAskModeLabel(payload.mode));
    if (payload.scope) recallBits.push('范围 ' + kbAskScopeLabel(payload.scope));
    if (payload.limit !== undefined) recallBits.push('Top ' + Number(payload.limit));
    if (payload.semantic_weight !== undefined) recallBits.push('权重 ' + kbRecallFixed(payload.semantic_weight));
    if (payload.min_score !== undefined) recallBits.push('最低分 ' + kbRecallFixed(payload.min_score));
    if (payload.total !== undefined) recallBits.push('共 ' + Number(payload.total) + ' / 返回 ' + Number(payload.returned || 0));
    out.detail = recallBits.join(' · ');
  } else if (kind === 'recall_case_save') {
    out.label = '评测题';
    out.tone = 'state';
    out.text = payload.q ? '保存评测题「' + payload.q + '」' : '保存评测题';
    var caseBits = [];
    caseBits.push(payload.expected ? '预期 ' + payload.expected : '未标注预期');
    if (payload.id) caseBits.push('#' + payload.id);
    out.detail = caseBits.join(' · ');
  } else if (kind === 'recall_eval' || kind === 'recall_case_eval') {
    out.label = '运行评测';
    out.tone = 'ai';
    var evalBits = [];
    if (payload.q) evalBits.push('「' + payload.q + '」');
    if (payload.expected) evalBits.push('预期 ' + payload.expected);
    if (payload.passed !== undefined && payload.passed !== null) {
      evalBits.push(payload.passed ? '通过' : '未通过');
    }
    if (payload.ids && Array.isArray(payload.ids)) evalBits.push('题数 ' + payload.ids.length);
    var evalSummary = payload.summary || {};
    if (evalSummary.total !== undefined) {
      evalBits.push('共 ' + Number(evalSummary.total) + ' 题 · 已标注 ' +
        Number(evalSummary.labeled || 0) + ' · 通过 ' + Number(evalSummary.passed || 0));
    } else if (payload.passed_total !== undefined || payload.failed !== undefined) {
      evalBits.push('通过 ' + Number(payload.passed_total || 0) + ' / 未通过 ' + Number(payload.failed || 0));
    }
    out.text = '运行召回评测';
    out.detail = evalBits.join(' · ');
  } else if (kind === 'compile_action') {
    out.label = '编译操作';
    out.tone = payload.ok === false ? 'error' : 'ingest';
    out.text = (payload.ok === false ? '编译失败：' : '编译操作：') +
      (payload.label || kbCompileActionLabel(payload.action));
    var compileBits = [];
    if (payload.limit !== undefined) compileBits.push('上限 ' + Number(payload.limit));
    if (payload.message) compileBits.push(payload.message);
    if (payload.error) compileBits.push(payload.error);
    out.detail = compileBits.join(' · ');
  } else {
    out.text = '记录了一条变更';
  }
  return out;
}

async function kbAuditLoad() {
  var body = kbEl('kb-audit-body');
  var hint = kbEl('kb-audit-hint');
  if (!body) return;
  var seq = ++_kbAuditSeq;
  body.innerHTML = '<div class="kb-loading"><span class="kb-spinner" aria-hidden="true"></span>正在读取操作记录…</div>';
  var data = await safeFetch(API + '/kb/events?limit=100');
  if (seq !== _kbAuditSeq) return;
  if (!data || data.ok === false) {
    body.innerHTML = '<p class="kb-ask-error">' + esc((data && data.error) || '读取操作记录失败') + '</p>';
    if (hint) hint.textContent = '读取失败';
    return;
  }
  var events = data.events || [];
  if (!events.length) {
    body.innerHTML = '<div class="kb-empty-card"><strong>还没有操作记录</strong>' +
      '<p>入库、AI 摘要、分类、状态，以及问答、召回、编译操作后会出现在这里。</p></div>';
    if (hint) hint.textContent = '最近 100 条 · 倒序';
    return;
  }
  var lastDate = '';
  var rows = events.map(function (event) {
    var desc = kbAuditDescribe(event);
    var slice = kbAuditSlice(event.at);
    var day = '';
    if (slice.date && slice.date !== lastDate) {
      lastDate = slice.date;
      day = '<div class="kb-audit-day">' + esc(slice.date) + '</div>';
    }
    var detail = desc.detail ? '<span class="kb-audit-detail">' + esc(desc.detail) + '</span>' : '';
    var model = event.model ? '<span class="kb-audit-model">' + esc(event.model) + '</span>' : '';
    var path = event.path
      ? '<button type="button" class="kb-linkbtn kb-audit-path" onclick="kbOpenPath(\'' +
        escAttr(event.path) + '\')">' + esc(event.path) + '</button>'
      : '';
    return day + '<article class="kb-audit-row">' +
      '<div class="kb-audit-row-head"><span class="kb-audit-kind is-' + desc.tone + '">' + esc(desc.label) + '</span>' +
      '<span class="kb-audit-text">' + esc(desc.text) + '</span>' +
      '<time class="kb-audit-time">' + esc(slice.time) + '</time></div>' +
      (path || detail || model ? '<div class="kb-audit-row-meta">' + path + detail + model + '</div>' : '') +
      '</article>';
  }).join('');
  body.innerHTML = rows;
  if (hint) hint.textContent = '最近 ' + events.length + ' 条 · 倒序 · ' +
    new Date().toLocaleTimeString('zh-CN', { hour12: false });
}

// ---------- 批量操作 ----------

function kbToggleSelectMode(force) {
  _kbSelectMode = typeof force === 'boolean' ? force : !_kbSelectMode;
  if (!_kbSelectMode) _kbSelected = {};
  var btn = kbEl('kb-select-toggle');
  if (btn) {
    btn.classList.toggle('is-on', _kbSelectMode);
    btn.setAttribute('aria-pressed', _kbSelectMode ? 'true' : 'false');
  }
  kbRenderList();
  kbRenderBatchbar();
}

function kbToggleSelect(input) {
  var path = input.getAttribute('data-path') || '';
  if (!path) return;
  if (input.checked) _kbSelected[path] = true;
  else delete _kbSelected[path];
  var card = input.closest('.kb-item');
  if (card) card.classList.toggle('is-selected', input.checked);
  kbRenderBatchbar();
}

function kbSelectedPaths() {
  return Object.keys(_kbSelected).filter(function (path) { return _kbSelected[path]; });
}

function kbRenderBatchbar() {
  var bar = kbEl('kb-batchbar');
  if (!bar) return;
  bar.classList.toggle('bl-hidden', !_kbSelectMode);
  if (!_kbSelectMode) return;
  var paths = kbSelectedPaths();
  var count = kbEl('kb-batch-count');
  if (count) count.textContent = '已选 ' + paths.length + ' 篇';
  bar.querySelectorAll('[data-batch="copy"]').forEach(function (btn) {
    var hasPublic = paths.some(function (path) { return !!_kbPublicPaths[path]; });
    btn.disabled = !hasPublic;
  });
  ['read', 'star', 'public', 'unpublic'].forEach(function (action) {
    bar.querySelectorAll('[data-batch="' + action + '"]').forEach(function (btn) {
      btn.disabled = paths.length === 0;
    });
  });
}

async function kbBatchAction(action) {
  if (action === 'exit') { kbToggleSelectMode(false); return; }
  if (action === 'all') {
    _kbItems.forEach(function (item) { _kbSelected[item.path] = true; });
    kbRenderList();
    kbRenderBatchbar();
    return;
  }
  if (action === 'clear') {
    _kbSelected = {};
    kbRenderList();
    kbRenderBatchbar();
    return;
  }
  var paths = kbSelectedPaths();
  if (!paths.length) { showToast('先勾选要操作的报告'); return; }
  // P2-5：撤销要还原“操作前”的状态，而不是机械取反（否则会把本来就收藏的条目一起取消）。
  var before = {};
  _kbItems.forEach(function (item) {
    if (paths.indexOf(item.path) !== -1) {
      before[item.path] = { read: !!item.read, starred: !!item.starred, public: !!item.public };
    }
  });
  if (action === 'copy') {
    var urls = paths.filter(function (path) { return !!_kbPublicPaths[path]; }).map(kbPublicUrl);
    if (!urls.length) { showToast('选中的报告都还没公开'); return; }
    await kbCopyText(urls.join('\n'), '已复制 ' + urls.length + ' 条公开链接');
    return;
  }
  var payload = { paths: paths };
  var label = '';
  if (action === 'read') { payload.read = true; label = '已标记已读'; }
  else if (action === 'star') { payload.starred = true; label = '已收藏'; }
  else if (action === 'public') { payload.public = true; label = '已公开'; }
  else if (action === 'unpublic') { payload.public = false; label = '已取消公开'; }
  var data = await safeFetch(API + '/kb/bulk', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!data) return;
  _kbSelected = {};
  showToast(label + '（' + (data.updated || 0) + ' 篇）' + ((data.missing || []).length ? '，' + data.missing.length + ' 篇未找到' : ''));
  if (action === 'read' || action === 'star' || action === 'public' || action === 'unpublic') {
    var field = action === 'read' ? 'read' : (action === 'star' ? 'starred' : 'public');
    var target = action === 'public';
    var revert = paths.filter(function (path) {
      var prev = before[path];
      if (!prev) return false;
      return action === 'unpublic' ? prev.public === true : prev[field] !== target;
    });
    if (revert.length) {
      kbUndoToast(label + '：' + (data.updated || 0) + ' 篇', function () {
        var body = { paths: revert };
        body[field] = action === 'unpublic';
        if (action === 'read') body.read = false;
        return fetch(API + '/kb/bulk', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }).then(function (resp) { return resp.json(); }).then(function () {
          kbLoadTree();
          kbLoad();
        });
      });
    }
  }
  await kbLoadPublicState();
  kbLoadTree();
  kbLoad();
}

async function kbCopyText(text, okMessage) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(okMessage || '已复制');
  } catch (err) {
    window.prompt('复制下面的内容：', text);
  }
}

// ---------- 搜索历史 ----------

function kbReadStore(key, fallback) {
  try {
    var raw = window.localStorage.getItem(key);
    var value = raw ? JSON.parse(raw) : fallback;
    return Array.isArray(value) ? value : fallback;
  } catch (err) {
    return fallback;
  }
}

function kbWriteStore(key, value) {
  try { window.localStorage.setItem(key, JSON.stringify(value)); } catch (err) { /* 隐私模式忽略 */ }
}

function kbLoadHistory() { _kbHist = kbReadStore(KB_HIST_KEY, []); }

function kbPushHistory(query) {
  var q = (query || '').trim();
  if (q.length < 2) return;
  _kbHist = _kbHist.filter(function (item) { return item !== q; });
  _kbHist.unshift(q);
  _kbHist = _kbHist.slice(0, 8);
  kbWriteStore(KB_HIST_KEY, _kbHist);
  kbRenderHistory();
}

function kbRenderHistory() {
  var box = kbEl('kb-search-hist');
  var input = kbEl('kb-search');
  if (!box || !input) return;
  if (!_kbHist.length || input.value) { box.classList.add('bl-hidden'); return; }
  box.innerHTML = _kbHist.map(function (q, index) {
    return '<span class="kb-hist-row" role="option">' +
      '<button type="button" class="kb-hist-item" data-hist="' + escAttr(q) + '" onclick="kbUseHistory(this.dataset.hist)">' +
        esc(q) + '</button>' +
      '<button type="button" class="kb-iconbtn kb-hist-del" aria-label="删除这条搜索历史" ' +
        'onclick="kbDeleteHistory(' + index + ')">✕</button></span>';
  }).join('');
  box.classList.remove('bl-hidden');
}

function kbUseHistory(q) {
  var input = kbEl('kb-search');
  if (input) input.value = q;
  kbState.q = q;
  kbState.offset = 0;
  var box = kbEl('kb-search-hist');
  if (box) box.classList.add('bl-hidden');
  kbLoadTree();
  kbLoad();
}

function kbDeleteHistory(index) {
  _kbHist.splice(index, 1);
  kbWriteStore(KB_HIST_KEY, _kbHist);
  kbRenderHistory();
}

function kbBindHistory() {
  var input = kbEl('kb-search');
  var box = kbEl('kb-search-hist');
  if (!input || !box) return;
  input.addEventListener('focus', function () { kbRenderHistory(); });
  input.addEventListener('blur', function () {
    setTimeout(function () {
      if (document.activeElement === input) return;
      box.classList.add('bl-hidden');
    }, 180);
  });
}

// ---------- 已保存筛选 ----------

function kbLoadSaved() { _kbSaved = kbReadStore(KB_SAVED_KEY, []); }

function kbFilterSnapshot() {
  return {
    q: kbState.q,
    category: kbState.category,
    channel: kbState.channel,
    credibility: kbState.credibility,
    series: kbState.series,
    dateFrom: kbState.dateFrom,
    dateTo: kbState.dateTo,
    view: kbState.view,
    sort: kbState.sort,
    mode: kbState.mode,
  };
}

function kbFilterLabel(snap) {
  var parts = [];
  if (snap.q) parts.push('「' + snap.q + '」');
  if (snap.category) parts.push(snap.category);
  if (snap.channel) parts.push('来源：' + snap.channel);
  if (snap.credibility) parts.push('可信度：' + kbCredLabel(snap.credibility));
  if (snap.series) parts.push(snap.series);
  if (snap.dateFrom || snap.dateTo) parts.push((snap.dateFrom || '…') + '→' + (snap.dateTo || '…'));
  if (snap.view && snap.view !== 'all') parts.push({ unread: '未读', starred: '收藏', public: '公开' }[snap.view] || snap.view);
  return parts.join(' · ') || '全部报告';
}

function kbSaveFilter() {
  var name = window.prompt('给当前筛选起个名字：', kbFilterLabel(kbFilterSnapshot()));
  if (name === null) return;
  name = (name || '').trim();
  if (!name) { showToast('名字不能为空'); return; }
  _kbSaved.unshift({ name: name.slice(0, 40), snap: kbFilterSnapshot() });
  _kbSaved = _kbSaved.slice(0, 10);
  kbWriteStore(KB_SAVED_KEY, _kbSaved);
  kbRenderSaved();
  showToast('已保存筛选「' + name + '」');
}

async function kbApplySaved(index) {
  var entry = _kbSaved[index];
  if (!entry || !entry.snap) return;
  var snap = entry.snap;
  kbState.q = snap.q || '';
  kbState.category = snap.category || '';
  kbState.channel = snap.channel || '';
  kbState.credibility = snap.credibility || '';
  kbState.series = snap.series || '';
  kbState.date = '';
  kbState.dateFrom = snap.dateFrom || '';
  kbState.dateTo = snap.dateTo || '';
  kbState.view = snap.view || 'all';
  kbState.sort = snap.sort || 'date_desc';
  kbState.mode = snap.mode || 'hybrid';
  kbState.offset = 0;
  var input = kbEl('kb-search');
  if (input) input.value = kbState.q;
  kbRenderSort();
  var clear = kbEl('kb-search-clear');
  if (clear) clear.classList.toggle('bl-hidden', !kbState.q);
  kbSyncDateInputs();
  kbRenderMode();
  kbLoadTree();
  kbLoad();
}

function kbDeleteSaved(index) {
  _kbSaved.splice(index, 1);
  kbWriteStore(KB_SAVED_KEY, _kbSaved);
  kbRenderSaved();
}

function kbRenderSaved() {
  var box = kbEl('kb-saved');
  var empty = kbEl('kb-saved-empty');
  var wrap = kbEl('kb-saved-wrap');
  if (!box) return;
  // 一条都没存过时整段不出现：空态文案本身也是噪音。
  if (wrap) wrap.classList.toggle('bl-hidden', !_kbSaved.length);
  if (empty) empty.classList.toggle('bl-hidden', !!_kbSaved.length);
  box.innerHTML = _kbSaved.map(function (entry, index) {
    return '<span class="kb-saved-row">' +
      '<button type="button" class="kb-saved-item" data-saved="' + index + '" title="' + escAttr(kbFilterLabel(entry.snap || {})) + '" ' +
        'onclick="kbApplySaved(' + index + ')">' + esc(entry.name) + '</button>' +
      '<button type="button" class="kb-iconbtn kb-saved-del" aria-label="删除保存的筛选" ' +
        'onclick="kbDeleteSaved(' + index + ')">✕</button></span>';
  }).join('');
}


/* ===== 剪藏：粘贴分享链接 → 知识库报告 ===== */
var _kbClipBusy = false;

function kbClipToggle() {
  var panel = kbEl('kb-clip-panel');
  if (!panel) return;
  if (panel.classList.contains('bl-hidden')) kbOpenClip();
  else panel.classList.add('bl-hidden');
}

function kbOpenClip() {
  var panel = kbEl('kb-clip-panel');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  var input = kbEl('kb-clip-input');
  if (input) input.focus();
}

function kbCloseClip() {
  var panel = kbEl('kb-clip-panel');
  if (panel) panel.classList.add('bl-hidden');
}

function kbRenderClipResult(items) {
  var box = kbEl('kb-clip-result');
  if (!box) return;
  box.classList.remove('bl-hidden');
  box.innerHTML = (items || []).map(function (item) {
    var ok = !!item.ok;
    var title = ok ? (item.title || '（未取到标题）') : (item.error || '抓取失败');
    var openPath = item.doc_url || item.path || '';
    var meta = ok
      ? [
          item.chars ? item.chars + ' 字' : '',
          item.updated ? '已更新' : '',
          openPath ? '<a href="#" onclick="kbClipOpen(' + JSON.stringify(openPath).replace(/"/g, '&quot;') + ');return false">打开文档</a>' : ''
        ].filter(Boolean).join(' · ')
      : '';
    return '<div class="kb-clip-row ' + (ok ? 'is-ok' : 'is-bad') + '">' +
      '<span class="kb-clip-badge">' + (ok ? '已入库' : '失败') + '</span>' +
      '<div class="kb-clip-main"><div>' + esc(title) + '</div>' +
      '<div class="kb-clip-url">' + esc(item.url || '') + '</div>' +
      (meta ? '<div class="kb-clip-url">' + meta + '</div>' : '') +
      '</div></div>';
  }).join('');
}

function kbClipOpen(path) {
  path = String(path || '');
  // 剪藏现在是库内文档：path = doc/<uid>.html，直接开文档页
  if (path.indexOf('doc/') === 0) {
    window.open(API + '/doc/' + path.slice(4).replace(/\.html$/, ''), '_blank');
    return;
  }
  if (typeof kbOpenPath === 'function') { kbOpenPath(path); return; }
  window.open(API + '/kb/report/' + path.split('/').map(encodeURIComponent).join('/'), '_blank');
}

async function kbSubmitClip() {
  if (_kbClipBusy) return;
  var input = kbEl('kb-clip-input');
  var btn = kbEl('kb-clip-submit');
  var hint = kbEl('kb-clip-hint');
  var text = input ? input.value.trim() : '';
  if (!text) { showToast('先粘贴带链接的文本', 'warning'); return; }
  _kbClipBusy = true;
  if (btn) { btn.disabled = true; btn.textContent = '抓取中…'; }
  if (hint) hint.textContent = '正在抓取：微信/普通网页约 1-3 秒，小红书要 OCR 会久一点…';
  try {
    var data = await safeFetch(API + '/kb/clip', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ text: text })
    });
    if (!data) return;
    kbRenderClipResult(data.items || []);
    if (data.imported) {
      showToast('已入库 ' + data.imported + ' 篇', 'success');
      if (input) input.value = '';
      if (typeof kbLoad === 'function') kbLoad(true);
      if (typeof kbLoadTree === 'function') kbLoadTree(true);
    } else {
      showToast(data.error || '没有抓到内容', 'error', 4000);
    }
  } finally {
    _kbClipBusy = false;
    if (btn) { btn.disabled = false; btn.textContent = '提取到知识库'; }
    if (hint) hint.textContent = '来源地址、站点、抓取时间会写进报告顶部';
  }
}

// ---------- v0.9：投喂（上传文件 / 粘贴文本 / 链接） ----------

var _kbIngestBusy = false;
var _kbIngestFiles = [];

function kbIngestToggle() {
  var panel = kbEl('kb-ingest-panel');
  if (!panel) return;
  if (panel.classList.contains('bl-hidden')) kbOpenIngest();
  else panel.classList.add('bl-hidden');
}

function kbOpenIngest() {
  var panel = kbEl('kb-ingest-panel');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  var input = kbEl('kb-ingest-input');
  if (input) input.focus();
  kbLoadIngestStats();
}

function kbCloseIngest() {
  var panel = kbEl('kb-ingest-panel');
  if (panel) panel.classList.add('bl-hidden');
}

function kbIngestPick(input) {
  _kbIngestFiles = Array.prototype.slice.call(input && input.files ? input.files : []);
  var label = kbEl('kb-ingest-files-label');
  if (!label) return;
  if (!_kbIngestFiles.length) { label.textContent = '未选择文件'; return; }
  var names = _kbIngestFiles.map(function (file) { return file.name; });
  label.textContent = '已选 ' + _kbIngestFiles.length + ' 个：' + names.slice(0, 3).join('、') +
    (names.length > 3 ? '…' : '');
}

async function kbLoadIngestStats() {
  var data = await safeFetch(API + '/kb/ingest/stats');
  var hint = kbEl('kb-ingest-hint');
  if (!data || !data.blob || !hint) return;
  var doc = data.documents || {};
  hint.textContent = '已投喂 ' + (doc.documents || 0) + ' 篇 · blob ' + (data.blob.blobs || 0) +
    ' 个（COS 加密镜像 ' + (data.blob.mirrored || 0) + '，>10MB 主存 COS ' + (data.blob.on_cos || 0) + '）';
}

function kbRenderIngestResult(items) {
  var box = kbEl('kb-ingest-result');
  if (!box) return;
  box.classList.remove('bl-hidden');
  box.innerHTML = (items || []).map(function (item) {
    var ok = !!item.ok;
    var name = item.name || (item.document && item.document.title) || '';
    var info = ok && item.extract
      ? [item.extract.kind, item.extract.chars + ' 字', item.extract.transcript_chars ? '转写 ' + item.extract.transcript_chars + ' 字' : '', item.extract.notes]
          .filter(Boolean).join(' · ')
      : (item.error || '');
    return '<div class="kb-clip-row ' + (ok ? 'is-ok' : 'is-bad') + '">' +
      '<span class="kb-clip-badge">' + (ok ? '已入库' : '失败') + '</span>' +
      '<div class="kb-clip-main"><div>' + esc(name) + '</div>' +
      '<div class="kb-clip-url">' + esc(info) + '</div></div></div>';
  }).join('');
}

async function kbSubmitIngest() {
  if (_kbIngestBusy) return;
  var textEl = kbEl('kb-ingest-input');
  var titleEl = kbEl('kb-ingest-title');
  var dateEl = kbEl('kb-ingest-date');
  var tagsEl = kbEl('kb-ingest-tags');
  var btn = kbEl('kb-ingest-submit');
  var hint = kbEl('kb-ingest-hint');
  var text = textEl ? textEl.value.trim() : '';
  var title = titleEl ? titleEl.value.trim() : '';
  var published = dateEl ? dateEl.value : '';
  var tags = tagsEl
    ? tagsEl.value.split(/[,，]/).map(function (v) { return v.trim(); }).filter(Boolean)
    : [];
  if (!_kbIngestFiles.length && !text) {
    showToast('先选文件，或粘贴文本 / 链接', 'warning');
    return;
  }
  _kbIngestBusy = true;
  if (btn) { btn.disabled = true; btn.textContent = '入库中…'; }
  if (hint) hint.textContent = '上传并解析中…（视频转写可能要几十秒）';
  try {
    var data;
    // 只贴了一个链接：交给剪藏管线（公众号/小红书/知乎有专用抓取，且按 source_url 去重），
    // 免得同一个链接从「添加」进和从「剪藏」进得到两种结果。
    if (!_kbIngestFiles.length && /^https?:\/\/\S+$/i.test(text)) {
      var clipped = await safeFetch(API + '/kb/clip', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ text: text }),
      });
      var imported = (clipped && clipped.imported) || 0;
      if (imported) {
        showToast('已按剪藏入库 ' + imported + ' 篇', 'success');
        if (textEl) textEl.value = '';
        kbCloseIngest();
        kbLoad(true);
        kbLoadTree(true);
      } else {
        showToast((clipped && clipped.error) || '这个链接没抓到正文', 'error', 4000);
      }
      return;
    }
    if (_kbIngestFiles.length) {
      var form = new FormData();
      _kbIngestFiles.forEach(function (file) { form.append('files', file); });
      form.append('title', title);
      form.append('published_at', published);
      form.append('tags', tags.join(','));
      data = await safeFetch(API + '/kb/upload', { method: 'POST', body: form });
    } else {
      var payload = { text: text, title: title, published_at: published, tags: tags, source: 'paste' };
      if (/^https?:\/\/\S+$/i.test(text)) {
        payload.url = text;
        payload.text = '';
        payload.source = 'url';
      }
      data = await safeFetch(API + '/kb/ingest', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(payload)
      });
    }
    if (!data) return;
    var items = data.items || (data.document
      ? [{ ok: true, name: data.document.title, document: data.document, extract: data.extract }]
      : []);
    kbRenderIngestResult(items);
    var okCount = items.filter(function (item) { return item.ok; }).length;
    if (okCount) {
      showToast('已入库 ' + okCount + ' 篇', 'success');
      if (textEl) textEl.value = '';
      _kbIngestFiles = [];
      var fileInput = kbEl('kb-ingest-files');
      if (fileInput) fileInput.value = '';
      var label = kbEl('kb-ingest-files-label');
      if (label) label.textContent = '未选择文件';
      if (typeof kbLoad === 'function') kbLoad(true);
      if (typeof kbLoadTree === 'function') kbLoadTree(true);
      kbLoadIngestStats();
    } else {
      showToast((items[0] && (items[0].error || items[0].extract && items[0].extract.notes)) || '没有入库成功', 'error', 4000);
    }
  } finally {
    _kbIngestBusy = false;
    if (btn) { btn.disabled = false; btn.textContent = '入库'; }
    if (hint && !/已投喂/.test(hint.textContent || '')) {
      hint.textContent = '超过 10MB 的文件会加密后主存 COS；视频转写需要几秒到几十秒';
    }
  }
}

// ---------- v1.0 P2：时间线 / 系列（导航不再按文件夹） ----------

function kbIsoDate(d) {
  var p = function (n) { return (n < 10 ? '0' : '') + n; };
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
}

function kbTimelineRange(key) {
  var now = new Date();
  var today = kbIsoDate(now);
  if (key === 'today') return [today, today];
  if (key === 'week') {
    var d = new Date(now.getTime());
    var shift = (d.getDay() + 6) % 7;
    d.setDate(d.getDate() - shift);
    return [kbIsoDate(d), today];
  }
  if (key === 'month') return [today.slice(0, 7) + '-01', today];
  if (key === 'year') return [today.slice(0, 4) + '-01-01', today];
  if (key === 'older') return ['', (Number(today.slice(0, 4)) - 1) + '-12-31'];
  var m = /^(\d{4})-(\d{2})$/.exec(key || '');
  if (m) {
    var last = new Date(Number(m[1]), Number(m[2]), 0);
    return [key + '-01', kbIsoDate(last)];
  }
  return ['', ''];
}

function kbSetTimeline(key) {
  var range = kbTimelineRange(key || '');
  var active = key !== 'all' && kbState.dateFrom === range[0] &&
    kbState.dateTo === range[1] && !kbState.date;
  kbState.date = '';
  kbState.dateFrom = active ? '' : range[0];
  kbState.dateTo = active ? '' : range[1];
  kbState.offset = 0;
  kbSyncDateInputs();
  kbRenderTimeline();
  if (typeof kbRenderFilterbar === 'function') kbRenderFilterbar();
  kbLoad();
  kbLoadTree();
}

function kbRenderTimeline() {
  var box = kbEl('kb-timeline');
  if (!box) return;
  var tree = _kbTree || {};
  // 「全部时间」放到最上面当复位项，其余保持后端顺序（今天→更早）。
  var buckets = (tree.timeline || []).slice().sort(function (a, b) {
    if (a.key === 'all') return -1;
    if (b.key === 'all') return 1;
    return 0;
  });
  var html = '';
  buckets.forEach(function (row) {
    var range = kbTimelineRange(row.key);
    var on = row.key === 'all'
      ? (!kbState.dateFrom && !kbState.dateTo && !kbState.date)
      : (kbState.dateFrom === range[0] && kbState.dateTo === range[1] && !kbState.date);
    // 十二个月份 chips 已下线：区间选择器全覆盖，且时间桶已经把「什么时候」答完了。
    // 空桶也不占位置——「今天 0」这种行只是在告诉用户导航有多长。
    if (row.key !== 'all' && !row.count && !on) return;
    html += '<button type="button" class="kb-tl" data-tl="' + escAttr(row.key) + '" aria-pressed="' +
      (on ? 'true' : 'false') + '" onclick="kbSetTimeline(this.dataset.tl)">' +
      '<span class="kb-tl-name">' + esc(row.label) + '</span>' +
      '<span class="kb-tl-n">' + row.count + '</span></button>';
  });
  box.innerHTML = html;
}

function kbRenderSeries() {
  var box = kbEl('kb-series-list');
  var wrap = kbEl('kb-series-wrap');
  if (!box) return;
  // 系列只显示当前分类下的：树的 series 已经带 category，按分类在前端筛，
  // 免得为了拿到系列再去请求一次会连带把分类列表压成一个的 /kb/tree?category=。
  var rows = ((_kbTree || {}).series || []).filter(function (row) {
    return !kbState.category || row.category === kbState.category;
  });
  var agg = {};
  rows.forEach(function (row) {
    if (!row.name) return;
    if (!agg[row.name]) agg[row.name] = { name: row.name, count: 0 };
    agg[row.name].count += row.count || 0;
  });
  var list = Object.keys(agg).map(function (k) { return agg[k]; })
    .sort(function (a, b) { return b.count - a.count; }).slice(0, 15);
  // 系列是「分类」下面的一层：没选分类就不显示，不再和分类并列抢位置。
  if (wrap) wrap.classList.toggle('bl-hidden', !kbState.category || !list.length);
  var html = '<button type="button" class="kb-series" data-series="" aria-pressed="' +
    (!kbState.series ? 'true' : 'false') + '" onclick="kbSetSeries(\'\')">全部系列</button>';
  list.forEach(function (row) {
    var on = kbState.series === row.name;
    html += '<button type="button" class="kb-series" data-series="' + escAttr(row.name) + '" aria-pressed="' +
      (on ? 'true' : 'false') + '" onclick="kbSetSeries(this.dataset.series)">' +
      esc(row.name) + '<span class="kb-series-n">' + row.count + '</span></button>';
  });
  box.innerHTML = html;
}

/* ===== 模型设置（v1.0.1）：从 DSH 模型列表选 provider/model，选择记进索引库 ===== */

var _kbAiCatalog = { providers: [], default: null };

function kbAiSetOpen(open) {
  var panel = kbEl('kb-ai-panel');
  var btn = kbEl('kb-ai-btn');
  if (!panel) return;
  panel.classList.toggle('bl-hidden', !open);
  if (btn) {
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    btn.classList.toggle('is-on', !!open);
  }
}

async function kbAiOpen() {
  kbAiSetOpen(true);
  await kbAiLoad();
}

function kbAiClose() {
  kbAiSetOpen(false);
}

/** 齿轮再点一次就是关（用户的预期），Esc 同样关。 */
function kbAiToggle() {
  var panel = kbEl('kb-ai-panel');
  if (!panel) return;
  if (panel.classList.contains('bl-hidden')) kbAiOpen();
  else kbAiClose();
}


function kbAiPaintStatus(data) {
  var box = kbEl('kb-ai-status');
  var btn = kbEl('kb-ai-btn');
  if (!box) return;
  var sel = data && data.selected;
  var current = sel
    ? sel.provider + '/' + sel.model
    : (data && data.provider ? data.provider + '/' + data.model + '（DSH 默认）' : '未选择');
  var ok = !!(data && data.available);
  box.className = 'kb-ai-status ' + (ok ? 'is-ok' : 'is-bad');
  box.textContent = (ok ? '可用：' : '不可用：') + current +
    (data && data.reason && !ok ? ' · ' + data.reason : '');
  if (btn) btn.classList.toggle('is-bad', !ok);
}

function kbAiFillProviders(selected) {
  var box = kbEl('kb-ai-provider');
  if (!box) return;
  var providers = (_kbAiCatalog.providers || []);
  var html = '<option value="">跟随 DSH 默认</option>';
  providers.forEach(function (p) {
    html += '<option value="' + escAttr(p.id) + '">' + esc(p.name || p.id) + '</option>';
  });
  box.innerHTML = html;
  if (selected && providers.some(function (p) { return p.id === selected; })) box.value = selected;
}

function kbAiFillModels(providerId, selected) {
  var box = kbEl('kb-ai-model');
  if (!box) return;
  var provider = (_kbAiCatalog.providers || []).filter(function (p) { return p.id === providerId; })[0];
  var models = provider ? provider.models || [] : [];
  var html = '';
  models.forEach(function (m) {
    html += '<option value="' + escAttr(m.id) + '">' + esc(m.name || m.id) + '</option>';
  });
  box.innerHTML = html || '<option value="">（先选 provider）</option>';
  if (selected && models.some(function (m) { return m.id === selected; })) box.value = selected;
  box.disabled = models.length === 0;
}

function kbAiPickProvider() {
  var provider = (kbEl('kb-ai-provider') || {}).value || '';
  kbAiFillModels(provider, '');
}

async function kbAiLoad() {
  var data = await safeFetch(API + '/kb/ai');
  if (!data || !data.ok) {
    kbAiPaintStatus({ available: false, reason: data && data.error ? data.error : '读取失败' });
    return;
  }
  _kbAiCatalog = { providers: data.providers || [], default: data.default || null };
  var sel = data.selected || null;
  var providerId = (sel && sel.provider) || (data.default && data.default.provider) || '';
  kbAiFillProviders(providerId);
  kbAiFillModels(providerId, (sel && sel.model) || (data.default && data.default.model) || '');
  kbAiPaintStatus(data);
}

async function kbAiSave() {
  var provider = (kbEl('kb-ai-provider') || {}).value || '';
  var model = (kbEl('kb-ai-model') || {}).value || '';
  if (!provider || !model) {
    showToast('先选一个 provider 和 model', 'warning');
    return;
  }
  var data = await safeFetch(API + '/kb/ai', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ provider: provider, model: model })
  });
  if (!data) return;
  if (!data.ok) {
    showToast(data.error || '保存失败', 'error', 4000);
    return;
  }
  kbAiPaintStatus(data.status || {});
  showToast('模型已记住：' + provider + '/' + model, 'success');
}

async function kbAiReset() {
  var data = await safeFetch(API + '/kb/ai', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ provider: '', model: '' })
  });
  if (!data) return;
  if (!data.ok) {
    showToast(data.error || '重置失败', 'error', 4000);
    return;
  }
  showToast('已回到 DSH 默认模型', 'success');
  await kbAiLoad();
}

/** 页面加载时静默刷新一次可用性红点（失败不打扰用户）。 */
async function kbAiSyncBadge() {
  var data = await safeFetch(API + '/kb/ai');
  if (!data || !data.ok) return;
  _kbAiCatalog = { providers: data.providers || [], default: data.default || null };
  kbAiPaintStatus(data);
}

// ============================================================
// 回顾（往年今天 / 还没读 / 随便翻翻）
// 知识库最大的失效模式是「存了不看」，所以给一个每天都能点的入口，
// 而不是再加一层组织方式。
// ============================================================

var _kbReviewItems = {};

function kbReviewOpen() {
  kbDigestClose();
  kbMenuClose();
  var panel = kbEl('kb-review');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  kbReviewLoad(false);
}

function kbReviewClose() {
  var panel = kbEl('kb-review');
  if (panel) panel.classList.add('bl-hidden');
}

async function kbReviewLoad(reshuffle) {
  var body = kbEl('kb-review-body');
  if (!body) return;
  body.innerHTML = '<div class="kb-review-empty">正在翻旧账…</div>';
  var url = API + '/kb/review?limit=3' + (reshuffle ? '&seed=' + (Date.now() % 1000000) : '');
  var data = await safeFetch(url);
  if (!data || data.ok === false) {
    body.innerHTML = '<div class="kb-review-empty">回顾没加载出来，稍后再试。</div>';
    return;
  }
  var groups = data.groups || [];
  if (!groups.length) {
    body.innerHTML = '<div class="kb-review-empty">库里还没有能回顾的报告。</div>';
    return;
  }
  _kbReviewItems = {};
  var html = '';
  groups.forEach(function (group) {
    html += '<section class="kb-review-group">' +
      '<div class="kb-review-group-head"><strong>' + esc(group.label) + '</strong>' +
      '<span>' + group.items.length + ' 篇</span></div>';
    group.items.forEach(function (item) {
      _kbReviewItems[item.path] = item;
      var meta = [];
      if (item.reason_note) meta.push('<span class="kb-review-note">' + esc(item.reason_note) + '</span>');
      if (item.date) meta.push('<span>' + kbFmtDate(item.date) + '</span>');
      if (item.category) meta.push('<span>' + esc(item.category) + '</span>');
      html += '<button type="button" class="kb-review-row" data-path="' + escAttr(item.path) + '"' +
        ' onclick="kbReviewOpenItem(this.dataset.path)">' +
        '<span class="kb-review-main">' +
        '<span class="kb-review-title">' + esc(item.title) + '</span>' +
        '<span class="kb-review-meta">' + meta.join('') + '</span>' +
        '</span></button>';
    });
    html += '</section>';
  });
  body.innerHTML = html;
  var hint = kbEl('kb-review-hint');
  if (hint) hint.textContent = '今天 ' + data.today + ' · 共 ' + data.courses + ' 篇，点标题看详情';
}

function kbReviewOpenItem(path) {
  var item = _kbReviewItems[path];
  if (!item) return;
  kbOpenItem(item);
}

// ============================================================
// 命令面板（⌘K）
// 入口少的前提是「路径短」：所有跳转与动作都能在一个输入框里到达，
// 常驻控件才敢只留四个。
// ============================================================

var _kbPalette = { built: false, cmds: [], reports: [], active: 0, seq: 0, timer: null, query: '' };

function kbPaletteAll() {
  return _kbPalette.cmds.concat(_kbPalette.reports);
}

function kbPaletteOpen(prefill) {
  kbMenuClose();
  if (!_kbPalette.built) kbPaletteBuild();
  var wrap = kbEl('kb-palette');
  if (!wrap) return;
  wrap.classList.remove('bl-hidden');
  var input = kbEl('kb-palette-input');
  if (input) {
    input.value = typeof prefill === 'string' ? prefill : '';
    input.focus();
    input.select();
  }
  kbPaletteRefresh();
}

function kbPaletteClose() {
  var wrap = kbEl('kb-palette');
  if (wrap) wrap.classList.add('bl-hidden');
  clearTimeout(_kbPalette.timer);
  _kbPalette.seq += 1;
}

function kbPaletteBuild() {
  var wrap = document.createElement('div');
  wrap.id = 'kb-palette';
  wrap.className = 'kb-palette kb-vk bl-hidden';
  wrap.setAttribute('role', 'dialog');
  wrap.setAttribute('aria-modal', 'true');
  wrap.setAttribute('aria-label', '命令面板');
  wrap.innerHTML =
    '<div class="kb-palette-box">' +
    '<input id="kb-palette-input" class="kb-palette-input" type="text" autocomplete="off" spellcheck="false"' +
    ' placeholder="搜索报告、跳转、执行动作…" role="combobox" aria-expanded="true" aria-autocomplete="list"' +
    ' aria-controls="kb-palette-list">' +
    '<div class="kb-palette-list" id="kb-palette-list" role="listbox" aria-label="命令与结果"></div>' +
    '<div class="kb-palette-foot"><span><kbd>↑</kbd><kbd>↓</kbd> 选择</span>' +
    '<span><kbd>↵</kbd> 执行</span><span><kbd>esc</kbd> 关闭</span></div>' +
    '</div>';
  document.body.appendChild(wrap);
  wrap.addEventListener('click', function (event) { if (event.target === wrap) kbPaletteClose(); });
  var input = wrap.querySelector('#kb-palette-input');
  input.addEventListener('input', function () { kbPaletteRefresh(); });
  input.addEventListener('keydown', kbPaletteKeydown);
  _kbPalette.built = true;
}

function kbPaletteRefresh() {
  var input = kbEl('kb-palette-input');
  var q = input ? input.value.trim() : '';
  _kbPalette.query = q;
  _kbPalette.cmds = kbPaletteCommands(q);
  _kbPalette.reports = [];
  _kbPalette.active = 0;
  kbPaletteRender();
  if (q) kbPaletteSearch(q);
}

function kbPaletteSearch(q) {
  var seq = ++_kbPalette.seq;
  clearTimeout(_kbPalette.timer);
  _kbPalette.timer = setTimeout(async function () {
    var data = await safeFetch(API + '/kb?q=' + encodeURIComponent(q) + '&limit=6');
    if (seq !== _kbPalette.seq || !data) return;
    _kbPalette.reports = (data.items || []).map(function (item) {
      return {
        group: '报告',
        label: item.title,
        hint: [kbFmtDate(item.date || ''), item.category].filter(Boolean).join(' · '),
        run: function () { kbPaletteClose(); kbOpenItem(item); },
      };
    });
    if (_kbPalette.active >= kbPaletteAll().length) _kbPalette.active = 0;
    kbPaletteRender();
  }, 200);
}

function kbPaletteCommands(q) {
  var needle = q.toLowerCase();
  var out = [];
  function add(group, label, hint, run, keys) {
    out.push({
      group: group,
      label: label,
      hint: hint || '',
      run: run,
      keys: ((label || '') + ' ' + (keys || '')).toLowerCase(),
    });
  }
  var queryActions = [];
  if (q) {
    // 这两条永远跟着输入走；但只有当没有任何命令命中时才排第一，
    // 否则输入「星标」回车会去搜列表，而不是跳到星标视图。
    queryActions = [
      { group: '搜索「' + q + '」', label: '在列表里搜索', hint: '回车看结果',
        run: function () { kbPaletteClose(); kbPaletteSearchList(q); }, keys: 'search 搜索 ' + q },
      { group: '搜索「' + q + '」', label: '拿去问 AI', hint: '带出处的回答',
        run: function () { kbPaletteClose(); kbAskOpen(q); }, keys: 'ask 问答 提问 ' + q },
    ];
  }
  add('动作', '回顾', '往年今天 / 还没读 / 随便翻翻', function () { kbPaletteClose(); kbReviewOpen(); }, 'review 回顾 旧报告');
  add('动作', '知识库周报', '最近 7 天的主题聚合', function () { kbPaletteClose(); kbDigestOpen(); }, 'digest 周报');
  add('动作', '召回测试', 'Top-K 检索片段、来源与分数', function () { kbPaletteClose(); kbRecallOpen(kbState.q || ''); }, 'recall 召回 检索测试');
  add('行动', '新对话', '清空当前问答线程并换新会话', function () { kbPaletteClose(); kbAskNewChat(); }, 'ask qa 新对话 清空');
  add('工具', '对话历史', '最近的问答会话', function () { kbPaletteClose(); kbQaHistoryOpen(); }, 'qa history 对话 历史');
  add('工具', '问答卡', '已保存的 FAQ 与同问缓存统计', function () { kbPaletteClose(); kbQaCardsOpen(); }, 'qa faq 问答卡 缓存');
  add('工具', '编译状态', '块索引 / 向量 / 图谱 / Wiki', function () { kbPaletteClose(); kbCompileOpen(); }, 'compile 编译 状态 向量');
  add('工具', '操作记录', '最近 100 条变更', function () { kbPaletteClose(); kbAuditOpen(); }, 'audit 审计 记录 时间线');
  add('动作', '投喂文件 / 文本 / 链接', '', function () { kbPaletteClose(); kbIngestToggle(); }, 'ingest 投喂 上传');
  add('动作', '剪藏网页', '公众号 / 小红书 / 知乎', function () { kbPaletteClose(); kbClipToggle(); }, 'clip 剪藏 收藏网页');
  add('动作', '切换主题', '浅色 / 深色', function () { kbPaletteClose(); toggleTheme(); }, 'theme 主题 深色');
  add('动作', '模型设置', '', function () { kbPaletteClose(); kbAiToggle(); }, 'ai 模型 provider');
  add('动作', '重新扫描数据目录', '', function () { kbPaletteClose(); kbRefresh(); }, 'refresh 刷新 扫描');
  add('跳转', '知识图谱', '实体与共现关系', function () { kbPaletteClose(); kbOpenExplore('graph'); }, 'graph 图谱');
  add('跳转', 'LLM Wiki', '模型撰写的知识长文', function () { kbPaletteClose(); kbOpenExplore('wiki'); }, 'wiki');
  add('跳转', '追溯命中', '检索结果连回原文', function () { kbPaletteClose(); kbOpenTrace(); }, 'trace 追溯');
  ['all', 'unread', 'starred', 'public'].forEach(function (view) {
    var names = { all: '全部', unread: '未读', starred: '星标', public: '公开' };
    add('视图', '只看「' + names[view] + '」', '', function () { kbPaletteClose(); kbSetView(view); }, 'view ' + names[view]);
  });
  ((_kbTree || {}).categories || []).forEach(function (cat) {
    add('分类', '分类：' + cat.name, cat.count + ' 篇', function () {
      kbPaletteClose();
      kbSetCategory(cat.name);
    }, 'category 分类 ' + cat.name);
  });
  ((_kbTree || {}).channels || []).forEach(function (row) {
    add('来源', '只看「' + row.name + '」', row.count + ' 篇', function () {
      kbPaletteClose();
      kbSetChannel(row.name);
    }, 'channel 来源 ' + row.name);
  });
  [['hybrid', '智能排序'], ['lexical', '纯关键词'], ['semantic', '语义探索']].forEach(function (row) {
    add('检索方式', row[1], kbState.mode === row[0] ? '当前' : '', function () {
      kbPaletteClose();
      kbSetMode(row[0]);
    }, 'mode 检索 ' + row[1]);
  });
  var matched = out.filter(function (item) { return !needle || item.keys.indexOf(needle) >= 0; });
  if (!q) return matched;
  // 命令命中 → 具体命令优先；一个都没命中 → 搜索/问 AI 顶上来
  return matched.length ? matched.concat(queryActions) : queryActions;
}

function kbPaletteSearchList(q) {
  var input = kbEl('kb-search');
  if (!input) return;
  input.value = q;
  kbState.offset = 0;
  kbOnSearch(q);
  input.focus();
}

function kbPaletteRender() {
  var list = kbEl('kb-palette-list');
  if (!list) return;
  var items = kbPaletteAll();
  if (!items.length) {
    list.innerHTML = '<div class="kb-palette-empty">没有匹配的命令或报告</div>';
    return;
  }
  if (_kbPalette.active >= items.length) _kbPalette.active = items.length - 1;
  var html = '';
  var lastGroup = '';
  items.forEach(function (item, index) {
    if (item.group !== lastGroup) {
      html += '<div class="kb-palette-group">' + esc(item.group) + '</div>';
      lastGroup = item.group;
    }
    html += '<div class="kb-palette-item" role="option" id="kb-pal-item-' + index + '"' +
      ' data-index="' + index + '" aria-selected="' + (index === _kbPalette.active ? 'true' : 'false') + '"' +
      ' onmouseenter="kbPaletteHover(' + index + ')" onclick="kbPalettePick(' + index + ')">' +
      '<span>' + esc(item.label) + '</span>' +
      (item.hint ? '<span class="kb-palette-item-hint">' + esc(item.hint) + '</span>' : '') +
      '</div>';
  });
  list.innerHTML = html;
  var input = kbEl('kb-palette-input');
  if (input) input.setAttribute('aria-activedescendant', 'kb-pal-item-' + _kbPalette.active);
  var active = kbEl('kb-pal-item-' + _kbPalette.active);
  if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
}

function kbPaletteHover(index) {
  if (_kbPalette.active === index) return;
  _kbPalette.active = index;
  // 只改 aria-selected，不整块重绘：鼠标划过时列表跳动会很廉价
  var nodes = document.querySelectorAll('#kb-palette-list .kb-palette-item');
  for (var i = 0; i < nodes.length; i++) {
    nodes[i].setAttribute('aria-selected', i === index ? 'true' : 'false');
  }
  var input = kbEl('kb-palette-input');
  if (input) input.setAttribute('aria-activedescendant', 'kb-pal-item-' + index);
}

function kbPaletteMove(delta) {
  var total = kbPaletteAll().length;
  if (!total) return;
  _kbPalette.active = (_kbPalette.active + delta + total) % total;
  kbPaletteRender();
}

function kbPalettePick(index) {
  var item = kbPaletteAll()[index];
  if (!item) return;
  kbPaletteClose();
  item.run();
}

function kbPaletteRun() {
  var item = kbPaletteAll()[_kbPalette.active];
  if (!item) return;
  kbPaletteClose();
  item.run();
}

function kbPaletteKeydown(event) {
  if (event.key === 'ArrowDown') { event.preventDefault(); kbPaletteMove(1); return; }
  if (event.key === 'ArrowUp') { event.preventDefault(); kbPaletteMove(-1); return; }
  if (event.key === 'Enter') { event.preventDefault(); kbPaletteRun(); return; }
  if (event.key === 'Escape') { event.preventDefault(); kbPaletteClose(); return; }
}

// 每日回顾提示：一天只出现一次，点「去看看」进回顾面板，点 ✕ 当天不再出现。
// 目的是让「回顾」有被看见的机会，而不是再造一个常驻入口。
var KB_NUDGE_KEY = 'kb:review-nudge-dismissed';

function kbTodayKey() {
  var now = new Date();
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  return now.getFullYear() + '-' + pad(now.getMonth() + 1) + '-' + pad(now.getDate());
}

async function kbReviewNudge() {
  var box = kbEl('kb-nudge');
  if (!box) return;
  var today = kbTodayKey();
  try {
    if (localStorage.getItem(KB_NUDGE_KEY) === today) return;
  } catch (e) {}
  var data = await safeFetch(API + '/kb/review?limit=1');
  if (!data || !data.groups || !data.groups.length) return;
  var group = data.groups[0];
  var item = group.items[0];
  if (!item) return;
  box.innerHTML =
    '<span class="kb-nudge-label">回顾</span>' +
    '<span class="kb-nudge-title">' + esc(item.title) + '</span>' +
    '<span class="kb-nudge-note">' + esc(item.reason_note || group.label) + '</span>' +
    '<button type="button" class="kb-nudge-open" id="kb-nudge-open" onclick="kbNudgeOpen()">去看看</button>' +
    '<button type="button" class="kb-nudge-close" aria-label="今天不再提示" onclick="kbNudgeDismiss()">✕</button>';
  box.classList.remove('bl-hidden');
}

function kbNudgeDismiss() {
  var box = kbEl('kb-nudge');
  if (box) box.classList.add('bl-hidden');
  try { localStorage.setItem(KB_NUDGE_KEY, kbTodayKey()); } catch (e) {}
}

function kbNudgeOpen() {
  kbNudgeDismiss();
  kbReviewOpen();
}

// ============================================================
// 整理（v0.20）：标签合并建议 + 疑似重复报告
// 两个都只出建议：标签合并点一下才落库，重复报告只列出来让人自己决定。
// ============================================================

var _kbTidyMergeGroups = [];

function kbTidyOpen() {
  kbMenuClose();
  kbReviewClose();
  kbDigestClose();
  var panel = kbEl('kb-tidy');
  if (!panel) return;
  panel.classList.remove('bl-hidden');
  panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  kbTidyLoad();
}

function kbTidyClose() {
  var panel = kbEl('kb-tidy');
  if (panel) panel.classList.add('bl-hidden');
}

async function kbTidyLoad() {
  var body = kbEl('kb-tidy-body');
  var hint = kbEl('kb-tidy-hint');
  if (!body) return;
  body.innerHTML = '<div class="kb-tidy-empty">正在扫全库…（标签相似度 + 正文重合度）</div>';
  if (hint) hint.textContent = '';
  var results = await Promise.all([
    safeFetch(API + '/kb/tags/merges?limit=20'),
    safeFetch(API + '/kb/duplicates?limit=20'),
  ]);
  var merges = results[0] || { groups: [] };
  var dupes = results[1] || { pairs: [] };
  _kbTidyMergeGroups = merges.groups || [];

  var html = '';
  // 标签
  html += '<section><div class="kb-tidy-group-head"><strong>标签可合并</strong><span>' +
    _kbTidyMergeGroups.length + ' 组</span></div>';
  if (!_kbTidyMergeGroups.length) {
    html += '<div class="kb-tidy-empty">没有发现近重复标签。</div>';
  } else {
    _kbTidyMergeGroups.forEach(function (group, index) {
      // 方向交给人定：包含关系里「A股 ⊂ A股收盘」，按词频当规范词会把广义词并进窄义词。
      var members = [group.canonical].concat((group.aliases || []).map(function (a) { return a.name; }));
      var options = members.map(function (name) {
        var count = name === group.canonical
          ? (group.aliases || []).reduce(function (sum, a) { return sum + (a.reports || 0); }, 0)
          : ((group.aliases || []).filter(function (a) { return a.name === name; })[0] || {}).reports || 0;
        return '<option value="' + escAttr(name) + '"' + (name === group.canonical ? ' selected' : '') + '>' +
          esc(name) + '（' + count + '）</option>';
      }).join('');
      html += '<div class="kb-tidy-row">' +
        '<div class="kb-tidy-main"><div class="kb-tidy-canon">' + esc(members.join(' / ')) + '</div>' +
        '<div class="kb-tidy-aliases">' + esc(group.reason || '') + ' · 合并到' +
        ' <select class="kb-tidy-select" data-group="' + index + '">' + options + '</select>' +
        '，其余作为别名</div></div>' +
        '<div class="kb-tidy-actions">' +
        '<button type="button" class="kb-btn kb-btn-quiet" onclick="kbTidyMerge(' + index + ')">合并</button>' +
        '</div></div>';
    });
  }
  html += '</section>';

  // 重复
  var pairs = dupes.pairs || [];
  html += '<section><div class="kb-tidy-group-head"><strong>疑似重复报告</strong><span>' +
    pairs.length + ' 组 · 扫描 ' + (dupes.scanned || 0) + ' 篇</span></div>';
  if (!pairs.length) {
    html += '<div class="kb-tidy-empty">正文重合度 ≥ 阈值的报告对没有发现。</div>';
  } else {
    pairs.forEach(function (pair) {
      html += '<div class="kb-tidy-row"><div class="kb-tidy-main kb-tidy-pair">' +
        '<button type="button" class="kb-tidy-side" onclick="kbOpenPath(\'' + escAttr(pair.a.path) + '\')">' +
        esc(pair.a.title) + '</button>' +
        '<button type="button" class="kb-tidy-side" onclick="kbOpenPath(\'' + escAttr(pair.b.path) + '\')">' +
        esc(pair.b.title) + '</button>' +
        '<span class="kb-tidy-aliases">' + esc(pair.reason || '') + '</span>' +
        '</div><div class="kb-tidy-actions"><span class="kb-tidy-score">' +
        (pair.score * 100).toFixed(0) + '%</span></div></div>';
    });
  }
  html += '</section>';
  body.innerHTML = html;

  if (hint) {
    hint.textContent = '标签 ' + _kbTidyMergeGroups.length + ' 组 · 重复 ' + pairs.length + ' 组 · 扫描 ' +
      (dupes.scanned || 0) + ' 篇（' + (dupes.elapsed_ms || 0) + 'ms）';
  }
}

async function kbTidyMerge(index) {
  var group = _kbTidyMergeGroups[index];
  if (!group) return;
  var select = document.querySelector('.kb-tidy-select[data-group="' + index + '"]');
  var canonical = select ? select.value : group.canonical;
  var aliases = [group.canonical].concat((group.aliases || []).map(function (a) { return a.name; }))
    .filter(function (name) { return name && name !== canonical; });
  var data = await safeFetch(API + '/kb/tags/merge', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ canonical: group.canonical, aliases: aliases }),
  });
  if (!data || data.ok === false) {
    showToast((data && data.error) || '合并失败', 'error');
    return;
  }
  showToast('已合并到「' + canonical + '」，移动 ' + (data.moved || 0) + ' 处', 'success');
  kbTidyLoad();
  kbLoadTree();
}

/** 整库导出成 Markdown zip：浏览器直接下载，不经过模型。 */
function kbExportMarkdown() {
  showToast('正在打包 Markdown，稍等…', 'info');
  var url = API + '/kb/export' + (kbState.category ? '?category=' + encodeURIComponent(kbState.category) : '');
  window.location.href = url;
}

// ---------- 两期对比（v0.20） ----------
// 报告型知识库最独有的能力：同一系列今天这份和上一期差在哪。默认比最近的一期。

function kbDiffClose() {
  var panel = kbEl('kb-diff');
  if (panel) panel.classList.add('bl-hidden');
}

async function kbDiffOpen(path) {
  var panel = kbEl('kb-diff');
  var body = kbEl('kb-diff-body');
  if (!panel || !body) return;
  kbTidyClose(); kbReviewClose(); kbDigestClose();
  panel.classList.remove('bl-hidden');
  panel.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  body.innerHTML = '<div class="kb-diff-empty">正在找同系列的上/下一期…</div>';
  var near = await safeFetch(API + '/kb/neighbors?path=' + encodeURIComponent(path) + '&limit=3');
  var items = (near && near.items) || [];
  var other = items.filter(function (item) { return item.path !== path; })[0];
  if (!other) {
    body.innerHTML = '<div class="kb-diff-empty">这个系列只有一篇，没有可比的对象。</div>';
    return;
  }
  body.innerHTML = '<div class="kb-diff-empty">正在对比正文（约 1 秒）…</div>';
  var data = await safeFetch(API + '/kb/diff?a=' + encodeURIComponent(other.path) + '&b=' + encodeURIComponent(path));
  if (!data || data.ok === false) {
    body.innerHTML = '<div class="kb-diff-empty">' + esc((data && data.error) || '对比失败') + '</div>';
    return;
  }
  kbDiffRender(data);
}

function kbDiffRender(data) {
  var body = kbEl('kb-diff-body');
  var hint = kbEl('kb-diff-hint');
  if (!body) return;
  var stats = data.stats || {};
  var html = '<div class="kb-diff-head">' +
    '<span>' + esc(data.a.title || '') + '<br><span class="kb-diff-stats"><span>' + kbFmtDate(data.a.date || '') + '</span></span></span>' +
    '<span>→</span>' +
    '<span>' + esc(data.b.title || '') + '<br><span class="kb-diff-stats"><span>' + kbFmtDate(data.b.date || '') + '</span></span></span>' +
    '</div>';
  html += '<div class="kb-diff-stats">' +
    '<span>新增 ' + (stats.added || 0) + ' 段</span>' +
    '<span>删除 ' + (stats.removed || 0) + ' 段</span>' +
    '<span>改写 ' + (stats.changed || 0) + ' 段</span>' +
    '<span>相似度 ' + Math.round((stats.similarity || 0) * 100) + '%</span>' +
    '<span>切分：' + (stats.basis === 'block' ? '块索引' : '正文') + '</span>' +
    '</div>';

  function section(title, rows, cls, render) {
    if (!rows || !rows.length) return '';
    return '<div class="kb-diff-sec-head">' + title + '（' + rows.length + '）</div>' +
      rows.map(function (row) { return '<div class="kb-diff-item ' + cls + '">' + render(row) + '</div>'; }).join('');
  }
  html += section('新增', data.added, 'is-add', function (row) { return esc(row.text || ''); });
  html += section('删除', data.removed, 'is-del', function (row) { return esc(row.text || ''); });
  html += section('改写', data.changed, '', function (row) {
    return '<div class="kb-diff-pair"><span class="kb-diff-before">' + esc((row.before || {}).text || '') + '</span>' +
      '<span class="kb-diff-after">' + esc((row.after || {}).text || '') + '</span></div>';
  });
  if (!(data.added || []).length && !(data.removed || []).length && !(data.changed || []).length) {
    html += '<div class="kb-diff-empty">两篇正文几乎一样，没有可展示的差异。</div>';
  }
  body.innerHTML = html;
  if (hint) hint.textContent = 'A → B：' + (data.a.date || '') + ' → ' + (data.b.date || '');
}
