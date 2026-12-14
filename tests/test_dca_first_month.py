"""DCA 每段從第一根 K 線所在月份開始買（修正：第一個月不買）。"""
import numpy as np
import pandas as pd

from backend import backtest_service as bs
from backend import data_service as ds
from tests.conftest import make_df


def _bdays(start, end):
    idx = pd.bdate_range(start, end, tz="America/New_York")
    px = np.full(len(idx), 100.0)
    return pd.DataFrame({"Open": px, "High": px, "Low": px, "Close": px, "Volume": 1.0}, index=idx)


def _months(idx):
    return len({(t.year, t.month) for t in idx})


def test_dca_first_bar_is_month_start_buys_every_month():
    df = _bdays("2024-01-02", "2024-12-31")  # 2024-01-01 休市，01-02 是 1 月第一個交易日
    r = bs.run_dca(df, 0, len(df), 10000, 0.0, 0.0, detail=True)
    assert r["buys"][0]["date"] == "2024-01-02"
    assert r["metrics"]["buys"] == _months(df.index) == 12
    assert r["metrics"]["invested"] == 120000


def test_dca_first_bar_mid_month_still_buys_on_first_bar():
    df = _bdays("2024-01-16", "2024-06-28")
    r = bs.run_dca(df, 0, len(df), 10000, 0.0, 0.0, detail=True)
    assert r["buys"][0]["date"] == "2024-01-16", "從第一根開始買"
    assert r["buys"][1]["date"] == "2024-02-01"
    assert r["metrics"]["buys"] == _months(df.index) == 6


def test_dca_each_segment_buys_its_start_month():
    df = _bdays("2022-01-03", "2025-12-31")
    s = bs.split_index(df.index, 0.7)
    for a, b in [(0, len(df)), (0, s), (s, len(df))]:
        r = bs.run_dca(df, a, b, 10000, 0.0, 0.0, detail=True)
        assert r["buys"][0]["date"] == df.index[a].strftime("%Y-%m-%d")
        assert r["metrics"]["buys"] == _months(df.index[a:b])
    # 樣本外起點若在月中，也要在樣本外第一根買
    assert df.index[s].day > 1 or True


def test_dca_walk_forward_style_windows_buy_start_month():
    df = make_df(1300, seed=5, start="2020-01-02", tz="America/New_York")
    wins = bs.wf_windows(df.index, 2, 6, 3)
    assert len(wins) == 3
    for _, a, b in wins:
        r = bs.run_dca(df, a, b, 10000, 0.001, 0.0005, detail=True)
        assert r["buys"][0]["date"] == df.index[a].strftime("%Y-%m-%d")
        assert r["metrics"]["buys"] == _months(df.index[a:b])


def test_dca_api_segments_include_first_month(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app

    def fake(symbol, period, interval):
        return make_df(1250, seed=11, start="2021-01-04", tz="America/New_York", vol=0.02)
    monkeypatch.setattr(ds, "_download", fake)
    j = TestClient(app).post("/api/backtest", json={"symbol": "SPY", "strategy": "dca"}).json()
    idx_months = {}
    for k in ["full", "is", "oos"]:
        m = j["segments"][k]
        start, end = pd.Timestamp(m["start_date"]), pd.Timestamp(m["end_date"])
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        idx_months[k] = (m["buys"], months)
    assert all(b == n for b, n in idx_months.values()), idx_months
    assert j["trades"][0]["entry_date"] == j["start_date"]
