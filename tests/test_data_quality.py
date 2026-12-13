import numpy as np
import pandas as pd
import pytest

from backend import data_service as ds
from tests.conftest import make_df


def test_clean_removes_duplicates_sorts_and_drops_nan():
    df = make_df(30)
    dup = pd.concat([df, df.iloc[[5]]])  # 重複時間戳
    dup = dup.iloc[::-1]  # 倒序
    dup.iloc[3, dup.columns.get_loc("Close")] = np.nan  # OHLC 缺值
    clean, q = ds.clean_ohlcv(dup)
    assert clean.index.is_monotonic_increasing
    assert not clean.index.duplicated().any()
    assert not clean[["Open", "High", "Low", "Close"]].isna().any().any()
    assert q["dropped_rows"] == 2  # 1 重複 + 1 NaN
    assert q["total_bars"] == len(clean) == 29
    assert any("重複" in a for a in q["anomalies"])
    assert any("未內插" in a for a in q["anomalies"])


def test_no_interpolation_of_missing_ohlc():
    df = make_df(20)
    df.iloc[10, df.columns.get_loc("Open")] = np.nan
    clean, q = ds.clean_ohlcv(df)
    assert df.index[10] not in clean.index  # 該列整列移除而非補值
    assert q["dropped_rows"] == 1 and q["filled_rows"] == 0


def test_volume_nan_filled_with_zero():
    df = make_df(20)
    df.iloc[4, df.columns.get_loc("Volume")] = np.nan
    clean, q = ds.clean_ohlcv(df)
    assert clean["Volume"].iloc[4] == 0
    assert q["filled_rows"] == 1 and q["dropped_rows"] == 0


def test_high_below_low_and_nonpositive_prices_dropped():
    df = make_df(20)
    df.iloc[2, df.columns.get_loc("High")] = df.iloc[2]["Low"] * 0.9
    df.iloc[7, df.columns.get_loc("Close")] = 0.0
    clean, q = ds.clean_ohlcv(df)
    assert len(clean) == 18
    assert q["dropped_rows"] == 2
    assert any("High < Low" in a for a in q["anomalies"])
    assert any("非正數" in a for a in q["anomalies"])


def test_clean_data_has_no_anomalies():
    clean, q = ds.clean_ohlcv(make_df(50))
    assert q["anomalies"] == [] and q["dropped_rows"] == 0 and q["filled_rows"] == 0


def test_empty_frame():
    clean, q = ds.clean_ohlcv(pd.DataFrame())
    assert clean.empty and q["total_bars"] == 0


def test_symbol_candidates_tw_resolution():
    assert ds.symbol_candidates("2330")[0] == "2330.TW"
    assert ds.symbol_candidates("3363")[0] == "3363.TWO"  # 上櫃
    assert ds.symbol_candidates("3363.TW")[0] == "3363.TWO"  # twstock 修正市場別
    assert ds.symbol_candidates("006208")[0] == "006208.TW"
    assert ds.symbol_candidates(" aapl ") == ["AAPL"]
    assert ds.symbol_candidates("btc-usd") == ["BTC-USD"]
    assert ds.symbol_candidates("") == []


def test_symbol_candidates_twstock_failure_fallback(monkeypatch):
    monkeypatch.setattr(ds, "_tw_info", lambda code: None)  # 模擬 twstock 查不到 / 失敗
    assert ds.symbol_candidates("9999") == ["9999.TW", "9999.TWO"]
    assert ds.symbol_candidates("9999.TW") == ["9999.TW", "9999.TWO"]


def test_market_of():
    assert ds.market_of("2330.TW") == "TW" and ds.market_of("3363.TWO") == "TW"
    assert ds.market_of("BTC-USD") == "CRYPTO" and ds.market_of("NVDA") == "US"


def test_get_name_tw_uses_twstock():
    assert ds.get_name("2330.TW") == "台積電"
    assert ds.get_name("3363.TWO") == "上詮"
    assert ds.tw_details("3363.TWO")["market_type"] == "上櫃"


def test_ttl_cache_and_refresh(monkeypatch):
    calls = []

    def fake(symbol, period, interval):
        calls.append(symbol)
        return make_df(40)

    monkeypatch.setattr(ds, "_download", fake)
    r1 = ds.get_ohlcv("NVDA")
    r2 = ds.get_ohlcv("NVDA")
    assert len(calls) == 1
    assert r1.quality["cached"] is False and r2.quality["cached"] is True
    assert r2.quality["fetched_at"] == r1.quality["fetched_at"]
    assert r2.quality["fetched_at"].endswith("+08:00")  # 台北時間
    ds.get_ohlcv("NVDA", refresh=True)
    assert len(calls) == 2


def test_ttl_expiry(monkeypatch):
    calls = []
    monkeypatch.setattr(ds, "_download", lambda *a: calls.append(1) or make_df(40))
    ds.get_ohlcv("SPY")
    key = next(iter(ds._cache))
    ts, res = ds._cache[key]
    ds._cache[key] = (ts - 10_000, res)  # 讓快取過期
    ds.get_ohlcv("SPY")
    assert len(calls) == 2


def test_tw_fallback_to_other_suffix(monkeypatch):
    monkeypatch.setattr(ds, "_tw_info", lambda code: None)

    def fake(symbol, period, interval):
        return make_df(40) if symbol.endswith(".TWO") else pd.DataFrame()

    monkeypatch.setattr(ds, "_download", fake)
    assert ds.get_ohlcv("1234").symbol == "1234.TWO"


def test_unavailable_raises(monkeypatch):
    monkeypatch.setattr(ds, "_download", lambda *a: pd.DataFrame())
    with pytest.raises(ds.DataUnavailable):
        ds.get_ohlcv("ZZZZ")


def test_last_closed_pos_crypto_today_is_open():
    from datetime import datetime, timezone

    idx = pd.date_range("2026-12-10", periods=4, freq="D", tz="UTC")
    df = pd.DataFrame({"Close": 1.0}, index=idx)
    now = datetime(2026, 12, 13, 5, 0, tzinfo=timezone.utc)
    assert ds.last_closed_pos(df, "1d", "BTC-USD", now) == 2  # 12/13 當日 K 未收
    assert ds.last_closed_pos(df, "1d", "BTC-USD", datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc)) == 3
