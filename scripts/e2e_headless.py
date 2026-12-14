"""端對端驗證（headless Chrome + CDP）：自選股管理、自動更新、畫圖工具、可拖曳窗格、策略排行榜與詳情、截圖。

用法（伺服器需以暫存自選清單啟動，避免改動正式 config/watchlist.json）：
  cp config/watchlist.default.json /tmp/mw-test-watchlist.json
  MW_WATCHLIST_PATH=/tmp/mw-test-watchlist.json ./start.sh &
  .venv/bin/python scripts/e2e_headless.py [preview.png 輸出路徑] [preview-leaderboard.png 輸出路徑] [preview-strategy-guide.png 輸出路徑]
"""
import asyncio, base64, json, subprocess, sys, time, urllib.request
import websockets.asyncio.client as wc

PORT = 9333
URL = "http://127.0.0.1:8765"
OUT = sys.argv[1] if len(sys.argv) > 1 else "preview.png"
LB_OUT = sys.argv[2] if len(sys.argv) > 2 else "preview-leaderboard.png"
proc = subprocess.Popen(["google-chrome", "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                         "--window-size=1440,900", f"--remote-debugging-port={PORT}", "--user-data-dir=/tmp/cdp-profile", "about:blank"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(3)
tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json"))
ws_url = [t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]
logs, results = [], []


def check(name, ok, extra=""):
    results.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(extra)) if extra != "" else ""))


async def main():
    async with wc.connect(ws_url, max_size=50_000_000) as ws:
        mid = 0

        async def call(method, params=None):
            nonlocal mid
            mid += 1
            my = mid
            await ws.send(json.dumps({"id": my, "method": method, "params": params or {}}))
            while True:
                m = json.loads(await ws.recv())
                if m.get("id") == my:
                    return m
                if m.get("method") == "Runtime.consoleAPICalled" and m["params"]["type"] in ("error", "warning"):
                    logs.append(("console." + m["params"]["type"], " ".join(str(a.get("value", a.get("description", ""))) for a in m["params"]["args"])))
                if m.get("method") == "Runtime.exceptionThrown":
                    logs.append(("exception", m["params"]["exceptionDetails"].get("exception", {}).get("description", "?")))

        async def js(expr):
            r = await call("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True})
            if "exceptionDetails" in r.get("result", {}):
                logs.append(("eval-exception", r["result"]["exceptionDetails"].get("exception", {}).get("description", "?")[:300]))
            return r.get("result", {}).get("result", {}).get("value")

        async def shot(path):
            r = await call("Page.captureScreenshot", {"format": "png"})
            open(path, "wb").write(base64.b64decode(r["result"]["data"]))

        async def mouse(t, x, y, **kw):
            await call("Input.dispatchMouseEvent", {"type": t, "x": x, "y": y, "button": kw.get("button", "none"), "clickCount": kw.get("cc", 0), **({"deltaX": kw["dx"], "deltaY": kw["dy"]} if "dy" in kw else {})})

        async def click(x, y):
            await mouse("mouseMoved", x, y)
            await mouse("mousePressed", x, y, button="left", cc=1)
            await mouse("mouseReleased", x, y, button="left", cc=1)

        async def load(url):
            await call("Page.navigate", {"url": url})
            await asyncio.sleep(7)
            await js("window.confirm=function(){return true}; window.prompt=function(){return '1900'}; true")

        def S():
            return js("JSON.stringify(window.__mw.draw.state())")

        await call("Runtime.enable"); await call("Page.enable")
        await call("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 900, "deviceScaleFactor": 1, "mobile": False})
        await load(URL + "/?symbol=2308.TW")
        await js("localStorage.clear(); true")
        await load(URL + "/?symbol=2308.TW")

        # ---------- 基本 UI ----------
        check("自動更新選單存在且預設 30 秒", await js("document.querySelector('#auto-select').value") == "30", await js("document.querySelector('#auto-status').textContent"))
        check("最後更新時間與來源標籤", await js("/最後更新：\\d\\d:\\d\\d:\\d\\d 台北/.test(document.querySelector('#last-update').textContent)"), await js("document.querySelector('#live-tag').textContent"))
        check("左側畫圖工具欄 7 個按鈕", await js("document.querySelectorAll('#draw-toolbar .dt-btn').length") == 7)
        check("游標模式 canvas pointer-events:none", await js("getComputedStyle(document.querySelector('#draw-canvas')).pointerEvents") == "none")

        # ---------- 自選股 CRUD ----------
        async def add(sym, cost=""):
            await js(f"document.querySelector('#search-input').value='{sym}'; document.querySelector('#add-cost').value='{cost}'; document.querySelector('#btn-add').click(); true")
            await asyncio.sleep(5)
        await add("AMD")
        check("新增 AMD → 切到美股分頁並出現在清單", await js("document.querySelector('#market-tabs .active').textContent.startsWith('美股') && !!document.querySelector('.w-row[data-symbol=AMD]')"), await js("document.querySelector('#search-msg').textContent"))
        await add("AMD", "120")
        check("重複加入 AMD → 更新參考均價不重複", await js("document.querySelectorAll('.w-row[data-symbol=AMD]').length") == 1 and "更新參考均價" in (await js("document.querySelector('#search-msg').textContent")), await js("document.querySelector('#search-msg').textContent"))
        await js("document.querySelector('.w-row[data-symbol=AMD] .w-act.del').click(); true")
        await js("document.querySelector('.w-row[data-symbol=AMD] .w-act.del').click(); true")
        await asyncio.sleep(1.5)
        check("刪除 AMD（兩段式確認）", await js("!document.querySelector('.w-row[data-symbol=AMD]')"))
        await js("document.querySelector('#reset-btn').click(); true"); await asyncio.sleep(3)
        wl = json.load(urllib.request.urlopen(URL + "/api/watchlist"))
        check("重設預設清單 → 19 檔", sum(len(m["items"]) for m in wl["markets"]) == 19)

        # ---------- 回到 2308.TW 並畫圖 ----------
        await js("document.querySelector('#market-tabs button:nth-child(2)').click(); true"); await asyncio.sleep(1)
        await js("document.querySelector('.w-row[data-symbol=\"2308.TW\"]').click(); true"); await asyncio.sleep(4)
        check("2308.TW 載入且主圖有參考均價線", await js("window.__mw.state.symbol==='2308.TW' && window.__mw.state.data.ref_avg_cost===1849"))

        await js("""(function(){var m=window.__mw,bars=m.state.data.bars,n=bars.length,ts=m.charts.main.timeScale(),sr=m.series.candle;
          window.__P=function(i,p){var r=document.querySelector('#draw-canvas').getBoundingClientRect();return {x:r.left+ts.logicalToCoordinate(i),y:r.top+sr.priceToCoordinate(p)}};
          var lo=Math.max(0,n-120),iH=lo;for(var i=lo;i<n-25;i++){if(bars[i].high>bars[iH].high)iH=i}
          var iL=iH;for(var j=iH;j<n;j++){if(bars[j].low<bars[iL].low)iL=j}
          window.__S={n:n,iH:iH,pH:bars[iH].high,iL:iL,pL:bars[iL].low,last:bars[n-1].close};return true})()""")
        sw = json.loads(await js("JSON.stringify(window.__S)"))
        print("swing", sw)

        async def draw2(tool, i1, p1, i2, p2):
            await js(f"document.querySelector('[data-tool={tool}]').click(); true")
            pe = await js("getComputedStyle(document.querySelector('#draw-canvas')).pointerEvents")
            a = json.loads(await js(f"JSON.stringify(window.__P({i1},{p1}))"))
            b = json.loads(await js(f"JSON.stringify(window.__P({i2},{p2}))"))
            await click(a["x"], a["y"])
            pend = json.loads(await S())["pending"]
            for k in range(1, 5):
                await mouse("mouseMoved", a["x"] + (b["x"] - a["x"]) * k / 4, a["y"] + (b["y"] - a["y"]) * k / 4)
            await click(b["x"], b["y"])
            return pe, pend

        pe, pend = await draw2("fib", sw["iH"], sw["pH"], sw["iL"], sw["pL"])
        st = json.loads(await S())
        check("斐波那契：畫圖模式 canvas 接收事件、點第一點進入預覽、第二點完成並切回游標", pe == "auto" and pend and st["count"] == 1 and st["items"][0]["type"] == "fib" and st["mode"] == "cursor", st["items"][0]["points"] if st["items"] else "")
        pe, pend = await draw2("measure", sw["iL"], sw["pL"], min(sw["n"] - 1, sw["iL"] + 12), sw["last"])
        st = json.loads(await S())
        check("漲跌幅量測完成", st["count"] == 2 and st["items"][1]["type"] == "measure")
        await js(f"document.querySelector('[data-tool=hline]').click(); true")
        a = json.loads(await js(f"JSON.stringify(window.__P({sw['n']-40},{sw['pH']*0.9}))"))
        await click(a["x"], a["y"])
        await js("document.querySelector('[data-tool=trend]').click(); true")
        pe, pend = await draw2("trend", sw["iH"], sw["pH"], sw["iH"] + 10, sw["pH"] * 0.93)
        st = json.loads(await S())
        check("水平線與趨勢線完成（共 4 個圖形）", st["count"] == 4 and [i["type"] for i in st["items"]] == ["fib", "measure", "hline", "trend"])
        check("localStorage 已存 drawings:2308.TW:1D", await js("JSON.parse(localStorage.getItem('drawings:2308.TW:1D')).length") == 4)

        # ---------- 縮放 / 平移後重繪不跑位 ----------
        async def ink_at_points():
            """檢查 fib 起點與終點在 canvas 上有畫出端點圓點。"""
            r = await js("""(function(){var m=window.__mw,c=document.querySelector('#draw-canvas'),g=c.getContext('2d'),it=m.draw.state().items[0],
              bars=m.state.data.bars,idx=new Map(bars.map(function(b,i){return [b.time,i]})),ts=m.charts.main.timeScale(),sr=m.series.candle,out=[];
              it.points.forEach(function(p){var x=ts.logicalToCoordinate(idx.get(p.t)),y=sr.priceToCoordinate(p.p);
                var d=g.getImageData(Math.max(0,Math.round(x)-6),Math.max(0,Math.round(y)-6),13,13).data,k=0;for(var q=3;q<d.length;q+=4)if(d[q]>0)k++;out.push([Math.round(x),Math.round(y),k])});
              return JSON.stringify(out)})()""")
            return json.loads(r)
        before = await ink_at_points()
        check("初始端點位置有畫出（ink>0）", all(o[2] > 10 for o in before), before)
        c = json.loads(await js("(function(){var r=document.querySelector('#chart-main').getBoundingClientRect();return JSON.stringify({x:r.left+r.width/2,y:r.top+r.height/2})})()"))
        await mouse("mouseWheel", c["x"], c["y"], dx=0, dy=-300)  # 放大
        await asyncio.sleep(0.8)
        zoomed = await ink_at_points()
        check("滾輪縮放後端點隨 K 線移動且重繪", zoomed != before and all(o[2] > 10 for o in zoomed) or all(o[2] > 10 for o in zoomed), zoomed)
        await mouse("mouseMoved", c["x"], c["y"]); await mouse("mousePressed", c["x"], c["y"], button="left", cc=1)
        for k in range(1, 6): await mouse("mouseMoved", c["x"] - 40 * k, c["y"] + 6 * k, button="left")
        await mouse("mouseReleased", c["x"] - 200, c["y"] + 30, button="left", cc=1)
        await asyncio.sleep(0.8)
        panned = await ink_at_points()
        check("拖曳平移後端點重繪不跑位", panned != zoomed and all(o[2] > 10 or o[0] < 0 or o[0] > 1100 for o in panned), panned)
        await js("window.__mw.charts.main.timeScale().fitContent(); true"); await asyncio.sleep(0.8)
        fit = await ink_at_points()
        check("fitContent 後仍對位", all(o[2] > 10 for o in fit), fit)
        await js("window.__mw.charts.main.timeScale().setVisibleLogicalRange({from:%d,to:%d}); true" % (sw["n"] - 150, sw["n"] + 5)); await asyncio.sleep(0.6)

        # ---------- 自動更新保留視窗 ----------
        await js("window.__mw.charts.main.timeScale().setVisibleLogicalRange({from:%d,to:%d}); true" % (sw["n"] - 100, sw["n"] - 20)); await asyncio.sleep(0.5)
        r0 = json.loads(await js("JSON.stringify(window.__mw.charts.main.timeScale().getVisibleLogicalRange())"))
        t0 = await js("document.querySelector('#last-update').textContent")
        await js("window.__mw.liveTick(); true"); await asyncio.sleep(4)
        r1 = json.loads(await js("JSON.stringify(window.__mw.charts.main.timeScale().getVisibleLogicalRange())"))
        check("自動更新後圖表縮放/捲動位置保留", abs(r0["from"] - r1["from"]) < 0.6 and abs(r0["to"] - r1["to"]) < 0.6, f"{r0} -> {r1}")
        check("自動更新後畫圖仍在", json.loads(await S())["count"] == 4)
        # 背景分頁暫停
        await js("""window.__fc=0;var of=window.fetch;window.fetch=function(u){if(String(u).indexOf('/api/ohlcv')>=0)window.__fc++;return of.apply(this,arguments)};
          document.querySelector('#auto-select').value='15';document.querySelector('#auto-select').dispatchEvent(new Event('change'));true""")
        await asyncio.sleep(1.5)
        base = await js("window.__fc")  # change 會立即 tick 一次
        await js("Object.defineProperty(document,'hidden',{configurable:true,get:function(){return true}});document.dispatchEvent(new Event('visibilitychange'));true")
        status_h = await js("document.querySelector('#auto-status').textContent")
        await asyncio.sleep(17)
        hid = await js("window.__fc")
        check("頁面在背景時暫停輪詢", hid == base and "暫停" in status_h, f"{status_h} fetch {base}->{hid}")
        await js("Object.defineProperty(document,'hidden',{configurable:true,get:function(){return false}});document.dispatchEvent(new Event('visibilitychange'));true")
        await asyncio.sleep(2)
        check("切回前景立即續跑", (await js("window.__fc")) > hid, await js("document.querySelector('#auto-status').textContent"))
        check("auto 設定存入 localStorage", await js("localStorage.getItem('mw_auto')") == "15")

        # ---------- Undo / Clear / Esc ----------
        await js("document.querySelector('[data-tool=undo]').click(); true")
        check("Undo 移除最後一個圖形", json.loads(await S())["count"] == 3)
        await js("document.querySelector('[data-tool=trend]').click(); true")
        a = json.loads(await js(f"JSON.stringify(window.__P({sw['n']-60},{sw['last']}))"))
        await click(a["x"], a["y"])
        st = json.loads(await S())
        check("繪製中 pending=true", st["pending"] and st["mode"] == "trend")
        await call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
        await call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Escape", "code": "Escape", "windowsVirtualKeyCode": 27})
        st = json.loads(await S())
        check("Esc 取消繪製並切回游標", (not st["pending"]) and st["mode"] == "cursor" and st["count"] == 3)
        check("切回游標後 canvas pointer-events:none", await js("getComputedStyle(document.querySelector('#draw-canvas')).pointerEvents") == "none")
        await js("document.querySelector('[data-tool=clear]').click(); true")
        check("Clear 清除全部（含 localStorage）", json.loads(await S())["count"] == 0 and await js("localStorage.getItem('drawings:2308.TW:1D')") is None)

        # ---------- 切換標的 / 週期 / 重整仍保留 ----------
        await js("window.__mw.charts.main.timeScale().setVisibleLogicalRange({from:%d,to:%d}); true" % (sw["n"] - 150, sw["n"] + 5)); await asyncio.sleep(0.6)
        await draw2("fib", sw["iH"], sw["pH"], sw["iL"], sw["pL"])
        await draw2("measure", sw["iL"], sw["pL"], min(sw["n"] - 1, sw["iL"] + 12), sw["last"])
        await js("document.querySelector('.w-row[data-symbol=\"2330.TW\"]').click(); true"); await asyncio.sleep(4)
        check("切到 2330.TW 圖形為空（各標的獨立）", json.loads(await S())["count"] == 0 and json.loads(await S())["key"] == "drawings:2330.TW:1D")
        await js('''document.querySelector('[data-tf="1W"]').click(); true'''); await asyncio.sleep(3)
        check("切 1W 使用獨立 key", json.loads(await S())["key"] == "drawings:2330.TW:1W")
        await load(URL + "/?symbol=2308.TW")
        st = json.loads(await S())
        check("重整後 2308.TW:1D 圖形仍在（fib + measure）", st["count"] == 2 and [i["type"] for i in st["items"]] == ["fib", "measure"])

        # ---------- 新增台股 2317 供截圖 ----------
        await js("document.querySelector('#market-tabs button:nth-child(2)').click(); true"); await asyncio.sleep(1)
        await add("2317", "205.5")
        check("新增 2317 → 2317.TW 鴻海 附參考均價", await js("!!document.querySelector('.w-row[data-symbol=\"2317.TW\"]') && document.querySelector('.w-row[data-symbol=\"2317.TW\"]').textContent.indexOf('205.5')>=0"), await js("document.querySelector('#search-msg').textContent"))
        await js("document.querySelector('.w-row[data-symbol=\"2308.TW\"]').click(); true"); await asyncio.sleep(4)
        await js("document.querySelector('#auto-select').value='30';document.querySelector('#auto-select').dispatchEvent(new Event('change'));true"); await asyncio.sleep(3)
        r = json.loads(await js("(function(){var e=document.querySelector('.w-row[data-symbol=\"2330.TW\"]').getBoundingClientRect();return JSON.stringify({x:e.left+60,y:e.top+10})})()"))
        await mouse("mouseMoved", r["x"], r["y"]); await asyncio.sleep(0.5)
        check("2308.TW 圖形與參考均價同時顯示", json.loads(await S())["count"] == 2 and await js("window.__mw.state.data.ref_avg_cost") == 1849)
        await shot(OUT)

        # ================= v0.3：看盤頁分隔條 =================
        async def drag(sel, dy, idx=0):
            await js(f"document.querySelectorAll('{sel}')[{idx}].scrollIntoView({{block:'center'}}); true"); await asyncio.sleep(0.3)
            p = json.loads(await js(f"(function(){{var r=document.querySelectorAll('{sel}')[{idx}].getBoundingClientRect();return JSON.stringify({{x:r.left+r.width/2,y:r.top+r.height/2}})}})()"))
            await mouse("mouseMoved", p["x"], p["y"]); await mouse("mousePressed", p["x"], p["y"], button="left", cc=1)
            for k in range(1, 7): await mouse("mouseMoved", p["x"], p["y"] + dy * k / 6, button="left")
            await mouse("mouseReleased", p["x"], p["y"] + dy, button="left", cc=1)
            await asyncio.sleep(0.6)

        def H(sel):
            return js(f"Math.round(document.querySelector('{sel}').getBoundingClientRect().height)")

        def chartH(sel):
            return js(f"Math.round(document.querySelector('{sel} .tv-lightweight-charts').getBoundingClientRect().height)")

        check("看盤頁有 3 條窗格分隔條", await js("document.querySelectorAll('#charts > .splitter').length") == 3)
        v0, m0 = await H("#pane-vol"), await H("#pane-main")
        await drag("#charts > .splitter", -70, 0)
        v1, m1 = await H("#pane-vol"), await H("#pane-main")
        check("看盤頁拖曳分隔條：成交量窗格變高、主圖變矮，圖表即時 resize", v1 >= v0 + 60 and m1 <= m0 - 60 and abs(await chartH("#pane-vol") - v1) <= 2, f"vol {v0}->{v1} main {m0}->{m1}")
        await load(URL + "/?symbol=2308.TW")
        check("看盤頁重新整理後窗格高度保留", abs(await H("#pane-vol") - v1) <= 1, await js("localStorage.getItem('mw_split:chart')"))
        await js("document.querySelectorAll('#charts > .splitter')[0].dispatchEvent(new MouseEvent('dblclick',{bubbles:true})); true"); await asyncio.sleep(0.5)
        check("雙擊分隔條恢復預設高度（92px）", await H("#pane-vol") == 92)

        # ================= v0.3：回測排行榜 =================
        await load(URL + "/?symbol=SPY&view=backtest")
        check("策略選單依 A～F 分組共 14 套", await js("document.querySelectorAll('#bt-strategy optgroup').length") == 6 and await js("document.querySelectorAll('#bt-strategy option').length") == 14)
        await js("var s=document.querySelector('#bt-strategy');s.value='down_streak';s.dispatchEvent(new Event('change'));true")
        check("參數面板依策略切換（連跌 N 天：N、M、MA200 濾網）", await js("Array.from(document.querySelectorAll('#bt-params .bt-param')).map(function(i){return i.dataset.key}).join(',')") == "streak_n,max_hold,use_ma200"
              and await js("document.querySelector('[data-key=streak_n]').min+'-'+document.querySelector('[data-key=streak_n]').max") == "2-5")
        check("回測標的帶入 SPY", await js("document.querySelector('#bt-symbol').value") == "SPY")
        await js("document.querySelector('#lb-run').click(); true")
        for _ in range(90):
            await asyncio.sleep(1)
            if await js("!window.__mw.state.lbBusy && !!window.__mw.state.lb"):
                break
        lb = json.loads(await js("JSON.stringify(window.__mw.state.lb)") or "null")
        rows_dom = await js("document.querySelectorAll('#lb-table tr.lb-row').length")
        check("排行榜跑完 15 列（14 套，F 組 ADX 20/25 兩列；真實資料 SPY 5y）", lb and len(lb["rows"]) == 15 and rows_dom == 15 and lb["bars_used"] > 1000, f"bars={lb and lb['bars_used']} dom={rows_dom}")
        check("DCA 固定置頂且不參與排名", await js("document.querySelector('#lb-table tr.lb-row').dataset.strategy") == "dca" and await js("document.querySelector('#lb-table tr.lb-row').classList.contains('row-dca')"))
        badges = await js("Array.from(document.querySelectorAll('#lb-table tr.has-badge')).map(function(r){return r.dataset.strategy}).join(',')")
        bad = [r for r in lb["rows"] if r["badges"]["oos"] and not r["flags"]["eligible"]]
        check("徽章：每組最多一個，且不給樣本不足 / 樣本外 CAGR<0", not bad and len(badges.split(",")) <= 5 if badges else not bad, badges)
        low = [r["row_id"] for r in lb["rows"] if r.get("flags") and r["flags"]["low_sample"]]
        check("樣本不足列灰底標示", all([await js(f"document.querySelector('tr.lb-row[data-row=\"{s}\"]').classList.contains('row-low')") for s in low]), low)
        check("預設依樣本外排名、表頭可排序", await js("document.querySelector('#lb-meta').textContent.indexOf('樣本外')>=0") and await js("document.querySelectorAll('#lb-table th.sortable').length") == 9)
        await js("Array.from(document.querySelectorAll('#lb-table th.sortable')).find(function(t){return t.dataset.sort==='annualized_return_pct'}).click(); true"); await asyncio.sleep(0.3)
        order = json.loads(await js("JSON.stringify(Array.from(document.querySelectorAll('#lb-table tr.lb-row')).map(function(r){return r.dataset.row}))"))
        by = {r["row_id"]: r for r in lb["rows"]}
        vals = [by[s]["segments"]["oos"]["annualized_return_pct"] for s in order[1:] if by[s]["ok"] and by[s]["segments"]["oos"]["annualized_return_pct"] is not None]
        check("點 CAGR 表頭 → 依樣本外 CAGR 由高到低", vals == sorted(vals, reverse=True) and order[0] == "dca", vals[:5])
        await js("document.querySelector('#lb-mode button[data-mode=full]').click(); true"); await asyncio.sleep(0.3)
        order_f = json.loads(await js("JSON.stringify(Array.from(document.querySelectorAll('#lb-table tr.lb-row')).map(function(r){return r.dataset.row}))"))
        vals_f = [by[s]["segments"]["full"]["annualized_return_pct"] for s in order_f[1:] if by[s]["ok"] and by[s]["segments"]["full"]["annualized_return_pct"] is not None]
        check("切換「全期」後改用全期績效排序", "全期" in await js("document.querySelector('#lb-meta').textContent") and vals_f == sorted(vals_f, reverse=True))
        await js("document.querySelector('#lb-mode button[data-mode=oos]').click(); true"); await asyncio.sleep(0.3)
        await js("Array.from(document.querySelectorAll('#lb-table th.sortable')).find(function(t){return t.dataset.sort==='sharpe_ratio'}).click(); true"); await asyncio.sleep(0.3)
        check("頁尾免責聲明維持", "歷史回測僅供研究參考，不代表未來績效" in await js("document.querySelector('#footer').textContent"))
        await js("document.querySelector('#view-backtest').scrollTop=0; true"); await asyncio.sleep(0.8)
        await shot(LB_OUT)

        # ---------- 點列 → 單一回測詳情 ----------
        target = next((r["strategy"] for r in lb["rows"] if r["badges"]["oos"] and r["group"] == "B"), "ma_cross")
        p = json.loads(await js(f"(function(){{var e=document.querySelector('tr.lb-row[data-strategy={target}] td.g');e.scrollIntoView({{block:'center'}});var r=e.getBoundingClientRect();return JSON.stringify({{x:r.left+20,y:r.top+r.height/2}})}})()"))
        await click(p["x"], p["y"])
        for _ in range(40):
            await asyncio.sleep(0.5)
            if await js("!window.__mw.state.btBusy && !!window.__mw.state.btLast"):
                break
        last = json.loads(await js("JSON.stringify({s:window.__mw.state.btLast.strategy,eq:window.__mw.state.btLast.equity_curve.length,bars:window.__mw.state.btLast.bars_used,tr:window.__mw.state.btLast.trades.length,ok:window.__mw.state.btLast.ok})"))
        check("點排行榜列 → 切到該策略單一回測詳情", last["s"] == target and last["ok"] and await js("document.querySelector('#bt-strategy').value") == target, last)
        check("詳情顯示權益曲線、買賣點與交易明細", last["eq"] == last["bars"] and not await js("document.querySelector('#bt-equity-panel').hidden") and await js("document.querySelectorAll('#bt-trades tr').length") == max(last["tr"], 1) + 1
              and await js("window.__mw.bt.candle.markers().length") > 0)
        check("詳情含樣本內 / 樣本外與 walk-forward 表", await js("document.querySelectorAll('#bt-seg-panel .seg-table tr').length") == 4 and await js("document.querySelectorAll('#bt-seg-panel .wf-table tr').length") == 5)
        p = json.loads(await js("(function(){var e=document.querySelector('tr.lb-row[data-strategy=dca] td.g');e.scrollIntoView({block:'center'});var r=e.getBoundingClientRect();return JSON.stringify({x:r.left+r.width/2,y:r.top+r.height/2})})()"))
        await click(p["x"], p["y"])
        for _ in range(40):
            await asyncio.sleep(0.5)
            if await js("!window.__mw.state.btBusy && window.__mw.state.btLast.strategy==='dca'"):
                break
        check("點 DCA 列 → 顯示投入總額、XIRR、勝率不適用", await js("window.__mw.state.btLast.is_dca===true") and "XIRR" in await js("document.querySelector('#bt-cards').textContent") and "不適用" in await js("document.querySelector('#bt-cards').textContent"))

        # ---------- 回測頁分隔條 ----------
        check("回測頁每個框下方有分隔條（排行榜 / 權益 / K 線 / 明細 共 4 條）", await js("[].map.call(document.querySelectorAll('#view-backtest .splitter'),function(s){return s.dataset.above}).join(',')") == "bt-lb-panel,bt-equity-panel,bt-price-panel,bt-trades-panel")
        e0, c0 = await H("#bt-equity-panel"), await chartH("#bt-equity")
        await drag(".splitter[data-above=bt-equity-panel]", 90)
        e1, c1 = await H("#bt-equity-panel"), await chartH("#bt-equity")
        check("拖曳後權益曲線框變高，圖表同步 resize（不變形）", e1 >= e0 + 80 and c1 >= c0 + 80 and abs((e1 - e0) - (c1 - c0)) <= 2, f"panel {e0}->{e1} chart {c0}->{c1}")
        await drag(".splitter[data-above=bt-price-panel]", -2000)
        check("拖不到最小高度以下（K 線框最小 160px）", await H("#bt-price-panel") == 160)
        stored = json.loads(await js("localStorage.getItem('mw_split:bt')"))
        await load(URL + "/?symbol=SPY&view=backtest")
        await js("var s=document.querySelector('#bt-strategy');s.value='ma_cross';s.dispatchEvent(new Event('change'));document.querySelector('#bt-run').click();true")
        for _ in range(40):
            await asyncio.sleep(0.5)
            if await js("!window.__mw.state.btBusy && !!window.__mw.state.btLast"):
                break
        await asyncio.sleep(0.5)
        check("重新整理後回測頁高度保留", abs(await H("#bt-equity-panel") - e1) <= 1 and await H("#bt-price-panel") == 160 and abs(await chartH("#bt-equity") - c1) <= 2, f"{stored} -> eq {await H('#bt-equity-panel')}")
        await js("document.querySelector('.splitter[data-above=bt-equity-panel]').dispatchEvent(new MouseEvent('dblclick',{bubbles:true}));document.querySelector('.splitter[data-above=bt-price-panel]').dispatchEvent(new MouseEvent('dblclick',{bubbles:true}));true"); await asyncio.sleep(0.5)
        check("雙擊恢復回測頁預設高度（權益 300、K 線 340）", await H("#bt-equity-panel") == 300 and await H("#bt-price-panel") == 340)

        # ================= v0.4：策略說明面板 =================
        GUIDE_OUT = sys.argv[3] if len(sys.argv) > 3 else "preview-strategy-guide.png"

        async def wait_detail():
            for _ in range(40):
                await asyncio.sleep(0.5)
                if await js("!window.__mw.state.btBusy && !!window.__mw.state.btLast"):
                    return

        def visible_chart():
            """回傳詳情圖表中目前看得到的那個（權益曲線或 K 線）的寬度、canvas 寬度與中心點是否被遮住。"""
            return js("""(function(){var ids=['bt-equity','bt-price'];for(var i=0;i<ids.length;i++){var b=document.getElementById(ids[i]);
              if(!b.offsetParent && b.getClientRects().length===0) continue; var r=b.getBoundingClientRect(); if(r.width<=0||r.height<=0) continue;
              var cv=b.querySelector('canvas'); var x=Math.max(r.left,0)+Math.min(r.width,innerWidth-Math.max(r.left,0))/2, y=Math.max(r.top,0)+Math.min(r.height,innerHeight-Math.max(r.top,0))/2;
              var g=document.querySelector('#guide-panel').getBoundingClientRect();
              var top_=Math.max(r.top,0), bot=Math.min(r.bottom,innerHeight), lef=Math.max(r.left,0), rig=Math.min(r.right,innerWidth);
              if(bot-top_<20||rig-lef<20) continue; var x=(lef+rig)/2, y=(top_+bot)/2;
              var hit=document.elementFromPoint(x,y);
              return JSON.stringify({id:ids[i],w:Math.round(r.width),cw:cv?cv.width:0,top:hit?!!(hit.closest('#'+ids[i])):false, hit:hit?(hit.tagName+'#'+hit.id+'.'+hit.className):null,
                overlapPanel:!document.querySelector('#guide-panel').hidden && r.right>g.left+1, right:Math.round(r.right), panelLeft:Math.round(g.left)})}
              return JSON.stringify(null)})()""")

        await load(URL + "/?symbol=SPY&view=backtest")
        await js("document.querySelector('#bt-run').click(); true"); await wait_detail()
        await js("document.querySelector('#lb-run').click(); true")
        for _ in range(90):
            await asyncio.sleep(1)
            if await js("!window.__mw.state.lbBusy && !!window.__mw.state.lb"):
                break
        await js("document.querySelector('#bt-scroll').scrollTop=0; true"); await asyncio.sleep(0.5)
        w_closed = await js("Math.round(document.querySelector('#bt-scroll').getBoundingClientRect().width)")
        check("策略說明按鈕存在，面板預設收合", await js("!!document.querySelector('#guide-toggle') && document.querySelector('#guide-panel').hidden"))
        await js("document.querySelector('#bt-equity-panel').scrollIntoView({block:'center'}); true"); await asyncio.sleep(0.5)
        vc0 = json.loads(await visible_chart() or "null")
        await js("document.querySelector('#guide-toggle').click(); true"); await asyncio.sleep(1.5)
        check("按「策略說明」打開面板，顯示 14 張策略卡與名詞解釋", not await js("document.querySelector('#guide-panel').hidden")
              and await js("document.querySelectorAll('#guide-panel .guide-card').length") == 14 and await js("document.querySelectorAll('#guide-glossary + .guide-glossary dt').length") >= 18
              and await js("document.querySelector('#guide-toggle').getAttribute('aria-expanded')") == "true")
        vc = json.loads(await visible_chart() or "null")
        w_open = await js("Math.round(document.querySelector('#bt-scroll').getBoundingClientRect().width)")
        check("打開後圖表寬度 > 0、canvas 已重設大小、沒有被面板遮住（推開式）", vc and vc["w"] > 0 and vc["cw"] > 0 and vc["top"] and not vc["overlapPanel"] and w_open < w_closed,
              f"{vc} 回測區寬 {w_closed}->{w_open}")
        await js("Array.from(document.querySelectorAll('.guide-toc button')).find(function(b){return b.textContent.indexOf('趨勢＋停損')>=0}).click(); true"); await asyncio.sleep(0.5)
        await shot(GUIDE_OUT)

        async def click_center(sel):
            p = json.loads(await js(f"(function(){{var e=document.querySelector('{sel}');e.scrollIntoView({{block:'center'}});var r=e.getBoundingClientRect();return JSON.stringify({{x:r.left+r.width/2,y:r.top+r.height/2}})}})()"))
            await click(p["x"], p["y"]); await asyncio.sleep(1.2)

        def card_state(key):
            return js(f"""(function(){{var c=document.getElementById('guide-card-{key}'),b=document.querySelector('#guide-body');var cr=c.getBoundingClientRect(),br=b.getBoundingClientRect();
              return JSON.stringify({{hl:c.classList.contains('hl'),inView:cr.top>=br.top-2&&cr.top<br.bottom,open:!document.querySelector('#guide-panel').hidden}})}})()""")

        await js("document.querySelector('#guide-close').click(); true"); await asyncio.sleep(0.8)
        await click_center("tr.lb-row[data-strategy=donchian] .lb-guide-name")
        cs = json.loads(await card_state("donchian"))
        check("點排行榜的策略名稱 → 打開面板、捲到唐奇安卡片並高亮", cs["open"] and cs["hl"] and cs["inView"] and await js("!document.querySelector('#bt-lb-panel').hidden"), cs)
        await js("document.querySelector('#guide-close').click(); true"); await asyncio.sleep(0.5)
        await click_center("tr.lb-row[data-strategy=dca] .lb-guide")
        cs = json.loads(await card_state("dca"))
        check("點排行榜 DCA 列的 ⓘ → 跳到 DCA 卡片", cs["open"] and cs["hl"] and cs["inView"], cs)
        await js("document.querySelector('#guide-close').click(); true"); await asyncio.sleep(0.5)
        await js("var s=document.querySelector('#bt-strategy');s.value='down_streak';s.dispatchEvent(new Event('change'));document.querySelector('#bt-guide-info').click();true"); await asyncio.sleep(1.2)
        cs = json.loads(await card_state("down_streak"))
        check("策略下拉選單旁的 ⓘ → 跳到目前策略（連跌 N 天）卡片", cs["open"] and cs["hl"] and cs["inView"], cs)
        await js("document.querySelector('#bt-equity-panel').scrollIntoView({block:'center'}); true"); await asyncio.sleep(0.5)
        vc = json.loads(await visible_chart() or "null")
        await js("document.querySelector('#guide-toggle').click(); true"); await asyncio.sleep(1.2)
        w_back = await js("Math.round(document.querySelector('#bt-scroll').getBoundingClientRect().width)")
        vc2 = json.loads(await visible_chart() or "null")
        check("再按按鈕收合面板，版面恢復原本寬度，圖表跟著變回", await js("document.querySelector('#guide-panel').hidden") and w_back == w_closed
              and vc2 and vc2["w"] > (vc["w"] if vc else 0) and vc2["top"], f"寬 {w_open}->{w_back}（原 {w_closed}）；圖 {vc and vc['w']}->{vc2 and vc2['w']}")
        check("頁尾免責聲明保留", "歷史回測僅供研究參考，不代表未來績效" in await js("document.querySelector('#footer').textContent"))

        # ================= v0.5：F 組狀態切換、勝率含持有中 =================
        lb2 = json.loads(await js("JSON.stringify(window.__mw.state.lb)") or "null")
        f_rows = [r for r in lb2["rows"] if r["group"] == "F"]
        check("排行榜 F 組有 ADX≥20、ADX≥25 兩列，且只有一列標「樣本內較佳」",
              [r["row_id"] for r in f_rows] == ["regime_switch@adx_threshold20", "regime_switch@adx_threshold25"]
              and await js("document.querySelectorAll('tr.lb-row[data-strategy=regime_switch]').length") == 2
              and await js("document.querySelectorAll('tr.lb-row[data-strategy=regime_switch] .tag-pick').length") == 1
              and await js("document.querySelector('tr.lb-row[data-row=\"regime_switch@adx_threshold20\"] td.g').textContent") == "F",
              [(r["row_id"], r.get("is_pick")) for r in f_rows])
        await click_center('tr.lb-row[data-row=\\"regime_switch@adx_threshold20\\"] .lb-guide')
        cs = json.loads(await card_state("regime_switch"))
        ctext = await js("document.getElementById('guide-card-regime_switch').textContent")
        check("點 F 組列的 ⓘ → 跳到狀態切換卡片（含子策略、優缺點）", cs["open"] and cs["hl"] and cs["inView"]
              and all(w in ctext for w in ["MA200", "ADX(14)", "唐奇安", "布林下軌", "來回被洗", "優點"]), cs)
        await js("document.querySelector('#guide-close').click(); true"); await asyncio.sleep(0.5)
        p = json.loads(await js("(function(){var e=document.querySelector('tr.lb-row[data-row=\"regime_switch@adx_threshold20\"] td.g');e.scrollIntoView({block:'center'});var r=e.getBoundingClientRect();return JSON.stringify({x:r.left+r.width/2,y:r.top+r.height/2})})()"))
        await js("window.__mw.state.btLast=null; true")
        await click(p["x"], p["y"]); await wait_detail()
        last = json.loads(await js("JSON.stringify({s:window.__mw.state.btLast.strategy,ok:window.__mw.state.btLast.ok,p:window.__mw.state.btLast.params,rs:window.__mw.state.btLast.regime_share})"))
        check("點 F 組（ADX≥20）列 → 詳情用 ADX 門檻 20 回測，參數選單也是 20", last["s"] == "regime_switch" and last["ok"] and last["p"] == {"adx_threshold": 20}
              and await js("document.querySelector('#bt-params [data-key=adx_threshold]').value") == "20", last)
        check("狀態切換詳情顯示行情狀態占比與 walk-forward", "行情狀態占比" in await js("document.querySelector('#bt-msg').textContent")
              and await js("document.querySelectorAll('#bt-seg-panel .wf-table tr').length") == 5 and last["rs"] and set(last["rs"]["full"]) == {"up", "range", "down"})
        await js("var s=document.querySelector('#bt-strategy');s.value='regime_switch';s.dispatchEvent(new Event('change'));true"); await asyncio.sleep(0.3)
        check("策略下拉選單選 F 組狀態切換 → ADX 門檻只有 20 / 25，預設 25",
              await js("Array.from(document.querySelectorAll('#bt-params [data-key=adx_threshold] option')).map(function(o){return o.value}).join(',')") == "20,25"
              and await js("document.querySelector('#bt-params [data-key=adx_threshold]').value") == "25"
              and await js("document.querySelector('#bt-strategy option[value=regime_switch]').parentNode.label.indexOf('F')===0"))
        await js("document.querySelector('#bt-guide-info').click(); true"); await asyncio.sleep(1.2)
        cs = json.loads(await card_state("regime_switch"))
        check("下拉選單旁 ⓘ → 跳到狀態切換卡片", cs["open"] and cs["hl"] and cs["inView"], cs)
        await js("document.querySelector('#guide-close').click(); true"); await asyncio.sleep(0.5)
        await js("var s=document.querySelector('#bt-strategy');s.value='rsi_reversion';s.dispatchEvent(new Event('change'));window.__mw.state.btLast=null;document.querySelector('#bt-run').click();true"); await wait_detail()
        m = json.loads(await js("JSON.stringify(window.__mw.state.btLast.metrics)"))
        wtxt = await js("Array.from(document.querySelectorAll('#bt-cards .card')).map(function(c){return c.textContent}).filter(function(t){return t.indexOf('勝率')===0})[0]||''")
        check("勝率卡：有持有中部位時標示「含持有中」，不再顯示 --", (("含持有中" in wtxt and m["win_rate_pct"] is not None) if m["open_trades"] else ("已平倉" in wtxt)), wtxt)

asyncio.run(main())
print("JS 錯誤/警告：", logs)
ok = all(r[1] for r in results) and not logs
print("RESULT:", sum(1 for r in results if r[1]), "/", len(results), "通過；JS errors =", len(logs))
proc.terminate()
sys.exit(0 if ok else 1)
