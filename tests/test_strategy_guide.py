"""策略說明面板：14 張策略卡、參數範圍與程式定義一致、名詞解釋門檻來自程式常數（不連網）。"""
import pytest
from fastapi.testclient import TestClient

from backend import backtest_service as bt
from backend import strategy_guide as sg
from backend.main import app

client = TestClient(app)


def _guide():
    r = client.get("/api/strategy-guide")
    assert r.status_code == 200
    return r.json()


def test_guide_has_all_14_cards_grouped():
    g = _guide()
    cards = [c for grp in g["groups"] for c in grp["cards"]]
    assert [c["key"] for c in cards] == list(bt.STRATEGIES) and len(cards) == 14
    assert [grp["id"] for grp in g["groups"]] == ["A", "B", "C", "D", "E", "F"]
    assert {grp["id"]: grp["goal"] for grp in g["groups"]} == {"A": "勝率", "B": "報酬", "C": "低回撤", "D": "風險調整", "E": "基準", "F": "依行情切換"}
    for c in cards:
        for k in ["entry", "exit", "fit", "unfit", "weakness", "goal", "label"]:
            assert c[k] and "{" not in c[k], (c["key"], k)
        assert c["params"], c["key"]


def _norm(params):
    return [{k: p.get(k) for k in ["key", "label", "type", "default", "min", "max", "step", "options"]} for p in params]


def test_card_params_match_strategy_definitions():
    g = _guide()
    defs = {s["key"]: s for grp in client.get("/api/strategies").json()["groups"] for s in grp["strategies"]}
    for grp in g["groups"]:
        for c in grp["cards"]:
            assert _norm(c["params"]) == _norm(defs[c["key"]]["params"]), c["key"]
            spec = bt.STRATEGY_SPECS[c["key"]]
            for p, d in zip(c["params"], spec["params"]):
                if p["type"] in ("int", "float"):
                    assert (p["min"], p["max"]) == (d["min"], d["max"])
    macd = next(c for grp in g["groups"] for c in grp["cards"] if c["key"] == "macd_cross")
    assert {p["key"]: (p["min"], p["max"]) for p in macd["params"] if p["type"] == "int"} == {
        "macd_fast": (5, 20), "macd_slow": (20, 60), "macd_signal": (5, 15)}


def test_card_params_follow_config_override(monkeypatch):
    """config 覆寫預設值時，卡片文字與參數表一起跟著變（同一份定義）。"""
    real = bt.get_strategy_config

    def fake():
        cfg = {**real(), "backtest": {**real()["backtest"], "rsi_reversion": {"rsi_window": 10, "oversold": 25, "overbought": 75}}}
        return cfg
    monkeypatch.setattr(bt, "get_strategy_config", fake)
    monkeypatch.setattr(sg, "get_strategy_config", fake)
    c = next(c for grp in sg.guide_payload()["groups"] for c in grp["cards"] if c["key"] == "rsi_reversion")
    assert [p["default"] for p in c["params"]] == [10, 25, 75]
    assert "RSI(10)" in c["entry"] and "低於 25" in c["entry"] and "高於 75" in c["exit"]


def test_glossary_terms_and_thresholds_from_code():
    g = _guide()
    terms = {x["term"]: x["text"] for x in g["glossary"]}
    joined = " ".join(terms)
    for needle in ["全期", "樣本內（前 70%）", "樣本外（後 30%）", "滾動驗證（walk-forward）", "CAGR（年化報酬）", "最大回撤（MDD）",
                   "夏普值（Sharpe）", "Sortino", "Calmar", "勝率", "持倉時間占比", "XIRR", "樣本不足", "樣本外衰退",
                   "樣本外 CAGR 為負", "各組第一名徽章 🏅", "資料不足", "價格沒有還原除權息"]:
        assert needle in terms, needle
    assert f"少於 {bt.LOW_SAMPLE_TRADES} 筆" in terms["樣本不足"]
    assert f"{bt.MIN_DATA_MULTIPLE} 倍" in terms["資料不足"]
    assert "訓練期目前只當暖機" in terms["滾動驗證（walk-forward）"] and "2 年" in terms["滾動驗證（walk-forward）"]
    common = " ".join(g["common"])
    assert "沒有做參數最佳化或參數掃描" in common and "可調參數" in common and "只能在樣本內挑參數" in common
    assert "掃描參數" not in common.replace("參數掃描", "")
    assert g["disclaimer"] == "歷史回測僅供研究參考，不代表未來績效"


def test_index_has_guide_ui():
    html = client.get("/").text
    for needle in ['id="guide-toggle"', 'id="guide-panel"', 'id="guide-close"', 'id="bt-guide-info"', 'id="bt-scroll"']:
        assert needle in html, needle
    assert "歷史回測僅供研究參考，不代表未來績效" in html
