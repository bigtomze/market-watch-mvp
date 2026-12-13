"""近即時報價層（僅查價，不含任何下單功能）。

來源優先順序：
- 加密貨幣 (-USD)：Binance 公開行情 API（免 key）→ 失敗退回 yfinance
- 台股 (.TW/.TWO)：盤中用 twstock.realtime（需 success 且 latest_trade_price 不是 "-"）→ 非盤中/無成交價/失敗退回 yfinance
- 美股：yfinance（短 TTL 快取）

每筆回傳都標示 source（binance / twstock_realtime / yfinance）、updated_at（台北時間）、attempts（各來源嘗試結果）。
"""
from __future__ import annotations

import math
import threading
import time as _time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout
from datetime import datetime

import httpx

from .config import get_strategy_config
from .data_service import TAIPEI, market_of, taipei_iso

SOURCE_LABELS = {"binance": "Binance", "twstock_realtime": "twstock", "yfinance": "yfinance"}


class RealtimeError(Exception):
    """單一來源取價失敗（訊息會記錄在 attempts）。"""


def _cfg() -> dict:
    base = {"ttl_seconds": 12, "binance_base": "https://api.binance.com", "binance_timeout": 3.0,
            "twstock_timeout": 4.0, "failure_cooldown_seconds": 60}
    try:
        base.update(get_strategy_config().get("realtime", {}))
    except Exception:
        pass
    return base


_cache: dict[str, tuple[float, dict]] = {}
_cooldown: dict[str, float] = {}
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()
        _cooldown.clear()


def _num(x):
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(f) or math.isinf(f)) else f


# ---------------------------------------------------------------- Binance
def binance_pair(symbol: str) -> str:
    base, _, quote = symbol.upper().rpartition("-")
    if not base or quote not in ("USD", "USDT"):
        raise RealtimeError("Binance 不支援此交易對：%s" % symbol)
    return base + "USDT"


def _fetch_binance(symbol: str) -> dict:
    cfg = _cfg()
    pair = binance_pair(symbol)
    try:
        r = httpx.get(cfg["binance_base"].rstrip("/") + "/api/v3/ticker/24hr", params={"symbol": pair},
                      timeout=float(cfg["binance_timeout"]))
    except httpx.HTTPError as e:
        raise RealtimeError("Binance 連線失敗：%s" % type(e).__name__)
    if r.status_code != 200:
        raise RealtimeError("Binance HTTP %s%s" % (r.status_code, "（地區封鎖）" if r.status_code in (403, 451) else ""))
    try:
        j = r.json()
        price = _num(j["lastPrice"])
    except (ValueError, KeyError, TypeError):
        raise RealtimeError("Binance 回應格式異常")
    if not price or price <= 0:
        raise RealtimeError("Binance 無有效價格")
    qt = None
    if j.get("closeTime"):
        qt = taipei_iso(datetime.fromtimestamp(float(j["closeTime"]) / 1000, TAIPEI))
    return {"price": price, "volume": _num(j.get("volume")), "quote_time": qt, "pair": pair,
            "change_pct_24h": _num(j.get("priceChangePercent"))}


# ---------------------------------------------------------------- twstock
def tw_market_open(now: datetime | None = None) -> bool:
    n = (now or datetime.now(TAIPEI)).astimezone(TAIPEI)
    if n.weekday() >= 5:
        return False
    return (9, 0) <= (n.hour, n.minute) <= (13, 35)


def _twstock_call(codes: list[str]):
    import twstock

    timeout = float(_cfg()["twstock_timeout"])
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        return ex.submit(twstock.realtime.get, codes if len(codes) > 1 else codes[0]).result(timeout=timeout)
    except FutTimeout:
        raise RealtimeError("twstock.realtime 逾時（%gs）" % timeout)
    except Exception as e:
        raise RealtimeError("twstock.realtime 失敗：%s" % type(e).__name__)
    finally:
        ex.shutdown(wait=False)


def _parse_twstock(code: str, d) -> dict:
    if not isinstance(d, dict) or not d.get("success"):
        msg = d.get("rtmessage") if isinstance(d, dict) else None
        raise RealtimeError("twstock.realtime 無資料%s" % ("（%s）" % msg if msg else ""))
    rt = d.get("realtime") or {}
    p = rt.get("latest_trade_price")
    if p in (None, "", "-"):
        raise RealtimeError("twstock.realtime 尚無成交價（latest_trade_price = %r）" % (p,))
    price = _num(p)
    if not price or price <= 0:
        raise RealtimeError("twstock.realtime 成交價無效：%r" % (p,))
    info = d.get("info") or {}
    return {"price": price, "volume": _num(rt.get("accumulate_trade_volume")), "quote_time": info.get("time"),
            "high": _num(rt.get("high")), "low": _num(rt.get("low")), "open": _num(rt.get("open"))}


def prefetch_twstock(symbols: list[str]) -> dict:
    """批次呼叫一次 twstock.realtime（多檔同一請求）。回傳 {symbol: dict 或 RealtimeError}。"""
    syms = [s.upper() for s in symbols if market_of(s) == "TW"]
    out: dict = {}
    if not syms:
        return out
    codes = [s.split(".")[0] for s in syms]
    try:
        data = _twstock_call(codes)
    except RealtimeError as e:
        return {s: e for s in syms}
    for s, c in zip(syms, codes):
        try:
            if len(codes) > 1:
                out[s] = _parse_twstock(c, data.get(c) if data.get("success", True) else None)
            else:
                out[s] = _parse_twstock(c, data)
        except RealtimeError as e:
            out[s] = e
    return out


# ---------------------------------------------------------------- yfinance
def _fetch_yfinance(symbol: str) -> dict:
    import yfinance as yf

    try:
        t = yf.Ticker(symbol)
        fi = t.fast_info
        price = _num(fi["last_price"])
        if price and price > 0:
            return {"price": price, "volume": _num(fi.get("last_volume") if hasattr(fi, "get") else None),
                    "high": _num(fi["day_high"]), "low": _num(fi["day_low"]), "open": _num(fi["open"]),
                    "quote_time": None}
    except Exception:
        pass
    try:  # 備援：最新 1 分 K
        h = yf.Ticker(symbol).history(period="1d", interval="1m")
        h = h.dropna(subset=["Close"])
        if not h.empty:
            return {"price": float(h["Close"].iloc[-1]), "volume": None, "quote_time": taipei_iso(h.index[-1].to_pydatetime()),
                    "high": float(h["High"].max()), "low": float(h["Low"].min()), "open": float(h["Open"].iloc[0])}
    except Exception as e:
        raise RealtimeError("yfinance 失敗：%s" % type(e).__name__)
    raise RealtimeError("yfinance 無最新價")


# ---------------------------------------------------------------- 主流程
def _cooling(source: str) -> bool:
    with _lock:
        return _cooldown.get(source, 0) > _time.time()


def _cool(source: str) -> None:
    with _lock:
        _cooldown[source] = _time.time() + float(_cfg()["failure_cooldown_seconds"])


def get_realtime_quote(symbol: str, refresh: bool = False, now: datetime | None = None, tw_prefetch: dict | None = None) -> dict:
    sym = symbol.upper()
    ttl = float(_cfg()["ttl_seconds"])
    if not refresh:
        with _lock:
            hit = _cache.get(sym)
        if hit and _time.time() - hit[0] < ttl:
            return {**hit[1], "cached": True}

    mkt = market_of(sym)
    attempts: list[dict] = []
    q: dict | None = None
    source = None

    def attempt(src: str, fn):
        nonlocal q, source
        try:
            q = fn()
            source = src
            attempts.append({"source": src, "ok": True, "reason": None})
        except RealtimeError as e:
            attempts.append({"source": src, "ok": False, "reason": str(e)})
            if src == "binance":
                _cool("binance")

    if mkt == "CRYPTO":
        if _cooling("binance"):
            attempts.append({"source": "binance", "ok": False, "reason": "Binance 近期失敗，冷卻中，直接使用 yfinance"})
        else:
            attempt("binance", lambda: _fetch_binance(sym))
    elif mkt == "TW":
        if not tw_market_open(now):
            attempts.append({"source": "twstock_realtime", "ok": False, "reason": "非盤中（週一至週五 09:00–13:30），改用 yfinance"})
        else:
            def tw():
                r = (tw_prefetch or {}).get(sym)
                if isinstance(r, RealtimeError):
                    raise r
                if r is not None:
                    return r
                return _parse_twstock(sym.split(".")[0], _twstock_call([sym.split(".")[0]]))
            attempt("twstock_realtime", tw)
    if q is None:
        attempt("yfinance", lambda: _fetch_yfinance(sym))
    if q is None:
        raise RealtimeError("；".join("%s：%s" % (a["source"], a["reason"]) for a in attempts))

    fb = None
    if attempts and attempts[0]["source"] != source:
        fb = attempts[0]["reason"]
    res = {
        "symbol": sym, "price": q["price"], "open": q.get("open"), "high": q.get("high"), "low": q.get("low"),
        "volume": q.get("volume"), "source": source, "source_label": SOURCE_LABELS[source],
        "quote_time": q.get("quote_time"), "updated_at": taipei_iso(), "fallback_reason": fb,
        "attempts": attempts, "cached": False, "change_pct_24h": q.get("change_pct_24h"),
    }
    with _lock:
        _cache[sym] = (_time.time(), res)
    return res


def get_realtime_quotes(symbols: list[str], refresh: bool = False, now: datetime | None = None) -> list[dict]:
    """批次：台股盤中時只打一次 twstock；其餘並行。單檔失敗回 {symbol, error}。"""
    syms = [s.upper() for s in symbols]
    pre = {}
    if any(market_of(s) == "TW" for s in syms) and tw_market_open(now):
        need = [s for s in syms if market_of(s) == "TW" and (refresh or s not in _cache or _time.time() - _cache[s][0] >= float(_cfg()["ttl_seconds"]))]
        pre = prefetch_twstock(need)

    def one(s):
        try:
            return get_realtime_quote(s, refresh, now, pre)
        except RealtimeError as e:
            return {"symbol": s, "error": str(e)}

    with ThreadPoolExecutor(max_workers=6) as ex:
        return list(ex.map(one, syms))
