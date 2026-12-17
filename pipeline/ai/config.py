"""AI 增强段配置。

密钥只从环境变量或 config/secrets.json 读取，绝不写回 settings.json。
所有调用方通过 ``load_ai_config()`` 拿到一份带 ``api_key`` 的运行期配置，
但后台 API 返回时必须用 ``public_config()`` 脱敏。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from ..utils import SECRETS_PATH, SETTINGS_PATH

TASK_NAMES = ("summary", "digest", "review", "category", "quality", "dedup")
TASK_LABELS = {
    "summary": "摘要重写",
    "digest": "日报综述",
    "review": "灰区二审",
    "category": "分类复核",
    "quality": "正文质检",
    "dedup": "同事件去重",
}

DEFAULT_TASKS = {name: "shadow" for name in TASK_NAMES}

DEFAULT_AI_CONFIG = {
    "enabled": False,
    "provider": "deepseek",
    "model": "deepseek-flash",
    "base_url": "https://api.deepseek.com",
    "thinking": False,
    "temperature": 0.2,
    "timeout": 60,
    "concurrency": 6,
    "max_retries": 2,
    "daily_budget_yuan": 3.0,
    "max_input_chars": 8000,
    "cache_ttl_days": 30,
    "shadow_mode": True,
    "tasks": DEFAULT_TASKS,
    "thresholds": {
        "review_min": 50,
        "review_max": 85,
        "summary_min_chars": 120,
        "summary_max_chars": 280,
        "quality_mark_below": 70,
        "dedup_auto_merge": 0.9,
        "dedup_max_pairs": 150,
    },
}


def _deep_merge(base: dict, patch: dict) -> dict:
    out = dict(base)
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _read_secret() -> str:
    """后台保存在 secrets.json 的密钥优先，环境变量仅作回退。

    这样后台「接口与密钥」页填写后能立即覆盖旧的 .env 值，不必重启服务；
    同时保留无后台环境（纯 .env 部署）的兼容性。
    """
    try:
        data = json.loads(Path(SECRETS_PATH).read_text(encoding="utf-8"))
    except Exception:
        data = {}
    if isinstance(data, dict):
        direct = data.get("deepseek_api_key") or data.get("DEEPSEEK_API_KEY")
        if isinstance(direct, str) and direct.strip():
            return direct.strip()
        nested = data.get("deepseek")
        if isinstance(nested, dict):
            value = nested.get("api_key") or nested.get("key")
            if isinstance(value, str) and value.strip():
                return value.strip()
    return os.environ.get("DEEPSEEK_API_KEY", "").strip()


def _positive(value, fallback):
    try:
        value = float(value)
        return value if value > 0 else fallback
    except (TypeError, ValueError):
        return fallback


def _nonnegative(value, fallback):
    try:
        value = float(value)
        return value if value >= 0 else fallback
    except (TypeError, ValueError):
        return fallback


def load_ai_config(settings_path: Path | str | None = None) -> dict:
    """读取 settings.ai，并注入环境变量中的密钥。"""
    path = Path(settings_path or SETTINGS_PATH)
    raw = {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and isinstance(payload.get("ai"), dict):
            raw = payload["ai"]
    except Exception:
        raw = {}

    cfg = _deep_merge(DEFAULT_AI_CONFIG, raw)
    # 后台页面写入的 base_url 为准；env 仅在配置为空时回退，避免页面改了不生效。
    env_base = os.environ.get("DEEPSEEK_BASE_URL", "").strip()
    cfg["base_url"] = (str(cfg.get("base_url") or "").strip()
                       or env_base or "https://api.deepseek.com")
    # 预算同样以 settings 为准；env 只在 settings 没有显式写该键时回退。
    if "daily_budget_yuan" in raw:
        cfg["daily_budget_yuan"] = _positive(cfg.get("daily_budget_yuan"), 3.0)
    else:
        cfg["daily_budget_yuan"] = _positive(
            os.environ.get("AI_DAILY_BUDGET_YUAN"),
            _positive(cfg.get("daily_budget_yuan"), 3.0))
    cfg["timeout"] = _positive(cfg.get("timeout"), 60)
    cfg["concurrency"] = int(_positive(cfg.get("concurrency"), 6))
    cfg["max_retries"] = int(_nonnegative(cfg.get("max_retries"), 2))
    cfg["max_input_chars"] = int(_positive(cfg.get("max_input_chars"), 8000))
    cfg["cache_ttl_days"] = int(_nonnegative(cfg.get("cache_ttl_days"), 30))
    cfg["api_key"] = _read_secret()
    cfg["key_present"] = bool(cfg["api_key"])
    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["shadow_mode"] = bool(cfg.get("shadow_mode", True))
    cfg["thinking"] = bool(cfg.get("thinking", False))

    tasks = cfg.get("tasks") if isinstance(cfg.get("tasks"), dict) else {}
    clean_tasks = {}
    for name in TASK_NAMES:
        mode = str(tasks.get(name, DEFAULT_TASKS[name])).lower()
        clean_tasks[name] = mode if mode in ("off", "shadow", "on") else "off"
    cfg["tasks"] = clean_tasks

    thresholds = cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else {}
    cfg["thresholds"] = _deep_merge(DEFAULT_AI_CONFIG["thresholds"], thresholds)
    return cfg


def effective_mode(cfg: dict, task: str) -> str:
    """全局影子模式下，所有 on 都降级为 shadow。"""
    mode = (cfg.get("tasks") or {}).get(task, "off")
    if cfg.get("shadow_mode") and mode == "on":
        return "shadow"
    return mode


def public_config(cfg: dict | None = None) -> dict:
    """供后台展示：密钥只返回是否已配置。"""
    cfg = cfg or load_ai_config()
    return {
        "enabled": bool(cfg.get("enabled")),
        "provider": cfg.get("provider", "deepseek"),
        "model": cfg.get("model", "deepseek-flash"),
        "base_url": cfg.get("base_url", ""),
        "thinking": bool(cfg.get("thinking")),
        "temperature": cfg.get("temperature", 0.2),
        "timeout": cfg.get("timeout", 60),
        "concurrency": cfg.get("concurrency", 6),
        "max_retries": cfg.get("max_retries", 2),
        "daily_budget_yuan": cfg.get("daily_budget_yuan", 3.0),
        "max_input_chars": cfg.get("max_input_chars", 8000),
        "cache_ttl_days": cfg.get("cache_ttl_days", 30),
        "shadow_mode": bool(cfg.get("shadow_mode", True)),
        "tasks": dict(cfg.get("tasks") or {}),
        "thresholds": dict(cfg.get("thresholds") or {}),
        "key_present": bool(cfg.get("api_key")),
    }
