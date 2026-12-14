"""技術指標與異常警示（參數來自 config/strategy_config.json）。"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from .config import get_strategy_config


def sma(s: pd.Series, window: int) -> pd.Series:
    return s.rolling(window, min_periods=window).mean()


def rsi(close: pd.Series, window: int = 14) -> pd.Series:
    """Wilder RSI。"""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    avg_loss = loss.ewm(alpha=1 / window, adjust=False, min_periods=window).mean()
    out = pd.Series(np.nan, index=close.index)
    valid = avg_gain.notna() & avg_loss.notna()
    both0 = valid & (avg_gain == 0) & (avg_loss == 0)
    only_loss0 = valid & (avg_loss == 0) & (avg_gain > 0)
    normal = valid & (avg_loss > 0)
    out[normal] = 100 - 100 / (1 + avg_gain[normal] / avg_loss[normal])
    out[only_loss0] = 100.0
    out[both0] = 50.0
    return out


def bollinger(close: pd.Series, window: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, window)
    sd = close.rolling(window, min_periods=window).std(ddof=0)
    return pd.DataFrame({"bb_mid": mid, "bb_upper": mid + k * sd, "bb_lower": mid - k * sd})


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    ema_f = close.ewm(span=fast, adjust=False, min_periods=fast).mean()
    ema_s = close.ewm(span=slow, adjust=False, min_periods=slow).mean()
    dif = ema_f - ema_s
    dea = dif.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd_dif": dif, "macd_dea": dea, "macd_hist": (dif - dea) * 2})


def atr(df: pd.DataFrame, window: int = 14) -> pd.Series:
    """Wilder ATR：真實區間 TR = max(H-L, |H-前收|, |L-前收|)，以 1/window 指數平滑。只用當下與過去資料。"""
    prev = df["Close"].shift(1)
    tr = pd.concat([df["High"] - df["Low"], (df["High"] - prev).abs(), (df["Low"] - prev).abs()], axis=1).max(axis=1, skipna=True)
    tr.iloc[0] = df["High"].iloc[0] - df["Low"].iloc[0]
    return tr.ewm(alpha=1 / window, adjust=False, min_periods=window).mean()


def adx(df: pd.DataFrame, window: int = 14) -> pd.Series:
    """Wilder ADX：+DM/-DM 與 TR 以 1/window 指數平滑得 +DI/-DI，DX = |+DI − -DI| / (+DI + -DI) × 100，再平滑一次。
    只用當下與過去資料；前約 2×window 根為 NaN。"""
    h, l, c = df["High"], df["Low"], df["Close"]
    up, dn = h.diff(), -l.diff()
    pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=df.index)
    prev = c.shift(1)
    tr = pd.concat([h - l, (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1, skipna=True)
    pdm.iloc[0] = mdm.iloc[0] = np.nan
    tr.iloc[0] = np.nan
    a = 1 / window
    atr_ = tr.ewm(alpha=a, adjust=False, min_periods=window).mean()
    pdi = 100 * pdm.ewm(alpha=a, adjust=False, min_periods=window).mean() / atr_
    mdi = 100 * mdm.ewm(alpha=a, adjust=False, min_periods=window).mean() / atr_
    tot = pdi + mdi
    dx = (100 * (pdi - mdi).abs() / tot).where(tot > 0, 0.0).where(tot.notna())
    return dx.ewm(alpha=a, adjust=False, min_periods=window).mean()


def compute_indicators(df: pd.DataFrame, cfg: dict | None = None) -> pd.DataFrame:
    """回傳與 df 同索引的指標表。欄位：ma{N}、bb_*、vol_ma、rsi、macd_*。"""
    cfg = (cfg or get_strategy_config())["indicators"]
    out = pd.DataFrame(index=df.index)
    close = df["Close"]
    for w in cfg["ma"]:
        out[f"ma{w}"] = sma(close, int(w))
    bb = cfg["bollinger"]
    out = out.join(bollinger(close, int(bb["window"]), float(bb["std"])))
    out["vol_ma"] = sma(df["Volume"], int(cfg["volume_ma"]))
    out["rsi"] = rsi(close, int(cfg["rsi"]["window"]))
    m = cfg["macd"]
    out = out.join(macd(close, int(m["fast"]), int(m["slow"]), int(m["signal"])))
    return out


def _num(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(f) or math.isinf(f)) else f


def series_payload(times: list, values: pd.Series, ndigits: int = 4) -> list[dict]:
    """把指標轉成 [{time, value}]；缺值（暖機期）不輸出，前端以空白資料對齊。"""
    out = []
    for t, v in zip(times, values.to_numpy()):
        f = _num(v)
        if f is not None:
            out.append({"time": t, "value": round(f, ndigits)})
    return out


def scan_alerts(df: pd.DataFrame, ind: pd.DataFrame, pos: int, times: list, cfg: dict | None = None) -> list[dict]:
    """掃描位置 pos（最新已收盤 K 線）的異常警示。"""
    cfg = (cfg or get_strategy_config())
    a = cfg["alerts"]
    alerts: list[dict] = []
    n = len(df)
    if n == 0:
        return alerts
    pos = pos if pos >= 0 else n + pos
    pos = max(0, min(pos, n - 1))
    t = times[pos]

    def add(type_, label, level, text):
        alerts.append({"type": type_, "label": label, "level": level, "text": text, "time": t})

    vs = a.get("volume_spike", {})
    if vs.get("enabled", True):
        vol, vma = _num(df["Volume"].iloc[pos]), _num(ind["vol_ma"].iloc[pos])
        mult = float(vs.get("multiplier", 2.0))
        if vol is not None and vma and vma > 0 and vol > mult * vma:
            add("volume_spike", "量增", "warn", f"量增異常：成交量為 20 日均量的 {vol / vma:.1f} 倍（門檻 {mult:g} 倍）")

    mc = a.get("ma_cross", {})
    if mc.get("enabled", True) and pos >= 1:
        f, s = f"ma{mc.get('fast', 5)}", f"ma{mc.get('slow', 20)}"
        if f in ind and s in ind:
            f0, s0 = _num(ind[f].iloc[pos]), _num(ind[s].iloc[pos])
            f1, s1 = _num(ind[f].iloc[pos - 1]), _num(ind[s].iloc[pos - 1])
            if None not in (f0, s0, f1, s1):
                if f1 <= s1 and f0 > s0:
                    add("golden_cross", "黃金交叉", "bull", f"均線交叉：{f.upper()} 上穿 {s.upper()}（黃金交叉）")
                elif f1 >= s1 and f0 < s0:
                    add("death_cross", "死亡交叉", "bear", f"均線交叉：{f.upper()} 下穿 {s.upper()}（死亡交叉）")

    re_ = a.get("rsi_extreme", {})
    if re_.get("enabled", True):
        r = _num(ind["rsi"].iloc[pos])
        ob, os_ = float(re_.get("overbought", 70)), float(re_.get("oversold", 30))
        if r is not None:
            if r >= ob:
                add("rsi_overbought", "RSI超買", "bear", f"RSI 極端：RSI(14) = {r:.1f} ≥ {ob:g}（超買）")
            elif r <= os_:
                add("rsi_oversold", "RSI超賣", "bull", f"RSI 極端：RSI(14) = {r:.1f} ≤ {os_:g}（超賣）")

    if a.get("bollinger_break", {}).get("enabled", True):
        c, up, lo = _num(df["Close"].iloc[pos]), _num(ind["bb_upper"].iloc[pos]), _num(ind["bb_lower"].iloc[pos])
        if None not in (c, up, lo):
            if c > up:
                add("bb_upper_break", "突破上軌", "warn", f"布林突破：收盤 {c:g} 突破上軌 {up:.2f}")
            elif c < lo:
                add("bb_lower_break", "跌破下軌", "warn", f"布林突破：收盤 {c:g} 跌破下軌 {lo:.2f}")
    return alerts
