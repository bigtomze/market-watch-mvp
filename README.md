# 市場看盤與回測（v0.5）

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

> v0.3 新增：**13 套回測策略（A～E 分組）**、**策略排行榜**、**樣本內 / 樣本外與 walk-forward**、**可拖曳窗格分隔條**，見「v0.3」一節。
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
- **策略回測**（vectorbt `Portfolio.from_signals`）：14 套策略依 A～F 分組（見「v0.3」與「v0.5」），每套有參數面板；純多頭、全倉進出；訊號收盤後計算並 `shift(1)`，下一根 K 線**開盤**成交（避免前視偏差）。輸出總報酬、CAGR、MDD、Sharpe、Sortino、Calmar、勝率、交易次數、持倉時間占比、Buy & Hold 對照、權益曲線、K 線買賣點、交易明細、樣本內/外與 walk-forward。0 筆交易或資料不足會友善提示而非報錯。

## v0.3：13 套回測策略、排行榜與防過擬合

![leaderboard](preview-leaderboard.png)

**通用規則**（所有策略一致，寫在 `backend/backtest_service.py`）：

- 第 t 根 K 線收盤判斷訊號，第 t+1 根開盤成交（訊號 `shift(1)`）；純多頭、全倉進出、不放空、不加槓桿（加密貨幣也一樣）。手續費、滑價、初始資金沿用既有預設（台股 0.25% / 美股 0.1% / 加密 0.1%、滑價 0.05%、100,000）。
- 指標只用當下及之前的資料；「前 N 日高低點」一律 `shift(1)`；停損也以收盤判斷、隔日開盤出場，不模擬盤中觸價。
- 實作方式：每套策略先算出「收盤後決定的持倉狀態」，再轉成乾淨交錯的進出場訊號交給 vectorbt `Portfolio.from_signals`。
- 年化：股票 252 天、加密貨幣 365 天（CAGR 以 K 線根數年化，Sharpe / Sortino 以日報酬年化，無風險利率 0）。
- 資料長度至少要是最長回看期的 2 倍，不足就回「資料不足」（例如 MA200 需 400 根、波動率濾網需 544 根）。因此回測預設區間改為 **5y**。

| 組 | # | 策略 | 規則（預設） | 可調範圍 |
| --- | --- | --- | --- | --- |
| A 高勝率／均值回歸 | 1 | RSI 區間反轉 | RSI(14)<30 買、>70 賣 | 期數 7–21、買點 20–40、賣點 60–80 |
| | 2 | 布林下軌反彈 | 收盤由 BB(20,2) 下軌下方回到下軌之上買；收盤碰到中軌賣（可切換上軌） | 期數 10–30、倍數 1.5–2.5 |
| | 3 | 連跌 N 天反彈 | 連續 N=3 天收黑且收盤 > MA200（濾網可關）買；收盤站上 MA5 或持有滿 M=10 天出場 | N 2–5、M 5–20 |
| B 高報酬／趨勢 | 4 | 均線交叉 | MA5 上穿 MA20 買、下穿賣 | 快線 3–20、慢線 20–120（快 < 慢） |
| | 5 | 唐奇安通道突破 | 收盤 > 前 20 日最高買；< 前 10 日最低賣 | 進場 20–55、出場 10–20 |
| | 6 | MACD 交叉 | DIF 上穿 DEA 買、下穿賣；可開「只在 DIF>0 才進場」（預設關） | 快 5–20、慢 20–60、訊號 5–15 |
| | 7 | 均線多頭排列 | MA5>MA20>MA60 買；MA5 跌破 MA20 賣 | 3–10、10–30、40–120 |
| | 8 | 時間序列動能 | 每月最後一個交易日看近 126 日報酬，>0 持有、否則空手 | 回看 63–252 |
| C 低回撤／防守 | 9 | 長均線濾網 | 收盤站上 MA200×(1+1%) 持有、跌破 MA200×(1−1%) 出場 | 期數 100–250、緩衝 0–3% |
| | 10 | ATR 移動停損 | MA20>MA60 且收盤 > MA20 進場；收盤 <「進場後最高收盤 − 3×ATR(14)」出場 | 倍數 2–4、ATR 10–20 |
| | 11 | 波動率濾網 | 收盤 > MA50 且 20 日年化波動率 < 過去 252 日第 80 百分位時持有 | 百分位 60–90 |
| D 風險調整 | 12 | 趨勢＋停損 | MA20 上穿 MA60 且通過第 11 套濾網進場；死亡交叉或 2.5×ATR 移動停損先到者出場 | 倍數 2–4 |
| E 定期定額基準 | 13 | DCA | 每月第一個交易日開盤買固定金額（預設 10,000），只買不賣 | 金額可調 |

**DCA**：用 pandas 另外計算（不套 vectorbt 全倉模型）。每一段（全期、樣本內、樣本外）都從該段第一根 K 線所在的月份開始買，第一根即使在月中也照買，不會漏掉第一期；之後每月第一個交易日開盤買進。台股以整股計、每筆手續費最低 20 元，不足一股的金額留到下個月一起買；其他市場可買零碎單位。輸出投入總額、期末市值、XIRR（365 天制）、市值曲線 MDD；勝率與交易次數不適用。排行榜固定置頂當對照，不參與排名。

**排行榜**（回測頁「🏆 一鍵跑排行榜」）：用預設參數對目前標的與區間跑完全部策略（不做參數最佳化），可依勝率、總報酬、CAGR、MDD、Sharpe、Sortino、Calmar（CAGR ÷ |MDD|）、交易次數、持倉時間占比排序，另有 Buy & Hold 對照欄與樣本內→樣本外 Sharpe。各組第一名加 🏅：A 看勝率、B 看 CAGR、C 看 MDD 最小（且 CAGR>0）、D 看 Sharpe、F 看 Sharpe（ADX 20／25 兩版互比）。預設依樣本外績效，可切換「全期」。點任一列就切到該策略的單一回測詳情（權益曲線、買賣點、交易明細、樣本內/外與 walk-forward 表）。

**防過擬合**：

- 依日期切分：前 70% 樣本內、後 30% 樣本外，兩段績效並排。指標用全序列計算，但樣本外的交易狀態從切點才開始（切點前一律空手，事件型策略要等切點後的新訊號）。
- 標示：樣本外交易 < 5 筆 →「樣本不足」灰底、不能當第一名；樣本外 Sharpe 低於樣本內一半（樣本內 Sharpe > 0 時）→「樣本外衰退」；樣本外 CAGR 為負 → 不能當第一名。
- 簡易 walk-forward：從資料結尾往回排 3 個連續的 6 個月測試期，每期前面需有 2 年訓練資料（第一版不做最佳化，訓練期只當暖機）；顯示每期績效與平均（需約 3.5 年資料，5y 區間可用）。

## v0.4：策略說明面板

![strategy-guide](preview-strategy-guide.png)

- 回測頁左側「📖 策略說明」按鈕會打開右側的**推開式**面板（回測區變窄，圖表由 `ResizeObserver` 呼叫 `chart.resize()` 重設大小，不會被遮住）；按「✕ 收合」或再按一次按鈕即可收合，版面恢復原寬。
- 面板內容（`GET /api/strategy-guide`，後端 `backend/strategy_guide.py`）：
  - 14 張策略卡，依 A～F 分組，每張寫進場、出場、可調參數、適合、不適合、主要弱點與所屬目標（勝率／報酬／低回撤／風險調整／基準／依行情切換）。
  - **可調參數表直接取自策略參數定義**（`STRATEGY_SPECS` 加上 `config/strategy_config.json` 的覆寫值），和參數面板、後端參數檢查是同一份資料；卡片內文的預設值也由同一份定義帶入。
  - 名詞解釋：全期、樣本內（前 70%）、樣本外（後 30%）、滾動驗證（walk-forward）、CAGR、最大回撤、夏普值、Sortino、Calmar、勝率、持倉時間占比、XIRR、樣本不足、樣本外衰退、樣本外 CAGR 為負、各組第一名徽章、資料不足、價格沒有還原除權息。門檻數字直接讀 `backtest_service.py` 的常數與設定檔。
  - 說明這一版沒有做參數最佳化或參數掃描，排行榜全部只用預設參數；樣本內目前只用來和樣本外對照，日後如果加入參數最佳化，也只能在樣本內挑參數。
- 排行榜的策略名稱（或旁邊的 ⓘ）、策略下拉選單旁的 ⓘ，點了都會打開面板、捲動到該策略的卡片並高亮約 2.6 秒。點排行榜其他欄位仍是切換到單一回測詳情。

### 可拖曳窗格分隔條

- 回測頁：排行榜、權益曲線、K 線買賣點、交易明細每個框下方都有分隔條，拖曳即調整高度（圖表由 `ResizeObserver` 呼叫 lightweight-charts `chart.resize()` 即時重設，不會變形）。
- 看盤頁：主圖 / 成交量 / RSI / MACD 之間也用同一個元件（`frontend/splitter.js`），拖曳時同時調整上下兩格，主圖自動填滿剩餘空間。
- 每格都有最小高度（主圖 160、副圖 50/60、排行榜 160、權益 140、K 線 160、明細 120 px）；雙擊分隔條恢復預設高度；高度存在 localStorage（`mw_split:chart`、`mw_split:bt`），重新整理後保留。


## v0.5：F 組狀態切換、DCA 檢查、勝率含持有中

### F 組「狀態切換（regime switching）」`regime_switch`
只做多、不放空；和其他策略一樣第 t 根收盤判斷、第 t+1 根開盤成交，有 70/30 分段與 walk-forward。

| 行情狀態 | 判斷（第 t 根收盤可知） | 子策略（固定參數） |
|---|---|---|
| 上升趨勢 | 收盤 > MA200、MA200 高於 20 根前（斜率回看 20 日）、ADX(14) ≥ 門檻 | 唐奇安通道：收盤突破前 20 日最高價買進；跌破前 10 日最低價出場 |
| 盤整 | ADX(14) < 門檻 | 布林下軌反彈：收盤由下軌（20 日、2 倍標準差）下方回到下軌之上買進；回到中軌出場 |
| 下跌／其他 | 其餘情況（含指標尚未算出） | 空手（持有中則隔天開盤出場） |

- 持有中若在「上升 ↔ 盤整」之間切換，部位保留但改用新狀態的出場規則。
- 參數只有 ADX 門檻（20 / 25）；排行榜並列兩個版本，只用**樣本內** Sharpe 標「樣本內較佳」，不看樣本外。F 組 🏅 依 Sharpe。
- 最長回看期 220（MA200 + 20 日斜率），資料至少 440 根，不足顯示「資料不足」。
- 選唐奇安而非均線多頭排列：多頭排列的長均線（MA60）和 MA200 濾網重疊，訊號更慢；唐奇安只看價格突破，在已確認的上升趨勢中進場較快、出場規則也單純。選布林下軌反彈而非 RSI：出場點是中軌，持有時間短，比較符合「盤整區間來回」的假設。
- 缺點：MA200、斜率、ADX 都落後；行情在狀態之間轉換時容易進出來回被洗。
- 詳情頁顯示全期與樣本外的行情狀態占比。

### DCA 檢查（2308.TW 樣本外 −4.98%）
經查不是程式錯誤：yfinance 價格與證交所資料一致（2025-06 約 400 元、2026-05 漲到 2,445 元、2026-12-14 收 940 元，沒有分割或缺值）。Buy & Hold 在樣本外第一天約 398 元一次買進；DCA 每月投入 10,000 元，平均成本約 989.5 元（含手續費）高於期末價，所以總報酬為負。詳情與排行榜提示現在列出**平均成本**與**期末價**，並加入回歸測試。

### 勝率含持有中部位
以前勝率只算已平倉交易，樣本外只有 1 筆而且還沒賣時會顯示「--」。現在勝率把持有中部位以區段最後收盤價計入；詳情另列只算已平倉的勝率與持有中筆數。

## 設定（可直接替換）

| 檔案 | 內容 |
| --- | --- |
| `config/watchlist.default.json` / `config/watchlist.json` | 預設 / 使用者自選清單；台股持股可加 `ref_avg_cost`（預設：2308=1849、2368=1011、3189=521、3363.TWO=700） |
| `config/strategy_config.json` | 週期對照、指標參數、警示規則與門檻、回測預設（區間 5y、本金 100,000、滑價 0.0005、手續費 台股 0.0025 / 美股 0.001 / 加密 0.001、樣本內比例 split_ratio 0.7、台股 DCA 最低手續費 tw_min_fee 20、walk_forward 設定；各策略預設參數也可在此覆寫）、快取 TTL |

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
| `GET /api/strategy-guide` | 策略說明面板內容（13 張策略卡 + 名詞解釋） |
| `GET /api/strategies` | 回測策略清單（A～E 分組、預設參數與可調範圍） |
| `POST /api/backtest` | 單一策略回測詳情，body 範例見下 |
| `POST /api/leaderboard` | 排行榜：`{symbol, period?, initial_cash?, fees?, slippage?, monthly_amount?}`，回每套策略的 `segments.full/is/oos`、`benchmark`、`flags`、`badges`、`walk_forward` |

`quality` 欄位：`total_bars`、`dropped_rows`、`filled_rows`、`anomalies`、`cached`、`fetched_at`（台北時間 ISO）、`price_source`、`price_updated_at`。

```bash
curl -s -X POST http://127.0.0.1:8765/api/backtest -H 'content-type: application/json' \
  -d '{"symbol":"2330","strategy":"ma_cross","fast_ma":5,"slow_ma":20,"period":"2y"}'
# strategy 可為 14 套之一（鍵名見 GET /api/strategies），參數放在 params，例如：
#   {"symbol":"SPY","strategy":"atr_trailing","params":{"atr_mult":3,"atr_window":14}}
#   {"symbol":"2330","strategy":"dca","params":{"monthly_amount":10000}}
#   {"symbol":"QQQ","strategy":"regime_switch","params":{"adx_threshold":20}}   # 只接受 20 或 25
# 舊欄位 fast_ma / slow_ma / rsi_window / oversold / overbought 仍可用；參數超出範圍回 422
# 另有 period（預設 5y）、initial_cash（預設 100000）、fees、slippage；未填 fees 依市場預設
```

`max_drawdown_pct` 為負值（例如 -20.19 代表回撤 20.19%）；勝率含持有中部位（以區段最後收盤價計未實現損益），另有 `win_rate_closed_pct`（只算已平倉）與 `open_trades`；夏普值以日報酬年化（股票 252、加密 365 日），無風險利率 0。

## 資料品質與快取

- 去除重複時間戳、依時間升冪排序。
- OHLC 缺值**整列濾除，不做內插**；`High < Low`、非正數價格整列移除；成交量缺值/負值補 0。收盤/開盤價超出高低區間僅標記於 `anomalies`。
- 記憶體 TTL 快取 300 秒（`cache_ttl_seconds`），`refresh=true` 強制重抓。
- 台股名稱 / 市場別（上市、上櫃）/ 產業來自 `twstock` 靜態代號表；查不到時自動 fallback 嘗試另一個後綴（`.TW` ↔ `.TWO`）。

## 專案結構

```
backend/   main.py（FastAPI）、data_service.py、realtime_service.py、watchlist_service.py、indicators.py、backtest_service.py、strategy_guide.py（策略說明）、models.py、config.py
frontend/  index.html、styles.css、app.js、drawings.js（畫圖工具）、splitter.js（可拖曳窗格分隔條）、vendor/（lightweight-charts 備援，Apache-2.0）
config/    watchlist.default.json（預設，不可變）、watchlist.json（使用者清單）、strategy_config.json
tests/     test_data_quality.py、test_indicators.py、test_api.py、test_watchlist.py、test_realtime.py、test_strategies.py、test_strategy_guide.py（皆不連網）
scripts/   e2e_headless.py（headless Chrome 端對端驗證 + preview.png / preview-leaderboard.png / preview-strategy-guide.png 截圖，需本機 Chrome 與網路）
```

## 注意事項

- 資料來自 Yahoo Finance（yfinance），價格為未還原股利的原始價，可能有延遲；僅供研究參考。
- 加密貨幣以 UTC 日界線切日，當日尚未收盤的 K 線不納入警示與回測。
- 回測限制：價格未還原股利（長期報酬會低估配息型標的）；只用日 K；第一版不做參數最佳化；樣本外期間短（5y 約 1.5 年）時交易次數常不足 5 筆，事件型策略（如「趨勢＋停損」需要新的黃金交叉）在樣本外或 walk-forward 測試期可能 0 筆交易。
- 歷史回測僅供研究參考，不代表未來績效。
