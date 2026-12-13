"""資料層：yfinance OHLCV + twstock 台股資訊 + 資料品質檢查 + TTL 快取。

重點：
- 缺值（OHLC 為 NaN）一律直接濾除，不做內插；成交量缺值補 0。
- 回傳 quality：total_bars / dropped_rows / filled_rows / anomalies / cached / fetched_at（台北時間）。
- 記憶體 TTL 快取（預設 300 秒），refresh=True 強制重抓。
"""
from __future__ import annotations

import re
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .config import find_watch_item, get_strategy_config

TAIPEI = ZoneInfo("Asia/Taipei")
OHLC = ["Open", "High", "Low", "Close"]
COLUMNS = OHLC + ["Volume"]


class DataUnavailable(Exception):
    """查無資料（代號錯誤、下市、網路問題等）。"""


# ---------------------------------------------------------------- 代號處理
_TW_NUMERIC = re.compile(r"^\d{4,6}[A-Z]?$")


def _tw_info(code: str):
    """查 twstock 靜態代號表；任何例外都回 None（安全 fallback）。"""
    try:
        import twstock  # 延遲載入，避免啟動時間過長

        return twstock.codes.get(code)
    except Exception:
        return None


def symbol_candidates(raw: str) -> list[str]:
    """把使用者輸入轉成 Yahoo Finance 代號候選清單（依優先順序）。"""
    s = (raw or "").strip().upper()
    if not s:
        return []
    if s.endswith(".TW") or s.endswith(".TWO"):
        code, suffix = s.rsplit(".", 1)
        other = "TWO" if suffix == "TW" else "TW"
        info = _tw_info(code)
        if info is not None:  # twstock 認得 → 以其市場別為優先
            first = "TWO" if info.market == "上櫃" else "TW"
            return [f"{code}.{first}", f"{code}.{'TW' if first == 'TWO' else 'TWO'}"]
        return [s, f"{code}.{other}"]
    if _TW_NUMERIC.match(s):
        info = _tw_info(s)
        if info is not None and info.market == "上櫃":
            return [f"{s}.TWO", f"{s}.TW"]
        return [f"{s}.TW", f"{s}.TWO"]
    return [s]


def market_of(symbol: str) -> str:
    s = symbol.upper()
    if s.endswith(".TW") or s.endswith(".TWO"):
        return "TW"
    if re.search(r"-(USD|USDT|USDC|EUR|BTC)$", s):
        return "CRYPTO"
    return "US"


def currency_of(symbol: str) -> str:
    return "TWD" if market_of(symbol) == "TW" else "USD"


_name_cache: dict[str, str] = {}


def _yf_name(symbol: str) -> str:
    import yfinance as yf

    info = yf.Ticker(symbol).get_info()
    return info.get("longName") or info.get("shortName") or symbol


def get_name(symbol: str, online: bool = False) -> str:
    """台股用 twstock 中文名；其餘優先用自選清單名稱，必要時才連線查 yfinance（逾時 4 秒 fallback）。"""
    sym = symbol.upper()
    if market_of(sym) == "TW":
        info = _tw_info(sym.split(".")[0])
        if info is not None and getattr(info, "name", None):
            return info.name
    item = find_watch_item(sym)
    if item and item.get("name"):
        return item["name"]
    if sym in _name_cache:
        return _name_cache[sym]
    if online:
        ex = ThreadPoolExecutor(max_workers=1)
        try:
            _name_cache[sym] = ex.submit(_yf_name, sym).result(timeout=4)
        except (FutTimeout, Exception):
            _name_cache[sym] = sym
        finally:
            ex.shutdown(wait=False)
        return _name_cache[sym]
    return sym


def tw_details(symbol: str) -> dict | None:
    """台股市場別 / 產業 / 類型（twstock）；非台股或查不到回 None。"""
    if market_of(symbol) != "TW":
        return None
    info = _tw_info(symbol.upper().split(".")[0])
    if info is None:
        return None
    return {
        "name": info.name,
        "market_type": info.market,  # 上市 / 上櫃
        "industry": info.group or None,
        "kind": info.type,
    }


# ---------------------------------------------------------------- 時間處理
def now_taipei() -> datetime:
    return datetime.now(TAIPEI)


def taipei_iso(dt: datetime | None = None) -> str:
    return (dt or now_taipei()).astimezone(TAIPEI).isoformat(timespec="seconds")


def to_time_key(ts: pd.Timestamp, interval: str):
    """日線以上回傳 'YYYY-MM-DD'；盤中回傳「台北牆上時間視為 UTC」的秒數，使圖表軸顯示台北時間。"""
    if interval in ("1d", "1wk", "1mo"):
        return ts.strftime("%Y-%m-%d")
    t = ts.tz_convert(TAIPEI) if ts.tzinfo is not None else ts.tz_localize("UTC").tz_convert(TAIPEI)
    return int(t.replace(tzinfo=timezone.utc).timestamp())


_CLOSE_LOCAL = {"TW": (13, 30), "US": (16, 0)}


def last_closed_pos(df: pd.DataFrame, interval: str, symbol: str, now: datetime | None = None) -> int:
    """回傳最新「已收盤」K 線的位置；若最後一根尚未收盤則回 -2（位置 len-2）。df 至少 1 筆。"""
    n = len(df)
    if n == 0:
        return -1
    now = now or datetime.now(timezone.utc)
    last = df.index[-1]
    mkt = market_of(symbol)
    if interval == "60m" or interval == "1h":
        end = last + timedelta(hours=1)
        end = end.tz_convert("UTC") if end.tzinfo is not None else end.tz_localize("UTC")
        return n - 1 if end <= pd.Timestamp(now) else max(n - 2, 0)
    tz = last.tzinfo or timezone.utc
    local = now.astimezone(tz)
    d = last.date()
    today = local.date()
    if interval == "1d":
        if d < today:
            return n - 1
        if mkt == "CRYPTO":  # 加密貨幣以 UTC 日界線，當日 K 線未收
            return max(n - 2, 0)
        h, m = _CLOSE_LOCAL.get(mkt, (16, 0))
        closed = d < today or (local.hour, local.minute) >= (h, m)
        return n - 1 if closed else max(n - 2, 0)
    if interval == "1wk":
        week_start = today - timedelta(days=today.weekday())
        if mkt != "CRYPTO" and today.weekday() >= 5:  # 週末：該週股市已收盤
            week_start = today + timedelta(days=7 - today.weekday())
        return n - 1 if d < week_start else max(n - 2, 0)
    if interval == "1mo":
        return n - 1 if (d.year, d.month) < (today.year, today.month) else max(n - 2, 0)
    return n - 1


# ---------------------------------------------------------------- 資料品質
def clean_ohlcv(raw: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """資料品質檢查。回傳 (乾淨 df, quality 片段)。不對 OHLC 做內插。"""
    anomalies: list[str] = []
    dropped = 0
    filled = 0
    df = raw.copy() if raw is not None else pd.DataFrame()
    raw_rows = len(df)
    if df.empty:
        return pd.DataFrame(columns=COLUMNS), {
            "raw_rows": 0, "total_bars": 0, "dropped_rows": 0, "filled_rows": 0, "anomalies": ["無任何資料列"]}
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    for c in OHLC:
        if c not in df.columns:
            raise DataUnavailable(f"資料缺少欄位 {c}")
    if "Volume" not in df.columns:
        df["Volume"] = 0.0
        anomalies.append("資料缺少成交量欄位，已整欄補 0")
    df = df[COLUMNS].astype(float)

    # 1) 重複時間戳（保留最後一筆）
    dup = df.index.duplicated(keep="last")
    if dup.any():
        dropped += int(dup.sum())
        anomalies.append(f"移除 {int(dup.sum())} 筆重複時間戳")
        df = df[~dup]
    # 2) 升冪排序
    if not df.index.is_monotonic_increasing:
        df = df.sort_index()
        anomalies.append("時間序列未排序，已依時間升冪排序")
    # 3) OHLC 缺值：直接濾除（不內插）
    na = df[OHLC].isna().any(axis=1)
    if na.any():
        dropped += int(na.sum())
        anomalies.append(f"移除 {int(na.sum())} 筆 OHLC 缺值（未內插）")
        df = df[~na]
    # 4) 非正數價格
    nonpos = (df[OHLC] <= 0).any(axis=1)
    if nonpos.any():
        dropped += int(nonpos.sum())
        anomalies.append(f"移除 {int(nonpos.sum())} 筆非正數價格")
        df = df[~nonpos]
    # 5) High < Low
    hl = df["High"] < df["Low"]
    if hl.any():
        dropped += int(hl.sum())
        anomalies.append(f"移除 {int(hl.sum())} 筆 High < Low 異常")
        df = df[~hl]
    # 6) 收盤/開盤超出高低區間：只標記不修改
    out = (df["Close"] > df["High"] * 1.0000001) | (df["Close"] < df["Low"] * 0.9999999) | \
          (df["Open"] > df["High"] * 1.0000001) | (df["Open"] < df["Low"] * 0.9999999)
    if out.any():
        anomalies.append(f"{int(out.sum())} 筆開/收盤價超出高低價區間（僅標記，未修改）")
    # 7) 成交量缺值或負值補 0
    badvol = df["Volume"].isna() | (df["Volume"] < 0)
    if badvol.any():
        filled += int(badvol.sum())
        anomalies.append(f"{int(badvol.sum())} 筆成交量缺值/負值已補 0")
        df.loc[badvol, "Volume"] = 0.0
    return df, {
        "raw_rows": raw_rows,
        "total_bars": int(len(df)),
        "dropped_rows": int(dropped),
        "filled_rows": int(filled),
        "anomalies": anomalies,
    }


# ---------------------------------------------------------------- 下載 + 快取
def _download(symbol: str, period: str, interval: str) -> pd.DataFrame:
    """實際呼叫 yfinance（測試時會被 monkeypatch 取代）。"""
    import yfinance as yf

    try:
        return yf.Ticker(symbol).history(period=period, interval=interval, auto_adjust=False, actions=False)
    except Exception as e:  # yfinance 對查無代號會丟例外或印錯誤
        raise DataUnavailable(f"{symbol} 抓取失敗：{e}") from e


@dataclass
class OhlcvResult:
    symbol: str
    period: str
    interval: str
    df: pd.DataFrame
    quality: dict


_cache: dict[tuple[str, str, str], tuple[float, OhlcvResult]] = {}
_cache_lock = threading.Lock()


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _ttl() -> float:
    try:
        return float(get_strategy_config().get("cache_ttl_seconds", 300))
    except Exception:
        return 300.0


def _fetch_one(symbol: str, period: str, interval: str, refresh: bool) -> OhlcvResult:
    key = (symbol, period, interval)
    if not refresh:
        with _cache_lock:
            hit = _cache.get(key)
        if hit and _time.time() - hit[0] < _ttl():
            r = hit[1]
            return OhlcvResult(r.symbol, r.period, r.interval, r.df, {**r.quality, "cached": True})
    raw = _download(symbol, period, interval)
    df, q = clean_ohlcv(raw)
    if df.empty:
        raise DataUnavailable(f"查無 {symbol} 的有效資料")
    q = {**q, "cached": False, "fetched_at": taipei_iso()}
    res = OhlcvResult(symbol, period, interval, df, q)
    with _cache_lock:
        _cache[key] = (_time.time(), res)
    return res


def get_ohlcv(raw_symbol: str, period: str = "1y", interval: str = "1d", refresh: bool = False) -> OhlcvResult:
    """抓取 OHLCV；台股純數字代號會自動解析 .TW / .TWO，並在第一候選無資料時 fallback。"""
    cands = symbol_candidates(raw_symbol)
    if not cands:
        raise DataUnavailable("請輸入代號")
    last_err: Exception | None = None
    for sym in cands:
        try:
            return _fetch_one(sym, period, interval, refresh)
        except DataUnavailable as e:
            last_err = e
    raise DataUnavailable(f"查無「{raw_symbol}」的資料（已嘗試：{', '.join(cands)}）") from last_err
