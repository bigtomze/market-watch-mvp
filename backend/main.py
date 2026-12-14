"""FastAPI 入口：API 路由 + 靜態前端。僅提供看盤、指標、警示與回測；不含任何下單 / 券商交易功能。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import data_service as ds
from . import realtime_service as rt
from . import watchlist_service as wls
from .strategy_guide import guide_payload
from .backtest_service import BacktestError, run_backtest, run_leaderboard, strategies_payload
from .config import find_watch_item, get_strategy_config, get_watchlist
from .indicators import compute_indicators, scan_alerts, series_payload
from .models import BacktestRequest, LeaderboardRequest, WatchlistAddRequest, WatchlistPatchRequest

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="三市場看盤與回測（僅供研究，不含下單）", version="0.3.0")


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
    """前端用的預設值（週期、指標參數、回測預設、自動更新選項與免責聲明）。"""
    return get_strategy_config()


# ---------------------------------------------------------------- 自選清單
def _watchlist_payload() -> dict:
    wl = get_watchlist()
    markets = []
    for m in wl["markets"]:
        items = []
        for it in m["items"]:
            items.append({**it, "name": it.get("name") or ds.get_name(it["symbol"]), "market": m["id"]})
        markets.append({**m, "items": items})
    return {"markets": markets}


@app.get("/api/watchlist")
def api_watchlist():
    return _watchlist_payload()


def _wl_call(fn, *a, **kw):
    try:
        res = fn(*a, **kw)
    except wls.WatchlistError as e:
        raise HTTPException(e.status, str(e))
    return {**res, "watchlist": _watchlist_payload()}


@app.post("/api/watchlist/items")
def api_watchlist_add(req: WatchlistAddRequest):
    """新增自選股；已存在則更新參考均價或回傳「已存在」，不會重複加入。"""
    return _wl_call(wls.add_item, req.symbol, req.ref_avg_cost, req.market, req.name)


@app.patch("/api/watchlist/items/{symbol}")
def api_watchlist_patch(symbol: str, req: WatchlistPatchRequest):
    return _wl_call(wls.set_ref_cost, symbol, req.ref_avg_cost)


@app.delete("/api/watchlist/items/{symbol}")
def api_watchlist_delete(symbol: str):
    return _wl_call(wls.delete_item, symbol)


@app.post("/api/watchlist/reset")
def api_watchlist_reset():
    return _wl_call(wls.reset)


@app.get("/api/resolve")
def api_resolve(q: str = Query(..., min_length=1)):
    cands = ds.symbol_candidates(q)
    if not cands:
        raise HTTPException(422, "請輸入代號")
    return {"input": q, "candidates": cands, "symbol": cands[0], "market": ds.market_of(cands[0])}


# ---------------------------------------------------------------- 近即時報價
def _live_info(q: dict | None, error: str | None = None) -> dict:
    if q is None:
        return {"ok": False, "merged": False, "source": None, "source_label": None, "price": None,
                "updated_at": ds.taipei_iso(), "error": error, "fallback_reason": None, "attempts": []}
    return {"ok": True, "merged": False, "source": q["source"], "source_label": q["source_label"], "price": q["price"],
            "updated_at": q["updated_at"], "quote_time": q.get("quote_time"), "error": None,
            "fallback_reason": q.get("fallback_reason"), "attempts": q["attempts"], "cached": q.get("cached", False)}


def apply_live(df, interval: str, sym: str, refresh: bool):
    """把近即時價合併到最後一根「未收盤」K 線（只改 close，必要時擴張 high/low；不新增、不改歷史 K 線）。"""
    try:
        q = rt.get_realtime_quote(sym, refresh)
    except rt.RealtimeError as e:
        return df, _live_info(None, str(e))
    info = _live_info(q)
    price = q["price"]
    last_close = float(df["Close"].iloc[-1])
    pos = ds.last_closed_pos(df, interval, sym)
    if pos >= len(df) - 1:
        info["merge_note"] = "最後一根 K 線已收盤，未合併即時價"
    elif not (0.5 * last_close <= price <= 2.0 * last_close):
        info["merge_note"] = "即時價與最後收盤相差過大（>2 倍或 <0.5 倍），視為異常未合併"
    else:
        df = df.copy()
        i = df.index[-1]
        df.loc[i, "Close"] = price
        df.loc[i, "High"] = max(float(df.loc[i, "High"]), price)
        df.loc[i, "Low"] = min(float(df.loc[i, "Low"]), price)
        info["merged"] = True
    return df, info


@app.get("/api/quote")
def api_quote(symbol: str, refresh: bool = False):
    """單一標的近即時報價（含來源、更新時間與各來源嘗試結果）。"""
    cands = ds.symbol_candidates(symbol)
    if not cands:
        raise HTTPException(422, "請輸入代號")
    sym = cands[0]
    try:
        q = rt.get_realtime_quote(sym, refresh)
    except rt.RealtimeError as e:
        if len(cands) > 1:  # 台股 .TW / .TWO fallback
            try:
                sym = cands[1]
                q = rt.get_realtime_quote(sym, refresh)
            except rt.RealtimeError as e2:
                raise HTTPException(404, f"查無「{symbol}」的報價：{e2}")
        else:
            raise HTTPException(404, f"查無「{symbol}」的報價：{e}")
    return {**q, "name": ds.get_name(q["symbol"]), "market": ds.market_of(q["symbol"])}


# ---------------------------------------------------------------- K 線與指標
@app.get("/api/ohlcv")
def api_ohlcv(symbol: str, tf: str = "1D", refresh: bool = False, live: bool = False):
    key, period, interval = _tf(tf)
    res = _fetch(symbol, period, interval, refresh)
    df, sym = res.df, res.symbol
    live_info = None
    if live:
        df, live_info = apply_live(df, interval, sym, refresh)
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
    merged = bool(live_info and live_info["merged"])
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
        "live": live_info,
        "quality": {
            "total_bars": res.quality["total_bars"], "dropped_rows": res.quality["dropped_rows"],
            "filled_rows": res.quality["filled_rows"], "anomalies": res.quality["anomalies"],
            "cached": res.quality["cached"], "fetched_at": res.quality["fetched_at"],
            "price_source": (live_info["source"] if merged else "yfinance"),
            "price_updated_at": (live_info["updated_at"] if merged else res.quality["fetched_at"]),
        },
    }


def _quote(symbol: str, refresh: bool, live_q: dict | None = None, live: bool = False) -> dict:
    try:
        res = ds.get_ohlcv(symbol, "1y", "1d", refresh)
    except ds.DataUnavailable as e:
        return {"symbol": symbol, "error": str(e)}
    df, sym = res.df, res.symbol
    ind = compute_indicators(df)
    times = [ds.to_time_key(t, "1d") for t in df.index]
    pos = ds.last_closed_pos(df, "1d", sym)
    alerts = scan_alerts(df, ind, pos, times)
    last = float(df["Close"].iloc[-1])
    prev = float(df["Close"].iloc[-2]) if len(df) > 1 else None
    out = {
        "symbol": sym, "name": ds.get_name(sym), "market": ds.market_of(sym),
        "price": last, "prev_close": prev,
        "change_pct": None if not prev else (last / prev - 1) * 100,
        "as_of": times[-1],
        "alerts": [{"type": a["type"], "label": a["label"], "level": a["level"], "text": a["text"]} for a in alerts],
        "cached": res.quality["cached"],
        "source": "yfinance", "source_label": "yfinance", "updated_at": res.quality["fetched_at"],
    }
    if live:
        lq = live_q
        if lq is None or "error" in lq:
            out["live_error"] = (lq or {}).get("error")
        else:
            price = lq["price"]
            if 0.5 * last <= price <= 2.0 * last:
                # 最後一根未收盤 → 前收是倒數第二根；已收盤 → 前收是最後一根
                if pos < len(df) - 1:
                    base = prev  # 最後一根未收盤 → 前收是倒數第二根
                elif abs(price - last) <= 1e-9 * max(1.0, abs(last)):
                    base = prev  # 已收盤且即時價 = 收盤價（休市）→ 維持當日漲跌幅
                else:
                    base = last  # 已收盤但新交易日已開始、日線尚未出現新 K → 相對昨收
                out.update({
                    "price": price, "prev_close": base,
                    "change_pct": None if not base else (price / base - 1) * 100,
                    "source": lq["source"], "source_label": lq["source_label"], "updated_at": lq["updated_at"],
                    "fallback_reason": lq.get("fallback_reason"),
                })
    return out


@app.get("/api/quotes")
def api_quotes(symbols: str, refresh: bool = False, live: bool = False):
    """批次報價（最新收盤、漲跌幅、警示標籤）；live=true 時改用近即時價並標示來源。單檔失敗不影響其他檔。"""
    syms = [s.strip() for s in symbols.split(",") if s.strip()][:30]
    if not syms:
        raise HTTPException(422, "請提供 symbols")
    live_map: dict[str, dict] = {}
    if live:
        canon = [(ds.symbol_candidates(s) or [s])[0] for s in syms]
        for s, q in zip(canon, rt.get_realtime_quotes(canon, refresh)):
            live_map[s] = q
    with ThreadPoolExecutor(max_workers=6) as ex:
        quotes = list(ex.map(
            lambda s: _quote(s, refresh, live_map.get((ds.symbol_candidates(s) or [s])[0]), live), syms))
    return {"quotes": quotes, "generated_at": ds.taipei_iso(), "live": live}


@app.post("/api/backtest")
def api_backtest(req: BacktestRequest):
    params = {
        "fast_ma": req.fast_ma, "slow_ma": req.slow_ma,
        "rsi_window": req.rsi_window, "oversold": req.oversold, "overbought": req.overbought,
    }
    params = {k: v for k, v in params.items() if v is not None}
    params.update({k: v for k, v in (req.params or {}).items() if v is not None})
    try:
        return run_backtest(
            req.symbol, req.strategy, req.period, req.initial_cash, req.fees, req.slippage, params, req.refresh
        )
    except BacktestError as e:
        raise HTTPException(422, str(e))
    except ds.DataUnavailable as e:
        raise HTTPException(404, str(e))


@app.get("/api/strategies")
def api_strategies():
    """回測策略清單（A～E 分組、預設參數與可調範圍）。"""
    return strategies_payload()


@app.get("/api/strategy-guide")
def api_strategy_guide():
    """策略說明面板：13 張策略卡（參數表直接取自策略參數定義）與名詞解釋。"""
    return guide_payload()


@app.post("/api/leaderboard")
def api_leaderboard(req: LeaderboardRequest):
    """以預設參數對同一標的與區間跑完全部策略：樣本內 / 樣本外 / 全期績效、Buy & Hold 對照、各組徽章與防過擬合標示。"""
    try:
        return run_leaderboard(req.symbol, req.period, req.initial_cash, req.fees, req.slippage, req.monthly_amount, req.refresh)
    except BacktestError as e:
        raise HTTPException(422, str(e))
    except ds.DataUnavailable as e:
        raise HTTPException(404, str(e))


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
