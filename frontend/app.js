/* 三市場看盤 前端：TradingView lightweight-charts v4.2.0（僅看盤 / 指標 / 警示 / 回測，無下單功能） */
(function () {
  'use strict';
  var LW = window.LightweightCharts;
  var $ = function (s, r) { return (r || document).querySelector(s); };
  var $$ = function (s, r) { return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  var UP = '#26a69a', DOWN = '#ef5350';
  var LINE_COLORS = { ma5: '#f0b90b', ma20: '#2962ff', ma60: '#e040fb', bb: '#00bcd4' };
  var MARKET_LABEL = { TW: '台股', US: '美股', CRYPTO: '加密貨幣' };

  var state = {
    cfg: null, watch: null, quotes: {}, market: 'TW', symbol: null, tf: '1D', data: null,
    ind: { ma5: true, ma20: true, ma60: true, bb: false },
    schemeManual: false, schemeValue: 'us', btFeesDirty: false, strats: null, lb: null, lbMode: 'oos', lbSort: { key: 'sharpe_ratio', dir: -1 }, btBusy: false, lbBusy: false, loadSeq: 0, auto: 30, tickBusy: false, lastUpdate: null
  };
  try { var sa = localStorage.getItem('mw_auto'); if (sa !== null) state.auto = parseInt(sa, 10) || 0; else state.auto = null; } catch (e) { state.auto = null; }
  var DRAW = null;

  /* ---------- 小工具 ---------- */
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function api(path, opts) {
    return fetch(path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var d = j && j.detail;
          if (Array.isArray(d)) d = d.map(function (x) { return x.msg; }).join('；');
          throw new Error(d || ('HTTP ' + r.status));
        }
        return j;
      });
    });
  }
  function effScheme(market) { return state.schemeManual ? state.schemeValue : (market === 'TW' ? 'tw' : 'us'); }
  function colorsFor(market) { return effScheme(market) === 'tw' ? { up: DOWN, down: UP } : { up: UP, down: DOWN }; }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function tkey(t) { return (t && typeof t === 'object') ? (t.year + '-' + pad(t.month) + '-' + pad(t.day)) : t; }
  function tlabel(t) {
    if (typeof t === 'number') {
      var d = new Date(t * 1000);
      return d.getUTCFullYear() + '-' + pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate()) + ' ' + pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes());
    }
    return t;
  }
  function precOf(p) { return p < 1 ? 4 : (p < 10 ? 3 : 2); }
  function fmt(v, p) { return (v === null || v === undefined || isNaN(v)) ? '--' : Number(v).toLocaleString('en-US', { minimumFractionDigits: p, maximumFractionDigits: p }); }
  function fmtVol(v) {
    if (v === null || v === undefined) return '--';
    var a = Math.abs(v);
    if (a >= 1e9) return (v / 1e9).toFixed(2) + 'B';
    if (a >= 1e6) return (v / 1e6).toFixed(2) + 'M';
    if (a >= 1e3) return (v / 1e3).toFixed(2) + 'K';
    return String(Math.round(v));
  }
  function fmtPct(v, nd) { if (v === null || v === undefined) return '--'; return (v > 0 ? '+' : '') + v.toFixed(nd === undefined ? 2 : nd) + '%'; }
  function hex(c, a) { return c + a; }

  /* ---------- 圖表建立 ---------- */
  function baseOpts(showTime) {
    return {
      layout: { background: { type: 'solid', color: '#131722' }, textColor: '#b2b5be', fontSize: 11 },
      grid: { vertLines: { color: '#1b2030' }, horzLines: { color: '#1b2030' } },
      rightPriceScale: { borderColor: '#2a2e39', minimumWidth: 76, scaleMargins: { top: 0.08, bottom: 0.08 } },
      timeScale: { borderColor: '#2a2e39', visible: showTime, rightOffset: 6, timeVisible: false, secondsVisible: false },
      crosshair: {
        mode: LW.CrosshairMode.Normal,
        vertLine: { color: '#758696', labelBackgroundColor: '#2a2e39' },
        horzLine: { color: '#758696', labelBackgroundColor: '#2a2e39' }
      }
    };
  }
  function mkChart(id, showTime) {
    var box = document.getElementById(id);
    var c = LW.createChart(box, Object.assign({ width: box.clientWidth || 600, height: box.clientHeight || 200 }, baseOpts(showTime)));
    var ro = new ResizeObserver(function () {
      if (box.clientWidth > 0 && box.clientHeight > 0) c.resize(box.clientWidth, box.clientHeight);
    });
    ro.observe(box);
    return c;
  }
  var lineOpts = function (color, extra) {
    return Object.assign({ color: color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }, extra || {});
  };

  var C = {}, S = {}, lookup = {}, barMap = new Map(), idxMap = new Map();
  function initCharts() {
    C.main = mkChart('chart-main', false);
    C.vol = mkChart('chart-vol', false);
    C.rsi = mkChart('chart-rsi', false);
    C.macd = mkChart('chart-macd', true);

    S.candle = C.main.addCandlestickSeries({ priceLineVisible: true, lastValueVisible: true });
    S.ma5 = C.main.addLineSeries(lineOpts(LINE_COLORS.ma5));
    S.ma20 = C.main.addLineSeries(lineOpts(LINE_COLORS.ma20));
    S.ma60 = C.main.addLineSeries(lineOpts(LINE_COLORS.ma60));
    S.bb_upper = C.main.addLineSeries(lineOpts(LINE_COLORS.bb, { visible: false }));
    S.bb_mid = C.main.addLineSeries(lineOpts(LINE_COLORS.bb, { visible: false, lineStyle: LW.LineStyle.Dotted }));
    S.bb_lower = C.main.addLineSeries(lineOpts(LINE_COLORS.bb, { visible: false }));
    S.ref = C.main.addLineSeries(lineOpts('#ffb74d', { lineStyle: LW.LineStyle.Dashed, lineWidth: 1, lastValueVisible: true, visible: false }));

    S.vol = C.vol.addHistogramSeries({ priceFormat: { type: 'volume' }, priceLineVisible: false, lastValueVisible: false });
    S.vol_ma = C.vol.addLineSeries(lineOpts('#f0b90b', { lineWidth: 1 }));

    S.rsi = C.rsi.addLineSeries(lineOpts('#b388ff', { lineWidth: 1, lastValueVisible: true,
      autoscaleInfoProvider: function () { return { priceRange: { minValue: 0, maxValue: 100 } }; } }));
    S.rsi.createPriceLine({ price: 70, color: '#787b86', lineWidth: 1, lineStyle: LW.LineStyle.Dashed, axisLabelVisible: true, title: '' });
    S.rsi.createPriceLine({ price: 30, color: '#787b86', lineWidth: 1, lineStyle: LW.LineStyle.Dashed, axisLabelVisible: true, title: '' });

    S.hist = C.macd.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
    S.dif = C.macd.addLineSeries(lineOpts('#f0b90b'));
    S.dea = C.macd.addLineSeries(lineOpts('#2962ff'));

    var all = [C.main, C.vol, C.rsi, C.macd], syncing = false;
    all.forEach(function (c) {
      c.timeScale().subscribeVisibleLogicalRangeChange(function (r) {
        if (syncing || !r) return;
        syncing = true;
        all.forEach(function (o) { if (o !== c) o.timeScale().setVisibleLogicalRange(r); });
        syncing = false;
      });
    });
    var pairs = [['main', S.candle], ['vol', S.vol], ['rsi', S.rsi], ['macd', S.hist]];
    var crossing = false;
    pairs.forEach(function (p) {
      C[p[0]].subscribeCrosshairMove(function (param) {
        if (crossing) return;
        crossing = true;
        try {
          pairs.forEach(function (q) {
            if (q[0] === p[0]) return;
            var v = param.time ? lookup[q[0]] && lookup[q[0]].get(tkey(param.time)) : undefined;
            if (v === undefined) C[q[0]].clearCrosshairPosition();
            else C[q[0]].setCrosshairPosition(v, param.time, q[1]);
          });
        } catch (e) { /* 舊版不支援時略過 */ }
        crossing = false;
        if (p[0] === 'main') updateLegend(param);
      });
    });
    // 副圖滑過時也更新圖例
    ['vol', 'rsi', 'macd'].forEach(function (k) { C[k].subscribeCrosshairMove(function (param) { updateLegend(param); }); });
  }

  /* ---------- 圖例 ---------- */
  function span(color, label, val) {
    var s = el('span'); var b = el('b', null, label); s.appendChild(b);
    var v = el('span', null, val); if (color) v.style.color = color; s.appendChild(v); return s;
  }
  function updateLegend(param) {
    var d = state.data; if (!d || !d.bars.length) return;
    var key = param && param.time ? tkey(param.time) : d.bars[d.bars.length - 1].time;
    var b = barMap.get(key); if (!b) { key = d.bars[d.bars.length - 1].time; b = barMap.get(key); }
    var i = idxMap.get(key), prev = i > 0 ? d.bars[i - 1].close : null;
    var cl = colorsFor(d.market), p = state.prec;
    var chg = prev ? (b.close - prev) : null, pct = prev ? (b.close / prev - 1) * 100 : null;
    var col = chg === null ? '#d1d4dc' : (chg >= 0 ? cl.up : cl.down);
    var lg = $('#legend'); lg.textContent = '';
    var l1 = el('div', 'l1');
    l1.appendChild(span('#d1d4dc', '', tlabel(key)));
    l1.appendChild(span(col, 'O', fmt(b.open, p))); l1.appendChild(span(col, 'H', fmt(b.high, p)));
    l1.appendChild(span(col, 'L', fmt(b.low, p))); l1.appendChild(span(col, 'C', fmt(b.close, p)));
    l1.appendChild(span(col, '漲跌', chg === null ? '--' : ((chg >= 0 ? '+' : '') + fmt(chg, p) + ' (' + fmtPct(pct) + ')')));
    l1.appendChild(span('#b2b5be', '量', fmtVol(b.volume)));
    lg.appendChild(l1);
    var l2 = el('div', 'l2');
    [['ma5', 'MA5'], ['ma20', 'MA20'], ['ma60', 'MA60']].forEach(function (m) {
      if (state.ind[m[0]]) l2.appendChild(span(LINE_COLORS[m[0]], m[1] + ' ', fmt(valAt(m[0], key), p)));
    });
    if (state.ind.bb) {
      l2.appendChild(span(LINE_COLORS.bb, 'BB上 ', fmt(valAt('bb_upper', key), p)));
      l2.appendChild(span(LINE_COLORS.bb, '中 ', fmt(valAt('bb_mid', key), p)));
      l2.appendChild(span(LINE_COLORS.bb, '下 ', fmt(valAt('bb_lower', key), p)));
    }
    if (d.ref_avg_cost) l2.appendChild(span('#ffb74d', '參考均價 ', fmt(d.ref_avg_cost, p)));
    lg.appendChild(l2);
    $('#vol-title').textContent = '成交量 ' + fmtVol(b.volume) + '　Vol MA20 ' + fmtVol(valAt('vol_ma', key));
  }
  var indMaps = {};
  function valAt(name, key) { var m = indMaps[name]; return m && m.has(key) ? m.get(key) : null; }

  /* ---------- 繪圖 ---------- */
  function seriesFromMap(times, map) {
    return times.map(function (t) { return map.has(t) ? { time: t, value: map.get(t) } : { time: t }; });
  }
  function renderChart(d, opts) {
    opts = opts || {};
    var saved = null, oldBars = null;
    if (opts.preserve && state.data) { saved = C.main.timeScale().getVisibleLogicalRange(); oldBars = state.data.bars; }
    state.data = d;
    var cl = colorsFor(d.market), p = precOf(d.last.close);
    state.prec = p;
    var times = d.bars.map(function (b) { return b.time; });
    barMap = new Map(); idxMap = new Map();
    d.bars.forEach(function (b, i) { barMap.set(b.time, b); idxMap.set(b.time, i); });
    indMaps = {};
    Object.keys(d.indicators).forEach(function (k) {
      var m = new Map(); d.indicators[k].forEach(function (x) { m.set(x.time, x.value); }); indMaps[k] = m;
    });

    var pf = { type: 'price', precision: p, minMove: 1 / Math.pow(10, p) };
    ['candle', 'ma5', 'ma20', 'ma60', 'bb_upper', 'bb_mid', 'bb_lower', 'ref'].forEach(function (k) { S[k].applyOptions({ priceFormat: pf }); });
    S.candle.applyOptions({ upColor: cl.up, downColor: cl.down, borderUpColor: cl.up, borderDownColor: cl.down, wickUpColor: cl.up, wickDownColor: cl.down });
    S.candle.setData(d.bars.map(function (b) { return { time: b.time, open: b.open, high: b.high, low: b.low, close: b.close }; }));
    ['ma5', 'ma20', 'ma60'].forEach(function (k) { S[k].setData(seriesFromMap(times, indMaps[k] || new Map())); });
    ['bb_upper', 'bb_mid', 'bb_lower'].forEach(function (k) { S[k].setData(seriesFromMap(times, indMaps[k] || new Map())); });
    applyIndVisibility();

    if (d.ref_avg_cost) {
      S.ref.setData(times.map(function (t) { return { time: t, value: d.ref_avg_cost }; }));
      S.ref.applyOptions({ visible: true, title: '參考均價 ' + d.ref_avg_cost });
    } else {
      S.ref.setData([]); S.ref.applyOptions({ visible: false });
    }

    S.vol.setData(d.bars.map(function (b) { return { time: b.time, value: b.volume, color: hex(b.close >= b.open ? cl.up : cl.down, '99') }; }));
    S.vol_ma.setData(seriesFromMap(times, indMaps.vol_ma || new Map()));
    S.rsi.setData(seriesFromMap(times, indMaps.rsi || new Map()));
    S.hist.setData(times.map(function (t) {
      var v = indMaps.macd_hist && indMaps.macd_hist.get(t);
      return v === undefined ? { time: t } : { time: t, value: v, color: hex(v >= 0 ? cl.up : cl.down, 'cc') };
    }));
    S.dif.setData(seriesFromMap(times, indMaps.macd_dif || new Map()));
    S.dea.setData(seriesFromMap(times, indMaps.macd_dea || new Map()));

    lookup = {
      main: new Map(d.bars.map(function (b) { return [b.time, b.close]; })),
      vol: new Map(d.bars.map(function (b) { return [b.time, b.volume]; })),
      rsi: indMaps.rsi || new Map(), macd: indMaps.macd_hist || new Map()
    };
    C.macd.timeScale().applyOptions({ timeVisible: d.timeframe === '1H' });
    var n = times.length, show = { '1H': 240, '1D': 150, '1W': 120, '1M': 60 }[d.timeframe] || n;
    if (saved && oldBars) {
      // 自動更新 / 色彩切換：還原使用者的縮放與捲動位置，不重設視窗
      var oldN = oldBars.length, width = saved.to - saved.from, from, to;
      if (saved.to >= oldN - 1) { to = (n - 1) + (saved.to - (oldN - 1)); from = to - width; }  // 停在最右側 → 跟著新 K 線
      else {
        var fi = idxMap.get(oldBars[Math.max(0, Math.min(oldN - 1, Math.round(saved.from)))].time);
        if (fi === undefined) { from = saved.from; to = saved.to; } else { from = fi + (saved.from - Math.round(saved.from)); to = from + width; }
      }
      C.main.timeScale().setVisibleLogicalRange({ from: from, to: to });
    } else {
      C.main.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - show), to: n + 5 });
    }
    updateLegend(null);
    if (DRAW) DRAW.redraw();
  }
  function applyIndVisibility() {
    ['ma5', 'ma20', 'ma60'].forEach(function (k) { S[k].applyOptions({ visible: !!state.ind[k] }); });
    ['bb_upper', 'bb_mid', 'bb_lower'].forEach(function (k) { S[k].applyOptions({ visible: !!state.ind.bb }); });
  }

  function renderHeader(d) {
    var cl = colorsFor(d.market), p = state.prec;
    $('#sym-code').textContent = d.symbol;
    $('#sym-name').textContent = d.name + (d.tw_info ? '｜' + d.tw_info.market_type + (d.tw_info.industry ? '・' + d.tw_info.industry : '') : '') + '｜' + (MARKET_LABEL[d.market] || d.market) + ' ' + d.currency;
    $('#sym-price').textContent = fmt(d.last.close, p);
    var chg = d.last.change, pct = d.last.change_pct, col = chg === null ? '#d1d4dc' : (chg >= 0 ? cl.up : cl.down);
    $('#sym-price').style.color = col;
    var sc = $('#sym-change'); sc.style.color = col;
    sc.textContent = chg === null ? '' : ((chg >= 0 ? '+' : '') + fmt(chg, p) + '  ' + fmtPct(pct));
    var q = d.quality, b = $('#quality-badge');
    var ok = q.anomalies.length === 0;
    b.className = 'badge ' + (ok ? 'ok' : 'warn');
    b.textContent = (ok ? '✓ ' : '⚠ ') + '資料品質：' + q.total_bars + ' 根・移除 ' + q.dropped_rows + '・補值 ' + q.filled_rows + '・' + (q.cached ? '快取' : '即時') + '・' + q.fetched_at.slice(11, 16) + ' 台北';
    b.title = '更新時間（台北）：' + q.fetched_at + '\n' + (ok ? '無異常' : q.anomalies.join('\n'));
    var chips = $('#alert-chips'); chips.textContent = '';
    if (!d.alerts.length) {
      chips.appendChild(el('span', 'muted', '最新已收盤 K 線（' + tlabel(d.alert_scan_time) + '）無異常訊號'));
    } else {
      d.alerts.forEach(function (a) { var c = el('span', 'chip ' + a.level, a.text); c.title = '掃描 K 線：' + tlabel(a.time); chips.appendChild(c); });
      chips.appendChild(el('span', 'muted', '（K 線 ' + tlabel(d.alert_scan_time) + '）'));
    }
    var sb = $('#scheme-btn'); sb.textContent = effScheme(d.market) === 'tw' ? '紅漲綠跌' : '綠漲紅跌';
    renderLiveInfo(d);
  }
  function taipeiClock() {
    return new Intl.DateTimeFormat('zh-TW', { timeZone: 'Asia/Taipei', hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(new Date());
  }
  function renderLiveInfo(d) {
    var lv = d.live, tag = $('#live-tag');
    var src = lv && lv.ok ? lv.source : 'yfinance';
    var label = lv && lv.ok ? lv.source_label : 'yfinance';
    tag.className = 'live-tag ' + src;
    tag.textContent = '來源：' + label + (lv && lv.ok && lv.merged ? '・已合併至最新 K' : '');
    var tip = [];
    if (lv && lv.attempts) lv.attempts.forEach(function (a) { tip.push((a.ok ? '✓ ' : '✗ ') + a.source + (a.reason ? '：' + a.reason : '')); });
    if (lv && lv.error) tip.push('即時報價失敗：' + lv.error);
    if (lv && lv.merge_note) tip.push(lv.merge_note);
    tag.title = tip.join('\n') || ('K 線資料：yfinance（' + d.quality.fetched_at + '）');
    var at = lv && lv.updated_at ? lv.updated_at : d.quality.fetched_at;
    state.lastUpdate = at;
    $('#last-update').textContent = '最後更新：' + at.slice(11, 19) + ' 台北';
    $('#last-update').title = at;
  }
  function updateAutoStatus() {
    var el2 = $('#auto-status');
    if (!state.auto) { el2.className = 'auto-status'; el2.textContent = '○ 已關閉'; return; }
    if (document.hidden) { el2.className = 'auto-status pause'; el2.textContent = '⏸ 背景暫停'; return; }
    el2.className = 'auto-status on'; el2.textContent = '● 每 ' + state.auto + ' 秒更新';
  }
  var autoTimer = null;
  function applyAuto() {
    if (autoTimer) { clearInterval(autoTimer); autoTimer = null; }
    $('#auto-select').value = String(state.auto || 0);
    if (state.auto > 0) autoTimer = setInterval(function () { if (!document.hidden) liveTick(); }, state.auto * 1000);
    updateAutoStatus();
  }
  // 自動更新：只重抓目前標的（含即時價）與目前市場清單報價；用 setData + 還原 range，不重設圖表視窗
  function liveTick() {
    if (!state.symbol || state.tickBusy) return Promise.resolve();
    state.tickBusy = true;
    var sym = state.symbol, tf = state.tf, seq = state.loadSeq;
    var p = api('/api/ohlcv?symbol=' + encodeURIComponent(sym) + '&tf=' + tf + '&live=true').then(function (d) {
      if (seq !== state.loadSeq || sym !== state.symbol || tf !== state.tf) return;
      renderChart(d, { preserve: true }); renderHeader(d);
    }).catch(function (e) {
      $('#last-update').textContent = '更新失敗：' + e.message;
    }).then(function () { state.tickBusy = false; });
    loadQuotes(state.market);
    return p;
  }

  /* ---------- 載入標的 ---------- */
  function setMsg(t, ok) { var m = $('#search-msg'); m.textContent = t || ''; m.className = 'search-msg' + (ok ? ' ok' : ''); }
  function loadChart(raw, opts) {
    opts = opts || {};
    var seq = ++state.loadSeq;
    var b = $('#quality-badge'); b.className = 'badge'; b.textContent = '載入中…';
    var url = '/api/ohlcv?symbol=' + encodeURIComponent(raw) + '&tf=' + state.tf + '&live=true' + (opts.refresh ? '&refresh=true' : '');
    return api(url).then(function (d) {
      if (seq !== state.loadSeq) return;
      var marketChanged = state.market !== d.market;
      state.symbol = d.symbol; state.market = d.market;
      if (!$('#search-msg').classList.contains('ok')) setMsg('');
      if (DRAW) DRAW.setKey(d.symbol, state.tf);
      renderChart(d); renderHeader(d);
      renderTabs(); renderList();
      if (marketChanged) loadQuotes(d.market);
      syncBacktestForm(d);
      return d;
    }).catch(function (e) {
      if (seq !== state.loadSeq) return;
      setMsg(e.message);  // 失敗時保留原本圖表與標的，只提示錯誤
      if (state.data) renderHeader(state.data);
      else { b.className = 'badge err'; b.textContent = '✕ 載入失敗'; b.title = e.message; $('#alert-chips').textContent = e.message; }
    });
  }

  /* ---------- 自選清單（後端持久化：新增 / 刪除 / 改均價 / 重設） ---------- */
  function marketItems(m) {
    var mk = state.watch.markets.filter(function (x) { return x.id === m; })[0];
    return mk ? mk.items.map(function (it) { return { symbol: it.symbol, name: it.name, ref: it.ref_avg_cost }; }) : [];
  }
  function renderTabs() {
    var box = $('#market-tabs'); box.textContent = '';
    ['US', 'TW', 'CRYPTO'].forEach(function (m) {
      var b = el('button', m === state.market ? 'active' : '', MARKET_LABEL[m] + ' ' + marketItems(m).length);
      b.addEventListener('click', function () { state.market = m; renderTabs(); renderList(); loadQuotes(m); });
      box.appendChild(b);
    });
  }
  function renderList() {
    var box = $('#watch-list'); box.textContent = '';
    var items = marketItems(state.market);
    if (!items.length) box.appendChild(el('div', 'search-msg muted', '此市場目前沒有自選股，請在上方輸入代號後按「＋ 加入自選」。'));
    items.forEach(function (it) {
      var q = state.quotes[it.symbol];
      var row = el('div', 'w-row' + (it.symbol === state.symbol ? ' sel' : ''));
      row.dataset.symbol = it.symbol;
      var left = el('div');
      var s = el('div', 'w-sym'); s.appendChild(el('span', null, it.symbol));
      if (q && q.alerts && q.alerts.length) {
        var bd = el('span', 'w-badges');
        q.alerts.slice(0, 3).forEach(function (a) { var x = el('span', 'w-badge ' + a.level, a.label); x.title = a.text; bd.appendChild(x); });
        s.appendChild(bd);
      }
      var act = el('span', 'w-actions');
      var ed = el('span', 'w-act edit', '✎'); ed.title = '設定 / 修改參考均價';
      ed.addEventListener('click', function (ev) { ev.stopPropagation(); editCost(it); });
      var del = el('span', 'w-act del', '×'); del.title = '從自選刪除（再按一次確認）';
      del.addEventListener('click', function (ev) {
        ev.stopPropagation();
        if (del.classList.contains('confirm')) { removeWatch(it.symbol); return; }
        del.classList.add('confirm'); del.textContent = '確定刪除？';
        setTimeout(function () { if (del.isConnected) { del.classList.remove('confirm'); del.textContent = '×'; } }, 3000);
      });
      act.appendChild(ed); act.appendChild(del); s.appendChild(act);
      left.appendChild(s);
      left.appendChild(el('div', 'w-name', (q && q.name) || it.name || ''));
      if (it.ref) left.appendChild(el('div', 'w-cost', '參考均價 ' + it.ref));
      var right = el('div');
      var cl = colorsFor(it.symbol.match(/\.TWO?$/) ? 'TW' : state.market);
      if (q && q.error) { right.appendChild(el('div', 'w-px muted', '無資料')); right.lastChild.title = q.error; }
      else if (q) {
        var pr = el('div', 'w-px', fmt(q.price, precOf(q.price)));
        pr.title = '來源：' + (q.source_label || 'yfinance') + (q.updated_at ? '・' + q.updated_at.slice(11, 19) + ' 台北' : '') + (q.fallback_reason ? '\n' + q.fallback_reason : '');
        var ch = el('div', 'w-chg', fmtPct(q.change_pct));
        ch.style.color = q.change_pct === null ? '#787b86' : (q.change_pct >= 0 ? cl.up : cl.down);
        right.appendChild(pr); right.appendChild(ch);
      } else { right.appendChild(el('div', 'w-px sk', '載入中…')); }
      row.appendChild(left); row.appendChild(right);
      row.addEventListener('click', function () { loadChart(it.symbol); });
      box.appendChild(row);
    });
  }
  function loadQuotes(m, refresh) {
    var syms = marketItems(m).map(function (i) { return i.symbol; });
    if (!syms.length) return Promise.resolve();
    return api('/api/quotes?live=true&symbols=' + encodeURIComponent(syms.join(',')) + (refresh ? '&refresh=true' : '')).then(function (r) {
      r.quotes.forEach(function (q, i) { state.quotes[syms[i]] = q; });
      renderList();
    }).catch(function () { /* 靜默：清單維持舊值 */ });
  }
  function loadAllQuotes() {
    var order = [state.market].concat(['TW', 'US', 'CRYPTO'].filter(function (x) { return x !== state.market; }));
    return order.reduce(function (p, m) { return p.then(function () { return loadQuotes(m); }); }, Promise.resolve());
  }
  function applyWatch(res, focusSymbol) {
    state.watch = res.watchlist;
    renderTabs(); renderList();
    if (focusSymbol && res.item) {
      state.market = res.item.market; renderTabs(); renderList();
      loadQuotes(res.item.market);
    }
  }
  function addWatch() {
    var sym = $('#search-input').value.trim(), cost = $('#add-cost').value.trim();
    if (!sym) { setMsg('請先輸入要加入的代號'); return; }
    var body = { symbol: sym, market: state.market };
    if (cost !== '') {
      var f = parseFloat(cost);
      if (!(f > 0)) { setMsg('參考均價必須是大於 0 的數字'); return; }
      body.ref_avg_cost = f;
    }
    var btn = $('#btn-add'); btn.disabled = true;
    setMsg('查詢並加入中…', true);
    api('/api/watchlist/items', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      .then(function (res) {
        applyWatch(res, true);
        setMsg(res.message, res.status !== 'exists');
        $('#search-input').value = ''; $('#add-cost').value = '';
        if (res.status !== 'exists' || res.item.symbol !== state.symbol) return loadChart(res.item.symbol);
      })
      .catch(function (e) { setMsg(e.message); })
      .then(function () { btn.disabled = false; });
  }
  function removeWatch(symbol) {
    api('/api/watchlist/items/' + encodeURIComponent(symbol), { method: 'DELETE' })
      .then(function (res) { delete state.quotes[symbol]; applyWatch(res, false); setMsg(res.message, true); })
      .catch(function (e) { setMsg(e.message); });
  }
  function editCost(it) {
    var v = window.prompt('設定 ' + it.symbol + ' 的參考均價（留空 = 清除）：', it.ref || '');
    if (v === null) return;
    v = v.trim();
    var body = v === '' ? { ref_avg_cost: null } : { ref_avg_cost: parseFloat(v) };
    if (v !== '' && !(body.ref_avg_cost > 0)) { setMsg('參考均價必須是大於 0 的數字'); return; }
    api('/api/watchlist/items/' + encodeURIComponent(it.symbol), { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      .then(function (res) {
        applyWatch(res, false); setMsg(res.message, true);
        if (it.symbol === state.symbol) loadChart(it.symbol);  // 主圖參考均價虛線同步
      })
      .catch(function (e) { setMsg(e.message); });
  }
  function resetWatch() {
    if (!window.confirm('確定要重設為預設自選清單嗎？\n你新增 / 刪除 / 修改的自選股與參考均價都會被還原。')) return;
    api('/api/watchlist/reset', { method: 'POST' }).then(function (res) {
      state.quotes = {};
      applyWatch(res, false); setMsg(res.message, true);
      loadAllQuotes();
      if (state.data) loadChart(state.symbol);
    }).catch(function (e) { setMsg(e.message); });
  }

  /* ---------- 回測 ---------- */
  var BT = {};
  var GROUP_BADGE_LABEL = { A: '勝率', B: 'CAGR', C: 'MDD 最小', D: 'Sharpe', F: 'Sharpe' };
  function mkBtCharts() {
    if (BT.equity) return;
    BT.equity = mkChart('bt-equity', true);
    BT.eq = BT.equity.addLineSeries({ color: '#2962ff', lineWidth: 2, priceLineVisible: false, title: '策略' });
    BT.bh = BT.equity.addLineSeries({ color: '#f0b90b', lineWidth: 2, priceLineVisible: false, title: 'B&H' });
    BT.price = mkChart('bt-price', true);
    BT.candle = BT.price.addCandlestickSeries({ priceLineVisible: false });
    var sync = false;
    [BT.equity, BT.price].forEach(function (c) {
      c.timeScale().subscribeVisibleLogicalRangeChange(function (r) {
        if (sync || !r) return; sync = true;
        [BT.equity, BT.price].forEach(function (o) { if (o !== c) o.timeScale().setVisibleLogicalRange(r); }); sync = false;
      });
    });
  }
  function syncBacktestForm(d) {
    $('#bt-symbol').value = d.symbol;
    if (!state.btFeesDirty || state.btMarket !== d.market) {
      var f = state.cfg.backtest.fees[d.market];
      if (f !== undefined) $('#bt-fees').value = f;
      state.btFeesDirty = false;
    }
    state.btMarket = d.market;
  }
  function card(k, v, s, color) {
    var c = el('div', 'card'); c.appendChild(el('div', 'k', k));
    var vv = el('div', 'v', v); if (color) vv.style.color = color; c.appendChild(vv);
    if (s) c.appendChild(el('div', 's', s));
    return c;
  }
  function stratSpec(key) {
    var out = null;
    (state.strats ? state.strats.groups : []).forEach(function (g) { g.strategies.forEach(function (s) { if (s.key === key) out = Object.assign({ group: g.id, group_label: g.label }, s); }); });
    return out;
  }
  function buildStrategySelect() {
    var sel = $('#bt-strategy'); sel.textContent = '';
    var no = 0;
    state.strats.groups.forEach(function (g) {
      var og = document.createElement('optgroup'); og.label = g.id + '｜' + g.label;
      g.strategies.forEach(function (s) { no++; var o = el('option', null, no + '. ' + s.label); o.value = s.key; og.appendChild(o); });
      sel.appendChild(og);
    });
    sel.value = 'ma_cross';
    renderParams('ma_cross');
  }
  function renderParams(key, values) {
    var s = stratSpec(key), box = $('#bt-params'); box.textContent = '';
    if (!s) return;
    $('#bt-strat-desc').textContent = s.group + ' 組（' + s.group_label + '）：' + s.desc;
    s.params.forEach(function (p) {
      var v = values && values[p.key] !== undefined ? values[p.key] : p.default;
      var lab = el('label', p.type === 'bool' ? 'chk' : null);
      var inp;
      if (p.type === 'bool') {
        inp = el('input'); inp.type = 'checkbox'; inp.checked = !!v;
        lab.appendChild(inp); lab.appendChild(document.createTextNode(p.label));
      } else if (p.type === 'select') {
        lab.appendChild(document.createTextNode(p.label));
        inp = el('select');
        p.options.forEach(function (o) { var op = el('option', null, o.label); op.value = o.value; inp.appendChild(op); });
        inp.value = v; lab.appendChild(inp);
      } else {
        lab.appendChild(document.createTextNode(p.label + '（' + p.min + '–' + Number(p.max).toLocaleString('en-US') + '）'));
        inp = el('input'); inp.type = 'number'; inp.min = p.min; inp.max = p.max; inp.step = p.step || 1; inp.value = v;
        lab.appendChild(inp);
      }
      inp.dataset.key = p.key; inp.dataset.type = p.type; inp.className = 'bt-param';
      if (p.hint) lab.title = p.hint;
      box.appendChild(lab);
    });
  }
  function collectParams() {
    var out = {};
    $$('#bt-params .bt-param').forEach(function (i) {
      var t = i.dataset.type;
      out[i.dataset.key] = t === 'bool' ? i.checked : (t === 'select' ? i.value : (t === 'int' ? parseInt(i.value, 10) : parseFloat(i.value)));
    });
    return out;
  }
  function btCommon() {
    return { symbol: $('#bt-symbol').value.trim(), period: $('#bt-period').value, initial_cash: parseFloat($('#bt-cash').value),
      fees: parseFloat($('#bt-fees').value), slippage: parseFloat($('#bt-slip').value) };
  }
  var DETAIL_PANES = ['#bt-cards', '#bt-seg-panel', '#bt-equity-panel', '#bt-price-panel', '#bt-trades-panel'];
  function runBacktest(ev) {
    if (ev) ev.preventDefault();
    var body = btCommon(); body.strategy = $('#bt-strategy').value; body.params = collectParams();
    var btn = $('#bt-run'); btn.disabled = true; btn.textContent = '回測中…';
    var msg = $('#bt-msg'); msg.hidden = false; msg.className = 'panel muted'; msg.style.color = ''; msg.textContent = '回測計算中（vectorbt）…';
    state.btBusy = true;
    return api('/api/backtest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      .then(renderBacktest)
      .catch(function (e) {
        msg.className = 'panel'; msg.textContent = '無法執行回測：' + e.message; msg.style.color = '#ef5350';
        DETAIL_PANES.forEach(function (s) { $(s).hidden = true; });
      })
      .then(function () { btn.disabled = false; btn.textContent = '執行單一回測'; state.btBusy = false; });
  }
  function segTable(r) {
    var p = $('#bt-seg-panel'); p.textContent = ''; p.hidden = false;
    p.appendChild(el('div', 'panel-title', '樣本內 / 樣本外（依日期 70% / 30% 切分，切點 ' + r.split_date + '）'));
    var t = el('table', 'seg-table'), dca = r.is_dca;
    var cols = dca ? [['投入總額', 'invested', 0], ['期末市值', 'final_value', 0], ['總報酬', 'total_return_pct', 'pct'], ['XIRR', 'xirr_pct', 'pct'], ['MDD', 'max_drawdown_pct', 'pct'], ['買入次數', 'buys', 0], ['平均成本', 'avg_cost', 2], ['期末價', 'last_close', 2]]
      : [['總報酬', 'total_return_pct', 'pct'], ['CAGR', 'annualized_return_pct', 'pct'], ['MDD', 'max_drawdown_pct', 'pct'], ['Sharpe', 'sharpe_ratio', 2], ['Sortino', 'sortino_ratio', 2], ['Calmar', 'calmar_ratio', 2], ['勝率', 'win_rate_pct', 'pct1'], ['交易次數', 'total_trades', 0], ['持倉占比', 'exposure_pct', 'pct1']];
    var h = el('tr'); h.appendChild(el('th', null, '區段'));
    cols.forEach(function (c) { h.appendChild(el('th', null, c[0])); });
    if (!dca) h.appendChild(el('th', null, 'B&H 報酬'));
    t.appendChild(h);
    [['is', '樣本內'], ['oos', '樣本外'], ['full', '全期']].forEach(function (sg) {
      var m = r.segments[sg[0]], tr = el('tr');
      tr.appendChild(el('td', null, sg[1] + '（' + m.start_date + ' ~ ' + m.end_date + '）'));
      cols.forEach(function (c) { tr.appendChild(el('td', null, fmtCell(m[c[1]], c[2]))); });
      if (!dca) tr.appendChild(el('td', null, fmtPct(r.benchmark[sg[0]].total_return_pct)));
      t.appendChild(tr);
    });
    p.appendChild(el('div', 'table-wrap', null)).appendChild(t);
    var wf = r.walk_forward;
    if (dca) return;
    var wt = el('div', 'panel-title', 'Walk-forward（訓練 2 年、測試 6 個月、滾動 3 次；預設參數，不做最佳化）');
    wt.style.marginTop = '10px'; p.appendChild(wt);
    if (!wf || !wf.windows.length) { p.appendChild(el('div', 'muted', (wf && wf.message) || '資料不足以做 walk-forward')); return; }
    var w = el('table', 'wf-table'), wh = el('tr');
    ['測試期', '訓練起點', '報酬', 'MDD', 'Sharpe', '交易次數', '勝率', 'B&H 報酬'].forEach(function (x) { wh.appendChild(el('th', null, x)); });
    w.appendChild(wh);
    wf.windows.concat([Object.assign({ avg: true }, wf.average)]).forEach(function (x) {
      var tr = el('tr', x.avg ? 'avg' : null);
      [x.avg ? '平均' : x.test_start + ' ~ ' + x.test_end, x.avg ? '' : x.train_start, fmtPct(x.total_return_pct), fmtPct(x.max_drawdown_pct),
        fmtCell(x.sharpe_ratio, 2), fmtCell(x.total_trades, x.avg ? 1 : 0), fmtCell(x.win_rate_pct, 'pct1'), fmtPct(x.benchmark_return_pct)].forEach(function (v) { tr.appendChild(el('td', null, v)); });
      w.appendChild(tr);
    });
    p.appendChild(el('div', 'table-wrap', null)).appendChild(w);
  }
  function fmtCell(v, kind) {
    if (v === null || v === undefined) return '--';
    if (kind === 'pct') return fmtPct(v);
    if (kind === 'pct1') return v.toFixed(1) + '%';
    return fmt(v, kind);
  }
  function renderBacktest(r) {
    var msg = $('#bt-msg'); msg.style.color = '';
    msg.textContent = '';
    state.btLast = r;
    if (!r.ok) {
      msg.hidden = false; msg.className = 'panel'; msg.textContent = r.message; msg.style.color = '#f0b90b';
      DETAIL_PANES.forEach(function (s) { $(s).hidden = true; });
      return;
    }
    var m = r.metrics, cl = colorsFor(r.market);
    var pc = function (v) { return v === null || v === undefined ? '#d1d4dc' : (v >= 0 ? cl.up : cl.down); };
    msg.className = 'panel muted';
    var head = el('div', 'bt-head', r.name + '（' + r.symbol + '）' + r.group + ' 組・' + r.strategy_label + '｜' + r.start_date + ' ~ ' + r.end_date + '｜' + r.bars_used + ' 根日K｜手續費 ' + (r.fees * 100).toFixed(3) + '%、滑價 ' + (r.slippage * 100).toFixed(3) + '%');
    msg.appendChild(head);
    r.warnings.forEach(function (w) { msg.appendChild(el('div', 'warnline', '⚠ ' + w)); });
    msg.appendChild(el('div', null, r.note));
    if (r.regime_share) {
      var rs = function (x) { return x ? '上升 ' + x.up + '%、盤整 ' + x.range + '%、下跌（空手）' + x.down + '%' : '--'; };
      msg.appendChild(el('div', 'regime-share', '行情狀態占比｜全期：' + rs(r.regime_share.full) + '｜樣本外：' + rs(r.regime_share.oos)));
    }
    msg.hidden = false;
    var cards = $('#bt-cards'); cards.textContent = ''; cards.hidden = false;
    if (r.is_dca) {
      cards.appendChild(card('投入總額', fmt(m.invested, 0), '每月 ' + fmt(r.params.monthly_amount, 0) + '・' + m.buys + ' 次'));
      cards.appendChild(card('期末市值', fmt(m.final_value, 0), '持有 ' + fmt(m.shares, 2) + ' 單位', pc(m.total_return_pct)));
      cards.appendChild(card('總報酬', fmtPct(m.total_return_pct), '期末市值 ÷ 投入總額', pc(m.total_return_pct)));
      cards.appendChild(card('XIRR', fmtCell(m.xirr_pct, 'pct'), '依實際現金流年化', pc(m.xirr_pct)));
      cards.appendChild(card('市值曲線 MDD', fmtPct(m.max_drawdown_pct), null, cl.down));
      cards.appendChild(card('勝率', '不適用', '只買不賣'));
      cards.appendChild(card('平均成本 / 期末價', fmt(m.avg_cost, 2) + ' / ' + fmt(m.last_close, 2), m.avg_cost > m.last_close ? '平均成本高於期末價 → 虧損' : '期末價高於平均成本', m.avg_cost > m.last_close ? cl.down : cl.up));
      cards.appendChild(card('排名', '不參與', '固定置頂當對照'));
    } else {
      cards.appendChild(card('總報酬', fmtPct(m.total_return_pct), '期末 ' + fmt(m.final_value, 0), pc(m.total_return_pct)));
      cards.appendChild(card('年化報酬 (CAGR)', m.annualized_return_pct === null ? '--（區間過短）' : fmtPct(m.annualized_return_pct), (r.market === 'CRYPTO' ? '365' : '252') + ' 天年化', pc(m.annualized_return_pct)));
      cards.appendChild(card('最大回撤 (MDD)', fmtPct(m.max_drawdown_pct), 'Buy & Hold：' + fmtPct(m.benchmark_max_drawdown_pct), cl.down));
      cards.appendChild(card('Sharpe / Sortino', fmtCell(m.sharpe_ratio, 2) + ' / ' + fmtCell(m.sortino_ratio, 2), 'Calmar ' + fmtCell(m.calmar_ratio, 2) + '・無風險利率 0%'));
      cards.appendChild(card('勝率', m.win_rate_pct === null ? '--（0 筆交易）' : m.win_rate_pct.toFixed(1) + '%', m.open_trades > 0
        ? '含持有中 ' + m.open_trades + ' 筆（以最新收盤計）・只算已平倉 ' + m.closed_trades + ' 筆：' + (m.win_rate_closed_pct === null ? '--' : m.win_rate_closed_pct.toFixed(1) + '%')
        : '已平倉 ' + m.closed_trades + ' 筆'));
      cards.appendChild(card('交易次數 / 持倉占比', m.total_trades + ' / ' + fmtCell(m.exposure_pct, 'pct1'), null));
      cards.appendChild(card('Buy & Hold 對照', fmtPct(m.benchmark_return_pct), '期末 ' + fmt(m.benchmark_final_value, 0), pc(m.benchmark_return_pct)));
      var diff = (m.total_return_pct - m.benchmark_return_pct);
      cards.appendChild(card('相對 Buy & Hold', fmtPct(diff), diff >= 0 ? '策略勝出' : '策略落後', pc(diff)));
    }
    segTable(r);

    $('#bt-eq-l1').textContent = r.curve_labels.strategy; $('#bt-eq-l2').textContent = r.curve_labels.buy_hold;
    $('#bt-equity-panel').hidden = false; $('#bt-price-panel').hidden = false;
    mkBtCharts();
    BT.eq.applyOptions({ title: r.is_dca ? 'DCA 市值' : '策略' }); BT.bh.applyOptions({ title: r.is_dca ? '累積投入' : 'B&H' });
    BT.equity.resize($('#bt-equity').clientWidth, $('#bt-equity').clientHeight);
    BT.price.resize($('#bt-price').clientWidth, $('#bt-price').clientHeight);
    BT.eq.setData(r.equity_curve.map(function (x) { return { time: x.time, value: x.strategy }; }));
    BT.bh.setData(r.equity_curve.map(function (x) { return { time: x.time, value: x.buy_hold }; }));
    var p = precOf(r.bars[r.bars.length - 1].close);
    BT.candle.applyOptions({ upColor: cl.up, downColor: cl.down, borderUpColor: cl.up, borderDownColor: cl.down, wickUpColor: cl.up, wickDownColor: cl.down,
      priceFormat: { type: 'price', precision: p, minMove: 1 / Math.pow(10, p) } });
    BT.candle.setData(r.bars);
    var marks = r.markers.slice().sort(function (a, b) { return a.time < b.time ? -1 : (a.time > b.time ? 1 : 0); }).map(function (k) {
      return k.type === 'buy'
        ? { time: k.time, position: 'belowBar', color: '#2196f3', shape: 'arrowUp' }
        : { time: k.time, position: 'aboveBar', color: '#ff9800', shape: 'arrowDown' };
    });
    BT.candle.setMarkers(marks);
    BT.equity.timeScale().fitContent();

    var tp = $('#bt-trades-panel'); tp.hidden = false; $('#bt-trade-count').textContent = r.trades.length;
    var t = $('#bt-trades'); t.textContent = '';
    var hr = el('tr'); ['進場日', '進場價', '出場日', '出場價', '數量', '損益', '報酬率', '狀態'].forEach(function (h) { hr.appendChild(el('th', null, h)); });
    t.appendChild(hr);
    if (!r.trades.length) { var e0 = el('tr'); var td = el('td', 'muted', '此區間沒有任何交易'); td.colSpan = 8; e0.appendChild(td); t.appendChild(e0); }
    r.trades.forEach(function (x) {
      var tr = el('tr');
      [x.entry_date, fmt(x.entry_price, p), x.exit_date || '--', x.exit_price === null ? '--' : fmt(x.exit_price, p), fmt(x.size, 2), fmt(x.pnl, 0), fmtPct(x.return_pct), x.status].forEach(function (v, i) {
        var c = el('td', null, v); if ((i === 5 || i === 6) && x.pnl !== null) c.style.color = x.pnl >= 0 ? cl.up : cl.down; tr.appendChild(c);
      });
      t.appendChild(tr);
    });
  }

  /* ---------- 排行榜 ---------- */
  var LB_COLS = [
    { k: 'win_rate_pct', t: '勝率', f: 'pct1' }, { k: 'total_return_pct', t: '總報酬', f: 'pct' }, { k: 'annualized_return_pct', t: 'CAGR', f: 'pct' },
    { k: 'max_drawdown_pct', t: 'MDD', f: 'pct' }, { k: 'sharpe_ratio', t: 'Sharpe', f: 2 }, { k: 'sortino_ratio', t: 'Sortino', f: 2 },
    { k: 'calmar_ratio', t: 'Calmar', f: 2 }, { k: 'total_trades', t: '交易次數', f: 0 }, { k: 'exposure_pct', t: '持倉時間', f: 'pct1' }
  ];
  function runLeaderboard() {
    var body = btCommon();
    var btn = $('#lb-run'); btn.disabled = true; btn.textContent = '排行榜計算中…';
    var panel = $('#bt-lb-panel'); panel.hidden = false;
    $('#lb-meta').textContent = '計算中（' + body.symbol + '，13 套策略）…';
    state.lbBusy = true;
    return api('/api/leaderboard', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      .then(function (j) { state.lb = j; renderLeaderboard(); })
      .catch(function (e) { $('#lb-meta').textContent = '無法產生排行榜：' + e.message; $('#lb-table').textContent = ''; })
      .then(function () { btn.disabled = false; btn.textContent = '🏆 一鍵跑排行榜（預設參數）'; state.lbBusy = false; });
  }
  function lbVal(row, k) {
    if (!row.ok) return null;
    return row.segments[state.lbMode][k];
  }
  function renderLeaderboard() {
    var j = state.lb; if (!j) return;
    var mode = state.lbMode, cl = colorsFor(j.market);
    $$('#lb-mode button').forEach(function (b) { b.classList.toggle('active', b.dataset.mode === mode); });
    var bh = j.benchmark ? j.benchmark[mode] : null;
    $('#lb-meta').textContent = j.name + '（' + j.symbol + '）｜' + j.start_date + ' ~ ' + j.end_date + '｜切點 ' + j.split_date +
      '｜目前排名依：' + (mode === 'oos' ? '樣本外（後 30%）' : '全期') + '｜B&H ' + (bh ? fmtPct(bh.total_return_pct) : '--');
    var t = $('#lb-table'); t.textContent = '';
    var hr = el('tr');
    var cols = [{ k: 'group', t: '組別' }, { k: 'label', t: '策略' }].concat(LB_COLS).concat([{ k: 'bh', t: 'B&H 報酬' }, { k: 'is_oos', t: 'Sharpe 內→外' }, { k: 'flags', t: '標示' }]);
    cols.forEach(function (c) {
      var th = el('th', null, c.t);
      if (LB_COLS.indexOf(c) >= 0) {
        th.className = 'sortable'; th.dataset.sort = c.k;
        if (state.lbSort.key === c.k) th.textContent = c.t + (state.lbSort.dir < 0 ? ' ▼' : ' ▲');
        th.addEventListener('click', function () {
          if (state.lbSort.key === c.k) state.lbSort.dir = -state.lbSort.dir;
          else state.lbSort = { key: c.k, dir: c.k === 'total_trades' ? -1 : -1 };
          renderLeaderboard();
        });
      }
      hr.appendChild(th);
    });
    t.appendChild(hr);
    var dca = j.rows.filter(function (r) { return r.group === 'E'; });
    var rest = j.rows.filter(function (r) { return r.group !== 'E'; });
    var sk = state.lbSort.key, dir = state.lbSort.dir;
    rest.sort(function (a, b) {
      var va = lbVal(a, sk), vb = lbVal(b, sk);
      if (va === null || va === undefined) return (vb === null || vb === undefined) ? 0 : 1;
      if (vb === null || vb === undefined) return -1;
      return dir * (va - vb);
    });
    dca.concat(rest).forEach(function (r) {
      var tr = el('tr', 'lb-row'); tr.dataset.strategy = r.strategy; tr.dataset.row = r.row_id || r.strategy;
      tr.appendChild(el('td', 'g g-' + r.group, r.group));
      var name = el('td', 'lb-name'); var nm = el('span', 'lb-guide-name', r.strategy_label);
      nm.title = '點策略名稱：打開策略說明並跳到這張卡';
      nm.addEventListener('click', function (ev) { ev.stopPropagation(); openGuideFor(r.strategy); });
      name.appendChild(nm);
      var gi = el('button', 'lb-guide', 'ⓘ'); gi.type = 'button'; gi.title = '策略說明';
      gi.addEventListener('click', function (ev) { ev.stopPropagation(); openGuideFor(r.strategy); });
      name.appendChild(gi);
      if (r.badges && r.badges[mode]) { var b = el('span', 'lb-badge', '🏅 ' + r.group + ' 組第一'); b.title = r.group + ' 組第一名（依' + GROUP_BADGE_LABEL[r.group] + '）'; name.appendChild(b); tr.classList.add('has-badge'); }
      tr.appendChild(name);
      if (!r.ok) {
        tr.classList.add('row-insufficient');
        var td = el('td', 'muted', r.message); td.colSpan = cols.length - 2; td.style.textAlign = 'left'; tr.appendChild(td);
      } else if (r.group === 'E') {
        tr.classList.add('row-dca');
        var m = r.segments[mode];
        name.title = '投入總額 ' + fmt(m.invested, 0) + '、期末市值 ' + fmt(m.final_value, 0) + '、XIRR ' + fmtCell(m.xirr_pct, 'pct') + '、平均成本 ' + fmt(m.avg_cost, 2) + '、期末價 ' + fmt(m.last_close, 2);
        [['不適用'], [fmtPct(m.total_return_pct), m.total_return_pct], ['XIRR ' + fmtCell(m.xirr_pct, 'pct'), m.xirr_pct], [fmtPct(m.max_drawdown_pct)], ['—'], ['—'], ['—'], ['不適用'], ['—'],
          [bh ? fmtPct(bh.total_return_pct) : '--'], ['—'], ['對照基準（不排名）']].forEach(function (x, i) {
          var c = el('td', i === 11 ? 'lb-flags' : null, x[0]); if (x.length > 1 && x[1] !== null) c.style.color = x[1] >= 0 ? cl.up : cl.down; tr.appendChild(c);
        });
      } else {
        var mm = r.segments[mode];
        LB_COLS.forEach(function (c) {
          var td = el('td', null, fmtCell(mm[c.k], c.f));
          if (c.k === 'total_return_pct' || c.k === 'annualized_return_pct') { if (mm[c.k] !== null) td.style.color = mm[c.k] >= 0 ? cl.up : cl.down; }
          if (c.k === sk) td.classList.add('sorted');
          tr.appendChild(td);
        });
        tr.appendChild(el('td', 'muted', bh ? fmtPct(bh.total_return_pct) : '--'));
        tr.appendChild(el('td', null, fmtCell(r.segments.is.sharpe_ratio, 2) + ' → ' + fmtCell(r.segments.oos.sharpe_ratio, 2)));
        var fl = el('td', 'lb-flags');
        if (r.flags.low_sample) { tr.classList.add('row-low'); fl.appendChild(el('span', 'tag tag-low', '樣本不足')); }
        if (r.flags.oos_decay) fl.appendChild(el('span', 'tag tag-decay', '樣本外衰退'));
        if (r.flags.oos_negative) fl.appendChild(el('span', 'tag tag-neg', 'CAGR<0'));
        if (r.is_pick) { var pk = el('span', 'tag tag-pick', '樣本內較佳'); pk.title = '同策略多個版本中，樣本內 Sharpe 較高者（不看樣本外）'; fl.appendChild(pk); }
        tr.appendChild(fl);
      }
      tr.title = '點一下查看此策略的單一回測詳情（權益曲線、買賣點、交易明細）';
      tr.addEventListener('click', function () { openDetail(r.strategy, r.variant, r.row_id); });
      t.appendChild(tr);
    });
  }
  function openDetail(key, values, rowId) {
    $$('#lb-table tr.lb-row').forEach(function (x) { x.classList.toggle('sel', x.dataset.row === (rowId || key)); });
    $('#bt-strategy').value = key; renderParams(key, values);
    return runBacktest().then(function () {
      var m = $('#bt-msg'); if (m && m.scrollIntoView) m.scrollIntoView({ block: 'start', behavior: 'auto' });
    });
  }


  /* ---------- 策略說明面板 ---------- */
  var GUIDE = { data: null, loading: null, hlTimer: null };
  function guideLoad() {
    if (GUIDE.data) return Promise.resolve(GUIDE.data);
    if (!GUIDE.loading) GUIDE.loading = api('/api/strategy-guide').then(function (g) { GUIDE.data = g; renderGuide(g); return g; })
      .catch(function (e) { GUIDE.loading = null; $('#guide-body').textContent = '無法載入策略說明：' + e.message; throw e; });
    return GUIDE.loading;
  }
  function guideRow(dl, k, v) { dl.appendChild(el('dt', null, k)); var dd = el('dd'); if (typeof v === 'string') dd.textContent = v; else dd.appendChild(v); dl.appendChild(dd); }
  function renderGuide(g) {
    var body = $('#guide-body'); body.textContent = '';
    var common = el('div', 'guide-common');
    g.common.forEach(function (t) { common.appendChild(el('div', null, '・' + t)); });
    body.appendChild(common);
    var toc = el('div', 'guide-toc');
    g.groups.forEach(function (grp) { grp.cards.forEach(function (c) {
      var b = el('button', null, c.group + '｜' + c.label); b.type = 'button';
      b.addEventListener('click', function () { scrollToCard(c.key); }); toc.appendChild(b);
    }); });
    body.appendChild(toc);
    var cardsWrap = el('div'); cardsWrap.id = 'guide-cards'; body.appendChild(cardsWrap);
    g.groups.forEach(function (grp) {
      var h = el('div', 'guide-group g-' + grp.id, grp.id + '｜' + grp.label);
      h.appendChild(el('span', 'guide-goal', '目標：' + grp.goal));
      cardsWrap.appendChild(h);
      grp.cards.forEach(function (c) {
        var card = el('div', 'guide-card'); card.id = 'guide-card-' + c.key; card.dataset.strategy = c.key;
        var t = el('h4'); t.appendChild(el('span', 'g g-' + c.group, c.group)); t.appendChild(el('span', null, c.label)); card.appendChild(t);
        var dl = el('dl');
        guideRow(dl, '進場', c.entry);
        guideRow(dl, '出場', c.exit);
        var ul = el('ul'); c.params.forEach(function (p) { ul.appendChild(el('li', null, p.text)); });
        guideRow(dl, '可調參數', ul);
        guideRow(dl, '適合', c.fit);
        guideRow(dl, '不適合', c.unfit);
        guideRow(dl, '主要弱點', c.weakness);
        guideRow(dl, '所屬目標', c.goal + '（' + c.group + ' 組：' + c.group_label + '）');
        card.appendChild(dl);
        cardsWrap.appendChild(card);
      });
    });
    var gh = el('div', 'guide-group', '名詞解釋'); gh.id = 'guide-glossary'; body.appendChild(gh);
    var gl = el('dl', 'guide-glossary');
    g.glossary.forEach(function (x) { gl.appendChild(el('dt', null, x.term)); gl.appendChild(el('dd', null, x.text)); });
    body.appendChild(gl);
    if (g.disclaimer) body.appendChild(el('p', 'hint', g.disclaimer));
  }
  function guideOpen(open) {
    var p = $('#guide-panel');
    p.hidden = !open;
    $('#guide-toggle').setAttribute('aria-expanded', open ? 'true' : 'false');
    // 推開式：回測區變窄後，圖表由 ResizeObserver 呼叫 chart.resize() 重設大小
    requestAnimationFrame(function () {
      if (BT.equity) { [['bt-equity', BT.equity], ['bt-price', BT.price]].forEach(function (x) { var b = $('#' + x[0]); if (b.clientWidth > 0) x[1].resize(b.clientWidth, b.clientHeight); }); }
    });
    return guideLoad();
  }
  function scrollToCard(key) {
    var card = document.getElementById('guide-card-' + key); if (!card) return false;
    var body = $('#guide-body');
    body.scrollTop += card.getBoundingClientRect().top - body.getBoundingClientRect().top - 8;
    $$('.guide-card.hl').forEach(function (c) { c.classList.remove('hl'); });
    card.classList.add('hl');
    clearTimeout(GUIDE.hlTimer); GUIDE.hlTimer = setTimeout(function () { card.classList.remove('hl'); }, 2600);
    return true;
  }
  function openGuideFor(key) {
    return guideOpen(true).then(function () { if (key) requestAnimationFrame(function () { scrollToCard(key); }); }).catch(function () {});
  }

  /* ---------- 事件與啟動 ---------- */
  function bind() {
    $$('#tf-group button').forEach(function (b) {
      b.addEventListener('click', function () {
        state.tf = b.dataset.tf;
        $$('#tf-group button').forEach(function (x) { x.classList.toggle('active', x === b); });
        loadChart(state.symbol);
      });
    });
    $$('#ind-group button').forEach(function (b) {
      b.addEventListener('click', function () {
        var k = b.dataset.ind; state.ind[k] = !state.ind[k]; b.classList.toggle('active', state.ind[k]);
        applyIndVisibility(); updateLegend(null);
      });
    });
    function rerenderScheme() { if (state.data) { renderChart(state.data, { preserve: true }); renderHeader(state.data); } renderList(); }
    $('#scheme-btn').addEventListener('click', function () {
      var cur = effScheme(state.market);
      state.schemeManual = true; state.schemeValue = cur === 'tw' ? 'us' : 'tw';
      $('#scheme-auto').checked = false; rerenderScheme();
    });
    $('#scheme-auto').addEventListener('change', function () { state.schemeManual = !this.checked; rerenderScheme(); });
    $('#refresh-btn').addEventListener('click', function () { loadChart(state.symbol, { refresh: true }); loadQuotes(state.market, true); });
    $('#search-form').addEventListener('submit', function (ev) {
      ev.preventDefault();
      var v = $('#search-input').value.trim(); if (!v) return;
      loadChart(v, { fromSearch: true }).then(function (d) {
        if (d) { var inList = state.watch.markets.some(function (m) { return m.items.some(function (i) { return i.symbol === d.symbol; }); });
          setMsg(inList ? '' : d.symbol + ' 尚未加入自選，可按「＋ 加入自選」', true); }
      });
    });
    $('#btn-add').addEventListener('click', addWatch);
    $('#reset-btn').addEventListener('click', resetWatch);
    $('#auto-select').addEventListener('change', function () {
      state.auto = parseInt(this.value, 10) || 0;
      try { localStorage.setItem('mw_auto', String(state.auto)); } catch (e) { /* ignore */ }
      applyAuto(); if (state.auto) liveTick();
    });
    document.addEventListener('visibilitychange', function () {
      updateAutoStatus();
      if (!document.hidden && state.auto > 0) liveTick();  // 切回前景立即補一次
    });
    $$('.main-tabs .tab').forEach(function (b) {
      b.addEventListener('click', function () {
        $$('.main-tabs .tab').forEach(function (x) { x.classList.toggle('active', x === b); });
        var v = b.dataset.view;
        $('#view-chart').hidden = v !== 'chart'; $('#view-backtest').hidden = v !== 'backtest';
        $('#chart-toolbar').style.visibility = v === 'chart' ? 'visible' : 'hidden';
        if (v === 'backtest' && state.data) syncBacktestForm(state.data);
      });
    });
    $('#bt-strategy').addEventListener('change', function () { renderParams(this.value); });
    $('#guide-toggle').addEventListener('click', function () { guideOpen($('#guide-panel').hidden); });
    $('#guide-close').addEventListener('click', function () { guideOpen(false); });
    $('#bt-guide-info').addEventListener('click', function () { openGuideFor($('#bt-strategy').value); });
    $('#guide-to-cards').addEventListener('click', function () { $('#guide-body').scrollTop = 0; });
    $('#guide-to-glossary').addEventListener('click', function () { var g = $('#guide-glossary'), b = $('#guide-body'); if (g) b.scrollTop += g.getBoundingClientRect().top - b.getBoundingClientRect().top - 8; });
    $('#lb-run').addEventListener('click', runLeaderboard);
    $$('#lb-mode button').forEach(function (b) { b.addEventListener('click', function () { state.lbMode = b.dataset.mode; renderLeaderboard(); }); });
    $('#bt-fees').addEventListener('input', function () { state.btFeesDirty = true; });
    $('#bt-form').addEventListener('submit', runBacktest);
  }

  var SPLIT = {};
  function initSplitters() {
    if (!window.MWSplit) return;
    // 看盤頁：主圖（自動填滿）/ 成交量 / RSI / MACD 之間的分隔條，拖曳時同時調整上下兩格
    SPLIT.chart = window.MWSplit.attach({ key: 'mw_split:chart', mode: 'pair', panes: [
      { el: $('#pane-main'), flex: true, min: 160 },
      { el: $('#pane-vol'), def: 92, min: 50 },
      { el: $('#pane-rsi'), def: 92, min: 50 },
      { el: $('#pane-macd'), def: 112, min: 60 }
    ] });
    // 回測頁：排行榜 / 權益曲線 / K 線買賣點 / 交易明細，每框下方一條分隔條（頁面可捲動）
    SPLIT.bt = window.MWSplit.attach({ key: 'mw_split:bt', mode: 'above', panes: [
      { el: $('#bt-lb-panel'), def: 540, min: 160 },
      { el: $('#bt-equity-panel'), def: 300, min: 140 },
      { el: $('#bt-price-panel'), def: 340, min: 160 },
      { el: $('#bt-trades-panel'), def: 300, min: 120 }
    ] });
  }
  function init() {
    if (!LW) { document.body.insertAdjacentHTML('afterbegin', '<p style="padding:20px;color:#ef5350">無法載入 lightweight-charts（CDN 與本機備援皆失敗）。</p>'); return; }
    var qs = new URLSearchParams(location.search);
    Promise.all([api('/api/config'), api('/api/watchlist'), api('/api/strategies')]).then(function (res) {
      state.cfg = res[0]; state.watch = res[1];
      var bt = state.cfg.backtest;
      $('#bt-cash').value = bt.initial_cash; $('#bt-slip').value = bt.slippage; $('#bt-period').value = bt.default_period;
      state.strats = res[2]; buildStrategySelect();
      state.tf = (qs.get('tf') || state.cfg.default_timeframe || '1D').toUpperCase();
      $$('#tf-group button').forEach(function (x) { x.classList.toggle('active', x.dataset.tf === state.tf); });
      if (state.auto === null) state.auto = (state.cfg.auto_refresh && state.cfg.auto_refresh.default) || 0;
      initCharts();
      DRAW = window.MWDraw.create({
        chart: C.main, series: S.candle, host: $('.pane.main'), toolbar: $('#draw-toolbar'),
        ctx: function () { return state.data ? { bars: state.data.bars, prec: state.prec, colors: colorsFor(state.data.market) } : null; }
      });
      bind(); applyAuto(); renderTabs(); renderList(); initSplitters();
      var start = qs.get('symbol') || '2308.TW';
      var ld = loadChart(start);
      loadAllQuotes();
      if (qs.get('view') === 'backtest') { var b = $('.main-tabs .tab[data-view="backtest"]'); b.click(); }
      window.__appReady = ld;
      window.__mw = { guide: GUIDE, state: state, draw: DRAW, charts: C, series: S, liveTick: liveTick, split: SPLIT, bt: BT, runLeaderboard: runLeaderboard, openDetail: openDetail };
    }).catch(function (e) { document.body.insertAdjacentHTML('afterbegin', '<p style="padding:20px;color:#ef5350">初始化失敗：' + e.message + '</p>'); });
  }
  init();
})();
