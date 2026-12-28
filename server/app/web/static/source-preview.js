/* dsh-kb — 统一来源片段抽屉。
 *
 * 主面板、Wiki 与图谱共用：任何带 `data-kb-source data-path="..."` 的元素
 * 点开都走同一份「来源片段」，不把原文引到新页面。
 * 脚本标签上的 data-api 决定取数地址，data-base 是应用根路径（独立子页用 /kb/）。
 */
(function () {
  'use strict';
  var script = document.currentScript;
  if (!script) {
    var scripts = document.getElementsByTagName('script');
    script = scripts[scripts.length - 1];
  }
  var API = (script && script.getAttribute('data-api')) || 'api/kb/source';
  var BASE = (script && script.getAttribute('data-base')) || '';

  var layer = null;
  var dialog = null;
  var requestSeq = 0;
  var lastFocus = null;
  var savedOverflow = '';
  var currentQuery = '';

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function appUrl(rel) {
    if (!rel) return '';
    if (/^(?:[a-z]+:)?\/\//i.test(rel) || /^(?:mailto:|tel:|javascript:|data:)/i.test(rel)) return rel;
    if (rel.charAt(0) === '/') return rel;
    return BASE + rel;
  }

  function kindLabel(kind) {
    if (kind === 'article') return 'LLM Wiki';
    if (kind === 'node') return '知识图谱';
    if (kind === 'report') return '报告';
    return '来源';
  }

  function matchLabel(match) {
    return {
      ord: '精确定位',
      best: '最佳匹配',
      first: '正文摘录',
      summary: '总览',
      overview: '总览',
    }[match] || '';
  }

  function credibilityLabel(value) {
    return { high: '高', medium: '中', low: '低' }[value] || '';
  }

  function focusable() {
    if (!dialog) return [];
    return Array.prototype.slice.call(
      dialog.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')
    ).filter(function (el) { return !el.disabled && el.offsetParent !== null; });
  }

  function onKeydown(event) {
    if (!layer || layer.hidden) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopImmediatePropagation();
      close();
      return;
    }
    if (event.key !== 'Tab') return;
    var nodes = focusable();
    if (!nodes.length) { event.preventDefault(); if (dialog) dialog.focus(); return; }
    var first = nodes[0];
    var last = nodes[nodes.length - 1];
    if (event.shiftKey && (document.activeElement === first || document.activeElement === dialog)) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function ensureLayer() {
    if (layer) return layer;
    layer = document.createElement('div');
    layer.className = 'kb-src-layer';
    layer.hidden = true;
    layer.innerHTML =
      '<div class="kb-src-backdrop" data-kb-src-close></div>' +
      '<section class="kb-src-dialog" role="dialog" aria-modal="true" aria-labelledby="kb-src-title" tabindex="-1">' +
        '<div class="kb-src-head">' +
          '<div class="kb-src-head-main">' +
            '<div class="kb-src-kicker" id="kb-src-kicker">SOURCE</div>' +
            '<h2 class="kb-src-title" id="kb-src-title">正在读取来源…</h2>' +
            '<div class="kb-src-meta" id="kb-src-meta"></div>' +
          '</div>' +
          '<button type="button" class="kb-src-close" data-kb-src-close aria-label="关闭来源片段">✕</button>' +
        '</div>' +
        '<div class="kb-src-body is-loading" id="kb-src-body" aria-live="polite">' +
          '<div class="kb-src-skeleton" aria-hidden="true"><span></span><span></span><span></span></div>' +
        '</div>' +
        '<div class="kb-src-foot" id="kb-src-foot"></div>' +
      '</section>';
    document.body.appendChild(layer);
    dialog = layer.querySelector('.kb-src-dialog');
    layer.addEventListener('click', function (event) {
      if (!event.target || !event.target.closest) return;
      if (event.target.closest('[data-kb-src-close]')) close();
      else if (event.target.closest('a.kb-src-btn[href]')) close();
    });
    return layer;
  }

  function setBodyHtml(html, loading) {
    var body = layer.querySelector('#kb-src-body');
    if (!body) return;
    body.innerHTML = html;
    body.classList.toggle('is-loading', !!loading);
    body.scrollTop = 0;
  }

  function setHead(kicker, title, meta) {
    var k = layer.querySelector('#kb-src-kicker');
    var t = layer.querySelector('#kb-src-title');
    var m = layer.querySelector('#kb-src-meta');
    if (k) k.textContent = kicker || 'SOURCE';
    if (t) t.textContent = title || '来源片段';
    if (m) m.innerHTML = meta || '';
  }

  function setFoot(html) {
    var foot = layer.querySelector('#kb-src-foot');
    if (!foot) return;
    foot.innerHTML = html || '';
    var openBtn = foot.querySelector('[data-kb-src-open-report]');
    if (openBtn) {
      openBtn.addEventListener('click', function () {
        var path = openBtn.getAttribute('data-path') || '';
        if (typeof window.kbOpenPath === 'function' && path) {
          var trigger = lastFocus;
          close();
          window.kbOpenPath(path);
          if (trigger) { /* focus is restored by close; drawer takes over */ }
        }
      });
    }
  }

  function renderSource(data, opts) {
    var source = data.source || {};
    var block = data.block || null;
    var kind = source.kind || 'report';
    var title = source.title || source.path || opts.path || '';
    var metaBits = [];
    if (source.date) metaBits.push('<span>' + esc(source.date) + '</span>');
    if (source.category) metaBits.push('<span>' + esc(source.category) + '</span>');
    var cred = credibilityLabel(String(source.credibility || '').toLowerCase());
    if (cred) {
      metaBits.push('<span class="kb-src-cred kb-src-cred-' +
        esc(String(source.credibility).toLowerCase()) + '">可信度：' + cred + '</span>');
    }
    if (source.scope) metaBits.push('<span class="kb-src-scope">适用范围：' + esc(source.scope) + '</span>');
    if (source.path) metaBits.push('<span class="kb-src-path">' + esc(source.path) + '</span>');
    setHead(kindLabel(kind) + ' · 来源片段', title, metaBits.join(''));

    var html = '';
    if (block && (block.text || block.heading)) {
      var tag = matchLabel(data.match || block.match || '');
      var blockLabel = kind === 'report' ? '原文片段' : '来源摘录';
      html += '<div class="kb-src-label">' + blockLabel + (tag ? '<span class="kb-src-match">' + esc(tag) + '</span>' : '') + '</div>';
      if (block.heading) html += '<h3 class="kb-src-heading">' + esc(block.heading) + '</h3>';
      if (block.text) html += '<blockquote class="kb-src-quote">' + esc(block.text) + '</blockquote>';
    } else if (source.summary) {
      html += '<div class="kb-src-label">来源摘要</div><p class="kb-src-summary">' + esc(source.summary) + '</p>';
    } else {
      html += '<p class="kb-src-empty">这条来源没有可展示的片段，可打开原文查看。</p>';
    }
    setBodyHtml(html, false);

    var actions = [];
    if (source.url) {
      var href = appUrl(source.url);
      if (kind === 'report' && typeof window.kbOpenPath === 'function') {
        actions.push(
          '<button type="button" class="kb-src-btn" data-kb-src-open-report data-path="' +
            esc(source.path || opts.path || '') + '">打开报告</button>'
        );
      } else {
        var label = kind === 'article' || kind === 'node' ? '打开 Wiki 页 ↗' : '打开原文 ↗';
        actions.push('<a class="kb-src-btn" href="' + esc(href) + '">' + label + '</a>');
      }
    }
    if (kind === 'report' && block && Number.isFinite(Number(block.ord)) && Number(block.ord) >= 0) {
      var trace = appUrl('trace?q=' + encodeURIComponent(opts.q || '') +
        '&path=' + encodeURIComponent(source.path || opts.path || '') +
        '&ord=' + Number(block.ord));
      actions.push('<a class="kb-src-btn" href="' + esc(trace) + '">定位原文</a>');
    }
    actions.push('<button type="button" class="kb-src-btn kb-src-primary" data-kb-src-close>关闭</button>');
    setFoot(actions.join(''));
  }

  function renderError(message) {
    setHead('来源片段', '读取来源失败', '');
    setBodyHtml(
      '<div class="kb-src-error">' + esc(message || '没有取到来源片段，请稍后重试。') + '</div>',
      false
    );
    setFoot('<button type="button" class="kb-src-btn kb-src-primary" data-kb-src-close>关闭</button>');
  }

  function open(opts) {
    opts = opts || {};
    var path = String(opts.path || '');
    if (!path) return;
    ensureLayer();
    lastFocus = opts.trigger || document.activeElement;
    currentQuery = String(opts.q || '');
    var seq = ++requestSeq;
    layer.hidden = false;
    savedOverflow = document.documentElement.style.overflow;
    document.documentElement.style.overflow = 'hidden';
    setHead('来源片段', '正在读取来源…', '');
    setBodyHtml(
      '<div class="kb-src-skeleton" aria-hidden="true"><span></span><span></span><span></span></div>',
      true
    );
    setFoot('');

    var params = ['path=' + encodeURIComponent(path)];
    if (currentQuery) params.push('q=' + encodeURIComponent(currentQuery));
    if (opts.ord !== undefined && opts.ord !== null && opts.ord !== '' && !isNaN(Number(opts.ord))) {
      params.push('ord=' + encodeURIComponent(String(opts.ord)));
    }
    var url = API + '?' + params.join('&');
    fetch(url, { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
      .then(function (response) {
        return response.json().catch(function () { return null; }).then(function (data) {
          if (!response.ok || !data || data.ok === false) {
            throw new Error((data && data.error) || ('读取来源失败（HTTP ' + response.status + '）'));
          }
          return data;
        });
      })
      .then(function (data) {
        if (seq !== requestSeq) return;
        renderSource(data, opts);
        if (dialog) {
          var closeBtn = dialog.querySelector('.kb-src-close');
          if (closeBtn) closeBtn.focus();
          else dialog.focus();
        }
      })
      .catch(function (error) {
        if (seq !== requestSeq) return;
        renderError(error && error.message ? error.message : '读取来源失败');
      });
    if (dialog) {
      dialog.focus();
    }
  }

  function close() {
    if (!layer || layer.hidden) return;
    requestSeq += 1;
    layer.hidden = true;
    document.documentElement.style.overflow = savedOverflow || '';
    if (lastFocus && typeof lastFocus.focus === 'function' && document.contains(lastFocus)) {
      try { lastFocus.focus(); } catch (error) {}
    }
    lastFocus = null;
  }

  document.addEventListener('click', function (event) {
    if (event.defaultPrevented || (event.button && event.button !== 0)) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    var target = event.target && event.target.closest ? event.target.closest('[data-kb-source]') : null;
    if (!target && event.target && event.target.closest) {
      // 旧 Wiki 文章没有 citation_anchors 时，正文 [n] 只指向 #src-N；从对应来源列表项取路径。
      var cite = event.target.closest('a[href^="#src-"]');
      if (cite) {
        var ref = document.getElementById(String(cite.getAttribute('href') || '').slice(1));
        if (ref && ref.hasAttribute('data-kb-source')) target = ref;
      }
    }
    if (!target) return;
    var path = target.getAttribute('data-path') || '';
    if (!path) return;
    event.preventDefault();
    if (event.stopImmediatePropagation) event.stopImmediatePropagation();
    else event.stopPropagation();
    open({
      path: path,
      ord: target.getAttribute('data-ord'),
      q: target.getAttribute('data-q') || '',
      trigger: target,
    });
  }, true);

  // 注册在主面板的 Escape 处理之前（脚本在 head 加载），避免关来源抽屉时把下面的模态层一起关掉。
  document.addEventListener('keydown', onKeydown);

  window.kbSourcePreview = { open: open, close: close };
})();
