"""自選股管理：新增 / 修改參考均價 / 刪除 / 重設（寫回 config/watchlist.json）。"""
from __future__ import annotations

from . import config
from . import data_service as ds

MARKET_LABELS = {"TW": ("台股", "TWD"), "US": ("美股", "USD"), "CRYPTO": ("加密貨幣", "USD")}


class WatchlistError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def decide_market(symbol: str, hint: str | None = None) -> str:
    """後綴規則優先（.TW/.TWO → TW、-USD → CRYPTO）；沒有明確後綴時才參考前端帶來的 market。"""
    s = symbol.upper()
    if s.endswith(".TW") or s.endswith(".TWO"):
        return "TW"
    m = ds.market_of(s)
    if m == "CRYPTO":
        return "CRYPTO"
    h = (hint or "").upper()
    return h if h in ("US", "CRYPTO") else "US"


def _find(data: dict, symbol: str):
    sym = symbol.upper()
    for m in data["markets"]:
        for it in m["items"]:
            if it["symbol"].upper() == sym:
                return m, it
    return None, None


def _group(data: dict, market: str) -> dict:
    for m in data["markets"]:
        if m["id"] == market:
            return m
    label, cur = MARKET_LABELS[market]
    g = {"id": market, "label": label, "currency": cur, "items": []}
    data["markets"].append(g)
    return g


def _clean_cost(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise WatchlistError(422, "參考均價必須是數字")
    if not (f > 0) or f == float("inf"):
        raise WatchlistError(422, "參考均價必須大於 0")
    return int(f) if f == int(f) else round(f, 4)


def add_item(raw_symbol: str, ref_avg_cost=None, market: str | None = None, name: str | None = None, validate: bool = True) -> dict:
    raw = (raw_symbol or "").strip().upper()
    if not raw:
        raise WatchlistError(422, "請輸入代號")
    cost = _clean_cost(ref_avg_cost)
    data = config.get_watchlist()

    # 1) 先用候選代號比對是否已存在（例如輸入 3363 → 3363.TWO）
    for cand in ds.symbol_candidates(raw):
        m, it = _find(data, cand)
        if it is not None:
            return _existing(data, m, it, cost)

    # 2) 驗證代號能抓到資料，並取得正確後綴（.TW / .TWO）
    symbol = ds.symbol_candidates(raw)[0]
    if validate:
        try:
            symbol = ds.get_ohlcv(raw).symbol
        except ds.DataUnavailable as e:
            raise WatchlistError(404, str(e))
        m, it = _find(data, symbol)
        if it is not None:
            return _existing(data, m, it, cost)

    mkt = decide_market(symbol, market)
    nm = (name or "").strip() or ds.get_name(symbol, online=True)
    item = {"symbol": symbol, "name": nm}
    if cost is not None:
        item["ref_avg_cost"] = cost
    _group(data, mkt)["items"].append(item)
    config.save_watchlist(data)
    return {"status": "added", "message": "已加入自選：%s %s" % (symbol, nm), "item": {**item, "market": mkt}}


def _existing(data: dict, group: dict, item: dict, cost) -> dict:
    if cost is not None and item.get("ref_avg_cost") != cost:
        item["ref_avg_cost"] = cost
        config.save_watchlist(data)
        return {"status": "updated", "message": "%s 已在自選清單，已更新參考均價為 %s" % (item["symbol"], cost),
                "item": {**item, "market": group["id"]}}
    return {"status": "exists", "message": "%s 已在自選清單中（未重複加入）" % item["symbol"],
            "item": {**item, "market": group["id"]}}


def set_ref_cost(symbol: str, cost) -> dict:
    cost = _clean_cost(cost)
    data = config.get_watchlist()
    g, it = _find(data, symbol)
    if it is None:
        raise WatchlistError(404, "自選清單中沒有 %s" % symbol)
    if cost is None:
        it.pop("ref_avg_cost", None)
        msg = "已清除 %s 的參考均價" % it["symbol"]
    else:
        it["ref_avg_cost"] = cost
        msg = "已更新 %s 的參考均價為 %s" % (it["symbol"], cost)
    config.save_watchlist(data)
    return {"status": "updated", "message": msg, "item": {**it, "market": g["id"]}}


def delete_item(symbol: str) -> dict:
    data = config.get_watchlist()
    g, it = _find(data, symbol)
    if it is None:
        raise WatchlistError(404, "自選清單中沒有 %s" % symbol)
    g["items"].remove(it)
    config.save_watchlist(data)
    return {"status": "deleted", "message": "已從自選刪除：%s" % it["symbol"], "item": {**it, "market": g["id"]}}


def reset() -> dict:
    config.reset_watchlist()
    return {"status": "reset", "message": "已重設為預設自選清單"}
