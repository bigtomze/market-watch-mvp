"""Pydantic schema。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class BacktestRequest(BaseModel):
    symbol: str = Field(..., description="代號，例如 2330、2330.TW、NVDA、BTC-USD")
    strategy: Literal["ma_cross", "rsi_reversion"] = "ma_cross"
    period: str = Field("2y", description="回測區間：1y / 2y / 3y / 5y")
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
