"""策略回測：A～E 五組共 13 套策略、排行榜、樣本內 / 樣本外切分與簡易 walk-forward。

通用規則（所有策略一致）：
- 第 t 根 K 線「收盤」判斷訊號，第 t+1 根「開盤」成交（訊號 shift(1)）；純多頭、全倉進出、不放空、不加槓桿。
- 指標只用當下及之前的資料；「前 N 日高低點」一律 shift(1)；停損也以收盤判斷、隔日開盤出場（不模擬盤中觸價）。
- 每套策略先算出「收盤後決定的持倉狀態」d[t]（True = 下一根持有），再轉成乾淨交錯的進出場訊號交給
  vectorbt Portfolio.from_signals；DCA（定期定額）用 pandas 另外計算，不套全倉模型。
- 年化：股票 252 天、加密貨幣 365 天；資料長度至少要是最長回看期的 2 倍，否則回「資料不足」。
"""
from __future__ import annotations

import math
import warnings
from typing import Any, Callable

import numpy as np
import pandas as pd

from .config import get_strategy_config
from .data_service import get_name, get_ohlcv, last_closed_pos, market_of
from .indicators import adx as calc_adx, atr as calc_atr, bollinger, macd as calc_macd, rsi as calc_rsi, sma

# 門檻常數（回測與策略說明共用，策略說明的名詞解釋直接讀這裡的值）
STOCK_ANN_DAYS, CRYPTO_ANN_DAYS = 252, 365
CAGR_MIN_BARS = 60          # 區段少於這麼多根不算 CAGR
LOW_SAMPLE_TRADES = 5       # 樣本外交易少於此數 →「樣本不足」
MIN_DATA_MULTIPLE = 2       # 資料長度至少為最長回看期的倍數
DCA_MIN_BARS = 60
DEFAULT_SPLIT_RATIO = 0.7
DEFAULT_WALK_FORWARD = {"train_years": 2, "test_months": 6, "rolls": 3}

GROUPS = {
    "A": "高勝率／均值回歸",
    "B": "高報酬／趨勢",
    "C": "低回撤／防守",
    "D": "風險調整",
    "E": "定期定額基準",
    "F": "狀態切換",
}
# 各組第一名的評比指標：A 勝率、B CAGR、C MDD 最小（且 CAGR>0）、D Sharpe、F Sharpe（兩個 ADX 門檻版本互比）
GROUP_BADGE_METRIC = {"A": "win_rate_pct", "B": "annualized_return_pct", "C": "max_drawdown_pct", "D": "sharpe_ratio",
                      "F": "sharpe_ratio"}
# F 組狀態切換的固定設定（不開放調整，避免過擬合）
REGIME_MA = 200             # 長均線
REGIME_SLOPE_LOOKBACK = 20  # MA200 斜率：MA200[t] 與 20 根前的 MA200 比較
REGIME_ADX_WINDOW = 14
REGIME_TREND = {"entry_n": 20, "exit_n": 10}             # 上升趨勢 → 唐奇安通道 20 日突破 / 10 日低點出場
REGIME_RANGE = {"bb_window": 20, "bb_std": 2.0}          # 盤整 → 布林下軌反彈，回到中軌出場
# 排行榜中同一策略要並列的版本（只掃 ADX 門檻 20 與 25）
LEADERBOARD_VARIANTS = {"regime_switch": [{"adx_threshold": 20}, {"adx_threshold": 25}]}


def _num(key, label, default, lo, hi, step=1, integer=True, hint=None):
    return {"key": key, "label": label, "type": "int" if integer else "float", "default": default,
            "min": lo, "max": hi, "step": step, "hint": hint}


def _bool(key, label, default, hint=None):
    return {"key": key, "label": label, "type": "bool", "default": default, "hint": hint}


def _sel(key, label, default, options, hint=None):
    return {"key": key, "label": label, "type": "select", "default": default, "options": options, "hint": hint}


STRATEGY_SPECS: dict[str, dict] = {
    # ---- A 高勝率／均值回歸
    "rsi_reversion": {"label": "RSI 區間反轉", "group": "A", "desc": "RSI 低於買點買進、高於賣點賣出。", "params": [
        _num("rsi_window", "RSI 期數", 14, 7, 21),
        _num("oversold", "買點（超賣）", 30, 20, 40, integer=False),
        _num("overbought", "賣點（超買）", 70, 60, 80, integer=False),
    ]},
    "bb_rebound": {"label": "布林下軌反彈", "group": "A", "desc": "收盤由下軌下方回到下軌之上買進；收盤碰到中軌（或上軌）賣出。", "params": [
        _num("bb_window", "布林期數", 20, 10, 30),
        _num("bb_std", "標準差倍數", 2.0, 1.5, 2.5, step=0.1, integer=False),
        _sel("bb_exit", "出場軌道", "mid", [{"value": "mid", "label": "中軌"}, {"value": "upper", "label": "上軌"}]),
    ]},
    "down_streak": {"label": "連跌 N 天反彈", "group": "A", "desc": "連續 N 天收黑（且收盤 > MA200）買進；收盤站上 MA5 或持有滿 M 天出場。", "params": [
        _num("streak_n", "連跌天數 N", 3, 2, 5),
        _num("max_hold", "最長持有天數 M", 10, 5, 20),
        _bool("use_ma200", "MA200 濾網", True, "收盤需在 MA200 之上才進場"),
    ]},
    # ---- B 高報酬／趨勢
    "ma_cross": {"label": "均線交叉", "group": "B", "desc": "快線上穿慢線買進、下穿賣出。", "params": [
        _num("fast_ma", "快線", 5, 3, 20),
        _num("slow_ma", "慢線", 20, 20, 120),
    ]},
    "donchian": {"label": "唐奇安通道突破", "group": "B", "desc": "收盤 > 前 N 日最高買進；收盤 < 前 M 日最低賣出（皆 shift(1)）。", "params": [
        _num("entry_n", "進場通道 N", 20, 20, 55),
        _num("exit_n", "出場通道 M", 10, 10, 20),
    ]},
    "macd_cross": {"label": "MACD 交叉", "group": "B", "desc": "DIF 上穿 DEA 買進、下穿賣出。", "params": [
        _num("macd_fast", "快線 EMA", 12, 5, 20),
        _num("macd_slow", "慢線 EMA", 26, 20, 60),
        _num("macd_signal", "訊號線", 9, 5, 15),
        _bool("dif_positive", "只在 DIF>0 才進場", False),
    ]},
    "ma_alignment": {"label": "均線多頭排列", "group": "B", "desc": "短 > 中 > 長均線買進；短均線跌破中均線賣出。", "params": [
        _num("ma_short", "短均線", 5, 3, 10),
        _num("ma_mid", "中均線", 20, 10, 30),
        _num("ma_long", "長均線", 60, 40, 120),
    ]},
    "ts_momentum": {"label": "時間序列動能", "group": "B", "desc": "每月最後一個交易日看近 N 日報酬，> 0 持有，否則空手。", "params": [
        _num("lookback", "回看期（日）", 126, 63, 252),
    ]},
    # ---- C 低回撤／防守
    "ma_filter": {"label": "長均線濾網", "group": "C", "desc": "收盤站上長均線（含緩衝帶）持有，跌破緩衝帶出場。", "params": [
        _num("ma_window", "均線期數", 200, 100, 250),
        _num("buffer_pct", "緩衝帶 %", 1.0, 0.0, 3.0, step=0.1, integer=False),
    ]},
    "atr_trailing": {"label": "ATR 移動停損", "group": "C", "desc": "MA20>MA60 且收盤 > MA20 進場；收盤 < 進場後最高收盤 − k×ATR 出場。", "params": [
        _num("atr_mult", "ATR 倍數 k", 3.0, 2.0, 4.0, step=0.1, integer=False),
        _num("atr_window", "ATR 期數", 14, 10, 20),
    ]},
    "vol_filter": {"label": "波動率濾網", "group": "C", "desc": "收盤 > MA50 且 20 日年化波動率 < 過去 252 日第 P 百分位時持有。", "params": [
        _num("vol_pct", "波動率百分位 P", 80, 60, 90),
    ]},
    # ---- D 風險調整
    "trend_stop": {"label": "趨勢＋停損", "group": "D", "desc": "MA20 上穿 MA60 且通過波動率濾網進場；死亡交叉或 k×ATR(14) 移動停損先到者出場。", "params": [
        _num("atr_mult", "ATR 倍數 k", 2.5, 2.0, 4.0, step=0.1, integer=False),
    ]},
    # ---- E 定期定額基準
    "dca": {"label": "定期定額（DCA）", "group": "E", "desc": "每月第一個交易日開盤買固定金額，只買不賣（對照基準，不參與排名）。", "params": [
        _num("monthly_amount", "每月投入金額", 10000, 100, 100_000_000, step=100, integer=False),
    ]},
    # ---- F 狀態切換
    "regime_switch": {"label": "狀態切換", "group": "F",
                      "desc": "以 MA200 位置、MA200 20 日斜率與 ADX(14) 判斷行情：上升趨勢用唐奇安突破、盤整用布林下軌反彈、下跌空手。", "params": [
        _sel("adx_threshold", "ADX 門檻", 25, [{"value": 20, "label": "20"}, {"value": 25, "label": "25"}],
             hint="只提供 20 / 25 兩個值；子策略參數固定"),
    ]},
}
STRATEGIES = tuple(STRATEGY_SPECS)
STRATEGY_LABELS = {k: v["label"] for k, v in STRATEGY_SPECS.items()}
RANKED = tuple(k for k, v in STRATEGY_SPECS.items() if v["group"] != "E")


class BacktestError(ValueError):
    """參數錯誤（回 422，訊息為繁體中文）。"""


def _f(x, nd=2):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else round(v, nd)


def _date_str(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


def strategies_payload() -> dict:
    """前端用的策略清單（依 A～E 分組，含參數範圍）。"""
    cfg = get_strategy_config()["backtest"]
    groups = []
    for g, glabel in GROUPS.items():
        items = []
        for k, s in STRATEGY_SPECS.items():
            if s["group"] != g:
                continue
            over = cfg.get(k, {})
            params = [{**p, "default": over.get(p["key"], p["default"])} for p in s["params"]]
            items.append({"key": k, "label": s["label"], "desc": s["desc"], "params": params})
        groups.append({"id": g, "label": glabel, "badge_metric": GROUP_BADGE_METRIC.get(g), "strategies": items})
    return {"groups": groups}


# ---------------------------------------------------------------- 參數
def resolve_params(strategy: str, params: dict | None) -> dict:
    if strategy not in STRATEGY_SPECS:
        raise BacktestError(f"不支援的策略：{strategy}（可用：{', '.join(STRATEGIES)}）")
    over = get_strategy_config()["backtest"].get(strategy, {})
    params = params or {}
    out: dict[str, Any] = {}
    for ps in STRATEGY_SPECS[strategy]["params"]:
        k = ps["key"]
        v = params.get(k)
        if v is None:
            v = over.get(k, ps["default"])
        if ps["type"] == "bool":
            if isinstance(v, str):
                v = v.strip().lower() in ("1", "true", "yes", "on")
            out[k] = bool(v)
        elif ps["type"] == "select":
            match = [o["value"] for o in ps["options"] if str(o["value"]) == str(v)]
            if not match:
                raise BacktestError(f"{ps['label']} 只能是：{'、'.join(o['label'] for o in ps['options'])}")
            out[k] = match[0]
        else:
            try:
                num = float(v)
            except (TypeError, ValueError):
                raise BacktestError(f"{ps['label']} 必須是數字")
            if math.isnan(num):
                raise BacktestError(f"{ps['label']} 必須是數字")
            if ps["type"] == "int":
                if abs(num - round(num)) > 1e-9:
                    raise BacktestError(f"{ps['label']} 必須是整數")
                num = int(round(num))
            if not (ps["min"] - 1e-9 <= num <= ps["max"] + 1e-9):
                raise BacktestError(f"{ps['label']} 需介於 {ps['min']:g}～{ps['max']:g}（目前 {num:g}）")
            out[k] = num
    if strategy == "ma_cross" and out["fast_ma"] >= out["slow_ma"]:
        raise BacktestError("快線週期必須小於慢線週期（fast_ma < slow_ma）")
    if strategy == "rsi_reversion" and not out["oversold"] < out["overbought"]:
        raise BacktestError("需符合 超賣門檻 < 超買門檻")
    if strategy == "macd_cross" and out["macd_fast"] >= out["macd_slow"]:
        raise BacktestError("MACD 快線必須小於慢線")
    if strategy == "ma_alignment" and not (out["ma_short"] < out["ma_mid"] < out["ma_long"]):
        raise BacktestError("均線需符合 短 < 中 < 長")
    return out


# ---------------------------------------------------------------- 訊號 / 持倉狀態
def _arr(s: pd.Series) -> np.ndarray:
    return s.fillna(False).to_numpy(dtype=bool) if s.dtype == object else np.nan_to_num(s.to_numpy(dtype=float), nan=0.0).astype(bool)


def hold_from_signals(en: np.ndarray, ex: np.ndarray, start: int = 0) -> np.ndarray:
    """由收盤訊號推出持倉狀態：空手時 en 且非 ex → 持有；持有時 ex → 出場。start 之前一律空手。"""
    n = len(en)
    d = np.zeros(n, dtype=bool)
    pos = False
    for t in range(start, n):
        if pos:
            if ex[t]:
                pos = False
        elif en[t] and not ex[t]:
            pos = True
        d[t] = pos
    return d


def _trailing(en: np.ndarray, close: np.ndarray, atr_v: np.ndarray, mult: float,
              extra_exit: np.ndarray | None = None):
    """ATR 移動停損：進場（成交）後追蹤最高收盤；收盤 < 最高收盤 − mult×ATR 即出場（隔日開盤成交）。"""
    def decide(start: int = 0) -> np.ndarray:
        n = len(close)
        d = np.zeros(n, dtype=bool)
        pos, peak = False, -np.inf
        for t in range(start, n):
            if pos:
                peak = max(peak, close[t])  # 第 t0+1 根（成交日）起的收盤
                stop = peak - mult * atr_v[t] if not np.isnan(atr_v[t]) else -np.inf
                if close[t] < stop or (extra_exit is not None and extra_exit[t]):
                    pos = False
            elif en[t]:
                pos, peak = True, -np.inf
            d[t] = pos
        return d
    return decide


def regime_series(df: pd.DataFrame, adx_threshold: float) -> pd.Series:
    """行情狀態（第 t 根收盤可知）：1 上升趨勢、2 盤整、0 下跌／其他（含指標尚未算出）。
    上升：收盤 > MA200、MA200 高於 20 根前、ADX(14) ≥ 門檻；盤整：ADX < 門檻；其餘為 0（空手）。"""
    c = df["Close"]
    ma = sma(c, REGIME_MA)
    slope_up = ma > ma.shift(REGIME_SLOPE_LOOKBACK)
    ax = calc_adx(df, REGIME_ADX_WINDOW)
    valid = ma.notna() & ma.shift(REGIME_SLOPE_LOOKBACK).notna() & ax.notna()
    up = valid & (c > ma) & slope_up & (ax >= adx_threshold)
    rng = valid & (ax < adx_threshold)
    return pd.Series(np.where(up, 1, np.where(rng, 2, 0)), index=df.index)


def build_plan(strategy: str, df: pd.DataFrame, p: dict, ann_days: int = 252) -> tuple[Callable[[int], np.ndarray], int]:
    """回傳 (decide(start) → 持倉狀態陣列, 最長回看期)。d[t] 只依賴第 t 根（含）以前的資料。"""
    c, o, h, l = df["Close"], df["Open"], df["High"], df["Low"]
    cv = c.to_numpy(dtype=float)
    n = len(df)

    def sig(en, ex):
        ea, xa = _arr(en), _arr(ex)
        return lambda start=0: hold_from_signals(ea, xa, start)

    def vol_cond(pct: float) -> pd.Series:
        lr = np.log(c).diff()
        vol = lr.rolling(20, min_periods=20).std(ddof=1) * math.sqrt(ann_days)
        thr = vol.rolling(252, min_periods=252).quantile(pct / 100.0)
        return (c > sma(c, 50)) & (vol < thr)

    if strategy == "regime_switch":
        reg = regime_series(df, float(p["adx_threshold"])).to_numpy()
        hh = h.rolling(REGIME_TREND["entry_n"], min_periods=REGIME_TREND["entry_n"]).max().shift(1)
        ll = l.rolling(REGIME_TREND["exit_n"], min_periods=REGIME_TREND["exit_n"]).min().shift(1)
        t_en, t_ex = _arr(c > hh), _arr(c < ll)
        b = bollinger(c, REGIME_RANGE["bb_window"], REGIME_RANGE["bb_std"])
        r_en = _arr((c.shift(1) < b["bb_lower"].shift(1)) & (c > b["bb_lower"]))
        r_ex = _arr(c >= b["bb_mid"])

        def decide(start=0):
            d = np.zeros(n, dtype=bool)
            pos = False
            for t in range(start, n):
                g = reg[t]
                if pos:
                    # 下跌 → 出場；上升 / 盤整 → 改用「當下狀態」子策略的出場規則
                    if g == 0 or (g == 1 and t_ex[t]) or (g == 2 and r_ex[t]):
                        pos = False
                elif (g == 1 and t_en[t] and not t_ex[t]) or (g == 2 and r_en[t] and not r_ex[t]):
                    pos = True
                d[t] = pos
            return d
        return decide, REGIME_MA + REGIME_SLOPE_LOOKBACK
    if strategy == "rsi_reversion":
        r = calc_rsi(c, p["rsi_window"])
        return sig(r < p["oversold"], r > p["overbought"]), p["rsi_window"]
    if strategy == "bb_rebound":
        b = bollinger(c, p["bb_window"], p["bb_std"])
        en = (c.shift(1) < b["bb_lower"].shift(1)) & (c > b["bb_lower"])
        target = b["bb_mid"] if p["bb_exit"] == "mid" else b["bb_upper"]
        return sig(en, c >= target), p["bb_window"] + 1
    if strategy == "down_streak":
        N, M = p["streak_n"], p["max_hold"]
        black = (c < o).astype(float)
        streak = black.rolling(N, min_periods=N).sum() >= N
        en = streak & (c > sma(c, 200)) if p["use_ma200"] else streak
        ea, xa = _arr(en), _arr(c > sma(c, 5))

        def decide(start=0):
            d = np.zeros(n, dtype=bool)
            pos, held = False, 0
            for t in range(start, n):
                if pos:
                    held += 1  # 收盤 t 時已持有的 K 線數（成交日起算）
                    if xa[t] or held >= M:
                        pos = False
                elif ea[t]:
                    pos, held = True, 0
                d[t] = pos
            return d
        return decide, (200 if p["use_ma200"] else max(N, 5))
    if strategy == "ma_cross":
        f, s = sma(c, p["fast_ma"]), sma(c, p["slow_ma"])
        en = (f > s) & (f.shift(1) <= s.shift(1))
        ex = (f < s) & (f.shift(1) >= s.shift(1))
        return sig(en, ex), p["slow_ma"]
    if strategy == "donchian":
        hh = h.rolling(p["entry_n"], min_periods=p["entry_n"]).max().shift(1)  # 前 N 日最高（不含今天）
        ll = l.rolling(p["exit_n"], min_periods=p["exit_n"]).min().shift(1)
        return sig(c > hh, c < ll), p["entry_n"] + 1
    if strategy == "macd_cross":
        m = calc_macd(c, p["macd_fast"], p["macd_slow"], p["macd_signal"])
        dif, dea = m["macd_dif"], m["macd_dea"]
        up = (dif > dea) & (dif.shift(1) <= dea.shift(1))
        if p["dif_positive"]:
            up = up & (dif > 0)
        dn = (dif < dea) & (dif.shift(1) >= dea.shift(1))
        return sig(up, dn), p["macd_slow"] + p["macd_signal"]
    if strategy == "ma_alignment":
        a, b, cc = sma(c, p["ma_short"]), sma(c, p["ma_mid"]), sma(c, p["ma_long"])
        return sig((a > b) & (b > cc), a < b), p["ma_long"]
    if strategy == "ts_momentum":
        L = p["lookback"]
        ret = (c / c.shift(L) - 1).to_numpy(dtype=float)
        ym = df.index.year.to_numpy() * 12 + df.index.month.to_numpy()
        month_end = np.zeros(n, dtype=bool)
        month_end[:-1] = ym[:-1] != ym[1:]  # 交易日曆：下一個交易日換月 → 本月最後一個交易日

        def decide(start=0):
            d = np.zeros(n, dtype=bool)
            pos = False
            for t in range(start, n):
                if month_end[t] and not np.isnan(ret[t]):
                    pos = bool(ret[t] > 0)
                d[t] = pos
            return d
        return decide, L
    if strategy == "ma_filter":
        ma = sma(c, p["ma_window"])
        b = p["buffer_pct"] / 100.0
        return sig(c > ma * (1 + b), c < ma * (1 - b)), p["ma_window"]
    if strategy == "atr_trailing":
        ma20, ma60 = sma(c, 20), sma(c, 60)
        en = _arr((ma20 > ma60) & (c > ma20))
        a = calc_atr(df, p["atr_window"]).to_numpy(dtype=float)
        return _trailing(en, cv, a, p["atr_mult"]), max(60, p["atr_window"])
    if strategy == "vol_filter":
        cond = vol_cond(p["vol_pct"])
        return sig(cond, ~cond), 272  # 20 日波動率 + 252 日百分位
    if strategy == "trend_stop":
        ma20, ma60 = sma(c, 20), sma(c, 60)
        golden = (ma20 > ma60) & (ma20.shift(1) <= ma60.shift(1))
        en = _arr(golden & vol_cond(80))
        death = _arr(ma20 < ma60)
        a = calc_atr(df, 14).to_numpy(dtype=float)
        return _trailing(en, cv, a, p["atr_mult"], extra_exit=death), 272
    raise BacktestError(f"不支援的策略：{strategy}")


def signals_from_hold(d: np.ndarray, index) -> tuple[pd.Series, pd.Series]:
    """持倉狀態 → 進出場訊號（已 shift(1)：第 t 根收盤決定，第 t+1 根開盤成交）。"""
    dd = pd.Series(d, index=index)
    prev = dd.shift(1, fill_value=False)
    raw_en, raw_ex = dd & ~prev, ~dd & prev
    return raw_en.shift(1, fill_value=False).astype(bool), raw_ex.shift(1, fill_value=False).astype(bool)


def build_signals(strategy: str, df: pd.DataFrame, params: dict) -> tuple[pd.Series, pd.Series, int]:
    """相容舊介面：回傳 (entries, exits, 最少所需 K 線數)。已 shift(1)。"""
    p = resolve_params(strategy, params)
    decide, lb = build_plan(strategy, df, p)
    en, ex = signals_from_hold(decide(0), df.index)
    return en, ex, MIN_DATA_MULTIPLE * lb


# ---------------------------------------------------------------- 績效
def _max_dd_pct(eq: pd.Series) -> float | None:
    peak = eq.cummax()
    return _f((eq / peak - 1.0).min() * 100)


def perf_metrics(eq: pd.Series, init_cash: float, ann_days: int) -> dict:
    final = float(eq.iloc[-1])
    total = final / init_cash - 1
    nbars = len(eq) - 1
    cagr = None
    if nbars >= CAGR_MIN_BARS and final > 0:
        cagr = ((final / init_cash) ** (ann_days / nbars) - 1) * 100
    rets = eq.pct_change().dropna()
    sharpe = sortino = None
    if len(rets) > 2:
        sd = rets.std(ddof=1)
        if sd > 0:
            sharpe = rets.mean() / sd * math.sqrt(ann_days)
        down = math.sqrt(float((np.minimum(rets.to_numpy(), 0.0) ** 2).mean()))
        if down > 0:
            sortino = rets.mean() / down * math.sqrt(ann_days)
    mdd = _max_dd_pct(eq)
    calmar = None
    if cagr is not None and mdd is not None and mdd < 0:
        calmar = cagr / abs(mdd)
    return {
        "final_value": _f(final),
        "total_return_pct": _f(total * 100),
        "annualized_return_pct": _f(cagr),
        "max_drawdown_pct": mdd,
        "sharpe_ratio": _f(sharpe, 3),
        "sortino_ratio": _f(sortino, 3),
        "calmar_ratio": _f(calmar, 3),
    }


def _portfolio(vbt, seg: pd.DataFrame, entries, exits, init_cash, fees, slippage):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return vbt.Portfolio.from_signals(
            seg["Close"], entries, exits, price=seg["Open"], size=np.inf,
            init_cash=init_cash, fees=fees, slippage=slippage, freq="1D",
        )


def run_segment(vbt, df: pd.DataFrame, d: np.ndarray, a: int, b: int, init_cash: float, fees: float,
                slippage: float, ann_days: int, detail: bool = False) -> dict:
    """在 [a, b) 區段回測；d 必須是 decide(start=a) 的結果（a 之前空手），交易從切點之後才開始計。"""
    en, ex = signals_from_hold(d, df.index)
    seg = df.iloc[a:b]
    pf = _portfolio(vbt, seg, en.iloc[a:b], ex.iloc[a:b], init_cash, fees, slippage)
    eq = pf.value()
    tr = pf.trades.records_readable
    held = pd.Series(d, index=df.index).shift(1, fill_value=False).iloc[a:b]  # 第 t 根持有 = d[t-1]
    m = perf_metrics(eq, init_cash, ann_days)
    closed_pnl, all_pnl, trades, markers = [], [], [], []
    for _, r in tr.iterrows():
        is_closed = str(r["Status"]).lower() == "closed"
        all_pnl.append(float(r["PnL"]))  # 持有中的部位以區段最後收盤價計未實現損益
        if is_closed:
            closed_pnl.append(float(r["PnL"]))
        if detail:
            entry_t = _date_str(r["Entry Timestamp"])
            exit_t = _date_str(r["Exit Timestamp"]) if is_closed else None
            markers.append({"time": entry_t, "type": "buy", "price": _f(r["Avg Entry Price"])})
            if exit_t:
                markers.append({"time": exit_t, "type": "sell", "price": _f(r["Avg Exit Price"])})
            trades.append({
                "entry_date": entry_t, "entry_price": _f(r["Avg Entry Price"]),
                "exit_date": exit_t, "exit_price": _f(r["Avg Exit Price"]) if exit_t else None,
                "size": _f(r["Size"], 4), "pnl": _f(r["PnL"]), "return_pct": _f(float(r["Return"]) * 100),
                "status": "已平倉" if exit_t else "持有中",
            })
    wins = sum(1 for x in all_pnl if x > 0)
    cwins = sum(1 for x in closed_pnl if x > 0)
    m.update({
        # 勝率 = 所有交易（含持有中，以最後收盤價計）中賺錢的比例；另附只算已平倉的勝率
        "win_rate_pct": _f(wins / len(all_pnl) * 100) if all_pnl else None,
        "win_rate_closed_pct": _f(cwins / len(closed_pnl) * 100) if closed_pnl else None,
        "total_trades": int(len(tr)),
        "closed_trades": len(closed_pnl),
        "open_trades": int(len(tr)) - len(closed_pnl),
        "exposure_pct": _f(float(held.mean()) * 100) if len(held) else None,
        "start_date": _date_str(seg.index[0]), "end_date": _date_str(seg.index[-1]), "bars": int(len(seg)),
    })
    out = {"metrics": m}
    if detail:
        out.update({"equity": eq, "trades": trades, "markers": markers})
    return out


def buy_hold(vbt, df: pd.DataFrame, a: int, b: int, init_cash, fees, slippage, ann_days) -> tuple[dict, pd.Series]:
    seg = df.iloc[a:b]
    first = pd.Series(False, index=seg.index)
    first.iloc[0] = True
    pf = _portfolio(vbt, seg, first, pd.Series(False, index=seg.index), init_cash, fees, slippage)
    eq = pf.value()
    return perf_metrics(eq, init_cash, ann_days), eq


# ---------------------------------------------------------------- DCA
def xirr(flows: list[tuple[pd.Timestamp, float]]) -> float | None:
    """以 365 天年化的 XIRR（二分法）。flows：[(日期, 金額)]，投入為負、期末市值為正。"""
    if len(flows) < 2:
        return None
    t0 = pd.Timestamp(flows[0][0])
    ys = np.array([(pd.Timestamp(d) - t0).days / 365.0 for d, _ in flows])
    cf = np.array([float(a) for _, a in flows])

    def npv(r):
        return float((cf / (1.0 + r) ** ys).sum())

    lo, hi = -0.9999, 1.0
    f_lo = npv(lo)
    while npv(hi) * f_lo > 0 and hi < 1e6:
        hi *= 2
    if npv(hi) * f_lo > 0:
        return None
    for _ in range(300):
        mid = (lo + hi) / 2
        fm = npv(mid)
        if abs(fm) < 1e-10:
            break
        if fm * f_lo > 0:
            lo, f_lo = mid, fm
        else:
            hi = mid
    return (lo + hi) / 2


def run_dca(df: pd.DataFrame, a: int, b: int, amount: float, fee_rate: float, slippage: float,
            min_fee: float = 0.0, integer_shares: bool = False, detail: bool = False) -> dict:
    """每段從第一根 K 線（所在月份，即使在月中）開始買，之後每月第一個交易日開盤買固定金額，只買不賣。台股以整股（股）計、手續費最低 min_fee 元，
    買不足一股的零錢留到下個月一起買。"""
    o = df["Open"].to_numpy(dtype=float)
    cl = df["Close"].to_numpy(dtype=float)
    ym = df.index.year.to_numpy() * 12 + df.index.month.to_numpy()
    shares = cash = invested = cost = 0.0
    flows, values, invested_curve, buys = [], [], [], []
    for t in range(a, b):
        if t == a or ym[t] != ym[t - 1]:  # 每段第一根（含月中開始）與之後每月第一個交易日都買
            invested += amount
            cash += amount
            px = o[t] * (1 + slippage)
            if integer_shares:
                qty = math.floor(cash / (px * (1 + fee_rate)))
                fee = max(min_fee, qty * px * fee_rate) if qty > 0 else 0.0
                while qty > 0 and qty * px + fee > cash + 1e-9:
                    qty -= 1
                    fee = max(min_fee, qty * px * fee_rate) if qty > 0 else 0.0
            else:
                fee = max(min_fee, cash * fee_rate / (1 + fee_rate))
                qty = max((cash - fee) / px, 0.0)
            if qty > 0:
                shares += qty
                cash -= qty * px + fee
                cost += qty * px + fee
                buys.append({"date": _date_str(df.index[t]), "price": _f(px, 4), "shares": _f(qty, 4), "fee": _f(fee)})
            flows.append((df.index[t], -amount))
        values.append(shares * cl[t] + cash)
        invested_curve.append(invested)
    idx = df.index[a:b]
    mv = pd.Series(values, index=idx)
    final = float(mv.iloc[-1]) if len(mv) else 0.0
    x = None
    if flows:
        x = xirr(flows + [(idx[-1], final)])
    mv_nz = mv[mv > 0]
    m = {
        "invested": _f(invested), "final_value": _f(final),
        "total_return_pct": _f((final / invested - 1) * 100) if invested > 0 else None,
        "xirr_pct": _f(x * 100) if x is not None else None,
        "max_drawdown_pct": _max_dd_pct(mv_nz) if len(mv_nz) else None,
        "buys": len(buys), "shares": _f(shares, 4),
        # 平均成本（含手續費）與期末收盤價：DCA 報酬為負時，通常是平均成本高於期末價
        "avg_cost": _f(cost / shares, 4) if shares > 0 else None,
        "last_close": _f(cl[b - 1], 4) if b > a else None,
        "cash_left": _f(cash),
        "win_rate_pct": None, "total_trades": None,
        "start_date": _date_str(idx[0]), "end_date": _date_str(idx[-1]), "bars": int(len(idx)),
    }
    out = {"metrics": m}
    if detail:
        out.update({"market_value": mv, "invested_curve": pd.Series(invested_curve, index=idx), "buys": buys})
    return out


# ---------------------------------------------------------------- 切分 / walk-forward
def split_index(index, ratio: float = 0.7) -> int:
    """依「日期」切分：前 ratio 為樣本內，回傳樣本外第一根的位置。"""
    t0, t1 = index[0], index[-1]
    cut = t0 + (t1 - t0) * ratio
    return int(min(max(np.searchsorted(index, cut, side="left"), 1), len(index) - 1))


def wf_windows(index, train_years=2, test_months=6, rolls=3) -> list[tuple[int, int, int]]:
    """以資料結尾往回排 rolls 個連續測試期；每期前面需有 train_years 年資料。回傳 [(train_start, test_start, test_end)]。"""
    end = index[-1]
    out = []
    for k in range(rolls, 0, -1):
        ts = end - pd.DateOffset(months=test_months * k)
        te = end - pd.DateOffset(months=test_months * (k - 1))
        tr = ts - pd.DateOffset(years=train_years)
        if tr < index[0]:
            return []
        a = int(np.searchsorted(index, ts, side="right"))
        b = len(index) if k == 1 else int(np.searchsorted(index, te, side="right"))
        out.append((int(np.searchsorted(index, tr, side="left")), a, b))
    return out


# ---------------------------------------------------------------- 主流程
def _context(symbol, period, initial_cash, fees, slippage, refresh):
    cfg = get_strategy_config()["backtest"]
    period = period or cfg.get("default_period", "5y")
    if period not in cfg.get("allowed_periods", ["1y", "2y", "3y", "5y"]):
        raise BacktestError(f"不支援的回測區間：{period}")
    if initial_cash is None or initial_cash <= 0:
        raise BacktestError("初始資金必須大於 0")
    res = get_ohlcv(symbol, period=period, interval="1d", refresh=refresh)  # DataUnavailable 由呼叫端處理
    sym = res.symbol
    mkt = market_of(sym)
    if fees is None:
        fees = cfg["fees"].get(mkt, 0.001)
    if slippage is None:
        slippage = cfg.get("slippage", 0.0005)
    if fees < 0 or fees >= 0.5 or slippage < 0 or slippage >= 0.5:
        raise BacktestError("手續費與滑價需介於 0 與 0.5 之間（以小數表示，例如 0.001 = 0.1%）")
    df = res.df
    cp = last_closed_pos(df, "1d", sym)
    df = df.iloc[: cp + 1] if cp >= 0 else df  # 排除尚未收盤的最後一根
    return {"cfg": cfg, "period": period, "res": res, "sym": sym, "mkt": mkt, "fees": fees, "slippage": slippage,
            "df": df, "ann": CRYPTO_ANN_DAYS if mkt == "CRYPTO" else STOCK_ANN_DAYS, "init": float(initial_cash), "name": get_name(sym)}


def _flags(seg: dict, bh: dict | None = None) -> dict:
    is_m, oos_m = seg["is"], seg["oos"]
    low = (oos_m.get("total_trades") or 0) < LOW_SAMPLE_TRADES
    decay = False
    if is_m.get("sharpe_ratio") is not None and is_m["sharpe_ratio"] > 0:
        decay = oos_m.get("sharpe_ratio") is None or oos_m["sharpe_ratio"] < is_m["sharpe_ratio"] / 2
    neg = oos_m.get("annualized_return_pct") is not None and oos_m["annualized_return_pct"] < 0
    return {"low_sample": low, "oos_decay": decay, "oos_negative": neg, "eligible": not low and not neg}


def _evaluate(vbt, ctx: dict, strategy: str, p: dict, detail: bool, with_wf: bool = True) -> dict:
    df, ann, init, fees, slip = ctx["df"], ctx["ann"], ctx["init"], ctx["fees"], ctx["slippage"]
    n = len(df)
    s = split_index(df.index, float(ctx["cfg"].get("split_ratio", DEFAULT_SPLIT_RATIO)))
    spec = STRATEGY_SPECS[strategy]
    base = {"strategy": strategy, "strategy_label": spec["label"], "group": spec["group"],
            "group_label": GROUPS[spec["group"]], "params": p, "split_date": _date_str(df.index[s]) if n > 1 else None}

    if strategy == "dca":
        need = DCA_MIN_BARS
        if n < need:
            return {**base, "ok": False, "insufficient": True,
                    "message": f"資料不足：僅有 {n} 根日 K，定期定額至少需要 {need} 根。", "need": need}
        is_tw = ctx["mkt"] == "TW"
        kw = dict(amount=float(p["monthly_amount"]), fee_rate=fees, slippage=slip,
                  min_fee=float(ctx["cfg"].get("tw_min_fee", 20)) if is_tw else 0.0, integer_shares=is_tw)
        full = run_dca(df, 0, n, detail=detail, **kw)
        segs = {"full": full["metrics"], "is": run_dca(df, 0, s, **kw)["metrics"], "oos": run_dca(df, s, n, **kw)["metrics"]}
        out = {**base, "ok": True, "insufficient": False, "message": None, "segments": segs, "flags": None,
               "need": need, "walk_forward": None}
        if detail:
            out["_dca"] = full
        return out

    decide, lb = build_plan(strategy, df, p, ann)
    need = MIN_DATA_MULTIPLE * lb
    if n < need:
        return {**base, "ok": False, "insufficient": True, "need": need,
                "message": f"資料不足：僅有 {n} 根日 K，此策略最長回看期 {lb} 根，至少需要 {need} 根（2 倍）才能回測，請拉長區間或調小參數。"}
    d0, ds_ = decide(0), decide(s)
    full = run_segment(vbt, df, d0, 0, n, init, fees, slip, ann, detail=detail)
    segs = {
        "full": full["metrics"],
        "is": run_segment(vbt, df, d0, 0, s, init, fees, slip, ann)["metrics"],
        "oos": run_segment(vbt, df, ds_, s, n, init, fees, slip, ann)["metrics"],
    }
    bh = {}
    bh_full_eq = None
    for key, (a, b) in {"full": (0, n), "is": (0, s), "oos": (s, n)}.items():
        m, eq = buy_hold(vbt, df, a, b, init, fees, slip, ann)
        bh[key] = m
        if key == "full":
            bh_full_eq = eq
    wf = None
    if with_wf:
        wins = wf_windows(df.index, **{**DEFAULT_WALK_FORWARD, **ctx["cfg"].get("walk_forward", {})})
        if wins:
            rows = []
            for (tr, a, b) in wins:
                m = run_segment(vbt, df, decide(a), a, b, init, fees, slip, ann)["metrics"]
                bm, _ = buy_hold(vbt, df, a, b, init, fees, slip, ann)
                rows.append({"train_start": _date_str(df.index[tr]), "test_start": m["start_date"], "test_end": m["end_date"],
                             "total_return_pct": m["total_return_pct"], "max_drawdown_pct": m["max_drawdown_pct"],
                             "sharpe_ratio": m["sharpe_ratio"], "total_trades": m["total_trades"],
                             "win_rate_pct": m["win_rate_pct"], "benchmark_return_pct": bm["total_return_pct"]})

            def avg(k):
                v = [r[k] for r in rows if r[k] is not None]
                return _f(sum(v) / len(v), 3) if v else None
            wf = {"windows": rows, "average": {k: avg(k) for k in ("total_return_pct", "max_drawdown_pct", "sharpe_ratio",
                                                                    "total_trades", "win_rate_pct", "benchmark_return_pct")}}
        else:
            wf = {"windows": [], "average": None, "message": "資料不足以做 walk-forward（需約 3.5 年：訓練 2 年 + 測試 6 個月 × 3）"}
    out = {**base, "ok": True, "insufficient": False, "message": None, "need": need, "segments": segs,
           "benchmark": bh, "flags": _flags(segs), "walk_forward": wf}
    if strategy == "regime_switch":
        reg = regime_series(df, float(p["adx_threshold"]))

        def share(a, b):
            seg = reg.iloc[a:b]
            return {k: _f(float((seg == v).mean()) * 100, 1) for k, v in (("up", 1), ("range", 2), ("down", 0))}
        out["regime_share"] = {"full": share(0, n), "is": share(0, s), "oos": share(s, n)}
    if detail:
        out["_full"] = full
        out["_bh_eq"] = bh_full_eq
    return out


def _empty_result(ctx, strategy, p, message, need=None):
    spec = STRATEGY_SPECS[strategy]
    return {
        "ok": False, "insufficient": True, "message": message, "symbol": ctx["sym"], "name": ctx["name"],
        "market": ctx["mkt"], "strategy": strategy, "strategy_label": spec["label"], "group": spec["group"],
        "group_label": GROUPS[spec["group"]], "period": ctx["period"], "params": p, "initial_cash": ctx["init"],
        "fees": ctx["fees"], "slippage": ctx["slippage"], "bars_used": int(len(ctx["df"])), "need": need,
        "warnings": [message], "metrics": None, "equity_curve": [], "bars": [], "markers": [], "trades": [],
        "disclaimer": get_strategy_config().get("disclaimer"),
    }


def run_backtest(
    symbol: str,
    strategy: str = "ma_cross",
    period: str | None = None,
    initial_cash: float = 100000.0,
    fees: float | None = None,
    slippage: float | None = None,
    params: dict | None = None,
    refresh: bool = False,
) -> dict:
    """單一策略回測詳情（權益曲線、買賣點、交易明細、樣本內 / 樣本外、walk-forward）。"""
    import vectorbt as vbt  # 延遲載入（import 較慢）

    if strategy not in STRATEGY_SPECS:
        raise BacktestError(f"不支援的策略：{strategy}（可用：{', '.join(STRATEGIES)}）")
    p = resolve_params(strategy, params)
    ctx = _context(symbol, period, initial_cash, fees, slippage, refresh)
    ev = _evaluate(vbt, ctx, strategy, p, detail=True)
    if not ev["ok"]:
        return _empty_result(ctx, strategy, p, ev["message"], ev.get("need"))
    df = ctx["df"]
    bars = [
        {"time": _date_str(t), "open": _f(o, 4), "high": _f(h, 4), "low": _f(l, 4), "close": _f(c, 4)}
        for t, o, h, l, c in zip(df.index, df["Open"], df["High"], df["Low"], df["Close"])
    ]
    common = {
        "ok": True, "insufficient": False, "message": None, "symbol": ctx["sym"], "name": ctx["name"], "market": ctx["mkt"],
        "strategy": strategy, "strategy_label": ev["strategy_label"], "group": ev["group"], "group_label": ev["group_label"],
        "period": ctx["period"], "params": p, "initial_cash": ctx["init"], "fees": ctx["fees"], "slippage": ctx["slippage"],
        "bars_used": int(len(df)), "start_date": _date_str(df.index[0]), "end_date": _date_str(df.index[-1]),
        "split_date": ev["split_date"], "segments": ev["segments"], "bars": bars, "quality": ctx["res"].quality,
        "disclaimer": get_strategy_config().get("disclaimer"),
    }
    if strategy == "dca":
        d = ev["_dca"]
        mv, inv = d["market_value"], d["invested_curve"]
        m = dict(d["metrics"])
        curve = [{"time": _date_str(t), "strategy": _f(a), "buy_hold": _f(b)} for t, a, b in zip(mv.index, mv.to_numpy(), inv.to_numpy())]
        trades = [{"entry_date": x["date"], "entry_price": x["price"], "exit_date": None, "exit_price": None,
                   "size": x["shares"], "pnl": None, "return_pct": None, "status": f"定投買入（手續費 {x['fee']}）"} for x in d["buys"]]
        markers = [{"time": x["date"], "type": "buy", "price": x["price"]} for x in d["buys"]]
        return {**common, "is_dca": True, "metrics": m, "equity_curve": curve,
                "curve_labels": {"strategy": "DCA 市值", "buy_hold": "累積投入"},
                "markers": markers, "trades": trades, "recent_trades": trades[-10:], "benchmark": None, "flags": None,
                "walk_forward": None, "warnings": [],
                "note": "每月第一個交易日開盤買入固定金額、只買不賣；" + ("台股以整股計、每筆手續費最低 20 元，不足一股的金額留到下月。" if ctx["mkt"] == "TW" else "可買零碎單位。") + "勝率與交易次數不適用。報酬以「累積投入本金」為分母；和 Buy & Hold（區段第一天一次買進）不同，DCA 的成本是各月買價的平均，可對照平均成本與期末價。"}
    full = ev["_full"]
    eq, eq_bh = full["equity"], ev["_bh_eq"]
    bh = ev["benchmark"]["full"]
    m = {**full["metrics"],
         "benchmark_return_pct": bh["total_return_pct"], "benchmark_annualized_return_pct": bh["annualized_return_pct"],
         "benchmark_max_drawdown_pct": bh["max_drawdown_pct"], "benchmark_final_value": bh["final_value"]}
    trades = full["trades"]
    warns = []
    if len(trades) == 0:
        warns.append("此區間內策略沒有觸發任何交易（0 筆），績效等同空手；可嘗試拉長區間或調整參數。")
    if trades and trades[-1]["exit_date"] is None:
        warns.append("最後一筆交易仍持有中，績效與勝率以最新收盤價計算未實現損益。")
    fl = ev["flags"]
    if fl["low_sample"]:
        warns.append("樣本外交易少於 5 筆（樣本不足），樣本外績效參考價值有限。")
    if fl["oos_decay"]:
        warns.append("樣本外 Sharpe 低於樣本內一半（樣本外衰退），留意過擬合。")
    curve = [{"time": _date_str(t), "strategy": _f(a), "buy_hold": _f(b)}
             for t, a, b in zip(eq.index, eq.to_numpy(), eq_bh.reindex(eq.index).to_numpy())]
    return {**common, "is_dca": False, "metrics": m, "equity_curve": curve,
            "curve_labels": {"strategy": "策略權益", "buy_hold": "Buy & Hold"},
            "markers": full["markers"], "trades": trades, "recent_trades": trades[-10:],
            "benchmark": ev["benchmark"], "flags": fl, "walk_forward": ev["walk_forward"], "warnings": warns,
            "regime_share": ev.get("regime_share"),
            "note": "訊號於收盤後計算並 shift(1)，下一根 K 線開盤成交；停損同樣以收盤判斷、隔日開盤出場；純多頭、全倉進出；價格未還原股利。"}


def _badges(rows: list[dict], mode: str) -> None:
    """各組第一名（A 勝率、B CAGR、C MDD 最小且 CAGR>0、D／F Sharpe）；樣本不足或樣本外 CAGR 為負者不能當第一名。"""
    for g, metric in GROUP_BADGE_METRIC.items():
        best, best_v = None, None
        for r in rows:
            if r["group"] != g or not r["ok"] or not r["flags"]["eligible"]:
                continue
            m = r["segments"][mode]
            v = m.get(metric)
            if v is None:
                continue
            if g == "C":
                cagr = m.get("annualized_return_pct")
                if cagr is None or cagr <= 0:
                    continue
                v = -abs(v)  # MDD 越接近 0 越好
            if best_v is None or v > best_v:
                best, best_v = r, v
        if best is not None:
            best["badges"][mode] = True


def run_leaderboard(symbol: str, period: str | None = None, initial_cash: float = 100000.0, fees: float | None = None,
                    slippage: float | None = None, monthly_amount: float | None = None, refresh: bool = False) -> dict:
    """一鍵以預設參數跑完全部策略（不做參數最佳化）。DCA 固定置頂、不參與排名。"""
    import vectorbt as vbt

    ctx = _context(symbol, period, initial_cash, fees, slippage, refresh)
    rows = []
    for k in STRATEGIES:
        for var in LEADERBOARD_VARIANTS.get(k, [None]):
            over = {"monthly_amount": monthly_amount} if k == "dca" else var
            p = resolve_params(k, over)
            ev = _evaluate(vbt, ctx, k, p, detail=False)
            ev["badges"] = {"oos": False, "full": False}
            ev["row_id"] = k if var is None else k + "@" + "_".join(f"{a}{b}" for a, b in var.items())
            if var is not None:
                ev["variant"] = var
                ev["strategy_label"] = STRATEGY_SPECS[k]["label"] + "（" + "、".join(
                    f"{'ADX≥' if a == 'adx_threshold' else a + '='}{b}" for a, b in var.items()) + "）"
            rows.append(ev)
        if k in LEADERBOARD_VARIANTS:
            # 多版本只用「樣本內」Sharpe 標出較佳者，不看樣本外，避免偷看答案
            vs = [r for r in rows if r["strategy"] == k and r["ok"]]
            if vs:
                best = max(vs, key=lambda r: r["segments"]["is"].get("sharpe_ratio") if r["segments"]["is"].get("sharpe_ratio") is not None else -1e9)
                for r in vs:
                    r["is_pick"] = r is best
    ranked = [r for r in rows if r["group"] != "E"]
    _badges(ranked, "oos")
    _badges(ranked, "full")
    df = ctx["df"]
    bh = None
    if len(df) > 2:
        s = split_index(df.index, float(ctx["cfg"].get("split_ratio", DEFAULT_SPLIT_RATIO)))
        bh = {key: buy_hold(vbt, df, a, b, ctx["init"], ctx["fees"], ctx["slippage"], ctx["ann"])[0]
              for key, (a, b) in {"full": (0, len(df)), "is": (0, s), "oos": (s, len(df))}.items()}
    return {
        "symbol": ctx["sym"], "name": ctx["name"], "market": ctx["mkt"], "period": ctx["period"],
        "initial_cash": ctx["init"], "fees": ctx["fees"], "slippage": ctx["slippage"],
        "bars_used": int(len(df)), "start_date": _date_str(df.index[0]), "end_date": _date_str(df.index[-1]),
        "split_date": rows[0].get("split_date"), "split_ratio": float(ctx["cfg"].get("split_ratio", DEFAULT_SPLIT_RATIO)),
        "benchmark": bh, "rows": rows, "default_mode": "oos",
        "groups": [{"id": g, "label": l, "badge_metric": GROUP_BADGE_METRIC.get(g)} for g, l in GROUPS.items()],
        "note": "全部使用預設參數（不做參數最佳化）。指標以全序列計算，樣本外交易從切點之後才開始計。",
        "disclaimer": get_strategy_config().get("disclaimer"),
    }
