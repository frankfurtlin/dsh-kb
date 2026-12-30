/* dsh-kb — graph-canvas.js（v2）
 *
 * 图谱画布重写。参考了三类「好看」的做法，只借手法、不引依赖（仍是零依赖手绘 canvas）：
 *   - sigma.js / ForceAtlas2：布局一次成交、镜头自适应、标签密度控制；
 *   - Obsidian 图谱：按组上色、hover 时只点亮邻域、其余压暗；
 *   - cosmos.gl / d3-hull：分组外轮廓（软填充 + 虚线边）+ 只给焦点发光。
 *
 * 相比旧版的关键改动：
 *   1. 分组外轮廓（簇）：六类实体各一色，凸包圆角路径，填充 6%、虚线边 40%；
 *   2. 节点：实心双色 + 内高光 + 细环，枢纽（≥30 篇）加一圈外环，不再用「果冻球」渐变；
 *   3. 边：整体发丝线，hover/选中只点亮邻域；流光是点击时一次性播放，不是常驻动画；
 *   4. 标签：胶囊底 + 碰撞避让，只给焦点/命中/枢纽，缩放越小越少；
 *   5. 交互：滚轮按增量缩放（夹住单次幅度）、拖拽 4px 阈值才算拖动、hover 命中半径收紧；
 *   6. 过滤框改成「压暗不重排」（旧版每敲一个字重跑 320 次力迭代，这就是「灵敏度太高」）；
 *   7. 空闲不跑 rAF：不再有常驻动画抖动。
 *
 * 数据契约：window.__KB_PREFIX__（反代前缀）、window.__KB_LIT__（检索命中的节点 slug）。
 *   GET {prefix}/api/graph/graph?limit=140 → {nodes:[{slug,kind,title,entity_type,report_count}], edges:[{source,target,weight}]}
 *   GET {prefix}/api/graph/node/<slug>     → 节点详情
 */
(function () {
  const PREFIX = window.__KB_PREFIX__ || '';
  const LIT = new Set(window.__KB_LIT__ || []);
  const HAS_LIT = LIT.size > 0;

  const canvas = document.getElementById('kb-canvas');
  const panel = document.getElementById('kb-panel');
  const meta = document.getElementById('kb-meta');
  const input = document.getElementById('kb-search');
  const refitBtn = document.getElementById('kb-refit');
  if (!canvas) return;
  const ctx = canvas.getContext('2d');

  const DARK = (document.documentElement.dataset.theme || '') === 'dark' ||
    window.matchMedia('(prefers-color-scheme: dark)').matches;

  /* ---------- 六类分组配色（与追溯页同一套） ---------- */
  const GROUP_COLORS = {
    '主题': '#389a8b',
    '产品': '#4d88b3',
    '公司': '#ca8050',
    '指数': '#cc5e75',
    '人物': '#745ac3',
    '地点': '#ac9042'
  };
  const FALLBACK = '#8c8779';

  function groupOf(n) {
    if (n.kind === 'topic') return '主题';
    return GROUP_COLORS[n.entity_type] ? n.entity_type : '';
  }
  function colorOf(n) {
    return GROUP_COLORS[groupOf(n)] || (n.kind === 'topic' ? GROUP_COLORS['主题'] : FALLBACK);
  }

  function css(name, fallback) {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  }
  const INK = { c: css('--ink', '#3d3a33'), dim: css('--ink-2', '#6f6a5f'), faint: css('--ink-3', '#9a948a') };
  const PAPER = css('--bg-soft', '#fbf8f1');
  const GOLD = css('--gold', '#a67c2e');
  const HAIR = DARK ? 'rgba(255,255,255,.10)' : 'rgba(0,0,0,.08)';
  const HAIR_DIM = DARK ? 'rgba(255,255,255,.04)' : 'rgba(0,0,0,.04)';

  function alpha(hex, a) {
    const m = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(String(hex).trim());
    if (!m) return 'rgba(140,135,121,' + a + ')';
    return 'rgba(' + parseInt(m[1], 16) + ',' + parseInt(m[2], 16) + ',' + parseInt(m[3], 16) + ',' + a + ')';
  }

  /* ---------- 状态 ---------- */
  let data = { nodes: [], edges: [] };
  let nodes = [], edges = [];
  let byslug = {};
  let hover = null, selected = null, hoverSince = 0;
  let view = { scale: 1, x: 0, y: 0 };
  let drag = { active: false, moved: false, fromX: 0, fromY: 0 };
  let filter = '';
  let matched = null;               // Set<slug> 或 null（无过滤）
  let pulses = [], raf = 0, simRaf = 0;
  let simStep = 0, relaxPass = 0, simNodes = null;

  const radius = (n) => Math.max(3, Math.min(11, 2.6 + Math.sqrt(n.report_count || 1) * 1.15));

  /* ---------- 画布尺寸 ---------- */
  function resize() {
    const ratio = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    canvas.width = Math.max(320, Math.floor(rect.width * ratio));
    canvas.height = Math.max(320, Math.floor(rect.height * ratio));
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  }

  const toScreen = (n) => ({ x: n.x * view.scale + view.x, y: n.y * view.scale + view.y });

  /* ---------- 布局：力导向一次成交 + 碰撞松弛 ---------- */
  function prepare() {
    const q = filter.trim().toLowerCase();
    matched = q ? new Set(
      data.nodes.filter(function (n) {
        return (n.title || n.slug).toLowerCase().indexOf(q) >= 0 ||
          (n.entity_type || '').toLowerCase().indexOf(q) >= 0;
      }).map(function (n) { return n.slug; })
    ) : null;

    nodes = data.nodes.slice();
    byslug = {};
    nodes.forEach(function (n) {
      n.x = Math.cos(hashString(n.slug) * 0.0007) * 180 + (Math.random() - 0.5) * 60;
      n.y = Math.sin(hashString(n.slug) * 0.0009) * 150 + (Math.random() - 0.5) * 60;
      n.vx = 0; n.vy = 0;
      byslug[n.slug] = n;
    });
    const keep = {};
    nodes.forEach(function (n) { keep[n.slug] = true; });
    edges = data.edges.filter(function (e) { return keep[e.source] && keep[e.target]; });

    const links = {};
    edges.forEach(function (e) {
      (links[e.source] = links[e.source] || []).push({ other: e.target, w: 1 / Math.sqrt(Math.max(1, e.weight || 1)) });
      (links[e.target] = links[e.target] || []).push({ other: e.source, w: 1 / Math.sqrt(Math.max(1, e.weight || 1)) });
    });
    simNodes = { links: links };
  }

  function hashString(text) {
    let h = 2166136261;
    for (let i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 16777619); }
    return Math.abs(h);
  }

  function forceIteration(step) {
    const links = simNodes.links;
    const K = 62, rep = 2600, iters = 300;
    const cool = 1 - step / iters;
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j];
        let dx = a.x - b.x, dy = a.y - b.y;
        const d2 = dx * dx + dy * dy + 0.01;
        if (d2 > 100000) continue;
        // 同组斥力小、异组斥力大：让六类实体各自成团，而不是搅成一坨
        const g = a.__g === undefined ? (a.__g = groupOf(a) || '他') : a.__g;
        const gb = b.__g === undefined ? (b.__g = groupOf(b) || '他') : b.__g;
        const f = (rep * (g === gb ? 0.55 : 1.9)) / d2;
        dx *= f; dy *= f;
        a.vx += dx; a.vy += dy; b.vx -= dx; b.vy -= dy;
      }
    }
    nodes.forEach(function (n) {
      (links[n.slug] || []).forEach(function (l) {
        const o = byslug[l.other];
        if (!o) return;
        const dx = o.x - n.x, dy = o.y - n.y;
        const d = Math.sqrt(dx * dx + dy * dy) + 0.01;
        const f = (d - K) / d * 0.03 * l.w;
        n.vx += dx * f; n.vy += dy * f;
        o.vx -= dx * f; o.vy -= dy * f;
      });
      n.vx += (0 - n.x) * 0.0016; n.vy += (0 - n.y) * 0.0016;
      n.x += Math.max(-8, Math.min(8, n.vx)) * cool;
      n.y += Math.max(-8, Math.min(8, n.vy)) * cool;
      n.vx *= 0.84; n.vy *= 0.84;
    });
  }

  function relaxIteration() {
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = nodes[i], b = nodes[j];
        const dx = b.x - a.x, dy = b.y - a.y;
        const d = Math.sqrt(dx * dx + dy * dy) || 0.01;
        const min = radius(a) + radius(b) + 22;
        if (d < min) {
          const push = (min - d) / d * 0.4;
          a.x -= dx * push; a.y -= dy * push;
          b.x += dx * push; b.y += dy * push;
        }
      }
    }
  }

  function layoutCacheKey() {
    return 'kbg2:' + nodes.map(function (n) { return n.slug; }).join(',') + '|' + edges.length;
  }

  function storeLayout() {
    try {
      const pos = {};
      nodes.forEach(function (n) { pos[n.slug] = [Math.round(n.x), Math.round(n.y)]; });
      sessionStorage.setItem(layoutCacheKey(), JSON.stringify(pos));
    } catch (e) { /* 隐私模式忽略 */ }
  }

  function applyLayout(cached) {
    try {
      const pos = JSON.parse(cached);
      let hit = 0;
      nodes.forEach(function (n) {
        const p = pos[n.slug];
        if (p) { n.x = p[0]; n.y = p[1]; hit++; }
      });
      return hit === nodes.length;
    } catch (e) { return false; }
  }

  /** 布局进度条：迭代期间给出百分比，结束就淡出。 */
  function setProgress(ratio) {
    const bar = document.getElementById('kb-progress');
    if (!bar) return;
    const done = ratio >= 1;
    bar.classList.toggle('is-idle', done);
    const fill = bar.firstElementChild;
    if (fill) fill.style.width = Math.round(Math.max(0, Math.min(1, ratio)) * 100) + '%';
  }

  function stepSim() {
    simRaf = 0;
    const t0 = performance.now();
    while (simStep < 300 && performance.now() - t0 < 16) { forceIteration(simStep); simStep++; }
    setProgress(simStep / 300);
    if (simStep % 10 === 0) {
      draw();   // 每 10 帧画一次足够看过程，别把迭代拖慢
      if (meta) meta.textContent = '布局中 ' + Math.round(simStep / 300 * 100) + '% · ' + nodes.length + ' 个节点 · ' + edges.length + ' 条边';
    }
    if (simStep < 300) { simRaf = requestAnimationFrame(stepSim); return; }
    stepRelax();
  }

  function stepRelax() {
    simRaf = 0;
    const t0 = performance.now();
    while (relaxPass < 120 && performance.now() - t0 < 16) { relaxIteration(); relaxPass++; }
    if (relaxPass % 20 === 0) draw();
    if (relaxPass < 120) { simRaf = requestAnimationFrame(stepRelax); return; }
    finishLayout();
  }

  function layout() {
    if (simRaf) cancelAnimationFrame(simRaf);
    simRaf = 0; simStep = 0; relaxPass = 0;
    prepare();
    // 布局期间先给一个保守镜头（等迭代结束再 fit），否则早期的小边界会算出过大的缩放
    view.scale = 0.55;
    view.x = canvas.getBoundingClientRect().width / 2 - 520 * view.scale;
    view.y = canvas.getBoundingClientRect().height / 2 - 380 * view.scale;
    draw();
    meta.textContent = '布局中 0% · ' + nodes.length + ' 个节点 · ' + edges.length + ' 条边';
    setProgress(0);
    let cached = null;
    try { cached = sessionStorage.getItem(layoutCacheKey()); } catch (e) { cached = null; }
    if (cached && applyLayout(cached)) { finishLayout(); return; }
    simRaf = requestAnimationFrame(stepSim);
  }

  function finishLayout() {
    setProgress(1);
    normalize(1000);
    fit(1.5);
    setTimeout(function () { fit(1.5); draw(); }, 60);
    meta.textContent = nodes.length + ' 个节点 · ' + edges.length + ' 条边 · 全图 ' + (data.total_nodes || nodes.length) + ' 节点';
    fillLegend();
    draw();
    storeLayout();
    try {
      window.__KG = { scale: view.scale, x: Math.round(view.x), y: Math.round(view.y),
        w: Math.round(canvas.getBoundingClientRect().width), h: Math.round(canvas.getBoundingClientRect().height) };
    } catch (e) {}
  }

  /** 把布局结果等比缩放到固定方框：物理尺度不再影响镜头算出 0.3 这种极小值。 */
  function normalize(target) {
    if (!nodes.length) return;
    let minX = 1e9, minY = 1e9, maxX = -1e9, maxY = -1e9;
    nodes.forEach(function (n) {
      minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
      minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
    });
    const w = Math.max(1, maxX - minX), h = Math.max(1, maxY - minY);
    const box = target || 1000;
    const rect = canvas.getBoundingClientRect();
    const aspect = rect.width / Math.max(1, rect.height);
    // 按画布比例归一化：宽屏就把横向铺到 1000，纵向按比例收，避免只被高度卡住
    // x/y 分别缩放：宽屏画布上让图铺满，而不是被高度卡成一个窄柱（节点半径在屏幕空间算，不受影响）
    const s2x = box / w, s2y = (box / aspect) / h;
    const cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
    nodes.forEach(function (n) { n.x = (n.x - cx) * s2x; n.y = (n.y - cy) * s2y; });
  }

  function fit(maxScale) {
    const cap = maxScale || 1.6;
    if (!nodes.length) { view = { scale: 1, x: 0, y: 0 }; return; }
    const rect = canvas.getBoundingClientRect();
    let minX = 1e9, minY = 1e9, maxX = -1e9, maxY = -1e9;
    nodes.forEach(function (n) {
      minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
      minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
    });
    const pad = 64;
    const sx = (rect.width - pad * 2) / Math.max(1, maxX - minX);
    const sy = (rect.height - pad * 2) / Math.max(1, maxY - minY);
    view.scale = Math.max(0.3, Math.min(cap, Math.min(sx, sy)));
    view.x = rect.width / 2 - ((minX + maxX) / 2) * view.scale;
    view.y = rect.height / 2 - ((minY + maxY) / 2) * view.scale;
  }

  /* ---------- 分组外轮廓 ---------- */
  function convexHull(points) {
    if (points.length < 3) return points.slice();
    const pts = points.slice().sort(function (a, b) { return a.x - b.x || a.y - b.y; });
    const cross = function (o, a, b) { return (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x); };
    const lower = [];
    pts.forEach(function (p) {
      while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) lower.pop();
      lower.push(p);
    });
    const upper = [];
    for (let i = pts.length - 1; i >= 0; i--) {
      const p = pts[i];
      while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) upper.pop();
      upper.push(p);
    }
    lower.pop(); upper.pop();
    return lower.concat(upper);
  }

  function roundedHullPath(points) {
    const n = points.length;
    if (n < 3) return '';
    let d = '';
    for (let i = 0; i < n; i++) {
      const p0 = points[(i + n - 1) % n], p1 = points[i], p2 = points[(i + 1) % n];
      const m1 = { x: (p0.x + p1.x) / 2, y: (p0.y + p1.y) / 2 };
      const m2 = { x: (p1.x + p2.x) / 2, y: (p1.y + p2.y) / 2 };
      if (i === 0) d += 'M' + m1.x.toFixed(1) + ',' + m1.y.toFixed(1);
      d += 'Q' + p1.x.toFixed(1) + ',' + p1.y.toFixed(1) + ' ' + m2.x.toFixed(1) + ',' + m2.y.toFixed(1);
    }
    return d + 'Z';
  }

  function groups() {
    const buckets = {};
    nodes.forEach(function (n) {
      const g = groupOf(n);
      if (!g) return;
      (buckets[g] = buckets[g] || []).push(n);
    });
    return buckets;
  }

  /* ---------- 绘制 ---------- */
  function draw(now) {
    const t = now || performance.now();
    const rect = canvas.getBoundingClientRect();
    ctx.clearRect(0, 0, rect.width, rect.height);
    drawDotGrid(rect);

    const pos = {};
    nodes.forEach(function (n) { pos[n.slug] = toScreen(n); });
    const focus = selected || hover;
    const litFocus = focus && LIT.has(focus.slug);

    // 1) 不再画分组外轮廓：这份数据的分组本来就互相重叠，虚线框只会糊成一片。

    // 2) 边
    edges.forEach(function (e) {
      const a = pos[e.source], b = pos[e.target];
      if (!a || !b) return;
      const hot = focus && (e.source === focus.slug || e.target === focus.slug);
      let stroke = hot ? alpha(colorOf(focus), 0.55) : HAIR;
      if (!hot && focus) stroke = HAIR_DIM;
      if (matched && !(matched.has(e.source) && matched.has(e.target))) stroke = HAIR_DIM;
      if (HAS_LIT && !hot && !(LIT.has(e.source) && LIT.has(e.target))) stroke = HAIR_DIM;
      ctx.strokeStyle = stroke;
      ctx.lineWidth = hot ? Math.min(2, 0.9 + Math.log2(1 + (e.weight || 1)) * 0.16) : Math.min(0.8, 0.3 + Math.log2(1 + (e.weight || 1)) * 0.08);
      const dx = b.x - a.x, dy = b.y - a.y;
      const len = Math.sqrt(dx * dx + dy * dy) || 1;
      const bow = Math.min(30, len * 0.12) * (hashString(e.source + e.target) % 2 ? 1 : -1);
      const cx = (a.x + b.x) / 2 - (dy / len) * bow;
      const cy = (a.y + b.y) / 2 + (dx / len) * bow;
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.quadraticCurveTo(cx, cy, b.x, b.y);
      ctx.stroke();
    });

    // 3) 点击后的单向流光（一次性，播放完就停）
    pulses = pulses.filter(function (p) { return t - p.t0 < p.dur; });
    pulses.forEach(function (p) {
      const from = pos[p.from];
      if (!from) return;
      const prog = Math.min(1, (t - p.t0) / p.dur);
      edges.forEach(function (e) {
        let other = null;
        if (e.source === p.from) other = e.target;
        else if (e.target === p.from) other = e.source;
        if (!other) return;
        const b = pos[other];
        if (!b) return;
        const dx = b.x - from.x, dy = b.y - from.y;
        const len = Math.sqrt(dx * dx + dy * dy) || 1;
        const bow = Math.min(30, len * 0.12) * (hashString(e.source + e.target) % 2 ? 1 : -1);
        const cx = (from.x + b.x) / 2 - (dy / len) * bow;
        const cy = (from.y + b.y) / 2 + (dx / len) * bow;
        const fade = 1 - prog;
        ctx.strokeStyle = alpha(colorOf(bySlug(p.from)), 0.5 * fade);
        ctx.lineWidth = 1.6;
        ctx.beginPath(); ctx.moveTo(from.x, from.y); ctx.quadraticCurveTo(cx, cy, b.x, b.y); ctx.stroke();
        const u = prog;
        const qx = (1 - u) * (1 - u) * from.x + 2 * (1 - u) * u * cx + u * u * b.x;
        const qy = (1 - u) * (1 - u) * from.y + 2 * (1 - u) * u * cy + u * u * b.y;
        ctx.fillStyle = alpha(PAPER === '' ? '#fff' : PAPER, 1);
        ctx.beginPath(); ctx.arc(qx, qy, 2.2, 0, Math.PI * 2); ctx.fill();
      });
    });

    // 4) 节点
    const placed = [];
    // 只给最大的 10 个枢纽留常驻标签，其余靠 hover / 命中点亮
    const hubOrder = nodes.slice().sort(function (a, b) { return (b.report_count || 0) - (a.report_count || 0); });
    const hubSet = new Set(hubOrder.slice(0, 10).map(function (n) { return n.slug; }));
    let labelBudget = 12;
    nodes.forEach(function (n) {
      const p = pos[n.slug];
      const r = radius(n) * view.scale;
      const color = colorOf(n);
      const isLit = LIT.has(n.slug);
      const isFocus = focus && focus.slug === n.slug;
      const dim = (focus && !isFocus && !isNeighbour(n.slug, focus.slug)) ||
        (matched && !matched.has(n.slug)) ||
        (HAS_LIT && !isLit && !isFocus);
      const glow = isLit || isFocus;

      ctx.save();
      ctx.globalAlpha = dim ? 0.28 : 1;

      if (glow) {
        const g = ctx.createRadialGradient(p.x, p.y, r * 0.6, p.x, p.y, r * 3.4);
        g.addColorStop(0, alpha(isLit ? GOLD : color, 0.30));
        g.addColorStop(1, alpha(isLit ? GOLD : color, 0));
        ctx.fillStyle = g;
        ctx.beginPath(); ctx.arc(p.x, p.y, r * 3.4, 0, Math.PI * 2); ctx.fill();
      }

      // 实心双层：外环 + 本体（本体带一点左上高光，不做整球渐变）
      ctx.beginPath();
      ctx.arc(p.x, p.y, r + 1.6, 0, Math.PI * 2);
      ctx.fillStyle = alpha(color, DARK ? 0.32 : 0.22);
      ctx.fill();

      ctx.beginPath();
      ctx.arc(p.x, p.y, r, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      ctx.strokeStyle = DARK ? 'rgba(255,255,255,.55)' : 'rgba(255,255,255,.85)';
      ctx.lineWidth = Math.max(0.6, r * 0.16);
      ctx.stroke();

      if (r > 2) {
        ctx.beginPath();
        ctx.arc(p.x - r * 0.32, p.y - r * 0.34, Math.max(0.8, r * 0.28), 0, Math.PI * 2);
        ctx.fillStyle = 'rgba(255,255,255,.55)';
        ctx.fill();
      }

      // 命中（检索点亮）用金色外环；枢纽加一圈同色细环
      if (isLit) {
        ctx.beginPath(); ctx.arc(p.x, p.y, r + 4.5, 0, Math.PI * 2);
        ctx.strokeStyle = GOLD; ctx.lineWidth = 1.8; ctx.stroke();
      } else if ((n.report_count || 0) >= 30) {
        ctx.beginPath(); ctx.arc(p.x, p.y, r + 4, 0, Math.PI * 2);
        ctx.strokeStyle = alpha(color, 0.35); ctx.lineWidth = 1; ctx.stroke();
      } else if (isFocus) {
        ctx.beginPath(); ctx.arc(p.x, p.y, r + 4, 0, Math.PI * 2);
        ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.stroke();
      }

      // 标签：焦点 / 命中 / 枢纽 / 过滤命中
      const litLabel = isLit && (n.report_count || 0) >= 22;
      const wants = isFocus || litLabel || hubSet.has(n.slug) || (matched && matched.has(n.slug));
      if (wants && labelBudget > 0 && view.scale > 0.35) {
        const label = (n.title || n.slug).slice(0, 12);
        ctx.font = '11.5px Geist, "Noto Sans CJK SC", "PingFang SC", system-ui, sans-serif';
        const w = ctx.measureText(label).width;
        const box = { x: p.x + r + 6, y: p.y - 9, w: w + 12, h: 18 };
        const clash = placed.some(function (b) {
          return box.x < b.x + b.w && b.x < box.x + box.w && box.y < b.y + b.h && b.y < box.y + box.h;
        });
        if (!clash) {
          placed.push(box);
          labelBudget -= 1;
          ctx.globalAlpha = dim ? 0.35 : 1;
          ctx.fillStyle = DARK ? 'rgba(17,17,19,.9)' : 'rgba(255,255,255,.94)';
          ctx.strokeStyle = DARK ? 'rgba(255,255,255,.16)' : 'rgba(0,0,0,.14)';
          ctx.lineWidth = 1;
          ctx.beginPath();
          const rr = 5, bx = box.x, by = box.y, bw = box.w, bh = box.h;
          ctx.moveTo(bx + rr, by);
          ctx.lineTo(bx + bw - rr, by); ctx.quadraticCurveTo(bx + bw, by, bx + bw, by + rr);
          ctx.lineTo(bx + bw, by + bh - rr); ctx.quadraticCurveTo(bx + bw, by + bh, bx + bw - rr, by + bh);
          ctx.lineTo(bx + rr, by + bh); ctx.quadraticCurveTo(bx, by + bh, bx, by + bh - rr);
          ctx.lineTo(bx, by + rr); ctx.quadraticCurveTo(bx, by, bx + rr, by);
          ctx.closePath();
          ctx.fill(); ctx.stroke();
          ctx.fillStyle = isLit ? GOLD : INK.c;
          ctx.fillText(label, box.x + 6, p.y + 4);
        }
      }
      ctx.restore();
    });

    // 测试用出口：镜头与投影响应每一帧（缩放/拖拽后 Playwright 立刻能读到）
    try {
      window.__KG = {
        scale: view.scale, x: Math.round(view.x), y: Math.round(view.y),
        w: Math.round(rect.width), h: Math.round(rect.height)
      };
    } catch (e) {}

    // 测试用出口：当前每帧投影后的节点位置（供 Playwright 断言点击/过滤不重排）
    try {
      window.__KG_NODES = nodes.map(function (n) {
        const p = pos[n.slug];
        return { slug: n.slug, title: n.title, x: Math.round(p.x), y: Math.round(p.y), r: Math.round(radius(n) * view.scale) };
      });
    } catch (e) {}

    if (HAS_LIT) {
      ctx.fillStyle = INK.faint;
      ctx.font = '11px Geist, "Noto Sans CJK SC", "PingFang SC", system-ui, sans-serif';
      ctx.fillText('检索命中 ' + LIT.size + ' 个节点', 14, rect.height - 14);
    }
  }

  function bySlug(slug) {
    return byslug[slug] || { kind: 'entity', entity_type: '' };
  }

  function isNeighbour(a, b) {
    if (!a || !b) return false;
    return edges.some(function (e) {
      return (e.source === a && e.target === b) || (e.target === a && e.source === b);
    });
  }

  function drawDotGrid(rect) {
    const step = 22;
    ctx.save();
    ctx.fillStyle = DARK ? 'rgba(255,255,255,.05)' : 'rgba(0,0,0,.09)';
    for (let x = step; x < rect.width; x += step) {
      for (let y = step; y < rect.height; y += step) {
        ctx.fillRect(x, y, 1, 1);
      }
    }
    ctx.restore();
  }

  /* ---------- 动画调度（空闲不跑 rAF） ---------- */
  function kick() {
    if (raf) return;
    raf = requestAnimationFrame(tick);
  }

  function tick() {
    raf = 0;
    const now = performance.now();
    draw(now);
    pulses = pulses.filter(function (p) { return now - p.t0 < p.dur; });
    if (pulses.length) kick();
    else { hoverSince = hoverSince || now; }
  }

  function firePulse(slug) {
    pulses.push({ from: slug, t0: performance.now(), dur: 760 });
    kick();
  }

  /* ---------- 命中拾取 ---------- */
  function pick(event) {
    const rect = canvas.getBoundingClientRect();
    const mx = event.clientX - rect.left, my = event.clientY - rect.top;
    let best = null, bestDist = 1e9;
    nodes.forEach(function (n) {
      const p = toScreen(n);
      const dx = p.x - mx, dy = p.y - my;
      const d = Math.sqrt(dx * dx + dy * dy);
      const hit = Math.max(radius(n) * view.scale + 3, 7);
      if (d < hit && d < bestDist) { best = n; bestDist = d; }
    });
    return best;
  }

  /* ---------- 节点详情 ---------- */
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function nodeHref(slug) { return PREFIX + '/graph/' + encodeURIComponent(slug); }

  async function openNode(n) {
    if (!n) return;
    selected = n;
    firePulse(n.slug);
    if (panel) {
      panel.innerHTML = '<div class="vk-side-card"><h3>' + esc(n.title || n.slug) + '</h3>' +
        '<p class="vk-side-muted">读取节点属性与相邻关系…</p></div>';
    }
    try {
      const base = PREFIX + '/api/graph/';
      const slug = encodeURIComponent(n.slug);
      const results = await Promise.all([
        fetch(base + 'node/' + slug).then(function (r) { return r.json(); }).catch(function () { return null; }),
        fetch(base + 'neighbors/' + slug + '?limit=10').then(function (r) { return r.json(); }).catch(function () { return null; }),
        fetch(base + 'related/' + slug + '?limit=6').then(function (r) { return r.json(); }).catch(function () { return null; }),
      ]);
      const raw = results[0] || {};
      const page = raw.page || raw;
      const neigh = results[1] || {};
      const related = results[2] || {};
      const title = page.title || n.title || n.slug;
      const kind = (n.kind || page.kind) === 'topic' ? '主题' : '实体';
      const type = n.entity_type || page.entity_type || '';
      const count = Number(n.report_count || page.report_count || 0);
      const props = [
        ['类型', kind + (type ? ' · ' + type : '')],
        ['提及报告', count + ' 篇'],
        ['最近更新', page.updated_at ? String(page.updated_at).slice(0, 10) : '—'],
        ['节点键', n.slug],
      ];
      const edges = Array.isArray(neigh.edges) ? neigh.edges.slice(0, 8) : [];
      let relRows = edges.map(function (e) {
        const wt = Number(e.weight || 0);
        return '<a class="vk-rel-row" href="' + esc(nodeHref(e.slug)) + '" data-node-slug="' + esc(e.slug) + '">' +
          '<span class="rel-arrow">↗</span><strong>' + esc(e.title || e.slug) + '</strong>' +
          (e.entity_type ? '<span>· ' + esc(e.entity_type) + '</span>' : '') +
          (wt ? '<span class="rel-weight">共现 ' + wt + '</span>' : '') + '</a>';
      }).join('');
      if (!relRows && Array.isArray(page.links)) {
        relRows = page.links.slice(0, 8).map(function (l) {
          return '<a class="vk-rel-row" href="' + esc(nodeHref(l.slug)) + '" data-node-slug="' + esc(l.slug) + '">' +
            '<span class="rel-arrow">↗</span><strong>' + esc(l.title || l.slug) + '</strong></a>';
        }).join('');
      }
      const srcRows = (Array.isArray(related.items) ? related.items : []).slice(0, 6).map(function (it, i) {
        return '<div class="vk-source-row"><span class="n">' + (i + 1) + '</span>' +
          '<a href="' + esc(PREFIX + '/reports/' + it.path) + '" data-kb-source' +
          ' data-path="' + esc(it.path) + '" data-q="' + esc(title) + '" title="查看来源片段">' +
          esc(it.title || it.path) + '</a>' +
          (it.date ? '<span class="date">' + esc(String(it.date).slice(0, 10)) + '</span>' : '') + '</div>';
      }).join('');
      if (!panel) return;
      panel.innerHTML =
        '<section class="vk-side-card">' +
          '<div class="vk-node-head"><div class="vk-node-head-main">' +
            '<h3 class="node-title"><span class="vk-node-dot" style="background:' + esc(colorOf(n)) + '"></span>' + esc(title) + '</h3>' +
            '<div class="vk-node-type">' + esc(kind) + (type ? ' · ' + esc(type) : '') + ' · ' + count + ' 篇报告提及</div>' +
          '</div><div class="vk-node-actions">' +
            '<button type="button" class="vk-btn xs" data-graph-ask="' + esc(n.slug) +
              '" data-graph-ask-title="' + esc(title) + '" title="把这个节点带入问答">用图谱提问</button>' +
            '<a class="vk-btn xs" href="' + esc(nodeHref(n.slug)) + '">打开节点页</a>' +
          '</div></div>' +
          '<dl class="kv">' + props.map(function (p) {
            return '<dt>' + esc(p[0]) + '</dt><dd>' + esc(p[1]) + '</dd>';
          }).join('') + '</dl>' +
        '</section>' +
        '<section class="vk-side-card"><h3>相邻节点' + (edges.length ? ' · ' + edges.length : '') + '</h3>' +
          '<div class="vk-rel-list">' + (relRows || '<span class="vk-side-muted">暂无相邻关系</span>') + '</div>' +
        '</section>' +
        '<section class="vk-side-card"><h3>来源报告</h3>' +
          (srcRows ? '<div class="vk-source-list">' + srcRows + '</div>' : '<span class="vk-side-muted">暂无相关报告</span>') +
        '</section>';
    } catch (error) {
      if (panel) {
        panel.innerHTML = '<div class="vk-side-card"><h3>' + esc(n.title || n.slug) + '</h3>' +
          '<p class="vk-side-muted">节点详情读取失败，请稍后重试。</p></div>';
      }
    }
  }

  /* ---------- 用图谱提问：内嵌走 postMessage，独立页跳主面板 ---------- */
  function askFromNode(button) {
    const title = button.getAttribute('data-graph-ask-title') ||
      button.getAttribute('data-graph-ask') || '';
    const question = '介绍一下「' + title + '」的相关事实与来源';
    const embedded = document.documentElement.classList.contains('vk-embedded') ||
      window.parent !== window;
    if (embedded) {
      try {
        window.parent.postMessage({ type: 'kb-ask', question: question, scope: 'graph' },
          window.location.origin);
      } catch (error) { /* 父页面不可达时忽略 */ }
    } else {
      window.location.href = PREFIX + '/?ask=' + encodeURIComponent(question) + '&scope=graph';
    }
  }

  if (panel) {
    panel.addEventListener('click', function (event) {
      const clickTarget = event.target;
      if (clickTarget && clickTarget.closest) {
        const askButton = clickTarget.closest('[data-graph-ask]');
        if (askButton) {
          event.preventDefault();
          askFromNode(askButton);
          return;
        }
      }
      const link = event.target && event.target.closest ? event.target.closest('[data-node-slug]') : null;
      if (!link) return;
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const target = byslug[link.getAttribute('data-node-slug')];
      if (!target) return;
      event.preventDefault();
      openNode(target);
    });
  }

  /* ---------- 图例 ---------- */
  function fillLegend() {
    const legend = document.getElementById('kb-legend');
    if (!legend) return;
    const counts = {};
    nodes.forEach(function (n) {
      const g = groupOf(n) || '其他';
      counts[g] = (counts[g] || 0) + 1;
    });
    const order = ['主题', '产品', '公司', '指数', '人物', '地点', '其他'];
    legend.innerHTML = order.filter(function (g) { return counts[g]; }).map(function (g) {
      return '<span><i style="background:' + (GROUP_COLORS[g] || FALLBACK) + '"></i>' + g + ' ' + counts[g] + '</span>';
    }).join('') + '<span><i class="line" style="background:' + HAIR + '"></i>共现 / 互链边 ' + edges.length + '</span>' +
      '<span class="muted">节点大小 ≈ 提及报告数 · 颜色 = 实体分组</span>';
  }

  /* ---------- 交互 ---------- */
  canvas.addEventListener('mousemove', function (event) {
    if (drag.active) {
      const dx = event.clientX - drag.fromX, dy = event.clientY - drag.fromY;
      if (!drag.moved && Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
      if (drag.moved) {
        view.x += dx; view.y += dy;
        drag.fromX = event.clientX; drag.fromY = event.clientY;
        draw();
      }
      return;
    }
    const n = pick(event);
    if (n !== hover) {
      hover = n;
      hoverSince = performance.now();
      canvas.style.cursor = n ? 'pointer' : 'grab';
      draw();
    }
  });

  canvas.addEventListener('mousedown', function (event) {
    drag = { active: true, moved: false, fromX: event.clientX, fromY: event.clientY };
    canvas.style.cursor = 'grabbing';
  });

  window.addEventListener('mouseup', function () {
    if (drag.active && !drag.moved) { /* 点击在 click 事件里处理 */ }
    drag.active = false;
    canvas.style.cursor = hover ? 'pointer' : 'grab';
  });

  canvas.addEventListener('click', function (event) {
    if (drag.moved) return;
    const n = pick(event);
    if (n) openNode(n);
  });

  canvas.addEventListener('wheel', function (event) {
    event.preventDefault();
    const rect = canvas.getBoundingClientRect();
    const mx = event.clientX - rect.left, my = event.clientY - rect.top;
    // 夹住单次幅度：触控板一次滑动会连发几十个事件，旧版按 1.12^N 直接飞出宇宙
    const delta = Math.max(-60, Math.min(60, event.deltaY));
    const factor = Math.exp(-delta * 0.0016);
    const next = Math.max(0.25, Math.min(3.2, view.scale * factor));
    const real = next / view.scale;
    view.scale = next;
    view.x = mx - (mx - view.x) * real;
    view.y = my - (my - view.y) * real;
    draw();
  }, { passive: false });

  canvas.addEventListener('mouseleave', function () {
    if (hover) { hover = null; canvas.style.cursor = 'grab'; draw(); }
  });

  // 过滤：压暗不重排（旧版每敲一个字重跑布局）
  let inputTimer = 0;
  if (input) {
    input.addEventListener('input', function () {
      filter = input.value || '';
      clearTimeout(inputTimer);
      inputTimer = setTimeout(function () {
        prepareFilterOnly();
        draw();
      }, 160);
    });
  }

  function prepareFilterOnly() {
    const q = filter.trim().toLowerCase();
    matched = q ? new Set(
      data.nodes.filter(function (n) {
        return (n.title || n.slug).toLowerCase().indexOf(q) >= 0 ||
          (n.entity_type || '').toLowerCase().indexOf(q) >= 0;
      }).map(function (n) { return n.slug; })
    ) : null;
  }

  if (refitBtn) refitBtn.addEventListener('click', function () { layout(); });
  window.addEventListener('resize', function () { resize(); draw(); });

  /* ---------- 跨视图：/graph/?node=<slug> 由后端注入 window.__KB_SELECT__ ---------- */
  function autoSelect() {
    let want = window.__KB_SELECT__ || '';
    if (Array.isArray(want)) want = want[0] || '';
    if (!want) {
      try { want = new URLSearchParams(location.search).get('node') || ''; } catch (error) { want = ''; }
    }
    if (!want) return;
    want = String(want);
    let target = byslug[want] || null;
    if (!target) {
      try { target = byslug[decodeURIComponent(want)] || null; } catch (error) { target = null; }
    }
    if (!target) {
      // 目标节点不在当前画布的 Top-N 里：仍打开侧栏，详情接口会补全标题与关系。
      target = { slug: want, title: want, kind: '', report_count: 0 };
    }
    openNode(target);
  }

  /* ---------- 启动 ---------- */
  resize();
  fetch(PREFIX + '/api/graph/graph?limit=140')
    .then(function (r) { return r.json(); })
    .then(function (payload) {
      data = payload;
      layout();
      autoSelect();
    })
    .catch(function () {
      if (meta) meta.textContent = '图谱数据加载失败';
    });
})();
