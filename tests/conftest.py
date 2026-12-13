import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def make_df(n=300, seed=1, start="2023-01-02", tz="Asia/Taipei", drift=0.0003, vol=0.015):
    """合成日 K（不連網）。"""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=n, tz=tz)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    open_ = np.concatenate([[close[0]], close[:-1]]) * (1 + rng.normal(0, 0.002, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.004, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.004, n)))
    volume = rng.integers(1_000_000, 5_000_000, n).astype(float)
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close, "Volume": volume}, index=idx)


@pytest.fixture
def synthetic():
    return make_df


@pytest.fixture(autouse=True)
def _clear_cache(tmp_path, monkeypatch):
    """每個測試都用 tmp_path 內的自選清單副本，且清空所有快取，絕不汙染正式 config/watchlist.json。"""
    import shutil

    from backend import config, data_service, realtime_service

    wl = tmp_path / "watchlist.json"
    shutil.copyfile(config.DEFAULT_WATCHLIST_PATH, wl)
    monkeypatch.setattr(config, "WATCHLIST_PATH", wl)
    data_service.clear_cache()
    realtime_service.clear_cache()
    yield
    data_service.clear_cache()
    realtime_service.clear_cache()
