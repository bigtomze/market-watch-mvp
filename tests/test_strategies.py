"""14 套策略的單元測試：不偷看未來、shift(1)、停損隔日開盤出場、DCA 與 XIRR、排行榜與防過擬合標示（皆不連網）。"""
import math

import numpy as np
import pandas as pd
import pytest
import vectorbt as vbt
from fastapi.testclient import TestClient

from backend import backtest_service as bs
from backend import data_service as ds
from backend.main import app
from tests.conftest import make_df

RANKED = list(bs.RANKED)
client = TestClient(app)


def df_long(n=900, seed=7, vol=0.02):
    return make_df(n, seed=seed, start="2020-01-02", tz="America/New_York", vol=vol)


def perturb_after(df, k, seed=99):
    """把第 k 根之後的價格整列乘上隨機倍數（OHLC 一起縮放，保持合法）。"""
    out = df.copy()
    rng = np.random.default_rng(seed)
    f = np.exp(rng.normal(0, 0.08, len(df) - k - 1)).cumprod()
    for c in ["Open", "High", "Low", "Close"]:
        out.iloc[k + 1:, out.columns.get_loc(c)] = df[c].iloc[k + 1:].to_numpy() * f
    return out


def plan(strategy, df, **over):
    p = bs.resolve_params(strategy, over)
    return bs.build_plan(strategy, df, p, 252)


# ------------------------------------------------------------------ 規格與參數
def test_strategy_registry_groups():
    j = client.get("/api/strategies").json()
    got = {g["id"]: [s["key"] for s in g["strategies"]] for g in j["groups"]}
    assert got == {
        "A": ["rsi_reversion", "bb_rebound", "down_streak"],
        "B": ["ma_cross", "donchian", "macd_cross", "ma_alignment", "ts_momentum"],
        "C": ["ma_filter", "atr_trailing", "vol_filter"],
        "D": ["trend_stop"],
        "E": ["dca"],
        "F": ["regime_switch"],
    }
    spec = {s["key"]: s for g in j["groups"] for s in g["strategies"]}
    rng = {p["key"]: (p["min"], p["max"], p["default"]) for p in spec["down_streak"]["params"] if p["type"] == "int"}
    assert rng == {"streak_n": (2, 5, 3), "max_hold": (5, 20, 10)}
    assert {p["key"]: p["default"] for p in spec["ma_filter"]["params"]} == {"ma_window": 200, "buffer_pct": 1.0}
    assert {p["key"]: p["default"] for p in spec["macd_cross"]["params"]}["dif_positive"] is False


@pytest.mark.parametrize("strategy,params,ok", [
    ("rsi_reversion", {"rsi_window": 6}, False), ("rsi_reversion", {"rsi_window": 21, "oversold": 40, "overbought": 60}, True),
    ("bb_rebound", {"bb_std": 2.6}, False), ("bb_rebound", {"bb_exit": "upper", "bb_window": 30}, True),
    ("down_streak", {"streak_n": 6}, False), ("down_streak", {"max_hold": 20, "use_ma200": False}, True),
    ("ma_cross", {"fast_ma": 20, "slow_ma": 20}, False), ("ma_cross", {"slow_ma": 121}, False),
    ("donchian", {"entry_n": 56}, False), ("donchian", {"exit_n": 9}, False),
    ("macd_cross", {"macd_fast": 20, "macd_slow": 20}, False),
    ("ma_alignment", {"ma_short": 10, "ma_mid": 10}, False), ("ma_alignment", {"ma_long": 121}, False),
    ("ts_momentum", {"lookback": 62}, False), ("ma_filter", {"buffer_pct": 3.5}, False),
    ("atr_trailing", {"atr_mult": 4.5}, False), ("vol_filter", {"vol_pct": 95}, False), ("trend_stop", {"atr_mult": 1.5}, False),
    ("dca", {"monthly_amount": 50000}, True),
])
def test_param_ranges(strategy, params, ok):
    if ok:
        bs.resolve_params(strategy, params)
    else:
        with pytest.raises(bs.BacktestError):
            bs.resolve_params(strategy, params)


# ------------------------------------------------------------------ 不偷看未來
@pytest.mark.parametrize("strategy", RANKED)
def test_no_lookahead(strategy):
    df = df_long()
    decide, lb = plan(strategy, df)
    base = decide(0)
    assert base.any(), f"{strategy} 在合成資料上應至少持有一次"
    for k in (lb * 2 + 10, 600, 820):
        alt_decide, _ = plan(strategy, perturb_after(df, k))
        alt = alt_decide(0)
        assert np.array_equal(base[: k + 1], alt[: k + 1]), f"{strategy}：改動第 {k} 根之後的資料，影響了之前的持倉決策"
        s = 650
        assert np.array_equal(decide(s)[: min(k, 900) + 1], alt_decide(s)[: min(k, 900) + 1])


@pytest.mark.parametrize("strategy", RANKED)
def test_start_index_is_flat_before(strategy):
    df = df_long()
    decide, _ = plan(strategy, df)
    d = decide(700)
    assert not d[:700].any()


# ------------------------------------------------------------------ shift(1)：收盤決定、隔日開盤成交
@pytest.mark.parametrize("strategy", RANKED)
def test_shift1_next_open_execution(strategy):
    df = df_long()
    decide, _ = plan(strategy, df)
    d = decide(0)
    en, ex = bs.signals_from_hold(d, df.index)
    for t in range(2, len(d)):
        assert en.iloc[t] == (d[t - 1] and not d[t - 2])
        assert ex.iloc[t] == (d[t - 2] and not d[t - 1])
    assert not en.iloc[0] and not ex.iloc[0]
    res = bs.run_segment(vbt, df, d, 0, len(df), 100000, 0.001, 0.0005, 252, detail=True)
    pos = {t: i for i, t in enumerate(df.index.strftime("%Y-%m-%d"))}
    for tr in res["trades"]:
        i = pos[tr["entry_date"]]
        assert d[i - 1] and (i < 2 or not d[i - 2]), "進場日前一根才是訊號日"
        assert tr["entry_price"] == pytest.approx(df["Open"].iloc[i] * 1.0005, abs=0.006)
        if tr["exit_date"]:
            j = pos[tr["exit_date"]]
            assert not d[j - 1] and d[j - 2]
            assert tr["exit_price"] == pytest.approx(df["Open"].iloc[j] * 0.9995, abs=0.006)


def test_donchian_uses_previous_highs():
    """收盤 = 當日最高且突破前 20 日最高 → 必須能進場（若沒 shift(1)，收盤永遠不可能 > 含當日的最高）。"""
    n = 80
    idx = pd.bdate_range("2024-01-01", periods=n, tz="America/New_York")
    c = np.full(n, 100.0)
    c[60] = 110.0
    df = pd.DataFrame({"Open": c, "High": c, "Low": c - 0.5, "Close": c, "Volume": 1.0}, index=idx)
    decide, _ = plan("donchian", df)
    d = decide(0)
    assert d[60] and not d[59]


# ------------------------------------------------------------------ 停損：收盤判斷、隔日開盤出場
def _trend_then_crash(n=200, crash_at=170):
    idx = pd.bdate_range("2023-01-02", periods=n, tz="America/New_York")
    c = 100 * np.exp(np.linspace(0, 0.6, n)) * (1 + 0.004 * np.sin(np.arange(n)))
    c[crash_at:] = c[crash_at - 1] * 0.80  # 收盤大跌 20% 後持平
    o = np.r_[c[0], c[:-1]]
    o[crash_at + 1] = c[crash_at] * 1.01  # 隔日開盤價（與收盤不同，方便驗證成交價）
    h, l = np.maximum(o, c) * 1.002, np.minimum(o, c) * 0.998
    return pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c, "Volume": 1.0}, index=idx), crash_at


@pytest.mark.parametrize("strategy", ["atr_trailing", "trend_stop"])
def test_trailing_stop_exits_next_open(strategy):
    df, k = _trend_then_crash()
    if strategy == "trend_stop":  # 需要黃金交叉 + 波動率濾網：直接用核心停損函式驗證時間點
        en = np.zeros(len(df), bool)
        en[100] = True
        decide = bs._trailing(en, df["Close"].to_numpy(), bs.calc_atr(df, 14).to_numpy(), 2.5,
                              extra_exit=np.zeros(len(df), bool))
    else:
        decide, _ = plan(strategy, df)
    d = decide(0)
    assert d[k - 1] and not d[k], "停損在大跌當天收盤判斷"
    res = bs.run_segment(vbt, df, d, 0, len(df), 100000, 0.0, 0.0, 252, detail=True)
    last = [t for t in res["trades"] if t["exit_date"]][-1]
    assert last["exit_date"] == df.index[k + 1].strftime("%Y-%m-%d"), "隔日出場"
    assert last["exit_price"] == pytest.approx(df["Open"].iloc[k + 1], abs=0.006), "以隔日開盤價成交（非盤中觸價）"


def test_trend_stop_death_cross_exit():
    df = df_long(900, seed=3)
    decide, _ = plan("trend_stop", df)
    d = decide(0)
    c = df["Close"]
    ma20, ma60 = bs.sma(c, 20).to_numpy(), bs.sma(c, 60).to_numpy()
    for t in range(1, len(d)):
        if d[t - 1] and ma20[t] < ma60[t]:
            assert not d[t], "死亡交叉當天收盤即決定出場"


def test_down_streak_max_hold_exit():
    n = 260
    idx = pd.bdate_range("2023-01-02", periods=n, tz="America/New_York")
    c = np.linspace(100, 130, n)
    o = c.copy()
    o[220:223] = c[220:223] + 1.0  # 220~222 連三根收黑（收 < 開）
    c2 = c.copy()
    c2[223:] = c[222] - 5  # 之後一直在 MA5 之下 → 只能靠「持有滿 M 天」出場
    c2[220:223] = c[220:223]
    df = pd.DataFrame({"Open": o, "High": np.maximum(o, c2) + 0.1, "Low": np.minimum(o, c2) - 0.1, "Close": c2, "Volume": 1.0}, index=idx)
    df.loc[df.index[223:], "Open"] = c2[223:]
    decide, _ = plan("down_streak", df, max_hold=5, use_ma200=False)
    d = decide(0)
    assert d[222] and d[226] and not d[227], "訊號日 222、第 223 根開盤進場，持有滿 5 根（223~227）於 227 收盤決定出場"
    res = bs.run_segment(vbt, df, d, 0, n, 100000, 0.0, 0.0, 252, detail=True)
    tr = res["trades"][0]
    assert tr["entry_date"] == idx[223].strftime("%Y-%m-%d") and tr["exit_date"] == idx[228].strftime("%Y-%m-%d")


def test_ts_momentum_only_changes_at_month_end():
    df = df_long()
    decide, _ = plan("ts_momentum", df)
    d = decide(0)
    ym = df.index.year * 12 + df.index.month
    for t in range(1, len(d) - 1):
        if d[t] != d[t - 1]:
            assert ym[t] != ym[t + 1], "只在每月最後一個交易日改變持倉"


def test_ma_filter_buffer_band():
    df = df_long()
    decide, _ = plan("ma_filter", df, buffer_pct=2.0)
    d = decide(0)
    c, ma = df["Close"].to_numpy(), bs.sma(df["Close"], 200).to_numpy()
    for t in range(1, len(d)):
        if d[t] and not d[t - 1]:
            assert c[t] > ma[t] * 1.02
        if d[t - 1] and not d[t]:
            assert c[t] < ma[t] * 0.98


# ------------------------------------------------------------------ DCA / XIRR
def test_xirr_known_answers():
    t = pd.Timestamp
    assert bs.xirr([(t("2020-01-01"), -1000), (t("2021-01-01"), 1100)]) == pytest.approx(1.1 ** (365 / 366) - 1, abs=1e-9)
    # 每年投入 1000 兩次、第三年拿回 2310 → 剛好 10%（區間皆 365 天）
    assert bs.xirr([(t("2021-01-01"), -1000), (t("2022-01-01"), -1000), (t("2023-01-01"), 2310)]) == pytest.approx(0.10, abs=1e-9)
    assert bs.xirr([(t("2021-01-01"), -1000), (t("2022-01-01"), 900)]) == pytest.approx(-0.10, abs=1e-9)
    assert bs.xirr([(t("2021-01-01"), -1000)]) is None


def _flat_df(n=130, px=100.0):
    idx = pd.bdate_range("2024-01-02", periods=n, tz="Asia/Taipei")
    return pd.DataFrame({"Open": px, "High": px, "Low": px, "Close": px, "Volume": 1.0}, index=idx)


def test_dca_tw_integer_shares_and_min_fee():
    df = _flat_df()
    r = bs.run_dca(df, 0, len(df), amount=1000, fee_rate=0.0025, slippage=0.0, min_fee=20, integer_shares=True, detail=True)
    first = r["buys"][0]
    assert first["shares"] == 9 and first["fee"] == 20, "1000 元買 9 股，手續費 2.25 元 < 最低 20 元"
    months = sorted({(t.year, t.month) for t in df.index})
    assert r["metrics"]["buys"] == len(months), "每段從第一根所在月份開始買，之後每月第一個交易日買一次"
    assert r["metrics"]["invested"] == 1000 * len(months)
    assert r["buys"][0]["date"] == df.index[0].strftime("%Y-%m-%d")
    assert r["metrics"]["win_rate_pct"] is None and r["metrics"]["total_trades"] is None
    # 零錢累積：每月剩 80 元，第 2 個月可用 1080 元 → 買 10 股
    assert r["buys"][1]["shares"] == 10
    # 零錢累積：每月投入 1000 只買得起 9 股（920 元）時，剩 80 元
    mid_df = df.iloc[5:]  # 從月中開始的一段：第一根仍買
    mid = bs.run_dca(mid_df, 0, len(mid_df), amount=1000, fee_rate=0.0025, slippage=0.0, min_fee=20, integer_shares=True, detail=True)
    assert mid["buys"][0]["date"] == mid_df.index[0].strftime("%Y-%m-%d") and mid["buys"][0]["shares"] == 9
    big = bs.run_dca(df, 0, len(df), amount=10000, fee_rate=0.0025, slippage=0.0, min_fee=20, integer_shares=True, detail=True)
    assert big["buys"][0]["shares"] == 99 and big["buys"][0]["fee"] == pytest.approx(24.75)


def test_dca_xirr_matches_constant_growth():
    """價格每日固定成長，零手續費 → DCA 的 XIRR 等於價格年化成長率（365 天制）。"""
    idx = pd.date_range("2022-01-01", "2024-12-31", freq="D", tz="UTC")
    g = 0.12
    px = 100 * (1 + g) ** (np.arange(len(idx)) / 365.0)
    df = pd.DataFrame({"Open": px, "High": px, "Low": px, "Close": px, "Volume": 1.0}, index=idx)
    r = bs.run_dca(df, 0, len(df), amount=10000, fee_rate=0.0, slippage=0.0)
    assert r["metrics"]["xirr_pct"] == pytest.approx(12.0, abs=0.05)
    assert r["metrics"]["max_drawdown_pct"] == 0


def test_dca_never_sells():
    df = df_long()
    r = bs.run_dca(df, 0, len(df), amount=10000, fee_rate=0.001, slippage=0.0005, detail=True)
    mv = r["market_value"]
    assert (r["invested_curve"].diff().fillna(0) >= 0).all()
    assert r["metrics"]["shares"] > 0 and len(mv) == len(df)


# ------------------------------------------------------------------ 切分、walk-forward、標示
def test_split_by_date_and_oos_trades_after_cut():
    df = df_long()
    s = bs.split_index(df.index, 0.7)
    cut = df.index[0] + (df.index[-1] - df.index[0]) * 0.7
    assert df.index[s - 1] < cut <= df.index[s]
    decide, _ = plan("ma_cross", df)
    res = bs.run_segment(vbt, df, decide(s), s, len(df), 100000, 0.001, 0.0005, 252, detail=True)
    assert res["trades"] and all(pd.Timestamp(t["entry_date"], tz=df.index.tz) > df.index[s] for t in res["trades"])
    assert res["equity"].iloc[0] == pytest.approx(100000)


def test_walk_forward_windows():
    df = df_long(1300)
    w = bs.wf_windows(df.index, 2, 6, 3)
    assert len(w) == 3
    for tr, a, b in w:
        assert 115 <= b - a <= 135, "測試期約 6 個月"
        assert 500 <= a - tr <= 530, "訓練期約 2 年"
    assert w[0][2] == w[1][1] and w[1][2] == w[2][1] and w[2][2] == len(df)
    assert bs.wf_windows(df_long(600).index, 2, 6, 3) == []


def test_flags_rules():
    seg = lambda sh_is, sh_oos, n, cagr: {"is": {"sharpe_ratio": sh_is}, "oos": {"sharpe_ratio": sh_oos, "total_trades": n, "annualized_return_pct": cagr}}
    f = bs._flags(seg(1.0, 0.4, 4, 5.0))
    assert f["low_sample"] and f["oos_decay"] and not f["eligible"]
    f = bs._flags(seg(1.0, 0.6, 5, -1.0))
    assert not f["low_sample"] and not f["oos_decay"] and f["oos_negative"] and not f["eligible"]
    assert bs._flags(seg(1.0, 0.6, 8, 3.0))["eligible"]


def test_badges_skip_ineligible():
    def row(k, g, wr, eligible=True, cagr=5.0, mdd=-10.0, sh=1.0):
        m = {"win_rate_pct": wr, "annualized_return_pct": cagr, "max_drawdown_pct": mdd, "sharpe_ratio": sh}
        return {"strategy": k, "group": g, "ok": True, "flags": {"eligible": eligible}, "segments": {"oos": m, "full": m},
                "badges": {"oos": False, "full": False}}
    rows = [row("a1", "A", 90, eligible=False), row("a2", "A", 60), row("c1", "C", 0, mdd=-5, cagr=-1), row("c2", "C", 0, mdd=-9)]
    bs._badges(rows, "oos")
    assert [r["strategy"] for r in rows if r["badges"]["oos"]] == ["a2", "c2"]


# ------------------------------------------------------------------ API
@pytest.fixture
def fake_dl(monkeypatch):
    def fake(symbol, period, interval):
        n = {"1y": 250, "2y": 500, "3y": 750, "5y": 1250}.get(period, 250)
        tz = "Asia/Taipei" if ".TW" in symbol else "America/New_York"
        return make_df(n, seed=11, start="2021-01-04", tz=tz, vol=0.02)
    monkeypatch.setattr(ds, "_download", fake)


def test_leaderboard_api(fake_dl):
    r = client.post("/api/leaderboard", json={"symbol": "SPY"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["period"] == "5y" and j["default_mode"] == "oos" and len(j["rows"]) == 15  # 14 套，F 組 ADX 20 / 25 兩列
    assert [r["strategy"] for r in j["rows"] if r["group"] == "E"] == ["dca"]
    assert set(j["benchmark"]) == {"full", "is", "oos"}
    for row in j["rows"]:
        assert row["ok"], row["message"]
        assert set(row["segments"]) == {"full", "is", "oos"}
        if row["strategy"] == "dca":
            assert row["badges"] == {"oos": False, "full": False}
            assert row["segments"]["full"]["invested"] > 0 and row["segments"]["full"]["xirr_pct"] is not None
            continue
        m = row["segments"]["oos"]
        for k in ["win_rate_pct", "total_return_pct", "annualized_return_pct", "max_drawdown_pct", "sharpe_ratio",
                  "sortino_ratio", "calmar_ratio", "total_trades", "exposure_pct"]:
            assert k in m
        if row["badges"]["oos"]:
            assert row["flags"]["eligible"]
    for g in "ABCDF":
        assert sum(1 for x in j["rows"] if x["group"] == g and x["badges"]["oos"]) <= 1
    assert j["disclaimer"] == "歷史回測僅供研究參考，不代表未來績效"


def test_leaderboard_insufficient_rows(fake_dl):
    j = client.post("/api/leaderboard", json={"symbol": "SPY", "period": "2y"}).json()
    by = {r["strategy"]: r for r in j["rows"]}
    assert not by["vol_filter"]["ok"] and "資料不足" in by["vol_filter"]["message"]
    assert not by["trend_stop"]["ok"]
    assert by["ma_cross"]["ok"]


@pytest.mark.parametrize("strategy", list(bs.STRATEGIES))
def test_backtest_detail_every_strategy(fake_dl, strategy):
    r = client.post("/api/backtest", json={"symbol": "SPY", "strategy": strategy})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] and j["group"] in "ABCDEF" and len(j["equity_curve"]) == j["bars_used"]
    assert set(j["segments"]) == {"full", "is", "oos"} and j["split_date"]
    if strategy == "dca":
        assert j["is_dca"] and j["metrics"]["xirr_pct"] is not None and j["walk_forward"] is None
    else:
        assert len(j["walk_forward"]["windows"]) == 3 and j["walk_forward"]["average"] is not None
        assert j["metrics"]["total_trades"] == len(j["trades"])


def test_backtest_params_dict_and_422(fake_dl):
    j = client.post("/api/backtest", json={"symbol": "SPY", "strategy": "bb_rebound", "params": {"bb_window": 15, "bb_exit": "upper"}}).json()
    assert j["params"]["bb_window"] == 15 and j["params"]["bb_exit"] == "upper"
    assert client.post("/api/backtest", json={"symbol": "SPY", "strategy": "donchian", "params": {"entry_n": 60}}).status_code == 422
    assert client.post("/api/backtest", json={"symbol": "SPY", "strategy": "vol_filter", "period": "2y"}).json()["insufficient"] is True
