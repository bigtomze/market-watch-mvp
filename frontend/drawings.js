/* 左側畫圖工具欄 + 主圖疊層（canvas）。僅前端繪圖，不含任何交易功能。
 * 座標：點位以「K 線時間 + 價格」儲存；繪製時用 logicalToCoordinate / priceToCoordinate 換算，
 * 縮放、平移、resize、資料更新、價格軸改變都會即時重繪（rAF 偵測座標簽名變化）。 */
(function () {
  'use strict';
  var FIB_LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
  var FIB_COLORS = ['#787b86', '#f23645', '#ff9800', '#4caf50', '#089981', '#00bcd4', '#787b86'];
  var TOOLS = [
    { id: 'cursor', tip: '游標／選取（Esc）', svg: '<path d="M5 3l12 8-5.2 1.3L15 19l-2.6 1.2-3.2-6.6L5 17z" fill="currentColor"/>' },
    { id: 'trend', tip: '趨勢線', svg: '<path d="M4 18L19 6" stroke="currentColor" stroke-width="1.8" fill="none"/><circle cx="4" cy="18" r="2.4" fill="currentColor"/><circle cx="19" cy="6" r="2.4" fill="currentColor"/>' },
    { id: 'hline', tip: '水平線（支撐／壓力）', svg: '<path d="M2 12h20" stroke="currentColor" stroke-width="1.8"/><circle cx="12" cy="12" r="2.4" fill="currentColor"/>' },
    { id: 'fib', tip: '斐波那契回撤', svg: '<path d="M3 4h18M3 9h18M3 14h18M3 20h18" stroke="currentColor" stroke-width="1.5"/><path d="M6 20L18 4" stroke="currentColor" stroke-width="1.2" stroke-dasharray="2 2"/>' },
    { id: 'measure', tip: '漲跌幅量測', svg: '<rect x="4" y="5" width="16" height="14" fill="currentColor" fill-opacity=".18" stroke="currentColor" stroke-width="1.5"/><path d="M12 8v8M9.5 10.5L12 8l2.5 2.5M9.5 13.5L12 16l2.5-2.5" stroke="currentColor" stroke-width="1.4" fill="none"/>' },
    { sep: true },
    { id: 'undo', action: true, tip: '復原（移除最後一個圖形）', svg: '<path d="M9 7H5V3M5.5 7A8 8 0 1 1 4 14" stroke="currentColor" stroke-width="1.8" fill="none"/>' },
    { id: 'clear', action: true, tip: '清除全部圖形', svg: '<path d="M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13M10 11v6M14 11v6" stroke="currentColor" stroke-width="1.6" fill="none"/>' }
  ];

  function create(o) {
    var chart = o.chart, series = o.series, host = o.host, tbEl = o.toolbar, ctxFn = o.ctx;
    var canvas = document.createElement('canvas');
    canvas.id = 'draw-canvas';
    host.appendChild(canvas);
    var g = canvas.getContext('2d');
    var st = { mode: 'cursor', key: null, items: [], pending: null, hover: null, w: 0, h: 0, dpr: 1, sig: '', idxFor: null, idx: null };
    var btns = {};

    /* ---------- 工具列 ---------- */
    TOOLS.forEach(function (t) {
      if (t.sep) { var s = document.createElement('div'); s.className = 'dt-sep'; tbEl.appendChild(s); return; }
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'dt-btn'; b.dataset.tool = t.id; b.dataset.tip = t.tip; b.setAttribute('aria-label', t.tip);
      b.innerHTML = '<svg viewBox="0 0 24 24" width="22" height="22">' + t.svg + '</svg>';
      b.addEventListener('click', function () {
        if (t.id === 'undo') undo();
        else if (t.id === 'clear') clearAll();
        else setMode(t.id);
      });
      tbEl.appendChild(b); btns[t.id] = b;
    });

    function setMode(m) {
      if (st.mode !== m) st.pending = null;
      st.mode = m;
      Object.keys(btns).forEach(function (k) { if (!TOOLS.filter(function (t) { return t.id === k; })[0].action) btns[k].classList.toggle('active', k === m); });
      canvas.style.pointerEvents = m === 'cursor' ? 'none' : 'auto';
      canvas.style.cursor = m === 'cursor' ? 'default' : 'crosshair';
      redraw();
    }
    function cancel() { st.pending = null; setMode('cursor'); }
    function undo() {
      if (st.pending) { st.pending = null; redraw(); return; }
      if (st.items.length) { st.items.pop(); save(); redraw(); }
    }
    function clearAll() {
      if (!st.items.length && !st.pending) return;
      if (!window.confirm('確定清除此標的 / 週期上的全部畫圖？')) return;
      st.items = []; st.pending = null; save(); redraw();
    }

    /* ---------- 持久化 ---------- */
    function save() {
      if (!st.key) return;
      try {
        if (st.items.length) localStorage.setItem(st.key, JSON.stringify(st.items));
        else localStorage.removeItem(st.key);
      } catch (e) { /* ignore */ }
    }
    function setKey(sym, tf) {
      var key = 'drawings:' + sym + ':' + tf;
      if (key === st.key) return;
      st.key = key; st.pending = null; st.items = [];
      try { st.items = JSON.parse(localStorage.getItem(key) || '[]') || []; } catch (e) { st.items = []; }
      redraw();
    }

    /* ---------- 座標換算 ---------- */
    function bars() { return (ctxFn() || {}).bars || []; }
    function indexMap() {
      var b = bars();
      var sig = b.length + '|' + (b.length ? b[0].time + '|' + b[b.length - 1].time : '');
      if (st.idxFor !== sig) { st.idx = new Map(); b.forEach(function (x, i) { st.idx.set(x.time, i); }); st.idxFor = sig; }
      return st.idx;
    }
    function toPoint(x, y) {
      var b = bars(); if (!b.length) return null;
      var lg = chart.timeScale().coordinateToLogical(x);
      var price = series.coordinateToPrice(y);
      if (lg === null || lg === undefined || price === null || price === undefined) return null;
      var i = Math.max(0, Math.min(b.length - 1, Math.round(lg)));
      return { t: b[i].time, p: price };
    }
    function toXY(pt) {
      var i = indexMap().get(pt.t);
      if (i === undefined) return null;
      var x = chart.timeScale().logicalToCoordinate(i), y = series.priceToCoordinate(pt.p);
      if (x === null || y === null || x === undefined || y === undefined) return null;
      return { x: x, y: y, i: i };
    }

    /* ---------- 繪製 ---------- */
    function fmtP(v) {
      var c = ctxFn() || {}, p = c.prec === undefined ? 2 : c.prec;
      return Number(v).toLocaleString('en-US', { minimumFractionDigits: p, maximumFractionDigits: p });
    }
    function tag(x, y, text, fg, bg, align) {
      g.font = '12px -apple-system,"Segoe UI","Noto Sans TC","Microsoft JhengHei",sans-serif';
      var w = g.measureText(text).width + 10, h = 18;
      var x0 = align === 'right' ? x - w : (align === 'center' ? x - w / 2 : x);
      g.fillStyle = bg; g.beginPath(); g.roundRect ? g.roundRect(x0, y - h / 2, w, h, 3) : g.rect(x0, y - h / 2, w, h); g.fill();
      g.fillStyle = fg; g.textBaseline = 'middle'; g.textAlign = 'left'; g.fillText(text, x0 + 5, y + 0.5);
    }
    function dot(x, y, color) {
      g.fillStyle = '#131722'; g.beginPath(); g.arc(x, y, 5, 0, 6.2832); g.fill();
      g.strokeStyle = color; g.lineWidth = 2; g.beginPath(); g.arc(x, y, 4, 0, 6.2832); g.stroke();
    }
    function plotW() {
      var w = 0;
      try { w = chart.priceScale('right').width(); } catch (e) { w = 0; }
      return st.w - (w > 0 ? w : 76);  // 繪圖區 = 疊層寬度 − 右側價格軸寬度
    }

    function drawTrend(a, b, preview) {
      var col = '#2962ff';
      g.strokeStyle = col; g.lineWidth = 2; g.setLineDash(preview ? [6, 4] : []);
      g.beginPath(); g.moveTo(a.x, a.y); g.lineTo(b.x, b.y); g.stroke(); g.setLineDash([]);
      dot(a.x, a.y, col); dot(b.x, b.y, col);
    }
    function drawH(a, pt) {
      var col = '#f0b90b', pw = plotW();
      g.strokeStyle = col; g.lineWidth = 1.5; g.setLineDash([]);
      g.beginPath(); g.moveTo(0, a.y); g.lineTo(pw, a.y); g.stroke();
      dot(a.x, a.y, col);
      return function () { tag(pw + 2, a.y, fmtP(pt.p), '#131722', col, 'left'); };
    }
    function drawFib(a, b, p1, p2, preview) {
      var pw = plotW(), xmin = Math.min(a.x, b.x), levels = [];
      FIB_LEVELS.forEach(function (lv, k) {
        var price = p2.p + (p1.p - p2.p) * lv;
        var y = series.priceToCoordinate(price);
        if (y === null || y === undefined) return;
        levels.push({ lv: lv, y: y, price: price, col: FIB_COLORS[k] });
      });
      for (var k = 0; k < levels.length - 1; k++) {
        g.fillStyle = levels[k + 1].col + '1c';
        g.fillRect(xmin, Math.min(levels[k].y, levels[k + 1].y), Math.max(pw - xmin, 0), Math.abs(levels[k + 1].y - levels[k].y));
      }
      levels.forEach(function (L) {
        g.strokeStyle = L.col; g.lineWidth = 1; g.setLineDash(preview ? [4, 3] : []);
        g.beginPath(); g.moveTo(xmin, L.y); g.lineTo(pw, L.y); g.stroke(); g.setLineDash([]);
        g.font = '12px -apple-system,"Segoe UI","Noto Sans TC",sans-serif'; g.textBaseline = 'bottom'; g.textAlign = 'left';
        g.fillStyle = L.col === '#787b86' ? '#b2b5be' : L.col;
        g.fillText((L.lv * 100).toFixed(1).replace(/\.0$/, '') + '% (' + fmtP(L.price) + ')', xmin + 6, L.y - 2);
      });
      g.strokeStyle = '#787b86'; g.lineWidth = 1; g.setLineDash([4, 4]);
      g.beginPath(); g.moveTo(a.x, a.y); g.lineTo(b.x, b.y); g.stroke(); g.setLineDash([]);
      dot(a.x, a.y, '#b2b5be'); dot(b.x, b.y, '#b2b5be');
    }
    function spanText(p1, p2, a, b) {
      var n = Math.abs(b.i - a.i), s;
      if (typeof p1.t === 'number') { var h = Math.abs(p2.t - p1.t) / 3600; s = '約 ' + (h >= 24 ? (h / 24).toFixed(1) + ' 天' : h.toFixed(1) + ' 小時'); }
      else { var d = Math.round(Math.abs(Date.parse(p2.t) - Date.parse(p1.t)) / 86400000); s = d + ' 天'; }
      return n + ' 根 K 線・' + s;
    }
    function drawMeasure(a, b, p1, p2) {
      var cl = (ctxFn() || {}).colors || { up: '#26a69a', down: '#ef5350' };
      var diff = p2.p - p1.p, pct = p1.p ? diff / p1.p * 100 : 0, col = diff >= 0 ? cl.up : cl.down;
      g.fillStyle = col + '2e'; g.strokeStyle = col; g.lineWidth = 1;
      var x = Math.min(a.x, b.x), y = Math.min(a.y, b.y), w = Math.abs(b.x - a.x), h = Math.abs(b.y - a.y);
      g.fillRect(x, y, w, h); g.strokeRect(x, y, w, h);
      g.beginPath(); g.moveTo(b.x, a.y); g.lineTo(b.x, b.y); g.stroke();
      var s = diff >= 0 ? '+' : '';
      var lines = ['價差 ' + s + fmtP(diff) + '（' + s + pct.toFixed(2) + '%）', spanText(p1, p2, a, b)];
      var cx = x + w / 2, ty = diff >= 0 ? y - 26 : y + h + 26;
      if (ty < 24) ty = y + h + 26; if (ty > st.h - 24) ty = y - 26;
      tag(cx, ty, lines[0], '#ffffff', col, 'center'); tag(cx, ty + 20, lines[1], '#ffffff', col + 'cc', 'center');
      dot(a.x, a.y, col); dot(b.x, b.y, col);
    }

    function drawItem(it, preview) {
      var pts = it.points, a = toXY(pts[0]); if (!a) return null;
      if (it.type === 'hline') return drawH(a, pts[0]);
      var b = toXY(pts[1]); if (!b) return null;
      if (it.type === 'trend') drawTrend(a, b, preview);
      else if (it.type === 'fib') drawFib(a, b, pts[0], pts[1], preview);
      else if (it.type === 'measure') drawMeasure(a, b, pts[0], pts[1]);
      return null;
    }

    function redraw() {
      var w = canvas.clientWidth, h = canvas.clientHeight, dpr = window.devicePixelRatio || 1;
      if (w === 0 || h === 0) return;
      if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
      st.w = w; st.h = h; st.dpr = dpr;
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);
      var pw = plotW(), after = [];
      g.save(); g.beginPath(); g.rect(0, 0, pw, h); g.clip();
      st.items.forEach(function (it) { var f = drawItem(it, false); if (f) after.push(f); });
      var pd = st.pending;
      if (pd) {
        var pts = pd.points.slice();
        if (pd.cursor && pd.type !== 'hline') pts.push(pd.cursor);
        if (pd.type === 'hline' && pd.cursor) pts = [pd.cursor];
        if ((pd.type === 'hline' && pts.length === 1) || pts.length === 2) { var f2 = drawItem({ type: pd.type, points: pts }, true); if (f2) after.push(f2); }
        else if (pts.length === 1) { var a0 = toXY(pts[0]); if (a0) dot(a0.x, a0.y, '#b2b5be'); }
      }
      g.restore();
      after.forEach(function (f) { f(); });
      st.sig = signature();
    }
    function signature() {
      try {
        var ts = chart.timeScale();
        return [canvas.clientWidth, canvas.clientHeight, ts.logicalToCoordinate(0), ts.logicalToCoordinate(100), series.priceToCoordinate(100), series.priceToCoordinate(1000), plotW(), bars().length].join('|');
      } catch (e) { return ''; }
    }
    // 價格軸 / 時間軸任何變動（縮放、平移、autoscale、resize）→ 簽名改變 → 重繪
    (function loop() {
      if ((st.items.length || st.pending) && signature() !== st.sig) redraw();
      window.requestAnimationFrame(loop);
    })();
    chart.timeScale().subscribeVisibleLogicalRangeChange(function () { redraw(); });
    if (window.ResizeObserver) new ResizeObserver(function () { redraw(); }).observe(host);

    /* ---------- 滑鼠 ---------- */
    function pos(ev) { var r = canvas.getBoundingClientRect(); return { x: ev.clientX - r.left, y: ev.clientY - r.top }; }
    canvas.addEventListener('mousemove', function (ev) {
      if (!st.pending) return;
      var p = pos(ev); st.pending.cursor = toPoint(p.x, p.y); redraw();
    });
    canvas.addEventListener('mouseleave', function () { if (st.pending) { st.pending.cursor = null; redraw(); } });
    canvas.addEventListener('click', function (ev) {
      if (st.mode === 'cursor') return;
      var p = pos(ev), pt = toPoint(p.x, p.y); if (!pt) return;
      if (st.mode === 'hline') { finish({ type: 'hline', points: [pt] }); return; }
      if (!st.pending) { st.pending = { type: st.mode, points: [pt], cursor: null }; redraw(); return; }
      finish({ type: st.mode, points: [st.pending.points[0], pt] });
    });
    function finish(it) {
      it.id = Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
      st.items.push(it); st.pending = null; save(); setMode('cursor');
    }
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape' && (st.pending || st.mode !== 'cursor')) cancel();
    });

    setMode('cursor');
    return {
      setKey: setKey, redraw: redraw, setMode: setMode, undo: undo, clear: clearAll, cancel: cancel,
      state: function () { return { mode: st.mode, key: st.key, count: st.items.length, pending: !!st.pending, items: JSON.parse(JSON.stringify(st.items)) }; },
      canvas: canvas
    };
  }
  window.MWDraw = { create: create };
})();
