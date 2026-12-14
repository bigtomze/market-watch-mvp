"""策略說明：回測頁「策略說明」面板的內容（13 張策略卡 + 名詞解釋）。

參數定義（名稱、預設值、範圍、選項）不在這裡重複：卡片的參數表直接由 backtest_service.strategies_payload()
產生，和策略下拉選單的參數面板、後端參數檢查共用同一份 STRATEGY_SPECS 與 config/strategy_config.json 覆寫值。
名詞解釋裡的門檻數字（切分比例、walk-forward、資料長度倍數、樣本不足筆數……）也都從程式實際使用的常數讀出。
"""
from __future__ import annotations

from . import backtest_service as bt
from .config import get_strategy_config

GOALS = {
    "A": "勝率",
    "B": "報酬",
    "C": "低回撤",
    "D": "風險調整",
    "E": "基準",
    "F": "依行情切換",
}

# 文字裡的佔位符：{n} = 第 n 個參數的預設值（依 STRATEGY_SPECS 的參數順序，0 起算）
CARDS: dict[str, dict] = {
    "rsi_reversion": {
        "entry": "收盤時 RSI({0}) 低於 {1}（超賣），而且目前空手 → 隔天開盤買進。",
        "exit": "收盤時 RSI 高於 {2}（超買）→ 隔天開盤賣出。",
        "fit": "適合：在一個區間裡上下來回震盪的行情，跌多了容易反彈。",
        "unfit": "不適合：一路往下的空頭行情。RSI 跌破 {1} 之後可能繼續跌，買了還會再套牢。",
        "weakness": "遇到大跌趨勢時會太早接刀；交易次數不多，有時樣本外不到 5 筆，會被標成「樣本不足」。",
    },
    "bb_rebound": {
        "entry": "前一天收盤在布林下軌下方，今天收盤回到下軌之上（價格從超跌區彈回來）→ 隔天開盤買進。",
        "exit": "收盤碰到或站上中軌（可改成上軌）→ 隔天開盤賣出。",
        "fit": "適合：盤整、來回震盪的行情。",
        "unfit": "不適合：單邊下跌。價格可能沿著下軌一路往下，反彈訊號一直失敗。",
        "weakness": "出場目標在中軌，獲利空間有限；跌勢中停損不是固定價位，可能一路抱著虧損。",
    },
    "down_streak": {
        "entry": "連續 {0} 天收黑（收盤 < 開盤），而且（濾網開啟時）收盤在 MA200 之上 → 隔天開盤買進。",
        "exit": "收盤站上 MA5 就賣；如果一直沒站上，持有滿 {1} 天也會強制賣出（都在隔天開盤成交）。",
        "fit": "適合：長期多頭裡的短線急跌，想撿短線反彈。",
        "unfit": "不適合：跌破長期均線的空頭（濾網關閉時更容易在空頭中進場）。",
        "weakness": "持有時間很短，賺的幅度常常很小，手續費和滑價會吃掉不少；如果反彈沒來，最多抱 {1} 天。",
    },
    "ma_cross": {
        "entry": "快線 MA{0} 由下往上穿過慢線 MA{1}（黃金交叉）→ 隔天開盤買進。",
        "exit": "快線由上往下穿過慢線（死亡交叉）→ 隔天開盤賣出。",
        "fit": "適合：有明顯趨勢、一段一段往上走的行情。",
        "unfit": "不適合：沒有方向的盤整。均線反覆交叉，會一直買在高點、賣在低點。",
        "weakness": "訊號落後價格，趨勢結束後才出場，常常吐回一部分獲利；盤整時假訊號多。",
    },
    "donchian": {
        "entry": "收盤價高於前 {0} 天的最高價（不含今天）→ 隔天開盤買進。",
        "exit": "收盤價低於前 {1} 天的最低價（不含今天）→ 隔天開盤賣出。",
        "fit": "適合：突破後會延續的趨勢行情。",
        "unfit": "不適合：區間盤整。突破後很快又跌回來，容易連續小虧。",
        "weakness": "買點通常離低點已經有一段距離；出場要等到跌破較短的低點，回吐幅度可能不小。",
    },
    "macd_cross": {
        "entry": "DIF 由下往上穿過 DEA → 隔天開盤買進。若打開「只在 DIF>0 才進場」，還要 DIF 大於 0 才買。",
        "exit": "DIF 由上往下穿過 DEA → 隔天開盤賣出。",
        "fit": "適合：趨勢明確的行情。",
        "unfit": "不適合：盤整時 DIF 和 DEA 纏在一起，交叉頻繁。",
        "weakness": "和均線交叉一樣會落後，而且盤整時交易次數多，成本累積快。預設參數為 ({0}, {1}, {2})。",
    },
    "ma_alignment": {
        "entry": "短均線 MA{0} > 中均線 MA{1} > 長均線 MA{2}（多頭排列）→ 隔天開盤買進。",
        "exit": "短均線 MA{0} 跌破中均線 MA{1} → 隔天開盤賣出。",
        "fit": "適合：已經形成多頭排列、持續上漲的趨勢。",
        "unfit": "不適合：均線糾結、方向不明的盤整。",
        "weakness": "進場條件是「狀態」而不是交叉，賣出後只要排列還在就可能很快再買回，來回進出；長均線讓它對轉折反應較慢。",
    },
    "ts_momentum": {
        "entry": "每個月最後一個交易日，看近 {0} 天的報酬率；大於 0 就決定持有（隔天開盤買進）。",
        "exit": "月底時近 {0} 天報酬率 ≤ 0，就決定空手（隔天開盤賣出）。月中不會改變。",
        "fit": "適合：長期趨勢延續的行情，例如一整年慢慢往上。",
        "unfit": "不適合：短時間內劇烈反轉。它一個月才判斷一次，反應慢。",
        "weakness": "每月只看一次，遇到急跌要等到月底才可能出場；持倉時間長，回撤接近買進持有。",
    },
    "ma_filter": {
        "entry": "收盤站上 MA{0} ×（1 + {1}%）→ 隔天開盤買進並持有。",
        "exit": "收盤跌破 MA{0} ×（1 − {1}%）→ 隔天開盤賣出。中間的緩衝帶內不改變。",
        "fit": "適合：長期多頭，以及想避開長期空頭的大跌。",
        "unfit": "不適合：價格在長期均線附近上下穿梭，即使有緩衝帶仍可能來回進出。",
        "weakness": "需要很長的暖機期（資料不足門檻是回看期的 2 倍）；反應慢，跌破才出場時已經跌了一段。交易次數通常很少。",
    },
    "atr_trailing": {
        "entry": "MA20 > MA60，而且收盤 > MA20 → 隔天開盤買進。",
        "exit": "停損線 = 進場後的最高收盤 − {0} × ATR({1})。收盤跌破停損線 → 隔天開盤賣出。",
        "fit": "適合：上漲趨勢中，想讓獲利繼續跑、跌破一段距離才走。",
        "unfit": "不適合：劇烈來回震盪，容易被洗出場。",
        "weakness": "出場只靠移動停損，沒有其他出場條件；跳空大跌時隔天開盤價可能遠低於停損線。",
    },
    "vol_filter": {
        "entry": "收盤 > MA50，而且 20 日年化波動率低於它過去 252 日的第 {0} 百分位 → 隔天開盤買進並持有。",
        "exit": "上面兩個條件只要有一個不成立 → 隔天開盤賣出。",
        "fit": "適合：穩定上漲、波動不大的行情。",
        "unfit": "不適合：波動突然放大的時期，會被迫出場，可能錯過之後的反彈。",
        "weakness": "需要很長的資料（20 日波動率再加 252 日百分位）；波動率是相對門檻，市場長期變得更波動時門檻也會跟著變。",
    },
    "trend_stop": {
        "entry": "MA20 由下往上穿過 MA60（黃金交叉），而且同時通過波動率濾網（收盤 > MA50、波動率低於過去 252 日第 80 百分位）→ 隔天開盤買進。",
        "exit": "MA20 跌破 MA60（死亡交叉），或收盤跌破「進場後最高收盤 − {0} × ATR(14)」的移動停損，哪個先發生就出場（隔天開盤賣出）。",
        "fit": "適合：趨勢剛轉多、波動不高的階段。",
        "unfit": "不適合：黃金交叉發生時剛好波動偏高，就不會進場；交易機會本來就少。",
        "weakness": "進場要同時符合兩個條件，樣本外或滾動驗證的測試期常常一筆交易都沒有，容易被標成「樣本不足」。",
    },
    "dca": {
        "entry": "每一段（全期、樣本內、樣本外）都從該段第一根 K 線開始，用固定金額 {0} 在開盤買進；第一根如果在月中也照買。之後每個月第一個交易日的開盤再買一次。",
        "exit": "不賣出，一路累積到回測結束。",
        "fit": "適合：當作對照基準，看看其他策略是不是真的比「每月固定買」好。",
        "unfit": "不適合：拿來和其他策略比勝率或交易次數（這兩項對 DCA 不適用）。",
        "weakness": "資金是分批投入，上漲時報酬率通常低於一開始就全倉買進；大跌時也會跟著跌，因為不賣。台股以整股買進，每筆手續費最低 20 元，買不到一股的零錢留到下個月。",
    },
    "regime_switch": {
        "entry": "每天收盤先判斷行情狀態（三個條件：收盤價在 MA{ma} 之上或之下、MA{ma} 和 {lb} 根前相比是上升還是下降、ADX({adx}) 是否 ≥ 門檻（預設 {0}）。"
                 "上升趨勢（收盤 > MA{ma}、MA{ma} 上升、ADX ≥ 門檻）時用唐奇安通道：收盤突破前 {dn} 日最高價就買；"
                 "盤整（ADX < 門檻）時用布林下軌反彈：收盤從布林下軌（{bw} 日、{bk} 倍標準差）下方回到下軌之上就買；"
                 "其餘情況（例如收盤在 MA{ma} 之下且 ADX ≥ 門檻）視為下跌趨勢，不進場。",
        "exit": "行情變成下跌趨勢就隔天開盤出場。仍在上升趨勢時，收盤跌破前 {dx} 日最低價出場；仍在盤整時，收盤回到布林中軌以上出場。"
                "持有中如果行情在上升和盤整之間切換，部位保留，但改用新狀態的出場規則。",
        "fit": "適合：一段時間有趨勢、一段時間盤整的標的，希望同一套規則在兩種行情都有對策，下跌時自動空手。",
        "unfit": "不適合：行情在 MA{ma} 附近來回、ADX 在門檻上下反覆的時期；或想要每天都持有的人。",
        "weakness": "優點：下跌趨勢時空手，可以避開一部分大跌；參數很少（只有 ADX 門檻 20 或 25，子策略都用固定預設值），比較不容易過度擬合。"
                    "缺點：MA{ma}、MA 斜率和 ADX 都是落後指標，行情轉向之後要過一段時間才會改判；"
                    "行情在狀態之間轉換時，容易進進出出、來回被洗，手續費和滑價會吃掉報酬。需要約 {need} 根日 K（MA{ma} 加 {lb} 根斜率回看期的 2 倍）才能回測。",
    },
}

COMMON = [
    "所有策略都是第 t 根 K 線收盤判斷，第 t+1 根開盤成交；只做多、全倉進出，不放空、不加槓桿。停損也是收盤判斷、隔天開盤出場。",
    "排行榜和這裡說的預設值，都是目前程式實際使用的預設參數。這一版沒有做參數最佳化或參數掃描，排行榜只用預設參數；唯一例外是 F 組狀態切換，ADX 門檻 20 和 25 兩個版本會並列顯示，並只用「樣本內」夏普值標出較佳的一個，不看樣本外。參數面板裡的是「可調參數」，你可以自己改了再跑單一回測。",
    "樣本內目前只用來和樣本外對照。日後如果加入參數最佳化，也只能在樣本內挑參數，再用樣本外檢查。",
]


def _fmt(v) -> str:
    if isinstance(v, bool):
        return "開" if v else "關"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (int, float)):
        return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:g}"
    return str(v)


def _param_text(p: dict) -> str:
    if p["type"] == "bool":
        rng = "開 / 關"
    elif p["type"] == "select":
        rng = " / ".join(o["label"] for o in p["options"])
    else:
        rng = f"{_fmt(p['min'])}～{_fmt(p['max'])}"
    default = p["default"]
    if p["type"] == "select":
        default = next((o["label"] for o in p["options"] if o["value"] == default), default)
    return f"{p['label']}：預設 {_fmt(default)}，可調 {rng}"


def _fill(text: str, params: list[dict]) -> str:
    vals = [_fmt(p["default"]) for p in params]
    # F 組狀態切換的固定設定直接讀程式常數，說明不會和實際邏輯脫節
    named = {"ma": bt.REGIME_MA, "lb": bt.REGIME_SLOPE_LOOKBACK, "adx": bt.REGIME_ADX_WINDOW,
             "dn": bt.REGIME_TREND["entry_n"], "dx": bt.REGIME_TREND["exit_n"],
             "bw": bt.REGIME_RANGE["bb_window"], "bk": _fmt(bt.REGIME_RANGE["bb_std"]),
             "need": (bt.REGIME_MA + bt.REGIME_SLOPE_LOOKBACK) * bt.MIN_DATA_MULTIPLE}
    try:
        return text.format(*vals, **named)
    except (IndexError, KeyError):
        return text


def guide_payload() -> dict:
    base = bt.strategies_payload()
    groups = []
    for g in base["groups"]:
        cards = []
        for s in g["strategies"]:
            c = CARDS[s["key"]]
            ps = s["params"]
            cards.append({
                "key": s["key"], "label": s["label"], "group": g["id"], "group_label": g["label"],
                "goal": GOALS[g["id"]],
                "entry": _fill(c["entry"], ps), "exit": _fill(c["exit"], ps),
                "params": [{**p, "text": _param_text(p)} for p in ps],
                "fit": _fill(c["fit"], ps), "unfit": _fill(c["unfit"], ps), "weakness": _fill(c["weakness"], ps),
            })
        groups.append({"id": g["id"], "label": g["label"], "goal": GOALS[g["id"]], "cards": cards})

    cfg = get_strategy_config()["backtest"]
    ratio = float(cfg.get("split_ratio", bt.DEFAULT_SPLIT_RATIO))
    wf = {**bt.DEFAULT_WALK_FORWARD, **cfg.get("walk_forward", {})}
    ip, op = round(ratio * 100), round((1 - ratio) * 100)
    glossary = [
        {"term": "全期", "text": "整段回測區間的績效，從第一根到最後一根已收盤的日 K。"},
        {"term": f"樣本內（前 {ip}%）", "text": f"依日期把回測區間切成兩段，前面 {ip}% 的時間是樣本內。目前只用來和樣本外對照，不會拿來挑參數。日後如果加入參數最佳化，也只能在樣本內挑參數。"},
        {"term": f"樣本外（後 {op}%）", "text": f"後面 {op}% 的時間是樣本外，比較接近「策略沒看過的資料」。指標用整段資料計算，但樣本外從切點開始空手，之後出現的訊號才算。排行榜預設依樣本外排名。"},
        {"term": "滾動驗證（walk-forward）", "text": f"從資料結尾往回排 {wf['rolls']} 段連續的 {wf['test_months']} 個月測試期，每段前面要有 {wf['train_years']} 年資料當訓練期。因為這一版不做參數最佳化，訓練期目前只當暖機（讓均線等指標先算得出來），並顯示每段測試期的績效和平均值。資料不到約 {wf['train_years'] + wf['rolls'] * wf['test_months'] / 12:g} 年就不會顯示。"},
        {"term": "CAGR（年化報酬）", "text": f"把總報酬換算成「平均每年」的報酬率，用 K 線根數計算：股票一年 {bt.STOCK_ANN_DAYS} 根、加密貨幣 {bt.CRYPTO_ANN_DAYS} 根。區段少於 {bt.CAGR_MIN_BARS} 根時不計算。"},
        {"term": "最大回撤（MDD）", "text": "從過去最高點往下掉最多的幅度，是負數，例如 −20% 代表最多曾經從高點跌 20%。越接近 0 越好。DCA 是用「持股市值＋未用現金」的曲線計算，每月新投入的錢也算在裡面。"},
        {"term": "夏普值（Sharpe）", "text": "平均報酬除以報酬的波動，再換算成年化；無風險利率當作 0。越高代表每承受一分波動換到的報酬越多。"},
        {"term": "Sortino", "text": "和夏普值類似，但只把「下跌」的波動算進風險，上漲的波動不算壞處。"},
        {"term": "Calmar", "text": "CAGR 除以最大回撤的絕對值。越高代表每一分最大回撤換到的年化報酬越多；最大回撤為 0 時不計算。"},
        {"term": "勝率", "text": "所有交易中賺錢的比例。還沒賣出的部位以區段最後一根收盤價計算損益，一起算進去（所以只有 1 筆持有中的交易也會有勝率）。詳情頁另外列出只算已平倉交易的勝率。DCA 只買不賣，所以不適用。"},
        {"term": "持倉時間占比", "text": "回測期間裡，手上有持股的天數比例。"},
        {"term": "XIRR", "text": "考慮每一筆錢投入時間不同的年化報酬率，用 365 天計算。DCA 每個月投入一次，所以用 XIRR 而不是一般的總報酬來比較。"},
        {"term": "DCA 和 Buy & Hold 為什麼差很多", "text": "Buy & Hold 在區段第一天一次買進；DCA 的報酬以累積投入本金為分母，成本是各月買價的平均（含手續費）。如果區段內先大漲再大跌，DCA 大部分的錢是在高價買進，平均成本可能高於期末價，報酬就會是負的，即使 Buy & Hold 是正的。詳情頁會列出平均成本和期末價。"},
        {"term": "ADX", "text": "平均趨向指標（Wilder，14 日），衡量趨勢強不強，不分漲跌方向。數字越大趨勢越明顯；常見門檻 20～25，低於門檻視為盤整。"},
        {"term": "樣本不足", "text": f"樣本外交易少於 {bt.LOW_SAMPLE_TRADES} 筆。該列會灰底，而且不能當第一名。"},
        {"term": "樣本外衰退", "text": f"樣本內夏普值大於 0，而且樣本外夏普值低於樣本內的一半（或樣本外算不出夏普值）。代表策略在沒看過的資料上表現變差，要留意過度擬合。"},
        {"term": "樣本外 CAGR 為負", "text": "樣本外的年化報酬是負的，不能當第一名。"},
        {"term": "各組第一名徽章 🏅", "text": "A 組比樣本外（或全期）勝率最高；B 組比 CAGR 最高；C 組比最大回撤最小，而且該段 CAGR 要大於 0；D 組比夏普值最高；F 組比夏普值最高（ADX 20 和 25 兩個版本互比）。不管依樣本外或全期排名，樣本不足或樣本外 CAGR 為負的策略都不能當第一名。E 組 DCA 只是對照，不參與排名。"},
        {"term": "資料不足", "text": f"資料長度至少要是該策略最長回看期的 {bt.MIN_DATA_MULTIPLE} 倍，不夠就顯示「資料不足」。例如用到 MA200 的策略至少要 {200 * bt.MIN_DATA_MULTIPLE} 根日 K。DCA 至少要 {bt.DCA_MIN_BARS} 根。"},
        {"term": "價格沒有還原除權息", "text": "回測用的是原始價格，沒有把配息、除權調整回去。會配息的標的，長期報酬會被低估。"},
    ]
    return {"groups": groups, "common": COMMON, "glossary": glossary,
            "disclaimer": get_strategy_config().get("disclaimer")}
