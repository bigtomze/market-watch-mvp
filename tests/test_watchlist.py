import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend import config
from backend import data_service as ds
from backend.main import app
from tests.conftest import make_df

client = TestClient(app)


@pytest.fixture(autouse=True)
def fake_download(monkeypatch):
    """3363.TW 與 BAD* 查無資料；其餘回合成資料。不連網。"""

    def fake(symbol, period, interval):
        if symbol == "3363.TW" or symbol.startswith("BAD"):
            return pd.DataFrame()
        return make_df(250, seed=3, start="2025-12-01")

    monkeypatch.setattr(ds, "_download", fake)


def symbols(j, market):
    return [i["symbol"] for m in j["watchlist"]["markets"] if m["id"] == market for i in m["items"]]


def disk():
    return json.loads(config.WATCHLIST_PATH.read_text(encoding="utf-8"))


def disk_symbols():
    return [i["symbol"] for m in disk()["markets"] for i in m["items"]]


def test_default_has_19_items_and_is_untouched_by_tests():
    d = config.get_default_watchlist()
    assert sum(len(m["items"]) for m in d["markets"]) == 19
    # 測試用的使用者清單在 tmp_path，不是正式檔
    assert "tmp" in str(config.WATCHLIST_PATH) or "pytest" in str(config.WATCHLIST_PATH)


def test_add_tw_numeric_resolves_suffix_name_and_ref_cost():
    j = client.post("/api/watchlist/items", json={"symbol": "2317", "ref_avg_cost": 205.5}).json()
    assert j["status"] == "added"
    assert j["item"]["symbol"] == "2317.TW" and j["item"]["market"] == "TW"
    assert j["item"]["name"] == "鴻海" and j["item"]["ref_avg_cost"] == 205.5
    assert "2317.TW" in symbols(j, "TW")
    assert "2317.TW" in disk_symbols()  # 已寫回檔案


def test_add_tw_otc_numeric_goes_to_two():
    j = client.post("/api/watchlist/items", json={"symbol": "6488"}).json()  # 環球晶（上櫃）
    assert j["item"]["symbol"].endswith(".TWO") and j["item"]["market"] == "TW"
    assert "ref_avg_cost" not in j["item"]


def test_market_decided_by_suffix_over_hint():
    j = client.post("/api/watchlist/items", json={"symbol": "DOGE-USD", "market": "US"}).json()
    assert j["item"]["market"] == "CRYPTO"
    j = client.post("/api/watchlist/items", json={"symbol": "2454.TW", "market": "CRYPTO"}).json()
    assert j["item"]["market"] == "TW"
    j = client.post("/api/watchlist/items", json={"symbol": "msft"}).json()
    assert j["item"]["symbol"] == "MSFT" and j["item"]["market"] == "US"


def test_duplicate_not_added_and_ref_cost_updated():
    n0 = len(disk_symbols())
    j = client.post("/api/watchlist/items", json={"symbol": "NVDA"}).json()
    assert j["status"] == "exists" and "未重複加入" in j["message"]
    j = client.post("/api/watchlist/items", json={"symbol": "NVDA", "ref_avg_cost": 120}).json()
    assert j["status"] == "updated" and j["item"]["ref_avg_cost"] == 120
    # 台股數字代號對應已存在的 3363.TWO，也不得重複
    j = client.post("/api/watchlist/items", json={"symbol": "3363", "ref_avg_cost": 650}).json()
    assert j["status"] == "updated" and j["item"]["symbol"] == "3363.TWO"
    assert len(disk_symbols()) == n0
    assert disk_symbols().count("3363.TWO") == 1


def test_add_invalid_symbol_and_bad_cost():
    r = client.post("/api/watchlist/items", json={"symbol": "BAD9"})
    assert r.status_code == 404 and "查無" in r.json()["detail"]
    assert client.post("/api/watchlist/items", json={"symbol": "AAPL", "ref_avg_cost": -5}).status_code == 422
    assert client.post("/api/watchlist/items", json={"symbol": ""}).status_code == 422
    assert "BAD9" not in disk_symbols()


def test_patch_and_clear_ref_cost():
    j = client.patch("/api/watchlist/items/2308.TW", json={"ref_avg_cost": 1900}).json()
    assert j["item"]["ref_avg_cost"] == 1900
    assert client.get("/api/ohlcv", params={"symbol": "2308.TW"}).json()["ref_avg_cost"] == 1900  # 主圖參考線同步
    j = client.patch("/api/watchlist/items/2308.TW", json={"ref_avg_cost": None}).json()
    assert "ref_avg_cost" not in j["item"]
    assert client.patch("/api/watchlist/items/NOPE", json={"ref_avg_cost": 1}).status_code == 404


def test_delete_and_persist():
    j = client.delete("/api/watchlist/items/SPY").json()
    assert j["status"] == "deleted" and "SPY" not in symbols(j, "US")
    assert "SPY" not in disk_symbols()
    assert "SPY" not in symbols({"watchlist": client.get("/api/watchlist").json()}, "US")  # 重新讀取仍保留刪除
    assert client.delete("/api/watchlist/items/SPY").status_code == 404
    assert client.delete("/api/watchlist/items/3363.TWO").status_code == 200  # 含點號的代號


def test_reset_restores_default_and_is_persisted():
    client.delete("/api/watchlist/items/QQQ")
    client.post("/api/watchlist/items", json={"symbol": "2317"})
    j = client.post("/api/watchlist/reset").json()
    assert j["status"] == "reset"
    assert disk() == config.get_default_watchlist()
    assert sum(len(m["items"]) for m in j["watchlist"]["markets"]) == 19


def test_persistence_survives_reload_and_corrupt_file_rebuilds():
    client.post("/api/watchlist/items", json={"symbol": "2317", "ref_avg_cost": 200})
    # 模擬重啟：直接重新讀檔
    again = config.get_watchlist()
    assert any(i["symbol"] == "2317.TW" and i["ref_avg_cost"] == 200 for m in again["markets"] for i in m["items"])
    config.WATCHLIST_PATH.write_text("{壞掉的 json", encoding="utf-8")
    assert sum(len(m["items"]) for m in config.get_watchlist()["markets"]) == 19  # 自動由預設重建
    config.WATCHLIST_PATH.unlink()
    assert sum(len(m["items"]) for m in config.get_watchlist()["markets"]) == 19  # 檔案不存在也會重建


def test_real_config_file_unchanged_by_tests():
    real = config.CONFIG_DIR / "watchlist.json"
    assert json.loads(real.read_text(encoding="utf-8")) == config.get_default_watchlist()
