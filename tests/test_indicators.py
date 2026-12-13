import numpy as np
import pandas as pd

from backend import indicators as ind
from tests.conftest import make_df


def test_sma_known_values():
    s = pd.Series([1, 2, 3, 4, 5, 6], dtype=float)
    out = ind.sma(s, 3)
    assert out.isna().sum() == 2
    assert out.iloc[2] == 2 and out.iloc[5] == 5


def test_rsi_extremes():
    up = pd.Series(np.arange(1, 60, dtype=float))
    down = pd.Series(np.arange(60, 1, -1, dtype=float))
    assert ind.rsi(up, 14).iloc[-1] == 100
    assert ind.rsi(down, 14).iloc[-1] < 1
    flat = ind.rsi(pd.Series([5.0] * 40), 14).iloc[-1]
    assert flat == 50


def test_rsi_bounds_on_random_data():
    r = ind.rsi(make_df(300)["Close"], 14).dropna()
    assert ((r >= 0) & (r <= 100)).all()


def test_bollinger_symmetry_and_order():
    c = make_df(100)["Close"]
    bb = ind.bollinger(c, 20, 2).dropna()
    assert (bb["bb_upper"] >= bb["bb_mid"]).all() and (bb["bb_mid"] >= bb["bb_lower"]).all()
    assert np.allclose(bb["bb_upper"] - bb["bb_mid"], bb["bb_mid"] - bb["bb_lower"])


def test_macd_hist_definition():
    m = ind.macd(make_df(120)["Close"]).dropna()
    assert np.allclose(m["macd_hist"], (m["macd_dif"] - m["macd_dea"]) * 2)


def test_compute_indicators_columns():
    out = ind.compute_indicators(make_df(120))
    for col in ["ma5", "ma20", "ma60", "bb_upper", "bb_mid", "bb_lower", "vol_ma", "rsi", "macd_dif", "macd_dea", "macd_hist"]:
        assert col in out.columns
    assert out["ma60"].isna().sum() == 59


def _times(df):
    return [str(t.date()) for t in df.index]


def test_alert_volume_spike():
    df = make_df(60)
    df.iloc[-1, df.columns.get_loc("Volume")] = df["Volume"].iloc[-21:-1].mean() * 3
    i = ind.compute_indicators(df)
    types = {a["type"] for a in ind.scan_alerts(df, i, len(df) - 1, _times(df))}
    assert "volume_spike" in types
    # 1.5 倍不應觸發（門檻 2 倍）
    df.iloc[-1, df.columns.get_loc("Volume")] = df["Volume"].iloc[-21:-1].mean() * 1.5
    i = ind.compute_indicators(df)
    assert "volume_spike" not in {a["type"] for a in ind.scan_alerts(df, i, len(df) - 1, _times(df))}


def test_alert_golden_and_death_cross():
    idx = pd.bdate_range("2024-01-01", periods=80)
    # 先跌後急漲 → MA5 上穿 MA20；再急跌 → 下穿
    prices = list(np.linspace(100, 80, 40)) + list(np.linspace(80, 120, 20)) + list(np.linspace(120, 70, 20))
    df = pd.DataFrame({"Open": prices, "High": prices, "Low": prices, "Close": prices, "Volume": 1e6}, index=idx)
    i = ind.compute_indicators(df)
    times = _times(df)
    found = {}
    for pos in range(25, len(df)):
        for a in ind.scan_alerts(df, i, pos, times):
            found.setdefault(a["type"], pos)
    assert "golden_cross" in found and "death_cross" in found
    assert found["golden_cross"] < found["death_cross"]


def test_alert_rsi_extreme_and_bollinger_break():
    idx = pd.bdate_range("2024-01-01", periods=60)
    up = list(np.full(40, 100.0)) + [100 + k for k in range(1, 20)] + [140.0]
    df = pd.DataFrame({"Open": up, "High": up, "Low": up, "Close": up, "Volume": 1e6}, index=idx)
    i = ind.compute_indicators(df)
    types = {a["type"] for a in ind.scan_alerts(df, i, len(df) - 1, _times(df))}
    assert "rsi_overbought" in types and "bb_upper_break" in types
    down = list(np.full(40, 100.0)) + [100 - k for k in range(1, 20)] + [60.0]
    df2 = pd.DataFrame({"Open": down, "High": down, "Low": down, "Close": down, "Volume": 1e6}, index=idx)
    i2 = ind.compute_indicators(df2)
    types2 = {a["type"] for a in ind.scan_alerts(df2, i2, len(df2) - 1, _times(df2))}
    assert "rsi_oversold" in types2 and "bb_lower_break" in types2


def test_no_alerts_on_quiet_series():
    idx = pd.bdate_range("2024-01-01", periods=80)
    prices = 100 + (np.arange(80) % 2) * 0.5
    df = pd.DataFrame({"Open": prices, "High": prices + .1, "Low": prices - .1, "Close": prices, "Volume": 1e6}, index=idx)
    i = ind.compute_indicators(df)
    types = {a["type"] for a in ind.scan_alerts(df, i, 40, _times(df))}
    assert not types & {"volume_spike", "rsi_overbought", "rsi_oversold", "bb_upper_break", "bb_lower_break"}


def test_series_payload_skips_nan():
    s = pd.Series([np.nan, 1.23456789, np.inf, 2.0])
    out = ind.series_payload(["a", "b", "c", "d"], s)
    assert out == [{"time": "b", "value": 1.2346}, {"time": "d", "value": 2.0}]
