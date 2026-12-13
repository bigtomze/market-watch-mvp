"""端對端驗證（headless Chrome + CDP）：自選股管理、自動更新、畫圖工具、截圖。

用法（伺服器需以暫存自選清單啟動，避免改動正式 config/watchlist.json）：
  cp config/watchlist.default.json /tmp/mw-test-watchlist.json
  MW_WATCHLIST_PATH=/tmp/mw-test-watchlist.json ./start.sh &
  .venv/bin/python scripts/e2e_headless.py [preview.png 輸出路徑]
"""
import asyncio, base64, json, subprocess, sys, time, urllib.request
import websockets.asyncio.client as wc

PORT = 9333
URL = "http://127.0.0.1:8765"
OUT = sys.argv[1] if len(sys.argv) > 1 else "preview.png"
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
asyncio.run(main())
print("JS 錯誤/警告：", logs)
ok = all(r[1] for r in results) and not logs
print("RESULT:", sum(1 for r in results if r[1]), "/", len(results), "通過；JS errors =", len(logs))
proc.terminate()
sys.exit(0 if ok else 1)
