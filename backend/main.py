"""FastAPI 入口：API 路由 + 靜態前端。僅提供看盤、指標、警示與回測；不含任何下單 / 券商交易功能。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import data_service as ds
from .backtest_service import BacktestError, run_backtest
from .config import find_watch_item, get_strategy_config, get_watchlist
from .indicators import compute_indicators, scan_alerts, series_payload
from .models import BacktestRequest

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="三市場看盤與回測（僅供研究，不含下單）", version="0.1.0")


def _tf(tf: str) -> tuple[str, str, str]:
    tfs = get_strategy_config()["timeframes"]
    key = (tf or get_strategy_config().get("default_timeframe", "1D")).upper()
    if key not in tfs:
        raise HTTPException(422, f"不支援的週期 {tf}，可用：{', '.join(tfs)}")
    return key, tfs[key]["period"], tfs[key]["interval"]


def _fetch(symbol: str, period: str, interval: str, refresh: bool) -> ds.OhlcvResult:
    try:
        return ds.get_ohlcv(symbol, period, interval, refresh)
    except ds.DataUnavailable as e:
        raise HTTPException(404, str(e))


@app.get("/api/health")
def health():
    return {"status": "ok", "time": ds.taipei_iso(), "timezone": "Asia/Taipei"}


@app.get("/api/config")
def api_config():
    """前端用的預設值（週期、指標參數、回測預設與免責聲明）。"""
    return get_strategy_config()


@app.get("/api/watchlist")
def api_watchlist():
    wl = get_watchlist()
    markets = []
    for m in wl["markets"]:
        items = []
        for it in m["items"]:
            items.append({**it, "name": it.get("name") or ds.get_name(it["symbol"]), "market": m["id"]})
        markets.append({**m, "items": items})
    return {"markets": markets}


@app.get("/api/resolve")
def api_resolve(q: str = Query(..., min_length=1)):
    cands = ds.symbol_candidates(q)
    if not cands:
        raise HTTPException(422, "請輸入代號")
    return {"input": q, "candidates": cands, "symbol": cands[0], "market": ds.market_of(cands[0])}


@app.get("/api/ohlcv")
def api_ohlcv(symbol: str, tf: str = "1D", refresh: bool = False):
    key, period, interval = _tf(tf)
    res = _fetch(symbol, period, interval, refresh)
    df, sym = res.df, res.symbol
    ind = compute_indicators(df)
    times = [ds.to_time_key(t, interval) for t in df.index]
    pos = ds.last_closed_pos(df, interval, sym)
    alerts = scan_alerts(df, ind, pos, times)

    bars = [
        {"time": t, "open": round(o, 4), "high": round(h, 4), "low": round(l, 4), "close": round(c, 4), "volume": float(v)}
        for t, o, h, l, c, v in zip(times, df["Open"], df["High"], df["Low"], df["Close"], df["Volume"])
    ]
    indicators = {col: series_payload(times, ind[col]) for col in ind.columns}
    last_close = float(df["Close"].iloc[-1])
    prev_close = float(df["Close"].iloc[-2]) if len(df) > 1 else None
    change = None if prev_close is None else last_close - prev_close
    item = find_watch_item(sym) or {}
    return {
        "symbol": sym,
        "name": ds.get_name(sym, online=True),
        "market": ds.market_of(sym),
        "currency": ds.currency_of(sym),
        "tw_info": ds.tw_details(sym),
        "timeframe": key, "period": period, "interval": interval,
        "ref_avg_cost": item.get("ref_avg_cost"),
        "bars": bars,
        "indicators": indicators,
        "alerts": alerts,
        "alert_scan_time": times[pos] if len(times) else None,
        "last_bar_closed": bool(len(df) - 1 == pos),
        "last": {
            "time": times[-1], "close": last_close, "prev_close": prev_close,
            "change": change, "change_pct": None if not prev_close else change / prev_close * 100,
        },
        "quality": {
            "total_bars": res.quality["total_bars"], "dropped_rows": res.quality["dropped_rows"],
            "filled_rows": res.quality["filled_rows"], "anomalies": res.quality["anomalies"],
            "cached": res.quality["cached"], "fetched_at": res.quality["fetched_at"],
        },
    }


def _quote(symbol: str, refresh: bool) -> dict:
    try:
        res = ds.get_ohlcv(symbol, "1y", "1d", refresh)
    except ds.DataUnavailable as e:
        return {"symbol": symbol, "error": str(e)}
    df, sym = res.df, res.symbol
    ind = compute_indicators(df)
    times = [ds.to_time_key(t, "1d") for t in df.index]
    alerts = scan_alerts(df, ind, ds.last_closed_pos(df, "1d", sym), times)
    last = float(df["Close"].iloc[-1])
    prev = float(df["Close"].iloc[-2]) if len(df) > 1 else None
    return {
        "symbol": sym, "name": ds.get_name(sym), "market": ds.market_of(sym),
        "price": last, "prev_close": prev,
        "change_pct": None if not prev else (last / prev - 1) * 100,
        "as_of": times[-1],
        "alerts": [{"type": a["type"], "label": a["label"], "level": a["level"], "text": a["text"]} for a in alerts],
        "cached": res.quality["cached"],
    }


@app.get("/api/quotes")
def api_quotes(symbols: str, refresh: bool = False):
    """批次報價（最新收盤、漲跌幅、警示標籤）。單檔失敗不影響其他檔。"""
    syms = [s.strip() for s in symbols.split(",") if s.strip()][:30]
    if not syms:
        raise HTTPException(422, "請提供 symbols")
    with ThreadPoolExecutor(max_workers=6) as ex:
        quotes = list(ex.map(lambda s: _quote(s, refresh), syms))
    return {"quotes": quotes, "generated_at": ds.taipei_iso()}


@app.post("/api/backtest")
def api_backtest(req: BacktestRequest):
    params = {
        "fast_ma": req.fast_ma, "slow_ma": req.slow_ma,
        "rsi_window": req.rsi_window, "oversold": req.oversold, "overbought": req.overbought,
    }
    try:
        return run_backtest(
            req.symbol, req.strategy, req.period, req.initial_cash, req.fees, req.slippage, params, req.refresh
        )
    except BacktestError as e:
        raise HTTPException(422, str(e))
    except ds.DataUnavailable as e:
        raise HTTPException(404, str(e))


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
