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
    "review": "待复核建议",
    "category": "分类复核",
    "quality": "正文质检",
    "dedup": "同事件去重",
}
SIDECAR_TASK_NAMES = ("review", "category", "quality", "dedup")

DEFAULT_TASKS = {name: "on" for name in TASK_NAMES}

# deepseek = 原生协议（请求体带 thinking 字段）；openai = 通用 OpenAI 兼容协议。
SUPPORTED_PROVIDERS = ("deepseek", "openai")
MODEL_KEY_SECRET_FIELD = "ai_model_keys"
MAX_MODELS = 30
MAX_MODEL_NAME_LEN = 100
MAX_MODEL_LABEL_LEN = 60
MAX_BASE_URL_LEN = 500

# 密钥字段的兼容读取规则（与后台写入 schema 共用同一份）。
AI_KEY_SECRET_KEYS = ("deepseek_api_key", "DEEPSEEK_API_KEY")
AI_KEY_NESTED_PATHS = (("deepseek", "api_key"), ("deepseek", "key"))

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
    "tasks": DEFAULT_TASKS,
    # 模型清单：每项 {name, label?, provider?, base_url?}；API Key 不进 settings，
    # 单独存在 secrets.json 的 ai_model_keys 里，未配则回退全局密钥。
    "models": [],
    # 分任务模型路由：留空/未列出的任务沿用全局 model。
    "task_models": {},
    "thresholds": {
        "review_min": 50,
        "review_max": 85,
        "quality_mark_below": 70,
        "category_min_confidence": 0.75,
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


def _read_secrets_dict() -> dict:
    try:
        data = json.loads(Path(SECRETS_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def normalize_model_name(value) -> str:
    """校验并返回规范化模型名；非法时抛 ValueError。"""
    if not isinstance(value, str):
        raise ValueError("模型名必须是字符串")
    name = value.strip()
    if not name:
        raise ValueError("模型名不能为空")
    if len(name) > MAX_MODEL_NAME_LEN or any(ch.isspace() for ch in name):
        raise ValueError(f"模型名必须不超过 {MAX_MODEL_NAME_LEN} 字符且不含空白字符")
    return name


def read_ai_key(data: dict) -> str:
    """从 secrets 字典读取全局 AI Key（兼容历史键名与嵌套写法）。"""
    if not isinstance(data, dict):
        return ""
    for key in AI_KEY_SECRET_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for parts in AI_KEY_NESTED_PATHS:
        node = data
        for part in parts:
            node = node.get(part) if isinstance(node, dict) else None
        if isinstance(node, str) and node.strip():
            return node.strip()
    return ""


def read_model_keys(data: dict) -> dict:
    """从 secrets 字典读取按模型名保存的专属 Key。"""
    raw = data.get(MODEL_KEY_SECRET_FIELD) if isinstance(data, dict) else None
    out = {}
    if isinstance(raw, dict):
        for name, value in raw.items():
            if (isinstance(name, str) and name.strip()
                    and isinstance(value, str) and value.strip()):
                out[name.strip()] = value.strip()
    return out


def _read_secret() -> str:
    """后台保存在 secrets.json 的密钥优先，环境变量仅作回退。"""
    return read_ai_key(_read_secrets_dict()) or os.environ.get("DEEPSEEK_API_KEY", "").strip()


def _read_model_keys() -> dict:
    """读取 secrets.json 里按模型名保存的专属 API Key（明文只在运行期内存里）。"""
    return read_model_keys(_read_secrets_dict())


def _normalize_models(raw_models, default_model: str, global_key: str,
                      model_keys: dict) -> list[dict]:
    """把 settings.ai.models 归一成运行期清单，并注入每个模型的实际密钥。

    合法条目保留 name/label/provider/base_url；未配独立地址/协议/密钥的模型
    在运行时回退全局 ai 配置。清单为空或未包含全局模型时自动补上全局模型，
    保证后台永远有可选项。
    """
    models: list[dict] = []
    seen: set[str] = set()

    def _append(name: str, label: str = "", provider: str = "",
                base_url: str = "") -> None:
        try:
            name = normalize_model_name(name)
        except ValueError:
            return
        if name in seen:
            return
        seen.add(name)
        provider = (provider or "").strip().lower()
        if provider not in SUPPORTED_PROVIDERS:
            provider = ""
        base_url = (base_url or "").strip().rstrip("/")
        if not (base_url.startswith("http://") or base_url.startswith("https://")):
            base_url = ""
        own_key = model_keys.get(name, "")
        models.append({
            "name": name,
            "label": (label or "").strip()[:60],
            "provider": provider,
            "base_url": base_url,
            "api_key": own_key or global_key,
            "has_own_key": bool(own_key),
        })

    if isinstance(raw_models, list):
        for item in raw_models:
            if isinstance(item, str):
                item = {"name": item}
            if not isinstance(item, dict):
                continue
            _append(str(item.get("name") or "").strip(),
                    str(item.get("label") or ""),
                    str(item.get("provider") or ""),
                    str(item.get("base_url") or ""))
    if default_model and default_model not in seen:
        _append(default_model)
    return models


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
    provider = str(cfg.get("provider") or "deepseek").strip().lower()
    cfg["provider"] = provider if provider in SUPPORTED_PROVIDERS else "deepseek"
    cfg["api_key"] = _read_secret()
    cfg["key_present"] = bool(cfg["api_key"])
    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["thinking"] = bool(cfg.get("thinking", False))
    cfg["models"] = _normalize_models(
        cfg.get("models"), str(cfg.get("model") or "deepseek-flash").strip(),
        cfg["api_key"], _read_model_keys())
    if cfg["models"] and any(m.get("has_own_key") for m in cfg["models"]):
        cfg["key_present"] = True

    tasks = cfg.get("tasks") if isinstance(cfg.get("tasks"), dict) else {}
    clean_tasks = {}
    for name in TASK_NAMES:
        mode = str(tasks.get(name, DEFAULT_TASKS[name])).lower()
        # 旧配置里的 shadow 一律视为 on：影子模式已取消，不再保留“只记录”状态。
        if mode == "shadow":
            mode = "on"
        clean_tasks[name] = mode if mode in ("off", "on") else "off"
    cfg["tasks"] = clean_tasks

    thresholds = cfg.get("thresholds") if isinstance(cfg.get("thresholds"), dict) else {}
    cfg["thresholds"] = _deep_merge(DEFAULT_AI_CONFIG["thresholds"], thresholds)

    raw_task_models = cfg.get("task_models")
    task_models = {}
    if isinstance(raw_task_models, dict):
        for name in TASK_NAMES:
            value = raw_task_models.get(name)
            if isinstance(value, str) and value.strip():
                task_models[name] = value.strip()
    cfg["task_models"] = task_models
    return cfg


def effective_mode(cfg: dict, task: str) -> str:
    """任务只有两种状态：生效或关闭；影子模式已取消。"""
    return "on" if (cfg.get("tasks") or {}).get(task, "off") == "on" else "off"


def resolve_model(cfg: dict, task: str) -> str:
    """按任务取模型名：任务级覆盖优先，留空回退全局 ai.model。"""
    models = cfg.get("task_models") if isinstance(cfg.get("task_models"), dict) else {}
    override = str(models.get(task) or "").strip()
    return override or str(cfg.get("model") or "deepseek-flash").strip()


def get_model_entry(cfg: dict, name: str) -> dict | None:
    models = cfg.get("models") if isinstance(cfg.get("models"), list) else []
    for entry in models:
        if isinstance(entry, dict) and entry.get("name") == name:
            return entry
    return None


def resolve_model_runtime(cfg: dict, task: str | None = None,
                          model: str | None = None) -> dict:
    """解析某任务/模型实际使用的接口配置。

    模型清单中的 provider/base_url/api_key 优先，未配置或模型不在清单中
    时逐项回退全局 ai 配置。返回的 api_key 只用于运行期请求，不得进后台响应。
    """
    if model:
        name = str(model).strip()
    elif task:
        name = resolve_model(cfg, task)
    else:
        name = str(cfg.get("model") or "deepseek-flash").strip()
    entry = get_model_entry(cfg, name) or {}
    provider = str(entry.get("provider") or cfg.get("provider") or "deepseek").strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        provider = "deepseek"
    base_url = str(entry.get("base_url") or cfg.get("base_url")
                   or "https://api.deepseek.com").strip().rstrip("/")
    api_key = str(entry.get("api_key") or cfg.get("api_key") or "").strip()
    return {
        "model": name,
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "has_own_base_url": bool(entry.get("base_url")),
        "has_own_key": bool(entry.get("has_own_key")),
    }


def public_config(cfg: dict | None = None) -> dict:
    """供后台展示：密钥只返回是否已配置。"""
    cfg = cfg or load_ai_config()
    public_models = []
    for entry in cfg.get("models") or []:
        if not isinstance(entry, dict):
            continue
        public_models.append({
            "name": entry.get("name", ""),
            "label": entry.get("label", ""),
            "provider": entry.get("provider", ""),
            "base_url": entry.get("base_url", ""),
            "has_own_key": bool(entry.get("has_own_key")),
        })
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
        "tasks": dict(cfg.get("tasks") or {}),
        "task_labels": dict(TASK_LABELS),
        "models": public_models,
        "task_models": dict(cfg.get("task_models") or {}),
        "thresholds": dict(cfg.get("thresholds") or {}),
        "key_present": bool(cfg.get("api_key")) or any(
            m.get("has_own_key") for m in cfg.get("models") or []
            if isinstance(m, dict)),
    }
