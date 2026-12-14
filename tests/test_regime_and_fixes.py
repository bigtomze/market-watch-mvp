"""v0.5：DCA 先漲後跌的回歸測試（2308.TW 樣本外情境）、勝率含持有中部位、ADX、F 組狀態切換（皆不連網）。"""
import numpy as np
import pandas as pd
import pytest
import vectorbt as vbt
from fastapi.testclient import TestClient

from backend import backtest_service as bs
from backend import data_service as ds
from backend import strategy_guide as sg
from backend.indicators import adx
from backend.main import app
from tests.conftest import make_df

client = TestClient(app)


def ohlc(close, start="2020-01-02", tz="America/New_York", spread=0.01):
    c = np.asarray(close, dtype=float)
    idx = pd.bdate_range(start, periods=len(c), tz=tz)
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"Open": o, "High": np.maximum(o, c) * (1 + spread), "Low": np.minimum(o, c) * (1 - spread),
                         "Close": c, "Volume": 1e6}, index=idx)


# ------------------------------------------------------------------ DCA：先大漲再大跌
# 2308.TW 樣本外（2025-06-16 ~ 2026-12-14）實際的 19 個買進日與開盤價（證交所 / yfinance 一致），期末收盤 940
TW2308_BUYS = [("2025-06-16", 398), ("2025-07-01", 417), ("2025-08-04", 579), ("2025-09-01", 706), ("2025-10-01", 870),
               ("2025-11-03", 992), ("2025-12-01", 936), ("2026-01-02", 970), ("2026-02-02", 1185), ("2026-03-02", 1355),
               ("2026-04-01", 1465), ("2026-05-04", 2250), ("2026-06-01", 2450), ("2026-07-01", 2020), ("2026-08-03", 1610),
               ("2026-09-01", 1845), ("2026-10-01", 1925), ("2026-11-02", 1255), ("2026-12-01", 1155)]


def _tw2308_df():
    idx = pd.DatetimeIndex([d for d, _ in TW2308_BUYS] + ["2026-12-14"]).tz_localize("Asia/Taipei")
    o = np.array([p for _, p in TW2308_BUYS] + [950], dtype=float)
    c = np.r_[o[:-1], 940.0]
    return pd.DataFrame({"Open": o, "High": np.maximum(o, c), "Low": np.minimum(o, c), "Close": c, "Volume": 1.0}, index=idx)


def test_dca_2308_oos_regression_numbers():
    """2308.TW 樣本外 DCA −4.98% 是正確結果：平均成本約 989.5 高於期末價 940（不是程式錯誤）。"""
    df = _tw2308_df()
    r = bs.run_dca(df, 0, len(df), 10000, 0.0025, 0.0005, min_fee=20, integer_shares=True, detail=True)
    m = r["metrics"]
    assert m["buys"] == 19 and m["invested"] == 190000 and m["shares"] == 191
    assert m["final_value"] == pytest.approx(180541.47, abs=0.01)
    assert m["total_return_pct"] == pytest.approx(-4.98, abs=0.01)
    assert m["xirr_pct"] == pytest.approx(-6.37, abs=0.05)
    assert m["avg_cost"] == pytest.approx(989.52, abs=0.01) and m["last_close"] == 940
    assert m["avg_cost"] > m["last_close"]
    # 期末市值 = 股數 × 期末價 + 剩餘現金；報酬分母是累積投入
    assert m["final_value"] == pytest.approx(m["shares"] * 940 + m["cash_left"], abs=0.01)
    assert m["total_return_pct"] == pytest.approx((m["final_value"] / m["invested"] - 1) * 100, abs=0.01)


def test_dca_rise_then_crash_negative_while_buy_hold_positive():
    up = np.linspace(100, 600, 250)
    down = np.linspace(600, 150, 130)
    df = ohlc(np.r_[up, down], spread=0.0)
    r = bs.run_dca(df, 0, len(df), 10000, 0.0, 0.0, detail=True)
    m = r["metrics"]
    bh = df["Close"].iloc[-1] / df["Open"].iloc[0] - 1
    assert bh > 0.4
    assert m["total_return_pct"] < 0 and m["avg_cost"] > m["last_close"]
    mv = r["market_value"]
    peak = mv.cummax()
    assert m["max_drawdown_pct"] == pytest.approx(float(((mv / peak) - 1).min() * 100), abs=0.01)


def test_dca_oos_segment_does_not_carry_in_sample_shares():
    df = make_df(1200, seed=5, start="2021-12-14", tz="Asia/Taipei", vol=0.02)
    s = bs.split_index(df.index, 0.7)
    kw = dict(amount=10000, fee_rate=0.0025, slippage=0.0005, min_fee=20, integer_shares=True, detail=True)
    full, oos = bs.run_dca(df, 0, len(df), **kw), bs.run_dca(df, s, len(df), **kw)
    assert oos["buys"][0]["date"] == bs._date_str(df.index[s])
    assert oos["metrics"]["shares"] == sum(b["shares"] for b in oos["buys"])
    assert oos["metrics"]["invested"] == 10000 * oos["metrics"]["buys"]
    assert full["metrics"]["shares"] == sum(b["shares"] for b in full["buys"])


# ------------------------------------------------------------------ 勝率含持有中部位
def _one_open_trade(direction):
    c = np.linspace(100, 60 if direction < 0 else 140, 120)
    df = ohlc(c, spread=0.0)
    d = np.zeros(len(df), dtype=bool)
    d[10:] = True  # 第 10 根收盤決定買進、之後一直持有（未平倉）
    return bs.run_segment(vbt, df, d, 0, len(df), 100000, 0.001, 0.0, 252, detail=True)


def test_win_rate_counts_open_trade_loss():
    r = _one_open_trade(-1)
    m = r["metrics"]
    assert m["total_trades"] == 1 and m["closed_trades"] == 0 and m["open_trades"] == 1
    assert m["win_rate_pct"] == 0.0 and m["win_rate_closed_pct"] is None
    assert r["trades"][0]["status"] == "持有中"


def test_win_rate_counts_open_trade_win():
    m = _one_open_trade(+1)["metrics"]
    assert m["win_rate_pct"] == 100.0 and m["open_trades"] == 1


def test_win_rate_none_only_when_no_trades():
    df = ohlc(np.linspace(100, 120, 100))
    m = bs.run_segment(vbt, df, np.zeros(len(df), dtype=bool), 0, len(df), 100000, 0.001, 0.0, 252)["metrics"]
    assert m["total_trades"] == 0 and m["win_rate_pct"] is None


# ------------------------------------------------------------------ ADX
def test_adx_trend_high_flat_low_and_no_lookahead():
    trend = ohlc(np.linspace(100, 300, 200))
    assert adx(trend, 14).iloc[-1] > 40
    zig = ohlc(100 + 3 * np.sin(np.arange(300) * 0.8))
    assert adx(zig, 14).iloc[-1] < 20
    df = make_df(400, seed=3)
    a_full = adx(df, 14)
    a_cut = adx(df.iloc[:250], 14)
    assert np.allclose(a_full.iloc[:250].to_numpy(), a_cut.to_numpy(), equal_nan=True)
    assert a_full.iloc[:27].isna().all() and a_full.iloc[30:].notna().all()


# ------------------------------------------------------------------ F 組狀態切換
def test_regime_classification():
    up = ohlc(np.linspace(100, 400, 300))
    assert bs.regime_series(up, 25).iloc[-1] == 1
    assert (bs.regime_series(up, 25).iloc[:219] == 0).all(), "MA200 + 20 日斜率算出前一律空手"
    rng = ohlc(np.r_[np.linspace(100, 200, 230), 200 + 4 * np.sin(np.arange(120) * 0.8)])
    assert bs.regime_series(rng, 20).iloc[-1] == 2
    down = ohlc(np.r_[np.linspace(100, 300, 230), np.linspace(300, 120, 120)])
    assert bs.regime_series(down, 25).iloc[-1] == 0


def test_regime_flat_in_downtrend_and_trades_next_open():
    c = np.r_[np.linspace(100, 300, 260), np.linspace(300, 120, 200)]
    df = ohlc(c, spread=0.001)  # 每根漲幅 > 價差，收盤會突破前 20 日高點
    p = bs.resolve_params("regime_switch", {"adx_threshold": 25})
    decide, lb = bs.build_plan("regime_switch", df, p, 252)
    assert lb == 220
    d = decide(0)
    reg = bs.regime_series(df, 25).to_numpy()
    assert not d[reg == 0].any(), "下跌（或未判定）狀態一律空手"
    assert d.any()
    r = bs.run_segment(vbt, df, d, 0, len(df), 100000, 0.001, 0.0, 252, detail=True)
    first = int(np.argmax(d))
    assert r["trades"][0]["entry_date"] == bs._date_str(df.index[first + 1]), "t 收盤決定、t+1 開盤成交"
    assert r["trades"][0]["entry_price"] == pytest.approx(df["Open"].iloc[first + 1], abs=0.01)


def test_regime_no_lookahead_and_oos_starts_flat():
    df = make_df(900, seed=21, vol=0.02)
    p = bs.resolve_params("regime_switch", None)
    k = 600
    out = df.copy()
    f = np.exp(np.random.default_rng(1).normal(0, 0.08, len(df) - k - 1)).cumprod()
    for col in ["Open", "High", "Low", "Close"]:
        out.iloc[k + 1:, out.columns.get_loc(col)] = df[col].iloc[k + 1:].to_numpy() * f
    d1 = bs.build_plan("regime_switch", df, p, 252)[0](0)
    d2 = bs.build_plan("regime_switch", out, p, 252)[0](0)
    assert (d1[:k + 1] == d2[:k + 1]).all()
    s = 630
    assert not bs.build_plan("regime_switch", df, p, 252)[0](s)[:s].any()


def test_regime_params_only_20_or_25():
    assert bs.resolve_params("regime_switch", None) == {"adx_threshold": 25}
    assert bs.resolve_params("regime_switch", {"adx_threshold": "20"}) == {"adx_threshold": 20}
    with pytest.raises(bs.BacktestError):
        bs.resolve_params("regime_switch", {"adx_threshold": 22})


@pytest.fixture
def fake_dl(monkeypatch):
    ds.clear_cache()

    def fake(symbol, period, interval):
        n = {"1y": 250, "2y": 430, "3y": 750, "5y": 1250}.get(period, 250)
        return make_df(n, seed=11, start="2021-01-04", tz="America/New_York", vol=0.02)
    monkeypatch.setattr(ds, "_download", fake)


def test_regime_insufficient_data_needs_440(fake_dl):
    j = client.post("/api/backtest", json={"symbol": "SPY", "strategy": "regime_switch", "period": "2y"}).json()
    assert not j["ok"] and "資料不足" in j["message"] and j["need"] == 440
    j = client.post("/api/backtest", json={"symbol": "SPY", "strategy": "regime_switch", "params": {"adx_threshold": "20"}}).json()
    assert j["ok"] and j["params"] == {"adx_threshold": 20} and j["walk_forward"]["windows"]
    assert set(j["regime_share"]["full"]) == {"up", "range", "down"}
    assert sum(j["regime_share"]["full"].values()) == pytest.approx(100, abs=0.2)


def test_leaderboard_has_two_regime_variants(fake_dl):
    j = client.post("/api/leaderboard", json={"symbol": "SPY"}).json()
    f = [r for r in j["rows"] if r["group"] == "F"]
    assert [r["row_id"] for r in f] == ["regime_switch@adx_threshold20", "regime_switch@adx_threshold25"]
    assert [r["params"]["adx_threshold"] for r in f] == [20, 25]
    assert f[0]["strategy_label"] == "狀態切換（ADX≥20）"
    assert sum(1 for r in f if r["is_pick"]) == 1
    pick = next(r for r in f if r["is_pick"])
    assert pick["segments"]["is"]["sharpe_ratio"] == max(r["segments"]["is"]["sharpe_ratio"] for r in f)
    assert sum(1 for r in f if r["badges"]["oos"]) <= 1
    assert {"id": "F", "label": "狀態切換", "badge_metric": "sharpe_ratio"} in j["groups"]
    j2 = client.post("/api/leaderboard", json={"symbol": "SPY", "period": "2y"}).json()
    assert all(not r["ok"] and "資料不足" in r["message"] for r in j2["rows"] if r["group"] == "F")


def test_regime_guide_card_matches_logic():
    g = sg.guide_payload()
    c = next(c for grp in g["groups"] for c in grp["cards"] if c["key"] == "regime_switch")
    txt = c["entry"] + c["exit"] + c["weakness"]
    for word in ["MA200", "20 根前", "ADX(14)", "唐奇安", "前 20 日最高價", "前 10 日最低價", "布林下軌", "中軌", "空手", "優點", "落後", "來回被洗", "440"]:
        assert word in txt, word
    gl = {x["term"]: x["text"] for x in g["glossary"]}
    assert "持有中" in gl["勝率"] and "F 組" in gl["各組第一名徽章 🏅"] and "ADX" in gl
