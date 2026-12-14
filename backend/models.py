"""Pydantic schema。"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class BacktestRequest(BaseModel):
    symbol: str = Field(..., description="代號，例如 2330、2330.TW、NVDA、BTC-USD")
    strategy: str = Field("ma_cross", description="策略代碼，見 GET /api/strategies")
    period: str | None = Field(None, description="回測區間：1y / 2y / 3y / 5y；未填用設定檔預設（5y）")
    initial_cash: float = Field(100000, gt=0)
    fees: float | None = Field(None, ge=0, lt=0.5, description="單邊手續費率（小數）；未填依市場預設")
    slippage: float | None = Field(None, ge=0, lt=0.5)
    # ma_cross
    fast_ma: int | None = Field(None, ge=1, le=400)
    slow_ma: int | None = Field(None, ge=2, le=400)
    # rsi_reversion
    rsi_window: int | None = Field(None, ge=2, le=100)
    oversold: float | None = Field(None, gt=0, lt=100)
    overbought: float | None = Field(None, gt=0, lt=100)
    params: dict[str, Any] | None = Field(None, description="策略參數（鍵名見 GET /api/strategies）；與上方舊欄位並存時以 params 為準")
    refresh: bool = False


class LeaderboardRequest(BaseModel):
    symbol: str = Field(..., description="代號")
    period: str | None = Field(None, description="回測區間；未填用設定檔預設（5y）")
    initial_cash: float = Field(100000, gt=0)
    fees: float | None = Field(None, ge=0, lt=0.5)
    slippage: float | None = Field(None, ge=0, lt=0.5)
    monthly_amount: float | None = Field(None, gt=0, description="DCA 每月投入金額；未填 10,000")
    refresh: bool = False


class WatchlistAddRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=20, description="代號；台股純數字會自動解析 .TW/.TWO")
    ref_avg_cost: float | None = Field(None, gt=0, description="選填：持股參考均價")
    market: Literal["TW", "US", "CRYPTO"] | None = Field(None, description="僅供參考；後綴規則優先")
    name: str | None = Field(None, max_length=60)


class WatchlistPatchRequest(BaseModel):
    ref_avg_cost: float | None = Field(None, gt=0, description="新的參考均價；null 代表清除")


class Quality(BaseModel):
    total_bars: int
    dropped_rows: int
    filled_rows: int
    anomalies: list[str]
    cached: bool
    fetched_at: str
