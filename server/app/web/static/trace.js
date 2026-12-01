/* dsh-kb — trace.js（v2：仪表盘式追溯视图）
 *
 * 布局：面包屑 / 标题+统计 / 标签+搜索 / 文档标签 / 命中列+原文+迷你地图 / 底部提问枢轴
 * 视觉：底部是提问枢轴，光线从它扇出连到原文里每一处命中块（当前块最亮）。
 *
 * 后端契约（server/app/api/routes/trace.py）：
 *   GET api/kb/trace?q=&docs=&per_doc=&limit=   → {query, mode, docs[], hits[]}
 *   GET api/kb/trace/doc?path=<path>            → {doc, blocks[]}
 *   GET api/kb/trace/stats                      → {blocks, embed}
 */

var TR = {
  q: '',
  hits: [],
  docs: [],
  activeDoc: '',
  activeOrd: -1,
  blocks: [],
  doc: null,
  tokens: [],
  busy: false,
  focusToken: 0,
  docCache: {},
  stats: null
};

var TR_CAT = {
  '市场全景': 'var(--tr-cat-market)',
  '个股分析': 'var(--tr-cat-stock)',
  '策略研究': 'var(--tr-cat-strategy)',
  '话题精读': 'var(--tr-cat-essay)',
  'Minecraft 版本': 'var(--tr-cat-mc)',
  '旅行影像': 'var(--tr-cat-travel)',
  '影像收录': 'var(--tr-cat-photo)',
  '技术演示': 'var(--tr-cat-tech)'
};

function trEl(id) { return document.getElementById(id); }
function trCatColor(category) { return TR_CAT[category] || 'var(--tr-cat-other)'; }

/* ---------- 文本 ---------- */

function trEscRe(text) {
  return String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function trTokens(q) {
  var seen = {};
  var out = [];
  q.split(/[\s,，、;；/|]+/).concat([q]).forEach(function (raw) {
    var token = (raw || '').trim();
    if (token.length < 2 || seen[token.toLowerCase()]) return;
    seen[token.toLowerCase()] = 1;
    out.push(token);
  });
  return out.sort(function (a, b) { return b.length - a.length; });
}

/** 转义 + 单次替换高亮（避免嵌套 <mark>）。 */
function trHighlight(text, tokens) {
  var safe = esc(text || '');
  if (!tokens || !tokens.length) return safe;
  var pattern = tokens.map(function (token) { return trEscRe(esc(token)); }).join('|');
  if (!pattern) return safe;
  try {
    return safe.replace(new RegExp('(' + pattern + ')', 'gi'), '<mark class="tr-hl">$1</mark>');
  } catch (e) {
    return safe;
  }
}

function trClip(text, limit) {
  text = String(text || '');
  return text.length > limit ? text.slice(0, limit) + '…' : text;
}

function trPct(value) {
  var n = Number(value || 0);
  return n >= 1 ? '1.00' : n.toFixed(2);
}

/* ---------- 检索日志 ---------- */

var TR_LIVE = [];

function trLog(text) {
  var now = new Date();
  var stamp = String(now.getHours()).padStart(2, '0') + ':' +
    String(now.getMinutes()).padStart(2, '0') + ':' + String(now.getSeconds()).padStart(2, '0');
  TR_LIVE.push({ at: stamp, text: text });
  if (TR_LIVE.length > 5) TR_LIVE.shift();
  var host = trEl('tr-live');
  if (!host) return;
  host.innerHTML = TR_LIVE.map(function (line) {
    return '<li><time>' + esc(line.at) + '</time><span>' + esc(line.text) + '</span></li>';
  }).join('');
}

/* ---------- 统计 ---------- */

async function trLoadStats() {
  var data = await safeFetch(API + '/kb/trace/stats');
  if (!data) return;
  TR.stats = data;
  var blocks = data.blocks || {};
  trEl('tr-stat-blocks').textContent = (blocks.blocks || 0).toLocaleString('en-US');
  trEl('tr-stat-docs').textContent = (blocks.docs || 0).toLocaleString('en-US');
}

/* ---------- 检索 ---------- */

async function trSearch(q, focus) {
  q = (q || '').trim();
  if (!q || TR.busy) return;
  TR.busy = true;
  trEl('tr-go').disabled = true;
  trEl('tr-ask-text').textContent = q;
  trEl('tr-mode').textContent = '检索中…';
  try {
    var url = API + '/kb/trace?q=' + encodeURIComponent(q) + '&docs=12&per_doc=4&limit=18';
    var data = await safeFetch(url);
    if (!data) { trEl('tr-mode').textContent = '检索失败'; return; }
    TR.q = data.query || q;
    TR.tokens = trTokens(TR.q);
    TR.hits = data.hits || [];
    TR.docs = data.docs || [];
    trSyncUrl(TR.q);
    trEl('tr-stat-hits').textContent = (data.hits || []).length;
    trEl('tr-stat-ms').textContent = (data.elapsed_ms || 0) + 'ms';
    var modeLabel = { hybrid: '混合检索', 'hybrid-core': '混合·去噪', semantic: '语义', global: '全库扫描' }[data.mode] || data.mode || '';
    trEl('tr-mode').textContent = modeLabel + ' · ' + (data.elapsed_ms || 0) + ' ms';
    trLog('召回 ' + TR.docs.length + ' 篇 · 命中 ' + TR.hits.length + ' 处 · ' + modeLabel);
    var graphLink = trEl('tr-graphlink');
    if (graphLink) {
      graphLink.href = 'graph/canvas?q=' + encodeURIComponent(TR.q);
      graphLink.hidden = false;
    }
    trRenderChips();
    trRenderHits();
    trRenderRail();

    if (data.empty) {
      trEl('tr-answer').innerHTML = '这条查询没有命中任何块。换一种说法，或减少关键词。';
      trEl('tr-reader').innerHTML = '<div class="tr-empty"><p class="tr-empty-title">没有命中</p>' +
        '<p class="tr-empty-desc">命中要求原文里出现这些词，或语义足够接近。也可以直接换个说法再试。</p></div>';
      trEl('tr-doc-head').hidden = true;
      trEl('tr-mini').hidden = true;
      trDrawBeams();
      return;
    }

    var target = TR.hits[0];
    if (focus && focus.path) {
      var exact = TR.hits.filter(function (hit) {
        return hit.path === focus.path && hit.ord === focus.ord;
      })[0];
      var sameDoc = TR.hits.filter(function (hit) { return hit.path === focus.path; })[0];
      target = exact || sameDoc || { path: focus.path, ord: Math.max(0, focus.ord || 0) };
    }
    await trOpenDoc(target.path, target.ord);
    trLog('打开 ' + trBaseName(target.path) + ' · 第 ' + (target.ord + 1) + ' 块');
  } finally {
    TR.busy = false;
    trEl('tr-go').disabled = false;
  }
}

function trBaseName(path) {
  var name = String(path || '').split('/').pop().replace(/\.html?$/, '');
  return name.length > 34 ? name.slice(0, 34) + '…' : name;
}

/* ---------- 文档标签 ---------- */

function trRenderChips() {
  var host = trEl('tr-chips');
  host.innerHTML = '';
  TR.docs.forEach(function (doc) {
    var chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'tr-chip' + (doc.path === TR.activeDoc ? ' is-active' : '');
    chip.style.setProperty('--tr-cat', trCatColor(doc.category));
    chip.title = doc.title + ' · ' + doc.date;
    chip.innerHTML = '<span class="tr-chip-dot"></span>' +
      '<span class="tr-chip-title">' + esc(trClip(doc.title, 42)) + '</span>' +
      '<span class="tr-chip-count">' + doc.hits + '</span>';
    chip.addEventListener('click', function () { trOpenDoc(doc.path, -1); });
    host.appendChild(chip);
  });
}

/* ---------- 命中列 ---------- */

function trRenderHits() {
  var host = trEl('tr-hits-body');
  host.innerHTML = '';
  trEl('tr-hits-count').textContent = TR.hits.length ? TR.hits.length + ' 处' : '';
  if (!TR.hits.length) {
    host.innerHTML = '<div class="tr-empty"><p class="tr-empty-title">检索结果连回原文</p>' +
      '<p class="tr-empty-desc">左列是按块命中的位置，右侧打开它所在的那篇原文并把光线连过去；点哪一条就跳到哪一段。</p>' +
      '<ul class="tr-empty-tips" id="tr-tips"></ul></div>';
    trRenderTips();
    return;
  }
  var top = Math.max.apply(null, TR.hits.map(function (hit) { return hit.score; }));
  TR.hits.forEach(function (hit, index) {
    var row = document.createElement('button');
    row.type = 'button';
    row.className = 'tr-hit' + (hit.path === TR.activeDoc && hit.ord === TR.activeOrd ? ' is-active' : '');
    row.dataset.path = hit.path;
    row.dataset.ord = String(hit.ord);
    row.style.setProperty('--tr-cat', trCatColor(hit.category));
    var isHeading = /^h[1-6]$/.test(hit.kind || '');
    var headLine = isHeading
      ? (hit.heading ? hit.heading + ' › ' : '') + hit.text
      : (hit.heading || '');
    var lines = (isHeading && hit.context && hit.context.length)
      ? hit.context.map(function (item) { return item.text; })
      : [hit.snippet || hit.text];
    row.innerHTML =
      '<div class="tr-hit-top">' +
        '<span class="tr-hit-no">' + (index + 1) + '</span>' +
        '<span class="tr-hit-dot"></span>' +
        '<span class="tr-hit-doc">' + esc(trClip(hit.title, 40)) + '</span>' +
        '<span class="tr-hit-score">' + trPct(hit.score) + '</span>' +
      '</div>' +
      (headLine ? '<p class="tr-hit-head">' + trHighlight(trClip(headLine, 84), TR.tokens) + '</p>' : '') +
      lines.map(function (line) {
        return '<p class="tr-hit-text">' + trHighlight(trClip(line, 220), TR.tokens) + '</p>';
      }).join('') +
      '<div class="tr-hit-foot">' +
        '<span class="tr-bar"><i style="width:' + Math.round((hit.score / Math.max(0.01, top)) * 100) + '%"></i></span>' +
        '<span class="tr-tag">' + esc(hit.match === 'semantic' ? '语义' : (hit.match === 'phrase' ? '原句' : '词')) + '</span>' +
      '</div>';
    row.addEventListener('click', function () { trSelect(hit.path, hit.ord); });
    host.appendChild(row);
  });
}

/** 来源标签文本：标题块直接用它自己，正文块用所属小节的最后一段。 */
function trHitLabel(hit) {
  var isHeading = /^h[1-6]$/.test(hit.kind || '');
  if (isHeading) return trClip(hit.text || hit.title || '', 18);
  // 正文块优先用块本身的开头（不同块的标签才不会全一样），太短才退回小节名
  var own = String(hit.text || '').replace(/\s+/g, ' ').trim();
  if (own.length >= 8) return trClip(own, 18);
  var parts = String(hit.heading || hit.text || '').split(' › ');
  return trClip(parts[parts.length - 1] || hit.title || '', 18);
}

/* ---------- 底部：提问 / 结论 / 来源标签 ---------- */

function trLabelCounts() {
  var counts = {};
  TR.hits.slice(0, 6).forEach(function (hit) {
    var key = trHitLabel(hit);
    counts[key] = (counts[key] || 0) + 1;
  });
  return counts;
}

function trRenderRail() {
  var active = TR.hits.filter(function (hit) {
    return hit.path === TR.activeDoc && hit.ord === TR.activeOrd;
  })[0] || TR.hits[0];

  if (active) {
    var label = trHitLabel(active);
    var isHeading = /^h[1-6]$/.test(active.kind || '');
    var body = isHeading
      ? (active.context && active.context.length ? active.context[0].text : '')
      : (active.text || '');
    body = trClip(String(body).replace(/\s+/g, ' '), 96);
    trEl('tr-answer').innerHTML =
      '<span class="tr-answer-key">' + esc(label) + '</span>' +
      (body ? '<b>' + trHighlight(body, TR.tokens) + '</b>' : '');
  } else {
    trEl('tr-answer').textContent = '';
  }

  var chips = trEl('tr-srcchips');
  chips.innerHTML = '';
  // 来源标签只列当前这篇原文里的命中，编号与左列 / 原文徽标同一个全局序号，
  // 这样「左列第 14 条 = 原文里的 14 号 = 底部的 14 号标签」能对上。
  var localHits = TR.hits
    .map(function (hit, index) { return { hit: hit, no: index + 1 }; })
    .filter(function (item) { return item.hit.path === TR.activeDoc; })
    .slice(0, 6);
  var counts = trLabelCounts();
  localHits.forEach(function (item) {
    var hit = item.hit;
    var chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'tr-srcchip' +
      (hit.path === TR.activeDoc && hit.ord === TR.activeOrd ? ' is-active' : '');
    chip.style.setProperty('--tr-cat', trCatColor(hit.category));
    chip.title = hit.title + ' · 第 ' + (hit.ord + 1) + ' 块';
    var label = trHitLabel(hit);
    chip.innerHTML = '<span class="tr-srcchip-no">' + item.no + '</span>' +
      '<span class="tr-srcchip-label">' + esc(trClip(label, 20)) + '</span>';
    chip.addEventListener('click', function () { trSelect(hit.path, hit.ord); });
    chips.appendChild(chip);
  });
}

/* ---------- 打开文档 ---------- */

async function trOpenDoc(path, focusOrd) {
  var previous = TR.activeDoc;
  TR.activeDoc = path;
  TR.activeOrd = focusOrd === undefined ? -1 : focusOrd;
  trRenderChips();
  trRenderHits();
  trRenderRail();
  if (TR.docCache[path]) {
    TR.doc = TR.docCache[path].doc;
    TR.blocks = TR.docCache[path].blocks;
    trRenderReader();
    trFocus(focusOrd, false);
    return;
  }
  trEl('tr-blocks').innerHTML = '<p class="tr-noop">加载原文…</p>';
  var data = await safeFetch(API + '/kb/trace/doc?path=' + encodeURIComponent(path));
  if (!data) {
    trEl('tr-blocks').innerHTML = '<p class="tr-noop">原文加载失败。</p>';
    return;
  }
  if (TR.activeDoc !== path) return;
  TR.docCache[path] = data;
  TR.doc = data.doc;
  TR.blocks = data.blocks || [];
  if (previous !== path) trEl('tr-reader').scrollTop = 0;
  trRenderReader();
  trFocus(focusOrd, false);
}

/** 滚到某一块。instant=true 用于程序化跳转：不依赖平滑动画，也不怕浏览器恢复滚动位置。 */
function trCenterNode(node) {
  var reader = trEl('tr-reader');
  if (!reader) return;
  var r = node.getBoundingClientRect();
  var c = reader.getBoundingClientRect();
  var delta = (r.top + r.height / 2) - (c.top + c.height / 2);
  reader.scrollTop = Math.max(0, reader.scrollTop + delta);
}

function trScrollTo(ord, instant) {
  var node = document.getElementById('tr-b-' + ord);
  if (!node) return false;
  if (!instant) {
    node.scrollIntoView({ block: 'center', behavior: 'smooth' });
    return true;
  }
  trCenterNode(node);
  // 长文刚渲染时高度还在变（字体、表格列宽），一次滚动会停在底部；短时间内多校正两次。
  // 用 token 防止用户中途点了别的条目还被拽回来。
  var token = ++TR.focusToken;
  var settle = function () {
    if (TR.focusToken !== token) return;
    trCenterNode(node);
    trDrawBeams();
  };
  requestAnimationFrame(settle);
  setTimeout(settle, 160);
  setTimeout(settle, 420);
  setTimeout(settle, 850);
  return true;
}

function trFocus(ord, instant) {
  if (ord === undefined || ord === null || ord < 0) {
    trDrawBeams();
    return;
  }
  TR.activeOrd = ord;
  trMarkHits();
  trMarkTargets();
  trRenderRail();
  if (trScrollTo(ord, instant !== false)) {
    setTimeout(function () { trDrawBeams(); }, 120);
  }
  trDrawBeams();
}

function trSelect(path, ord) {
  if (path !== TR.activeDoc) { trOpenDoc(path, ord); return; }
  trFocus(ord);
}

/* ---------- 原文渲染 ---------- */

function trRenderReader() {
  var head = trEl('tr-doc-head');
  if (TR.doc) {
    head.hidden = false;
    var url = 'reports/' + String(TR.doc.path).split('/').map(encodeURIComponent).join('/');
    head.innerHTML =
      '<h1 class="tr-doc-title">' + esc(TR.doc.title) + '</h1>' +
      '<div class="tr-doc-meta">' +
        (TR.doc.date ? '<span>' + esc(TR.doc.date) + '</span>' : '') +
        (TR.doc.category ? '<span>' + esc(TR.doc.category) + '</span>' : '') +
        '<span>' + TR.blocks.length + ' 块</span>' +
        '<a href="' + esc(url) + '" target="_blank" rel="noopener">打开原始排版 ↗</a>' +
      '</div>';
    head.style.setProperty('--tr-cat', trCatColor(TR.doc.category));
  } else {
    head.hidden = true;
  }

  var host = trEl('tr-blocks');
  host.innerHTML = '';
  if (!TR.blocks.length) {
    host.innerHTML = '<p class="tr-noop">这篇没有可解析的原文块（可能是 PDF / 纯附件类文档）。</p>';
    trEl('tr-mini').hidden = true;
    return;
  }
  var hitIndex = {};
  TR.hits.forEach(function (hit, index) {
    if (hit.path === TR.activeDoc && hitIndex[hit.ord] === undefined) hitIndex[hit.ord] = index + 1;
  });
  TR.hitIndex = hitIndex;

  var index = 0;
  while (index < TR.blocks.length) {
    var block = TR.blocks[index];
    if (block.kind === 'tr' && Number(block.table_id) > 0) {
      var group = [];
      var tableId = Number(block.table_id);
      while (index < TR.blocks.length && TR.blocks[index].kind === 'tr' &&
             Number(TR.blocks[index].table_id) === tableId) {
        group.push(TR.blocks[index]);
        index += 1;
      }
      host.appendChild(trTable(group));
      continue;
    }
    host.appendChild(trBlock(block));
    index += 1;
  }
  trRenderMini();
}

function trBlock(block) {
  var node = document.createElement('div');
  node.className = 'tr-blk';
  node.id = 'tr-b-' + block.ord;
  node.dataset.ord = String(block.ord);
  // 键盘可达：Tab 走到某块，Enter/空格 把它设为当前定位块
  node.tabIndex = 0;
  node.setAttribute('role', 'button');
  node.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      TR.activeOrd = block.ord;
      trMarkTargets();
      trSyncFromReader(block.ord);
      trRenderRail();
      trDrawBeams();
    }
  });
  var text = trHighlight(block.text, TR.tokens);
  if (/^h[1-4]$/.test(block.kind || '')) {
    node.className += ' tr-blk-h ' + block.kind;
    node.innerHTML = text;
  } else if (block.kind === 'li') {
    node.className += ' tr-blk-li';
    node.innerHTML = text;
  } else if (block.kind === 'card') {
    node.className += ' tr-blk-card';
    node.innerHTML = text;
  } else if (block.kind === 'pre') {
    node.className += ' tr-blk-p';
    node.innerHTML = '<code>' + text + '</code>';
  } else {
    node.className += ' tr-blk-p';
    node.innerHTML = text;
  }
  if (TR.hitIndex && TR.hitIndex[block.ord]) {
    node.classList.add('is-hit');
    var badge = document.createElement('span');
    badge.className = 'tr-blk-no';
    badge.textContent = String(TR.hitIndex[block.ord]);
    node.appendChild(badge);
  }
  node.addEventListener('click', function () {
    TR.activeOrd = block.ord;
    trMarkTargets();
    trSyncFromReader(block.ord);
    trDrawBeams();
  });
  return node;
}

function trTable(rows) {
  var wrap = document.createElement('div');
  wrap.className = 'tr-table';
  rows.forEach(function (block) {
    var row = document.createElement('div');
    row.className = 'tr-row';
    row.id = 'tr-b-' + block.ord;
    row.dataset.ord = String(block.ord);
    row.tabIndex = 0;
    row.setAttribute('role', 'button');
    row.addEventListener('keydown', function (event) {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        TR.activeOrd = block.ord;
        trMarkTargets();
        trSyncFromReader(block.ord);
        trRenderRail();
        trDrawBeams();
      }
    });
    var cells = String(block.text).split(' | ');
    if (cells.length > 8) cells = cells.slice(0, 8);
    row.innerHTML = cells.map(function (cell) {
      return '<span class="tr-cell">' + trHighlight(cell, TR.tokens) + '</span>';
    }).join('');
    if (TR.hitIndex && TR.hitIndex[block.ord]) {
      row.classList.add('is-hit');
      var badge = document.createElement('span');
      badge.className = 'tr-blk-no';
      badge.textContent = String(TR.hitIndex[block.ord]);
      row.appendChild(badge);
    }
    row.addEventListener('click', function (event) {
      event.stopPropagation();
      TR.activeOrd = block.ord;
      trMarkTargets();
      trSyncFromReader(block.ord);
      trDrawBeams();
    });
    wrap.appendChild(row);
  });
  return wrap;
}

function trSyncFromReader(ord) {
  var hit = TR.hits.filter(function (item) { return item.path === TR.activeDoc && item.ord === ord; })[0];
  if (hit) {
    trMarkHits();
    trRenderRail();
  }
}

function trMarkHits() {
  document.querySelectorAll('.tr-hit').forEach(function (row) {
    var active = row.dataset.path === TR.activeDoc && Number(row.dataset.ord) === TR.activeOrd;
    row.classList.toggle('is-active', active);
    if (active) {
      var box = trEl('tr-hits-body');
      var top = row.offsetTop - box.clientHeight / 2 + row.offsetHeight / 2;
      box.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
    }
  });
}

function trMarkTargets() {
  document.querySelectorAll('.tr-blk.is-target, .tr-row.is-target').forEach(function (node) {
    node.classList.remove('is-target');
  });
  var node = document.getElementById('tr-b-' + TR.activeOrd);
  if (node) node.classList.add('is-target');
  document.querySelectorAll('.tr-mini-tick').forEach(function (tick) {
    tick.classList.toggle('is-active', Number(tick.dataset.ord) === TR.activeOrd);
  });
}

/* ---------- 迷你地图 ---------- */

function trRenderMini() {
  var host = trEl('tr-mini');
  if (!TR.blocks.length || TR.blocks.length < 8) { host.hidden = true; return; }
  host.hidden = false;
  host.innerHTML = '<div class="tr-mini-track"></div><div class="tr-mini-view"></div>';
  var total = TR.blocks.length;
  TR.hits.filter(function (hit) { return hit.path === TR.activeDoc; }).forEach(function (hit) {
    var tick = document.createElement('div');
    tick.className = 'tr-mini-tick' + (hit.ord === TR.activeOrd ? ' is-active' : '');
    tick.dataset.ord = String(hit.ord);
    tick.style.top = 'calc(12px + ' + ((hit.ord / total) * 100) + '% - ' + ((hit.ord / total) * 24) + 'px)';
    tick.title = '#' + (hit.ord + 1) + (hit.heading ? ' · ' + hit.heading : '');
    tick.addEventListener('click', function () { trFocus(hit.ord); });
    host.appendChild(tick);
  });
  trUpdateMiniView();
}

function trUpdateMiniView() {
  var reader = trEl('tr-reader');
  var host = trEl('tr-mini');
  var view = host.querySelector('.tr-mini-view');
  if (!view) return;
  var height = host.clientHeight - 24;
  if (height <= 0) return;
  var ratio = reader.scrollTop / Math.max(1, reader.scrollHeight - reader.clientHeight);
  var size = Math.max(12, (reader.clientHeight / Math.max(1, reader.scrollHeight)) * height);
  view.style.height = size + 'px';
  view.style.top = (12 + ratio * (height - size)) + 'px';
}

/* ---------- 光线：从底部提问枢轴扇出到命中块 ---------- */

var trBeamFrame = 0;

function trScheduleBeams() {
  if (trBeamFrame) return;
  trBeamFrame = requestAnimationFrame(function () {
    trBeamFrame = 0;
    trDrawBeams();
  });
}

function trDrawBeams() {
  var svg = trEl('tr-beams');
  var main = trEl('tr-main');
  if (!svg || !main) return;
  if (window.matchMedia('(max-width: 860px)').matches) { svg.innerHTML = ''; return; }
  var box = main.getBoundingClientRect();
  svg.setAttribute('viewBox', '0 0 ' + box.width + ' ' + box.height);
  // 枢轴放在命中列与原文的接缝上：光线只在原文区里扇开，不横穿来源列表。
  var hitsCol = trEl('tr-hits');
  var hitsBox = hitsCol ? hitsCol.getBoundingClientRect() : null;
  var originX = hitsBox ? (hitsBox.right - box.left) + 10 : 340;
  var originY = box.height - 3;
  var parts = [];
  parts.push('<circle class="tr-beam-head" cx="' + originX.toFixed(1) + '" cy="' + originY.toFixed(1) + '" r="3"></circle>');
  var hits = TR.hits.filter(function (hit) { return hit.path === TR.activeDoc; });
  hits.forEach(function (hit) {
    var target = document.getElementById('tr-b-' + hit.ord);
    var row = document.querySelector('.tr-hit[data-path="' + cssEscape(hit.path) + '"][data-ord="' + hit.ord + '"]');
    if (!target) return;
    var t = target.getBoundingClientRect();
    if (!t.height) return;
    if (t.bottom < box.top || t.top > box.bottom) return;
    var x2 = t.left - box.left;
    var y2 = t.top - box.top + t.height / 2;
    var active = hit.ord === TR.activeOrd;
    var dx = Math.max(30, Math.abs(y2 - originY) * 0.34);
    var d = 'M' + originX.toFixed(1) + ',' + originY.toFixed(1) +
      ' C' + (originX + dx * 0.2 + (row ? 40 : 0)).toFixed(1) + ',' + (originY - dx).toFixed(1) +
      ' ' + (x2 - dx).toFixed(1) + ',' + y2.toFixed(1) +
      ' ' + x2.toFixed(1) + ',' + y2.toFixed(1);
    parts.push('<path class="tr-beam' + (active ? ' is-active' : '') + '" style="--tr-cat:' +
      trCatColor(hit.category) + '" d="' + d + '"></path>');
    if (active) {
      parts.push('<path class="tr-beam-glow" style="--tr-cat:' + trCatColor(hit.category) + '" d="' + d + '"></path>');
      parts.push('<circle class="tr-beam-head" style="fill:' + trCatColor(hit.category) +
        '" cx="' + x2.toFixed(1) + '" cy="' + y2.toFixed(1) + '" r="2.8"></circle>');
    }
  });
  svg.innerHTML = parts.join('');
}

function cssEscape(value) {
  return String(value).replace(/["\\]/g, '\\$&');
}

/* ---------- 空态建议 ---------- */

var TR_TIPS = ['两市成交额 万亿', '换手率 中位数', '紫金矿业 铜金产量', '半导体 国产替代'];

function trRenderTips() {
  var host = trEl('tr-tips');
  if (!host) return;
  host.innerHTML = '';
  TR_TIPS.forEach(function (tip) {
    var li = document.createElement('li');
    li.textContent = tip;
    li.addEventListener('click', function () {
      trEl('tr-q').value = tip;
      trSearch(tip);
    });
    host.appendChild(li);
  });
}

/* ---------- URL 与启动 ---------- */

function trSyncUrl(q) {
  try {
    var url = new URL(window.location.href);
    if (q) url.searchParams.set('q', q); else url.searchParams.delete('q');
    url.searchParams.delete('path');
    url.searchParams.delete('ord');
    window.history.replaceState(null, '', url.toString());
  } catch (e) {}
}

function trReadParams() {
  try {
    var url = new URL(window.location.href);
    var ordRaw = url.searchParams.get('ord');
    var ord = ordRaw !== null && ordRaw !== '' && !isNaN(Number(ordRaw)) ? Number(ordRaw) : -1;
    return {
      q: url.searchParams.get('q') || '',
      path: url.searchParams.get('path') || '',
      ord: ord
    };
  } catch (e) {
    return { q: '', path: '', ord: -1 };
  }
}

function trInit() {
  try { if ('scrollRestoration' in history) history.scrollRestoration = 'manual'; } catch (e) {}
  trRenderTips();
  trLoadStats();
  var locateTab = trEl('tr-tab-locate');
  if (locateTab) {
    locateTab.addEventListener('click', function () {
      if (TR.activeOrd >= 0) trFocus(TR.activeOrd, true);
    });
  }
  trEl('tr-form').addEventListener('submit', function (event) {
    event.preventDefault();
    trSearch(trEl('tr-q').value, null);
  });
  var reader = trEl('tr-reader');
  var hits = trEl('tr-hits-body');
  reader.addEventListener('scroll', function () { trScheduleBeams(); trUpdateMiniView(); }, { passive: true });
  hits.addEventListener('scroll', trScheduleBeams, { passive: true });
  window.addEventListener('resize', function () { trScheduleBeams(); trUpdateMiniView(); });
  document.addEventListener('keydown', function (event) {
    if (event.key === '/' && document.activeElement !== trEl('tr-q')) {
      event.preventDefault();
      trEl('tr-q').focus();
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      if (!TR.hits.length) return;
      if (document.activeElement === trEl('tr-q')) return;
      event.preventDefault();
      var index = TR.hits.findIndex(function (hit) {
        return hit.path === TR.activeDoc && hit.ord === TR.activeOrd;
      });
      index += event.key === 'ArrowDown' ? 1 : -1;
      index = Math.max(0, Math.min(TR.hits.length - 1, index));
      var hit = TR.hits[index];
      if (hit) trSelect(hit.path, hit.ord);
    }
  });
  var params = trReadParams();
  if (!params.q) {
    trEl('tr-blocks').innerHTML = '<div class="tr-placeholder"><b>原文会开在这里</b>' +
      '<span>上面输入一个问题或几个词：左侧列出命中的块，这里打开它所在的那篇原文，' +
      '光线从底部枢轴连到每一处命中，点哪条就跳到哪一段。</span></div>';
  }
  if (params.q) {
    trEl('tr-q').value = params.q;
    trSearch(params.q, params.path ? { path: params.path, ord: params.ord } : null);
  } else {
    trEl('tr-q').focus();
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', trInit);
} else {
  trInit();
}
