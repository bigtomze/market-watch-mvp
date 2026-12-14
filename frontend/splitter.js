/* 可拖曳窗格分隔條（TradingView 風格）。
 * MWSplit.attach({ key, mode, panes: [{ el, def, min, flex }] })
 *  - mode 'pair'：分隔條放在相鄰兩窗格之間，拖曳同時調整上下兩格（flex 窗格自動吃掉剩餘空間）。
 *  - mode 'above'：每個窗格下方放一條分隔條，只調整上方窗格高度（適合可捲動的頁面）。
 * 每格有最小高度；雙擊分隔條恢復預設高度；高度存在 localStorage（key）。
 * 圖表本身由 ResizeObserver 呼叫 lightweight-charts 的 chart.resize() 即時重設大小，不會變形。 */
(function () {
  'use strict';
  function load(key) { try { return JSON.parse(localStorage.getItem(key) || '{}') || {}; } catch (e) { return {}; } }
  function save(key, obj) { try { localStorage.setItem(key, JSON.stringify(obj)); } catch (e) { /* ignore */ } }

  function attach(opts) {
    var key = opts.key, mode = opts.mode || 'above', panes = opts.panes;
    var stored = load(key);
    function apply(p) {
      if (p.flex) return;
      var h = stored[p.el.id];
      p.el.style.height = Math.max(p.min, (typeof h === 'number' ? h : p.def)) + 'px';
      p.el.style.flex = 'none';
    }
    panes.forEach(apply);

    function mk(above, below) {
      var s = document.createElement('div');
      s.className = 'splitter';
      s.setAttribute('role', 'separator');
      s.setAttribute('aria-orientation', 'horizontal');
      s.title = '拖曳調整高度；雙擊恢復預設';
      s.dataset.above = above.el.id;
      if (below) s.dataset.below = below.el.id;
      above.el.parentNode.insertBefore(s, above.el.nextSibling);
      var drag = null;
      s.addEventListener('pointerdown', function (ev) {
        if (ev.button !== 0) return;
        ev.preventDefault();
        drag = { y: ev.clientY, a: above.el.getBoundingClientRect().height, b: below ? below.el.getBoundingClientRect().height : 0 };
        s.classList.add('drag'); document.body.classList.add('splitting');
        try { s.setPointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
      });
      s.addEventListener('pointermove', function (ev) {
        if (!drag) return;
        var dy = ev.clientY - drag.y;
        if (mode === 'pair' && below) {
          // 夾住範圍：兩格都不能小於最小高度
          dy = Math.max(dy, above.min - drag.a);
          dy = Math.min(dy, drag.b - below.min);
          if (!above.flex) { above.el.style.height = (drag.a + dy) + 'px'; stored[above.el.id] = Math.round(drag.a + dy); }
          if (!below.flex) { below.el.style.height = (drag.b - dy) + 'px'; stored[below.el.id] = Math.round(drag.b - dy); }
        } else {
          var h = Math.max(above.min, Math.min(above.max || 4000, drag.a + dy));
          above.el.style.height = h + 'px'; stored[above.el.id] = Math.round(h);
        }
      });
      function end(ev) {
        if (!drag) return;
        drag = null; s.classList.remove('drag'); document.body.classList.remove('splitting');
        try { s.releasePointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
        save(key, stored);
        if (opts.onChange) opts.onChange();
      }
      s.addEventListener('pointerup', end);
      s.addEventListener('pointercancel', end);
      s.addEventListener('dblclick', function () {
        [above, below].forEach(function (p) { if (p) { delete stored[p.el.id]; apply(p); } });
        save(key, stored);
        if (opts.onChange) opts.onChange();
      });
      return s;
    }
    var bars = [];
    if (mode === 'pair') { for (var i = 0; i < panes.length - 1; i++) bars.push(mk(panes[i], panes[i + 1])); }
    else panes.forEach(function (p) { bars.push(mk(p, null)); });
    return {
      splitters: bars,
      heights: function () { var o = {}; panes.forEach(function (p) { o[p.el.id] = Math.round(p.el.getBoundingClientRect().height); }); return o; },
      reset: function () { stored = {}; save(key, stored); panes.forEach(apply); }
    };
  }
  window.MWSplit = { attach: attach };
})();
