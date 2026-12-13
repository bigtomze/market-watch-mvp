import time
from datetime import datetime

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend import data_service as ds
from backend import realtime_service as rt
from backend.main import app
from tests.conftest import make_df

client = TestClient(app)
TPE = ds.TAIPEI
OPEN = datetime(2026, 12, 14, 10, 30, tzinfo=TPE)  # 週一盤中
CLOSED = datetime(2026, 12, 13, 10, 30, tzinfo=TPE)  # 週日


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._b = body

    def json(self):
        if self._b is None:
            raise ValueError("no json")
        return self._b


BINANCE_OK = {"lastPrice": "48123.45", "volume": "1234.5", "priceChangePercent": "-0.5", "closeTime": 1797170000000}


def yf_stub(price=100.0):
    calls = []

    def f(symbol):
        calls.append(symbol)
        return {"price": price, "volume": None, "quote_time": None, "high": price, "low": price, "open": price}

    f.calls = calls
    return f


# ---------------- Binance
def test_binance_success(monkeypatch):
    seen = {}

    def fake_get(url, params=None, timeout=None):
        seen.update(url=url, params=params, timeout=timeout)
        return FakeResp(200, BINANCE_OK)

    monkeypatch.setattr(rt.httpx, "get", fake_get)
    y = yf_stub()
    monkeypatch.setattr(rt, "_fetch_yfinance", y)
    q = rt.get_realtime_quote("BTC-USD")
    assert q["source"] == "binance" and q["price"] == 48123.45 and q["fallback_reason"] is None
    assert seen["params"] == {"symbol": "BTCUSDT"} and seen["timeout"] <= 3
    assert y.calls == []
    assert q["updated_at"].endswith("+08:00")


@pytest.mark.parametrize("resp", [
    FakeResp(451), FakeResp(400, {"msg": "Invalid symbol"}), FakeResp(200, {"oops": 1}), FakeResp(200, {"lastPrice": "0"}),
    httpx.ConnectTimeout("t"), httpx.ConnectError("x"),
])
def test_binance_failure_falls_back_to_yfinance(monkeypatch, resp):
    def fake_get(*a, **k):
        if isinstance(resp, Exception):
            raise resp
        return resp

    monkeypatch.setattr(rt.httpx, "get", fake_get)
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub(47000.0))
    q = rt.get_realtime_quote("ETH-USD")
    assert q["source"] == "yfinance" and q["price"] == 47000.0
    assert q["fallback_reason"] and "Binance" in q["fallback_reason"]
    assert [a["source"] for a in q["attempts"]] == ["binance", "yfinance"]
    assert q["attempts"][0]["ok"] is False


def test_binance_failure_enters_cooldown(monkeypatch):
    n = {"c": 0}

    def fake_get(*a, **k):
        n["c"] += 1
        return FakeResp(451)

    monkeypatch.setattr(rt.httpx, "get", fake_get)
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub())
    rt.get_realtime_quote("BTC-USD", refresh=True)
    q = rt.get_realtime_quote("SOL-USD", refresh=True)
    assert n["c"] == 1  # 第二次直接冷卻，不再打 Binance
    assert "冷卻" in q["fallback_reason"]


def test_binance_pair_mapping():
    assert rt.binance_pair("BTC-USD") == "BTCUSDT" and rt.binance_pair("bnb-usd") == "BNBUSDT"
    with pytest.raises(rt.RealtimeError):
        rt.binance_pair("BTC-EUR")


# ---------------- twstock
def tw_payload(price="2050.0"):
    return {"success": True, "info": {"code": "2330", "time": "2026-12-14 10:30:00"},
            "realtime": {"latest_trade_price": price, "accumulate_trade_volume": "1000", "high": "2060", "low": "2040", "open": "2045"}}


def test_twstock_success_during_market(monkeypatch):
    monkeypatch.setattr("twstock.realtime.get", lambda codes: tw_payload())
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub())
    q = rt.get_realtime_quote("2330.TW", now=OPEN)
    assert q["source"] == "twstock_realtime" and q["price"] == 2050.0 and q["high"] == 2060.0
    assert q["quote_time"] == "2026-12-14 10:30:00"


@pytest.mark.parametrize("payload", [tw_payload("-"), {"success": False, "rtmessage": "查無"}, None, ValueError("boom")])
def test_twstock_invalid_falls_back(monkeypatch, payload):
    def fake(codes):
        if isinstance(payload, Exception):
            raise payload
        return payload

    monkeypatch.setattr("twstock.realtime.get", fake)
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub(1999.0))
    q = rt.get_realtime_quote("2330.TW", now=OPEN)
    assert q["source"] == "yfinance" and q["price"] == 1999.0 and "twstock" in q["fallback_reason"]


def test_twstock_timeout_falls_back(monkeypatch):
    monkeypatch.setattr(rt, "_cfg", lambda: {"ttl_seconds": 12, "twstock_timeout": 0.2, "failure_cooldown_seconds": 60,
                                              "binance_base": "x", "binance_timeout": 1})
    monkeypatch.setattr("twstock.realtime.get", lambda codes: time.sleep(1.5) or tw_payload())
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub())
    t = time.time()
    q = rt.get_realtime_quote("2330.TW", now=OPEN)
    assert time.time() - t < 1.2 and q["source"] == "yfinance" and "逾時" in q["fallback_reason"]


def test_twstock_skipped_outside_market_hours(monkeypatch):
    def boom(codes):
        raise AssertionError("非盤中不應呼叫 twstock.realtime")

    monkeypatch.setattr("twstock.realtime.get", boom)
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub())
    q = rt.get_realtime_quote("3363.TWO", now=CLOSED)
    assert q["source"] == "yfinance" and "非盤中" in q["fallback_reason"]
    assert rt.tw_market_open(OPEN) and not rt.tw_market_open(CLOSED)
    assert not rt.tw_market_open(datetime(2026, 12, 14, 14, 0, tzinfo=TPE))


def test_twstock_batch_single_call(monkeypatch):
    calls = []

    def fake(codes):
        calls.append(codes)
        return {"2330": tw_payload("2050"), "2308": tw_payload("-"), "success": True}

    monkeypatch.setattr("twstock.realtime.get", fake)
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub(900.0))
    out = rt.get_realtime_quotes(["2330.TW", "2308.TW"], now=OPEN)
    assert len(calls) == 1 and calls[0] == ["2330", "2308"]
    assert out[0]["source"] == "twstock_realtime" and out[1]["source"] == "yfinance"


# ---------------- 美股短快取
def test_us_uses_yfinance_with_short_ttl_cache(monkeypatch):
    y = yf_stub(130.0)
    monkeypatch.setattr(rt, "_fetch_yfinance", y)
    q1 = rt.get_realtime_quote("NVDA")
    q2 = rt.get_realtime_quote("NVDA")
    assert q1["source"] == "yfinance" and q1["cached"] is False and q2["cached"] is True and len(y.calls) == 1
    rt.get_realtime_quote("NVDA", refresh=True)
    assert len(y.calls) == 2
    ts, val = rt._cache["NVDA"]
    rt._cache["NVDA"] = (ts - 100, val)  # 過期
    rt.get_realtime_quote("NVDA")
    assert len(y.calls) == 3
    assert 10 <= rt._cfg()["ttl_seconds"] <= 15


def test_all_sources_fail_raises(monkeypatch):
    def bad(symbol):
        raise rt.RealtimeError("yfinance 無最新價")

    monkeypatch.setattr(rt, "_fetch_yfinance", bad)
    with pytest.raises(rt.RealtimeError):
        rt.get_realtime_quote("ZZZ")
    out = rt.get_realtime_quotes(["ZZZ"])
    assert "error" in out[0]


# ---------------- API 整合：合併進最後一根未收盤 K 線
@pytest.fixture
def crypto_df(monkeypatch):
    def fake(symbol, period, interval):
        df = make_df(120, seed=5, start="2026-08-17", tz="UTC")
        today = pd.Timestamp.now(tz="UTC").normalize()
        df.index = pd.date_range(end=today, periods=len(df), freq="D")  # 最後一根 = 今日（未收盤）
        return df

    monkeypatch.setattr(ds, "_download", fake)


def test_ohlcv_live_merges_into_open_bar(monkeypatch, crypto_df):
    base = client.get("/api/ohlcv", params={"symbol": "BTC-USD"}).json()
    last = base["bars"][-1]
    price = round(last["high"] * 1.01, 2)
    monkeypatch.setattr(rt.httpx, "get", lambda *a, **k: FakeResp(200, {**BINANCE_OK, "lastPrice": str(price)}))
    j = client.get("/api/ohlcv", params={"symbol": "BTC-USD", "live": "true"}).json()
    assert j["live"]["merged"] is True and j["live"]["source"] == "binance"
    b = j["bars"][-1]
    assert b["close"] == price and b["high"] == price and b["low"] == last["low"] and b["open"] == last["open"]
    assert j["bars"][:-1] == base["bars"][:-1]  # 歷史 K 線完全不變
    assert j["quality"]["price_source"] == "binance" and j["quality"]["price_updated_at"].endswith("+08:00")
    # 快取中的歷史資料未被汙染
    again = client.get("/api/ohlcv", params={"symbol": "BTC-USD"}).json()
    assert again["bars"][-1] == last and again["quality"]["price_source"] == "yfinance"


def test_ohlcv_live_low_extends_and_outlier_rejected(monkeypatch, crypto_df):
    base = client.get("/api/ohlcv", params={"symbol": "BTC-USD"}).json()
    last = base["bars"][-1]
    low = round(last["low"] * 0.99, 2)
    monkeypatch.setattr(rt.httpx, "get", lambda *a, **k: FakeResp(200, {**BINANCE_OK, "lastPrice": str(low)}))
    b = client.get("/api/ohlcv", params={"symbol": "BTC-USD", "live": "true", "refresh": "true"}).json()["bars"][-1]
    assert b["low"] == low and b["close"] == low
    monkeypatch.setattr(rt.httpx, "get", lambda *a, **k: FakeResp(200, {**BINANCE_OK, "lastPrice": str(last["close"] * 5)}))
    j = client.get("/api/ohlcv", params={"symbol": "BTC-USD", "live": "true", "refresh": "true"}).json()
    assert j["live"]["merged"] is False and "異常" in j["live"]["merge_note"]


def test_ohlcv_live_not_merged_when_bar_closed(monkeypatch):
    monkeypatch.setattr(ds, "_download", lambda *a: make_df(120, start="2025-06-02", tz="America/New_York"))
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub(120.0))
    j = client.get("/api/ohlcv", params={"symbol": "NVDA", "live": "true"}).json()
    assert j["live"]["merged"] is False and "已收盤" in j["live"]["merge_note"]


def test_ohlcv_live_failure_is_graceful(monkeypatch, crypto_df):
    monkeypatch.setattr(rt.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("x")))

    def bad(symbol):
        raise rt.RealtimeError("yfinance 無最新價")

    monkeypatch.setattr(rt, "_fetch_yfinance", bad)
    r = client.get("/api/ohlcv", params={"symbol": "BTC-USD", "live": "true"})
    assert r.status_code == 200 and r.json()["live"]["ok"] is False and r.json()["live"]["error"]


def test_quote_endpoint_and_quotes_live(monkeypatch, crypto_df):
    monkeypatch.setattr(rt.httpx, "get", lambda *a, **k: FakeResp(200, BINANCE_OK))
    q = client.get("/api/quote", params={"symbol": "BTC-USD"}).json()
    assert q["source"] == "binance" and q["price"] == 48123.45 and q["market"] == "CRYPTO" and q["updated_at"].endswith("+08:00")
    close = client.get("/api/ohlcv", params={"symbol": "BTC-USD"}).json()["last"]["close"]
    monkeypatch.setattr(rt.httpx, "get", lambda *a, **k: FakeResp(200, {**BINANCE_OK, "lastPrice": str(close * 1.02)}))
    monkeypatch.setattr(rt, "_fetch_yfinance", yf_stub(77.0))
    rt.clear_cache()
    qs = client.get("/api/quotes", params={"symbols": "BTC-USD,NOPE_NOT", "live": "true"}).json()
    assert qs["live"] is True
    assert qs["quotes"][0]["source"] == "binance" and qs["quotes"][0]["source_label"] == "Binance"
    assert qs["quotes"][1]["symbol"] == "NOPE_NOT" and qs["quotes"][1]["source"] in ("yfinance",)
    plain = client.get("/api/quotes", params={"symbols": "BTC-USD"}).json()["quotes"][0]
    assert plain["source"] == "yfinance"
