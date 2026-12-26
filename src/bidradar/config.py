from __future__ import annotations

import copy
import os
import sys
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG: dict[str, Any] = {
    "db": "./data/bidradar.db",
    "keywords": ["信息化", "人工智能", "网络安全"],
    "sources": {
        "cebpub": False,
        "ggzy": True,
        "ccgp": False,
        "ted": True,
        "worldbank": True,
        "sam": False,
        "searxng": False,
        "gd": True,
        "js": True,
        "zj": True,
    },
    "filters": {
        "regions": [],
        "exclude": ["废标", "终止公告"],
    },
    "notify": {
        "webhook": "",
        "min_amount": 0,
    },
    "schedule": {
        "interval_seconds": 600,
    },
}

CONFIG_FILENAME = "config.yaml"


def _deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def find_config(path: str | Path | None = None) -> Path:
    if path:
        return Path(path).expanduser()
    import os

    env_path = os.getenv("BIDRADAR_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return Path.cwd() / CONFIG_FILENAME


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    config_path = find_config(path)
    if not config_path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配置文件格式错误: {config_path}")
    config = _deep_merge(DEFAULT_CONFIG, data)
    config["_config_path"] = str(config_path)
    config["_base_dir"] = str(config_path.parent)
    return config


def is_serverless() -> bool:
    return bool(os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"))


def db_path(config: dict[str, Any]) -> Path:
    env_db = os.getenv("BIDRADAR_DB")
    if env_db:
        return Path(env_db).expanduser()
    raw = Path(str(config.get("db") or "./data/bidradar.db")).expanduser()
    if raw.is_absolute():
        return raw
    if is_serverless():
        return Path("/tmp/bidradar.db")
    return Path(config.get("_base_dir") or Path.cwd()) / raw


def sites_dir(config: dict[str, Any] | None = None) -> Path:
    candidates: list[Path] = []
    if config and config.get("_base_dir"):
        candidates.append(Path(str(config["_base_dir"])) / "sites")
    candidates.append(Path.cwd() / "sites")
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "sites")
    candidates.append(Path(__file__).resolve().parents[2] / "sites")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def write_default_config(path: str | Path | None = None) -> Path:
    target = find_config(path)
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        yaml.safe_dump(DEFAULT_CONFIG, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return target
