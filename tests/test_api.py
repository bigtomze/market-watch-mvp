import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend import data_service as ds
from backend.main import app
from tests.conftest import make_df

client = TestClient(app)


@pytest.fixture(autouse=True)
def fake_download(monkeypatch):
    """所有 API 測試都不連網。3363.TW 模擬查無資料，3363.TWO 才有。"""

    def fake(symbol, period, interval):
        if symbol == "3363.TW" or symbol.startswith("BAD"):
            return pd.DataFrame()
        n = {"1y": 250, "60d": 400, "3y": 156, "5y": 60, "2y": 500, "3y ": 750}.get(period, 250)
        if interval == "1d":
            n = {"1y": 250, "2y": 500, "3y": 750, "5y": 1250}.get(period, 250)
        tz = "UTC" if symbol.endswith("-USD") else ("Asia/Taipei" if ".TW" in symbol else "America/New_York")
        df = make_df(n, seed=abs(hash(symbol)) % 1000, start="2022-01-03", tz=tz)
        if interval == "60m":
            df.index = pd.date_range("2026-10-01 09:00", periods=len(df), freq="h", tz=tz)
        return df

    monkeypatch.setattr(ds, "_download", fake)


def test_index_html():
    r = client.get("/")
    assert r.status_code == 200 and "lightweight-charts" in r.text and "看盤圖表" in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/drawings.js").status_code == 200
    for needle in ["draw-toolbar", "auto-select", "btn-add", "reset-btn", "add-cost", "last-update", "live-tag"]:
        assert needle in r.text, needle


def test_watchlist_three_markets():
    j = client.get("/api/watchlist").json()
    ids = {m["id"]: m for m in j["markets"]}
    assert set(ids) == {"US", "TW", "CRYPTO"}
    assert [i["symbol"] for i in ids["TW"]["items"]] == ["006208.TW", "00646.TW", "2330.TW", "2308.TW", "2368.TW", "3189.TW", "3363.TWO"]
    assert [i["symbol"] for i in ids["US"]["items"]] == ["SPY", "QQQ", "SOXX", "NVDA", "TSM", "AVGO", "KLAC"]
    assert len(ids["CRYPTO"]["items"]) == 5
    costs = {i["symbol"]: i.get("ref_avg_cost") for i in ids["TW"]["items"]}
    assert costs["2308.TW"] == 1849 and costs["2368.TW"] == 1011 and costs["3189.TW"] == 521 and costs["3363.TWO"] == 700


def test_config_endpoint_and_health():
    assert client.get("/api/health").json()["timezone"] == "Asia/Taipei"
    cfg = client.get("/api/config").json()
    assert set(cfg["timeframes"]) == {"1H", "1D", "1W", "1M"}
    assert cfg["backtest"]["fees"] == {"TW": 0.0025, "US": 0.001, "CRYPTO": 0.001}


@pytest.mark.parametrize("sym,mkt", [("NVDA", "US"), ("2330.TW", "TW"), ("BTC-USD", "CRYPTO")])
def test_ohlcv_shape(sym, mkt):
    j = client.get("/api/ohlcv", params={"symbol": sym}).json()
    assert j["market"] == mkt and j["timeframe"] == "1D"
    assert len(j["bars"]) == 250
    for k in ["ma5", "ma20", "ma60", "bb_upper", "bb_mid", "bb_lower", "vol_ma", "rsi", "macd_dif", "macd_dea", "macd_hist"]:
        assert j["indicators"][k], k
    q = j["quality"]
    assert set(q) == {"total_bars", "dropped_rows", "filled_rows", "anomalies", "cached", "fetched_at", "price_source", "price_updated_at"}
    assert q["fetched_at"].endswith("+08:00")
    assert isinstance(j["alerts"], list)


def test_ohlcv_ref_avg_cost_and_tw_info():
    j = client.get("/api/ohlcv", params={"symbol": "2308.TW"}).json()
    assert j["ref_avg_cost"] == 1849 and j["name"] == "台達電"
    j = client.get("/api/ohlcv", params={"symbol": "NVDA"}).json()
    assert j["ref_avg_cost"] is None


def test_ohlcv_tw_numeric_and_two_fallback():
    j = client.get("/api/ohlcv", params={"symbol": "2330"}).json()
    assert j["symbol"] == "2330.TW"
    j = client.get("/api/ohlcv", params={"symbol": "3363.TW"}).json()  # 使用者輸入錯誤後綴
    assert j["symbol"] == "3363.TWO" and j["tw_info"]["market_type"] == "上櫃"


def test_ohlcv_cached_flag_and_refresh():
    assert client.get("/api/ohlcv", params={"symbol": "SPY"}).json()["quality"]["cached"] is False
    assert client.get("/api/ohlcv", params={"symbol": "SPY"}).json()["quality"]["cached"] is True
    assert client.get("/api/ohlcv", params={"symbol": "SPY", "refresh": "true"}).json()["quality"]["cached"] is False


def test_ohlcv_timeframes_and_errors():
    j = client.get("/api/ohlcv", params={"symbol": "NVDA", "tf": "1H"}).json()
    assert isinstance(j["bars"][0]["time"], int)
    assert client.get("/api/ohlcv", params={"symbol": "NVDA", "tf": "1W"}).json()["interval"] == "1wk"
    assert client.get("/api/ohlcv", params={"symbol": "NVDA", "tf": "1M"}).json()["interval"] == "1mo"
    assert client.get("/api/ohlcv", params={"symbol": "NVDA", "tf": "9X"}).status_code == 422
    r = client.get("/api/ohlcv", params={"symbol": "BAD1"})
    assert r.status_code == 404 and "查無" in r.json()["detail"]


def test_quotes_batch_partial_failure():
    j = client.get("/api/quotes", params={"symbols": "NVDA,BAD2,2330.TW"}).json()
    q = j["quotes"]
    assert q[0]["symbol"] == "NVDA" and q[0]["price"] > 0 and "change_pct" in q[0]
    assert "error" in q[1]
    assert q[2]["symbol"] == "2330.TW" and q[2]["name"] == "台積電"


def test_resolve():
    assert client.get("/api/resolve", params={"q": "2330"}).json()["symbol"] == "2330.TW"
    assert client.get("/api/resolve", params={"q": "AAPL"}).json()["symbol"] == "AAPL"


@pytest.mark.parametrize("body", [
    {"symbol": "NVDA", "strategy": "ma_cross"},
    {"symbol": "2330", "strategy": "rsi_reversion"},
    {"symbol": "BTC-USD", "strategy": "ma_cross", "fast_ma": 10, "slow_ma": 30},
])
def test_backtest_ok(body):
    r = client.post("/api/backtest", json=body)
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] is True
    m = j["metrics"]
    for k in ["total_return_pct", "annualized_return_pct", "max_drawdown_pct", "sharpe_ratio", "win_rate_pct",
              "total_trades", "final_value", "benchmark_return_pct"]:
        assert k in m
    assert m["max_drawdown_pct"] <= 0
    assert len(j["equity_curve"]) == j["bars_used"]
    assert {"time", "strategy", "buy_hold"} <= set(j["equity_curve"][0])
    assert j["initial_cash"] == 100000 and abs(j["equity_curve"][0]["strategy"] - 100000) < 1
    assert j["disclaimer"] == "歷史回測僅供研究參考，不代表未來績效"


def test_backtest_default_fees_by_market():
    assert client.post("/api/backtest", json={"symbol": "2330.TW"}).json()["fees"] == 0.0025
    assert client.post("/api/backtest", json={"symbol": "NVDA"}).json()["fees"] == 0.001
    assert client.post("/api/backtest", json={"symbol": "BTC-USD"}).json()["fees"] == 0.001
    assert client.post("/api/backtest", json={"symbol": "NVDA"}).json()["slippage"] == 0.0005
    assert client.post("/api/backtest", json={"symbol": "NVDA", "fees": 0.003}).json()["fees"] == 0.003


def test_backtest_trades_consistent():
    j = client.post("/api/backtest", json={"symbol": "SPY", "strategy": "ma_cross"}).json()
    assert j["metrics"]["total_trades"] == len(j["trades"])
    dates = {b["time"] for b in j["bars"]}
    assert all(m["time"] in dates for m in j["markers"])
    # 無前視偏差：第一筆進場日不得早於慢線暖機後的次一根
    if j["trades"]:
        assert j["trades"][0]["entry_date"] > j["bars"][20]["time"]


def test_backtest_zero_trades_is_friendly(monkeypatch):
    flat = make_df(300)
    for c in ["Open", "High", "Low", "Close"]:
        flat[c] = np.linspace(100, 130, 300)
    monkeypatch.setattr(ds, "_download", lambda *a: flat.copy())
    j = client.post("/api/backtest", json={"symbol": "NVDA", "strategy": "rsi_reversion"}).json()
    assert j["ok"] is True and j["metrics"]["total_trades"] == 0
    assert j["metrics"]["win_rate_pct"] is None
    assert any("0 筆" in w for w in j["warnings"])


def test_backtest_insufficient_data_is_friendly(monkeypatch):
    monkeypatch.setattr(ds, "_download", lambda *a: make_df(15))
    r = client.post("/api/backtest", json={"symbol": "NVDA"})
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is False and j["insufficient"] is True and "資料不足" in j["message"]


def test_backtest_validation_errors():
    assert client.post("/api/backtest", json={"symbol": "NVDA", "fast_ma": 30, "slow_ma": 10}).status_code == 422
    assert client.post("/api/backtest", json={"symbol": "NVDA", "period": "9y"}).status_code == 422
    assert client.post("/api/backtest", json={"symbol": "NVDA", "strategy": "foo"}).status_code == 422
    assert client.post("/api/backtest", json={"symbol": "NVDA", "strategy": "rsi_reversion", "oversold": 80, "overbought": 20}).status_code == 422
    assert client.post("/api/backtest", json={"symbol": "BAD3"}).status_code == 404


def test_no_trading_endpoints():
    paths = {r.path for r in app.routes}
    assert not any(w in p for p in paths for w in ("order", "trade", "broker", "buy", "sell"))
