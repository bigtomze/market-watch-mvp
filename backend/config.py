"""讀取 config/*.json。

- strategy_config.json：依檔案修改時間自動重載。
- watchlist：預設清單 watchlist.default.json（不可變）；使用者清單 watchlist.json（可寫入、持久化）。
  環境變數 MW_WATCHLIST_PATH 可改使用者清單路徑（測試用）。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from threading import RLock
from typing import Any

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
DEFAULT_WATCHLIST_PATH = CONFIG_DIR / "watchlist.default.json"
WATCHLIST_PATH = Path(os.environ.get("MW_WATCHLIST_PATH") or (CONFIG_DIR / "watchlist.json"))

_lock = RLock()
_cache: dict[str, tuple[float, Any]] = {}
_wl_lock = RLock()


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


def get_strategy_config() -> dict:
    return _load("strategy_config.json")


# ---------------------------------------------------------------- 自選清單
def get_default_watchlist() -> dict:
    return json.loads(DEFAULT_WATCHLIST_PATH.read_text(encoding="utf-8"))


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def get_watchlist() -> dict:
    """讀取使用者清單；檔案不存在或毀損時自動由預設清單重建。每次直接讀檔（檔案很小），確保寫入立即可見。"""
    with _wl_lock:
        path = WATCHLIST_PATH
        if not path.exists():
            shutil.copyfile(DEFAULT_WATCHLIST_PATH, path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data.get("markets"), list):
                raise ValueError("markets 格式錯誤")
            return data
        except (OSError, ValueError):
            shutil.copyfile(DEFAULT_WATCHLIST_PATH, path)
            return json.loads(path.read_text(encoding="utf-8"))


def save_watchlist(data: dict) -> None:
    with _wl_lock:
        _atomic_write(WATCHLIST_PATH, data)


def reset_watchlist() -> dict:
    with _wl_lock:
        data = get_default_watchlist()
        _atomic_write(WATCHLIST_PATH, data)
        return data


def find_watch_item(symbol: str) -> dict | None:
    sym = symbol.upper()
    for m in get_watchlist().get("markets", []):
        for it in m.get("items", []):
            if it["symbol"].upper() == sym:
                return {**it, "market": m["id"]}
    return None
