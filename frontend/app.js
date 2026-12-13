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
    schemeManual: false, schemeValue: 'us', custom: [], btFeesDirty: false, loadSeq: 0
  };
  try { state.custom = JSON.parse(localStorage.getItem('mw_custom') || '[]'); } catch (e) { state.custom = []; }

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
  function renderChart(d) {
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
    C.main.timeScale().setVisibleLogicalRange({ from: Math.max(0, n - show), to: n + 5 });
    updateLegend(null);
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
  }

  /* ---------- 載入標的 ---------- */
  function setMsg(t) { $('#search-msg').textContent = t || ''; }
  function loadChart(raw, opts) {
    opts = opts || {};
    var seq = ++state.loadSeq;
    var b = $('#quality-badge'); b.className = 'badge'; b.textContent = '載入中…';
    var url = '/api/ohlcv?symbol=' + encodeURIComponent(raw) + '&tf=' + state.tf + (opts.refresh ? '&refresh=true' : '');
    return api(url).then(function (d) {
      if (seq !== state.loadSeq) return;
      var marketChanged = state.market !== d.market;
      state.symbol = d.symbol; state.market = d.market;
      setMsg('');
      if (opts.fromSearch) addCustomIfNew(d);
      renderChart(d); renderHeader(d);
      renderTabs(); renderList();
      if (marketChanged || opts.fromSearch) loadQuotes(d.market);
      syncBacktestForm(d);
      return d;
    }).catch(function (e) {
      if (seq !== state.loadSeq) return;
      setMsg(e.message);  // 失敗時保留原本圖表與標的，只提示錯誤
      if (state.data) renderHeader(state.data);
      else { b.className = 'badge err'; b.textContent = '✕ 載入失敗'; b.title = e.message; $('#alert-chips').textContent = e.message; }
    });
  }

  /* ---------- 自選清單 ---------- */
  function marketItems(m) {
    var items = [];
    var mk = state.watch.markets.filter(function (x) { return x.id === m; })[0];
    if (mk) mk.items.forEach(function (it) { items.push({ symbol: it.symbol, name: it.name, ref: it.ref_avg_cost, custom: false }); });
    state.custom.forEach(function (c) { if (c.market === m && !items.some(function (i) { return i.symbol === c.symbol; })) items.push({ symbol: c.symbol, name: c.name, custom: true }); });
    return items;
  }
  function addCustomIfNew(d) {
    var inWl = state.watch.markets.some(function (m) { return m.items.some(function (i) { return i.symbol === d.symbol; }); });
    if (inWl || state.custom.some(function (c) { return c.symbol === d.symbol; })) return;
    state.custom.push({ symbol: d.symbol, name: d.name, market: d.market });
    try { localStorage.setItem('mw_custom', JSON.stringify(state.custom)); } catch (e) { /* ignore */ }
  }
  function renderTabs() {
    var box = $('#market-tabs'); box.textContent = '';
    ['US', 'TW', 'CRYPTO'].forEach(function (m) {
      var b = el('button', m === state.market ? 'active' : '', MARKET_LABEL[m]);
      b.addEventListener('click', function () { state.market = m; renderTabs(); renderList(); loadQuotes(m); });
      box.appendChild(b);
    });
  }
  function renderList() {
    var box = $('#watch-list'); box.textContent = '';
    marketItems(state.market).forEach(function (it) {
      var q = state.quotes[it.symbol];
      var row = el('div', 'w-row' + (it.symbol === state.symbol ? ' sel' : ''));
      var left = el('div');
      var s = el('div', 'w-sym'); s.appendChild(el('span', null, it.symbol));
      if (q && q.alerts && q.alerts.length) {
        var bd = el('span', 'w-badges');
        q.alerts.slice(0, 3).forEach(function (a) { var x = el('span', 'w-badge ' + a.level, a.label); x.title = a.text; bd.appendChild(x); });
        s.appendChild(bd);
      }
      if (it.custom) {
        var del = el('span', 'w-del', '✕'); del.title = '從自訂清單移除';
        del.addEventListener('click', function (ev) {
          ev.stopPropagation();
          state.custom = state.custom.filter(function (c) { return c.symbol !== it.symbol; });
          try { localStorage.setItem('mw_custom', JSON.stringify(state.custom)); } catch (e) { /* ignore */ }
          renderList();
        });
        s.appendChild(del);
      }
      left.appendChild(s);
      var nm = el('div', 'w-name', (q && q.name) || it.name || ''); left.appendChild(nm);
      if (it.ref) left.appendChild(el('div', 'w-cost', '參考均價 ' + it.ref));
      var right = el('div');
      var cl = colorsFor(it.symbol.match(/\.TWO?$/) ? 'TW' : state.market);
      if (q && q.error) { right.appendChild(el('div', 'w-px muted', '無資料')); right.lastChild.title = q.error; }
      else if (q) {
        var pr = el('div', 'w-px', fmt(q.price, precOf(q.price)));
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
    return api('/api/quotes?symbols=' + encodeURIComponent(syms.join(',')) + (refresh ? '&refresh=true' : '')).then(function (r) {
      r.quotes.forEach(function (q, i) { state.quotes[syms[i]] = q; });
      renderList();
    }).catch(function () { /* 靜默：清單維持載入中 */ });
  }
  function loadAllQuotes() {
    var order = [state.market].concat(['TW', 'US', 'CRYPTO'].filter(function (x) { return x !== state.market; }));
    return order.reduce(function (p, m) { return p.then(function () { return loadQuotes(m); }); }, Promise.resolve());
  }

  /* ---------- 回測 ---------- */
  var BT = {};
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
  function runBacktest(ev) {
    ev.preventDefault();
    var strat = $('#bt-strategy').value;
    var body = {
      symbol: $('#bt-symbol').value.trim(), strategy: strat, period: $('#bt-period').value,
      initial_cash: parseFloat($('#bt-cash').value), fees: parseFloat($('#bt-fees').value), slippage: parseFloat($('#bt-slip').value)
    };
    if (strat === 'ma_cross') { body.fast_ma = parseInt($('#bt-fast').value, 10); body.slow_ma = parseInt($('#bt-slow').value, 10); }
    else { body.rsi_window = parseInt($('#bt-rsiw').value, 10); body.oversold = parseFloat($('#bt-os').value); body.overbought = parseFloat($('#bt-ob').value); }
    var btn = $('#bt-run'); btn.disabled = true; btn.textContent = '回測中…';
    var msg = $('#bt-msg'); msg.hidden = false; msg.className = 'panel muted'; msg.textContent = '回測計算中（vectorbt）…';
    api('/api/backtest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      .then(renderBacktest)
      .catch(function (e) {
        msg.className = 'panel'; msg.textContent = '無法執行回測：' + e.message; msg.style.color = '#ef5350';
        ['#bt-cards', '#bt-equity-panel', '#bt-price-panel', '#bt-trades-panel'].forEach(function (s) { $(s).hidden = true; });
      })
      .then(function () { btn.disabled = false; btn.textContent = '執行回測'; });
  }
  function renderBacktest(r) {
    var msg = $('#bt-msg'); msg.style.color = '';
    msg.textContent = '';
    if (!r.ok) {
      msg.hidden = false; msg.className = 'panel'; msg.textContent = r.message; msg.style.color = '#f0b90b';
      ['#bt-cards', '#bt-equity-panel', '#bt-price-panel', '#bt-trades-panel'].forEach(function (s) { $(s).hidden = true; });
      return;
    }
    var m = r.metrics, cl = colorsFor(r.market);
    var pc = function (v) { return v === null || v === undefined ? '#d1d4dc' : (v >= 0 ? cl.up : cl.down); };
    msg.className = 'panel muted';
    msg.appendChild(el('div', null, r.name + '（' + r.symbol + '）' + r.strategy_label + '｜' + r.start_date + ' ~ ' + r.end_date + '｜' + r.bars_used + ' 根日K｜手續費 ' + (r.fees * 100).toFixed(3) + '%、滑價 ' + (r.slippage * 100).toFixed(3) + '%'));
    r.warnings.forEach(function (w) { msg.appendChild(el('div', 'warnline', '⚠ ' + w)); });
    msg.appendChild(el('div', null, r.note));
    msg.hidden = false;
    var cards = $('#bt-cards'); cards.textContent = ''; cards.hidden = false;
    cards.appendChild(card('總報酬', fmtPct(m.total_return_pct), '期末 ' + fmt(m.final_value, 0), pc(m.total_return_pct)));
    cards.appendChild(card('年化報酬 (CAGR)', m.annualized_return_pct === null ? '--（區間過短）' : fmtPct(m.annualized_return_pct), null, pc(m.annualized_return_pct)));
    cards.appendChild(card('最大回撤 (MDD)', fmtPct(m.max_drawdown_pct), 'Buy & Hold：' + fmtPct(m.benchmark_max_drawdown_pct), cl.down));
    cards.appendChild(card('夏普值', m.sharpe_ratio === null ? '--' : m.sharpe_ratio.toFixed(2), '無風險利率 0%'));
    cards.appendChild(card('勝率', m.win_rate_pct === null ? '--' : m.win_rate_pct.toFixed(1) + '%', '已平倉 ' + m.closed_trades + ' 筆' + (m.total_trades > m.closed_trades ? '（另有持有中部位未計入）' : '')));
    cards.appendChild(card('交易次數', String(m.total_trades), null));
    cards.appendChild(card('Buy & Hold 對照', fmtPct(m.benchmark_return_pct), '期末 ' + fmt(m.benchmark_final_value, 0), pc(m.benchmark_return_pct)));
    var diff = (m.total_return_pct - m.benchmark_return_pct);
    cards.appendChild(card('相對 Buy & Hold', fmtPct(diff), diff >= 0 ? '策略勝出' : '策略落後', pc(diff)));

    $('#bt-equity-panel').hidden = false; $('#bt-price-panel').hidden = false;
    mkBtCharts();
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
    var head = el('tr'); ['進場日', '進場價', '出場日', '出場價', '數量', '損益', '報酬率', '狀態'].forEach(function (h) { head.appendChild(el('th', null, h)); });
    t.appendChild(head);
    if (!r.trades.length) { var e0 = el('tr'); var td = el('td', 'muted', '此區間沒有任何交易'); td.colSpan = 8; e0.appendChild(td); t.appendChild(e0); }
    r.trades.forEach(function (x) {
      var tr = el('tr');
      [x.entry_date, fmt(x.entry_price, p), x.exit_date || '--', x.exit_price === null ? '--' : fmt(x.exit_price, p), fmt(x.size, 2), fmt(x.pnl, 0), fmtPct(x.return_pct), x.status].forEach(function (v, i) {
        var c = el('td', null, v); if (i === 5 || i === 6) c.style.color = x.pnl >= 0 ? cl.up : cl.down; tr.appendChild(c);
      });
      t.appendChild(tr);
    });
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
    function rerenderScheme() { if (state.data) { renderChart(state.data); renderHeader(state.data); } renderList(); }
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
      loadChart(v, { fromSearch: true }).then(function (d) { if (d) $('#search-input').value = ''; });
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
    $('#bt-strategy').addEventListener('change', function () {
      var ma = this.value === 'ma_cross'; $('#bt-params-ma').hidden = !ma; $('#bt-params-rsi').hidden = ma;
    });
    $('#bt-fees').addEventListener('input', function () { state.btFeesDirty = true; });
    $('#bt-form').addEventListener('submit', runBacktest);
  }

  function init() {
    if (!LW) { document.body.insertAdjacentHTML('afterbegin', '<p style="padding:20px;color:#ef5350">無法載入 lightweight-charts（CDN 與本機備援皆失敗）。</p>'); return; }
    var qs = new URLSearchParams(location.search);
    Promise.all([api('/api/config'), api('/api/watchlist')]).then(function (res) {
      state.cfg = res[0]; state.watch = res[1];
      var bt = state.cfg.backtest;
      $('#bt-cash').value = bt.initial_cash; $('#bt-slip').value = bt.slippage; $('#bt-period').value = bt.default_period;
      $('#bt-fast').value = bt.ma_cross.fast_ma; $('#bt-slow').value = bt.ma_cross.slow_ma;
      $('#bt-rsiw').value = bt.rsi_reversion.rsi_window; $('#bt-os').value = bt.rsi_reversion.oversold; $('#bt-ob').value = bt.rsi_reversion.overbought;
      state.tf = (qs.get('tf') || state.cfg.default_timeframe || '1D').toUpperCase();
      $$('#tf-group button').forEach(function (x) { x.classList.toggle('active', x.dataset.tf === state.tf); });
      initCharts(); bind(); renderTabs(); renderList();
      var start = qs.get('symbol') || '2308.TW';
      var ld = loadChart(start);
      loadAllQuotes();
      if (qs.get('view') === 'backtest') { var b = $('.main-tabs .tab[data-view="backtest"]'); b.click(); }
      setInterval(function () { loadQuotes(state.market); }, 5 * 60 * 1000);
      window.__appReady = ld;
    }).catch(function (e) { document.body.insertAdjacentHTML('afterbegin', '<p style="padding:20px;color:#ef5350">初始化失敗：' + e.message + '</p>'); });
  }
  init();
})();
