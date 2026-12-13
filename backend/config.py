"""讀取 config/*.json（每次依檔案修改時間自動重載，方便快速替換設定）。"""
from __future__ import annotations

import json
from pathlib import Path
from threading import Lock
from typing import Any

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

_lock = Lock()
_cache: dict[str, tuple[float, Any]] = {}


def _load(name: str) -> Any:
    path = CONFIG_DIR / name
    mtime = path.stat().st_mtime
    with _lock:
        hit = _cache.get(name)
        if hit and hit[0] == mtime:
            return hit[1]
        data = json.loads(path.read_text(encoding="utf-8"))
        _cache[name] = (mtime, data)
        return data


def get_watchlist() -> dict:
    return _load("watchlist.json")


def get_strategy_config() -> dict:
    return _load("strategy_config.json")


def find_watch_item(symbol: str) -> dict | None:
    sym = symbol.upper()
    for m in get_watchlist().get("markets", []):
        for it in m.get("items", []):
            if it["symbol"].upper() == sym:
                return {**it, "market": m["id"]}
    return None
