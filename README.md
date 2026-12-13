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

- **看盤圖表**：lightweight-charts v4.2.0（CDN，附本機備援 `frontend/vendor/`）互動 K 線，滾輪縮放、拖曳平移、十字游標顯示 OHLCV 與單根漲跌幅。
  - 週期：`1H`（近 60 天）、`1D`（近 1 年，預設）、`1W`（近 3 年）、`1M`（近 5 年）。
  - 主圖：MA5 / MA20 / MA60（預設開）、布林通道 BB(20, 2)（預設關）、持股「參考均價」虛線（`ref_avg_cost`）。
  - 副圖：成交量 + Vol MA20、RSI(14)（70/30 參考線）、MACD(12, 26, 9)（DIF / DEA / 柱狀體），時間軸與十字游標連動。
  - 漲跌色彩：美股/加密「綠漲紅跌」、台股「紅漲綠跌」，依市場自動切換，也可一鍵手動切換。
- **異常警示**（掃描最新「已收盤」K 線，顯示於警示面板與自選清單標籤）：量增（> 2 × Vol MA20）、MA5 與 MA20 黃金/死亡交叉、RSI ≥ 70 或 ≤ 30、收盤突破布林上/下軌。
- **自選清單**：美股／台股／加密貨幣三頁籤，批次非同步載入最新收盤與漲跌幅；輸入框可查任意代號（`2330` → `2330.TW`、`3363` → `3363.TWO`、`AAPL`、`BTC-USD`），查過的代號保存在瀏覽器 localStorage。
- **策略回測**（vectorbt `Portfolio.from_signals`）：均線交叉、RSI 區間反轉；純多頭、全倉進出；訊號收盤後計算並 `shift(1)`，下一根 K 線**開盤**成交（避免前視偏差）。輸出總報酬、年化 CAGR、最大回撤、夏普值、勝率、交易次數、Buy & Hold 對照、權益曲線（策略 vs B&H）、K 線買賣點、可摺疊交易明細。0 筆交易或資料不足會友善提示而非報錯。

## 設定（可直接替換）

| 檔案 | 內容 |
| --- | --- |
| `config/watchlist.json` | 三大市場預設自選清單；台股持股可加 `ref_avg_cost`（目前：2308=1849、2368=1011、3189=521、3363.TWO=700） |
| `config/strategy_config.json` | 週期對照、指標參數、警示規則與門檻、回測預設（區間 2y、本金 100,000、滑價 0.0005、手續費 台股 0.0025 / 美股 0.001 / 加密 0.001）、快取 TTL |

設定檔依修改時間自動重載，改完不必重啟伺服器。

## API

| 路由 | 說明 |
| --- | --- |
| `GET /` | 前端頁面（靜態檔在 `/static/`） |
| `GET /api/health`、`GET /api/config` | 健康檢查（台北時間）、前端預設值 |
| `GET /api/watchlist` | 三大市場自選清單 |
| `GET /api/resolve?q=2330` | 代號解析（台股自動補 `.TW` / `.TWO`） |
| `GET /api/ohlcv?symbol=NVDA&tf=1D&refresh=false` | K 線 + 全部指標 + 警示 + `quality` |
| `GET /api/quotes?symbols=SPY,2330.TW` | 批次最新收盤 / 漲跌幅 / 警示標籤 |
| `POST /api/backtest` | 回測，body 範例見下 |

`quality` 欄位：`total_bars`、`dropped_rows`、`filled_rows`、`anomalies`、`cached`、`fetched_at`（台北時間 ISO）。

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
backend/   main.py（FastAPI）、data_service.py、indicators.py、backtest_service.py、models.py、config.py
frontend/  index.html、styles.css、app.js、vendor/（lightweight-charts 備援，Apache-2.0）
config/    watchlist.json、strategy_config.json
tests/     test_data_quality.py、test_indicators.py、test_api.py
```

## 注意事項

- 資料來自 Yahoo Finance（yfinance），價格為未還原股利的原始價，可能有延遲；僅供研究參考。
- 加密貨幣以 UTC 日界線切日，當日尚未收盤的 K 線不納入警示與回測。
- 歷史回測僅供研究參考，不代表未來績效。
