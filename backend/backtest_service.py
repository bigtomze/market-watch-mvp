"""vectorbt 回測：均線交叉 / RSI 區間反轉。純多頭、全倉進出。

避免前視偏差：訊號以收盤價計算後 shift(1)，於下一根 K 線的「開盤價」成交。
"""
from __future__ import annotations

import math
import warnings

import numpy as np
import pandas as pd

from .config import get_strategy_config
from .data_service import DataUnavailable, get_ohlcv, last_closed_pos, market_of, get_name
from .indicators import rsi as calc_rsi, sma

STRATEGIES = ("ma_cross", "rsi_reversion")
STRATEGY_LABELS = {"ma_cross": "均線交叉", "rsi_reversion": "RSI 區間反轉"}


class BacktestError(ValueError):
    """參數錯誤（回 422，訊息為繁體中文）。"""


def _f(x, nd=2):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(v) or math.isinf(v)) else round(v, nd)


def build_signals(strategy: str, df: pd.DataFrame, params: dict) -> tuple[pd.Series, pd.Series, int]:
    """回傳 (entries, exits, 最少所需 K 線數)。已 shift(1)。"""
    close = df["Close"]
    if strategy == "ma_cross":
        fast, slow = int(params["fast_ma"]), int(params["slow_ma"])
        if fast < 1 or slow < 2:
            raise BacktestError("均線週期必須為正整數")
        if fast >= slow:
            raise BacktestError("快線週期必須小於慢線週期（fast_ma < slow_ma）")
        f, s = sma(close, fast), sma(close, slow)
        raw_en = (f > s) & (f.shift(1) <= s.shift(1))
        raw_ex = (f < s) & (f.shift(1) >= s.shift(1))
        need = slow + 5
    elif strategy == "rsi_reversion":
        w, lo, hi = int(params["rsi_window"]), float(params["oversold"]), float(params["overbought"])
        if w < 2:
            raise BacktestError("RSI 週期至少為 2")
        if not (0 < lo < hi < 100):
            raise BacktestError("需符合 0 < 超賣門檻 < 超買門檻 < 100")
        r = calc_rsi(close, w)
        raw_en = (r < lo).fillna(False)
        raw_ex = (r > hi).fillna(False)
        need = w + 5
    else:
        raise BacktestError(f"不支援的策略：{strategy}")
    entries = raw_en.shift(1, fill_value=False).astype(bool)
    exits = raw_ex.shift(1, fill_value=False).astype(bool)
    return entries, exits, max(need, 30)


def _date_str(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


def _max_dd_pct(eq: pd.Series) -> float | None:
    peak = eq.cummax()
    dd = (eq / peak - 1.0).min()
    return _f(dd * 100)


def _perf(eq: pd.Series, init_cash: float, ann_days: int) -> dict:
    final = float(eq.iloc[-1])
    days = max((eq.index[-1] - eq.index[0]).days, 1)
    total = final / init_cash - 1
    cagr = None
    if days >= 90 and final > 0:
        cagr = _f(((final / init_cash) ** (365.25 / days) - 1) * 100)
    rets = eq.pct_change().dropna()
    sharpe = None
    if len(rets) > 2 and rets.std(ddof=1) > 0:
        sharpe = _f(rets.mean() / rets.std(ddof=1) * math.sqrt(ann_days), 3)
    return {
        "final_value": _f(final),
        "total_return_pct": _f(total * 100),
        "annualized_return_pct": cagr,
        "max_drawdown_pct": _max_dd_pct(eq),
        "sharpe_ratio": sharpe,
    }


def _empty_result(symbol, name, strategy, period, init_cash, fees, slippage, params, message, bars=0):
    return {
        "ok": False, "insufficient": True, "message": message, "symbol": symbol, "name": name,
        "strategy": strategy, "strategy_label": STRATEGY_LABELS.get(strategy, strategy),
        "period": period, "params": params, "initial_cash": init_cash, "fees": fees, "slippage": slippage,
        "bars_used": bars, "warnings": [message], "metrics": None, "equity_curve": [], "bars": [],
        "markers": [], "trades": [],
    }


def run_backtest(
    symbol: str,
    strategy: str = "ma_cross",
    period: str = "2y",
    initial_cash: float = 100000.0,
    fees: float | None = None,
    slippage: float | None = None,
    params: dict | None = None,
    refresh: bool = False,
) -> dict:
    import vectorbt as vbt  # 延遲載入（import 較慢）

    cfg = get_strategy_config()["backtest"]
    if strategy not in STRATEGIES:
        raise BacktestError(f"不支援的策略：{strategy}（可用：{', '.join(STRATEGIES)}）")
    if period not in cfg.get("allowed_periods", ["1y", "2y", "3y", "5y"]):
        raise BacktestError(f"不支援的回測區間：{period}")
    if initial_cash is None or initial_cash <= 0:
        raise BacktestError("初始資金必須大於 0")
    p = {**cfg[strategy], **{k: v for k, v in (params or {}).items() if v is not None}}

    res = get_ohlcv(symbol, period=period, interval="1d", refresh=refresh)  # DataUnavailable 由呼叫端處理
    sym = res.symbol
    mkt = market_of(sym)
    if fees is None:
        fees = cfg["fees"].get(mkt, 0.001)
    if slippage is None:
        slippage = cfg.get("slippage", 0.0005)
    if fees < 0 or fees >= 0.5 or slippage < 0 or slippage >= 0.5:
        raise BacktestError("手續費與滑價需介於 0 與 0.5 之間（以小數表示，例如 0.001 = 0.1%）")
    name = get_name(sym)

    df = res.df
    cp = last_closed_pos(df, "1d", sym)
    df = df.iloc[: cp + 1] if cp >= 0 else df  # 排除尚未收盤的最後一根
    entries, exits, need = build_signals(strategy, df, p)
    if len(df) < need:
        return _empty_result(sym, name, strategy, period, initial_cash, fees, slippage, p,
                             f"資料不足：僅有 {len(df)} 根日 K，至少需要 {need} 根才能回測，請拉長區間或調小參數。", len(df))

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        pf = vbt.Portfolio.from_signals(
            df["Close"], entries, exits, price=df["Open"], size=np.inf,
            init_cash=initial_cash, fees=fees, slippage=slippage, freq="1D",
        )
        first = pd.Series(False, index=df.index)
        first.iloc[0] = True
        bh = vbt.Portfolio.from_signals(
            df["Close"], first, pd.Series(False, index=df.index), price=df["Open"], size=np.inf,
            init_cash=initial_cash, fees=fees, slippage=slippage, freq="1D",
        )
        eq = pf.value()
        eq_bh = bh.value()
        tr = pf.trades.records_readable

    ann_days = 365 if mkt == "CRYPTO" else 252
    perf = _perf(eq, initial_cash, ann_days)
    perf_bh = _perf(eq_bh, initial_cash, ann_days)

    trades, markers = [], []
    closed_pnl = []
    for _, r in tr.iterrows():
        status = str(r["Status"])
        entry_t = _date_str(r["Entry Timestamp"])
        markers.append({"time": entry_t, "type": "buy", "price": _f(r["Avg Entry Price"])})
        exit_t = None
        if status.lower() == "closed":
            exit_t = _date_str(r["Exit Timestamp"])
            markers.append({"time": exit_t, "type": "sell", "price": _f(r["Avg Exit Price"])})
            closed_pnl.append(float(r["PnL"]))
        trades.append({
            "entry_date": entry_t, "entry_price": _f(r["Avg Entry Price"]),
            "exit_date": exit_t, "exit_price": _f(r["Avg Exit Price"]) if exit_t else None,
            "size": _f(r["Size"], 4), "pnl": _f(r["PnL"]), "return_pct": _f(float(r["Return"]) * 100),
            "status": "已平倉" if exit_t else "持有中",
        })
    wins = sum(1 for x in closed_pnl if x > 0)
    win_rate = _f(wins / len(closed_pnl) * 100) if closed_pnl else None

    warns = []
    if len(trades) == 0:
        warns.append("此區間內策略沒有觸發任何交易（0 筆），績效等同空手；可嘗試拉長區間或調整參數。")
    if trades and trades[-1]["exit_date"] is None:
        warns.append("最後一筆交易仍持有中，績效以最新收盤價計算未實現損益。")

    metrics = {
        **perf,
        "win_rate_pct": win_rate,
        "total_trades": len(trades),
        "closed_trades": len(closed_pnl),
        "benchmark_return_pct": perf_bh["total_return_pct"],
        "benchmark_annualized_return_pct": perf_bh["annualized_return_pct"],
        "benchmark_max_drawdown_pct": perf_bh["max_drawdown_pct"],
        "benchmark_final_value": perf_bh["final_value"],
    }
    curve = [
        {"time": _date_str(t), "strategy": _f(a), "buy_hold": _f(b)}
        for t, a, b in zip(eq.index, eq.to_numpy(), eq_bh.reindex(eq.index).to_numpy())
    ]
    bars = [
        {"time": _date_str(t), "open": _f(o, 4), "high": _f(h, 4), "low": _f(l, 4), "close": _f(c, 4)}
        for t, o, h, l, c in zip(df.index, df["Open"], df["High"], df["Low"], df["Close"])
    ]
    return {
        "ok": True, "insufficient": False, "message": None,
        "symbol": sym, "name": name, "market": mkt, "strategy": strategy,
        "strategy_label": STRATEGY_LABELS[strategy], "period": period, "params": p,
        "initial_cash": initial_cash, "fees": fees, "slippage": slippage,
        "bars_used": int(len(df)), "start_date": _date_str(df.index[0]), "end_date": _date_str(df.index[-1]),
        "metrics": metrics, "equity_curve": curve, "bars": bars, "markers": markers,
        "trades": trades, "recent_trades": trades[-10:], "warnings": warns,
        "quality": res.quality,
        "note": "訊號於收盤後計算並 shift(1)，下一根 K 線開盤成交；純多頭、全倉進出；價格未還原股利。",
        "disclaimer": get_strategy_config().get("disclaimer"),
    }
