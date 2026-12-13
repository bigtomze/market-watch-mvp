# 三市場看盤與回測（MVP 第一階段）

TradingView 風格的深色看盤網頁，涵蓋 **美股 (US)**、**台股 (TW)**、**加密貨幣 (Crypto)**。
只做 **看盤、技術指標、異常警示、策略回測**；**不含任何真實下單或券商交易 API**，亦非投資建議。
時間標示統一使用 `Asia/Taipei`（UTC+8）。

![preview](preview.png)

## 快速開始

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt   # 或 uv pip install --python .venv/bin/python -r requirements.txt
./start.sh                                   # 預設 http://127.0.0.1:8765（可用 PORT / HOST 覆寫）
.venv/bin/pytest -v                          # 單元與 API 測試（不連網）
```

需要 Python 3.10+（已在 3.13 實測 vectorbt 可正常安裝與執行）。

## 功能

> v0.2 新增：**自選股管理（後端持久化）**、**自動更新 / 近即時報價**、**左側畫圖工具欄**，見下方各節。

- **看盤圖表**：lightweight-charts v4.2.0（CDN，附本機備援 `frontend/vendor/`）互動 K 線，滾輪縮放、拖曳平移、十字游標顯示 OHLCV 與單根漲跌幅。
  - 週期：`1H`（近 60 天）、`1D`（近 1 年，預設）、`1W`（近 3 年）、`1M`（近 5 年）。
  - 主圖：MA5 / MA20 / MA60（預設開）、布林通道 BB(20, 2)（預設關）、持股「參考均價」虛線（`ref_avg_cost`）。
  - 副圖：成交量 + Vol MA20、RSI(14)（70/30 參考線）、MACD(12, 26, 9)（DIF / DEA / 柱狀體），時間軸與十字游標連動。
  - 漲跌色彩：美股/加密「綠漲紅跌」、台股「紅漲綠跌」，依市場自動切換，也可一鍵手動切換。
- **異常警示**（掃描最新「已收盤」K 線，顯示於警示面板與自選清單標籤）：量增（> 2 × Vol MA20）、MA5 與 MA20 黃金/死亡交叉、RSI ≥ 70 或 ≤ 30、收盤突破布林上/下軌。
- **自選清單**：美股／台股／加密貨幣三頁籤，批次非同步載入最新價與漲跌幅（hover 顯示報價來源與時間）。輸入框可「🔍 查詢」任意代號（`2330` → `2330.TW`、`3363` → `3363.TWO`、`AAPL`、`BTC-USD`），或「＋ 加入自選」（可選填參考均價）；每列 hover 顯示 ✎（改參考均價）與 ×（刪除，需再按一次確認）；底部「↺ 重設預設清單」（有確認提示）。

### 自選股管理（持久化）

- `config/watchlist.default.json`：不可變預設清單（19 檔）。`config/watchlist.json`：使用者清單，所有新增 / 刪除 / 改均價都會寫回此檔（原子寫入），重開網頁或重啟伺服器都會保留；檔案遺失或毀損會自動由預設重建。環境變數 `MW_WATCHLIST_PATH` 可改用其他路徑（測試 / 試用時避免改動正式檔）。
- 新增時台股純數字（`2317`、`3363`）由 twstock 判斷 `.TW` / `.TWO` 並帶入中文名稱；市場分類以後綴規則為準（`.TW`/`.TWO` → TW、`-USD` → CRYPTO、其餘 → US，沒有明確後綴時才參考前端帶的 `market`）；新增前會實際抓一次資料驗證代號；已存在則不重複加入（有帶 `ref_avg_cost` 就更新均價）。

### 自動更新與近即時報價

- 工具列「自動更新」可選 關閉 / 15 / 30 / 60 秒（預設 30 秒，記在 localStorage `mw_auto`），顯示「最後更新 HH:MM:SS 台北」與來源標籤（Binance / twstock / yfinance）。頁面在背景（`document.hidden`）時暫停輪詢，切回前景立即補一次。
- 自動更新不會重設圖表：更新前記下 `getVisibleLogicalRange()`，更新後還原（停在最右側時會跟著新 K 線）；畫圖與指標開關不受影響。
- 報價來源（後端 `backend/realtime_service.py`，短 TTL 快取 12 秒，`refresh=true` 略過）：
  - 加密貨幣：先直連 Binance 公開 API（`/api/v3/ticker/24hr`，timeout 3 秒，免 key）；網路錯誤 / 451 / 無此交易對 → 退回 yfinance；失敗後冷卻 60 秒直接走 yfinance，避免每次都等逾時。
  - 台股：盤中（週一至週五 09:00–13:35）才呼叫 `twstock.realtime`（多檔合併為一次請求、4 秒逾時保護，需 `success` 且 `latest_trade_price` 不是 `"-"`）；非盤中 / 無成交價 / 失敗 → 退回 yfinance。
  - 美股：yfinance `fast_info`（失敗再用最新 1 分 K），短 TTL 快取。
  - `GET /api/quote?symbol=` 回傳 `source`、`updated_at`（台北時間）、`fallback_reason`、`attempts`；`/api/quotes?live=true` 與 `/api/ohlcv?live=true` 會把即時價合併進**最後一根未收盤 K 線**（只改 close、必要時擴張 high/low；已收盤或價格與收盤相差超過 2 倍 / 低於 0.5 倍則不合併；快取的歷史 K 線不受影響），並在 `quality.price_source` / `quality.price_updated_at` 標示。

### 畫圖工具欄

主圖左側的 TradingView 風格工具欄（canvas 疊層，用 `logicalToCoordinate` / `priceToCoordinate` / `coordinateToLogical` / `coordinateToPrice` 換算，縮放、平移、resize、資料更新、價格軸改變皆即時重繪）：游標、趨勢線、水平線（右側標價）、斐波那契回撤（0 / 23.6 / 38.2 / 50 / 61.8 / 78.6 / 100% 與色帶、標示價格）、漲跌幅量測（價差、%、K 線根數與天數，漲跌異色）、復原、清除全部；`Esc` 取消繪製並回游標。圖形依「標的＋週期」存於 localStorage（`drawings:2308.TW:1D`）。
- **策略回測**（vectorbt `Portfolio.from_signals`）：均線交叉、RSI 區間反轉；純多頭、全倉進出；訊號收盤後計算並 `shift(1)`，下一根 K 線**開盤**成交（避免前視偏差）。輸出總報酬、年化 CAGR、最大回撤、夏普值、勝率、交易次數、Buy & Hold 對照、權益曲線（策略 vs B&H）、K 線買賣點、可摺疊交易明細。0 筆交易或資料不足會友善提示而非報錯。

## 設定（可直接替換）

| 檔案 | 內容 |
| --- | --- |
| `config/watchlist.default.json` / `config/watchlist.json` | 預設 / 使用者自選清單；台股持股可加 `ref_avg_cost`（預設：2308=1849、2368=1011、3189=521、3363.TWO=700） |
| `config/strategy_config.json` | 週期對照、指標參數、警示規則與門檻、回測預設（區間 2y、本金 100,000、滑價 0.0005、手續費 台股 0.0025 / 美股 0.001 / 加密 0.001）、快取 TTL |

設定檔依修改時間自動重載，改完不必重啟伺服器。

## API

| 路由 | 說明 |
| --- | --- |
| `GET /` | 前端頁面（靜態檔在 `/static/`） |
| `GET /api/health`、`GET /api/config` | 健康檢查（台北時間）、前端預設值 |
| `GET /api/watchlist` | 三大市場自選清單 |
| `POST /api/watchlist/items` | 新增自選 `{symbol, ref_avg_cost?, market?, name?}`；回 `status`（added / updated / exists）、`item`、完整 `watchlist` |
| `PATCH /api/watchlist/items/{symbol}` | 修改 / 清除（null）參考均價 |
| `DELETE /api/watchlist/items/{symbol}` | 刪除自選 |
| `POST /api/watchlist/reset` | 重設為 `watchlist.default.json` |
| `GET /api/quote?symbol=` | 單一標的近即時報價（含來源與嘗試記錄） |
| `GET /api/resolve?q=2330` | 代號解析（台股自動補 `.TW` / `.TWO`） |
| `GET /api/ohlcv?symbol=NVDA&tf=1D&refresh=false&live=false` | K 線 + 全部指標 + 警示 + `quality`（`live=true` 合併即時價並回 `live` 區塊） |
| `GET /api/quotes?symbols=SPY,2330.TW&live=false` | 批次最新價 / 漲跌幅 / 警示標籤（`live=true` 為近即時價與來源） |
| `POST /api/backtest` | 回測，body 範例見下 |

`quality` 欄位：`total_bars`、`dropped_rows`、`filled_rows`、`anomalies`、`cached`、`fetched_at`（台北時間 ISO）、`price_source`、`price_updated_at`。

```bash
curl -s -X POST http://127.0.0.1:8765/api/backtest -H 'content-type: application/json' \
  -d '{"symbol":"2330","strategy":"ma_cross","fast_ma":5,"slow_ma":20,"period":"2y"}'
# strategy: ma_cross（fast_ma, slow_ma）｜rsi_reversion（rsi_window, oversold, overbought）
# 另有 initial_cash（預設 100000）、fees、slippage；未填 fees 依市場預設
```

`max_drawdown_pct` 為負值（例如 -20.19 代表回撤 20.19%）；勝率只計已平倉交易；夏普值以日報酬年化（股票 252、加密 365 日），無風險利率 0。

## 資料品質與快取

- 去除重複時間戳、依時間升冪排序。
- OHLC 缺值**整列濾除，不做內插**；`High < Low`、非正數價格整列移除；成交量缺值/負值補 0。收盤/開盤價超出高低區間僅標記於 `anomalies`。
- 記憶體 TTL 快取 300 秒（`cache_ttl_seconds`），`refresh=true` 強制重抓。
- 台股名稱 / 市場別（上市、上櫃）/ 產業來自 `twstock` 靜態代號表；查不到時自動 fallback 嘗試另一個後綴（`.TW` ↔ `.TWO`）。

## 專案結構

```
backend/   main.py（FastAPI）、data_service.py、realtime_service.py、watchlist_service.py、indicators.py、backtest_service.py、models.py、config.py
frontend/  index.html、styles.css、app.js、drawings.js（畫圖工具）、vendor/（lightweight-charts 備援，Apache-2.0）
config/    watchlist.default.json（預設，不可變）、watchlist.json（使用者清單）、strategy_config.json
tests/     test_data_quality.py、test_indicators.py、test_api.py、test_watchlist.py、test_realtime.py（皆不連網）
scripts/   e2e_headless.py（headless Chrome 端對端驗證 + 截圖，需本機 Chrome）
```

## 注意事項

- 資料來自 Yahoo Finance（yfinance），價格為未還原股利的原始價，可能有延遲；僅供研究參考。
- 加密貨幣以 UTC 日界線切日，當日尚未收盤的 K 線不納入警示與回測。
- 歷史回測僅供研究參考，不代表未來績效。
