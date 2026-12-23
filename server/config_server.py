#!/usr/bin/env python3
"""
安全管理后台 — 配置服务器

提供 REST API + 静态文件服务，用于管理日报系统的各项配置。

用法:
    python config_server.py [--project-dir DIR] [port]
    python config_server.py 8090
    python config_server.py --project-dir /path/to/project 8090

默认端口 8090，--project-dir 默认为项目根目录（server/ 的父目录）。
访问 http://localhost:8090/config.html

安全说明（2026-09-29 加固）：
  - 静态文件服务改为**白名单**：仅放行管理页面与日报产物，其余一律 403。
    此前直接复用 SimpleHTTPRequestHandler 会对外暴露 .env、config/ 密钥、
    docs/ 部署文档（含 SSH 凭据）、data/ 中间数据与全部源码。
  - 认证失败按来源 IP 计数并锁定；用户名/密码使用固定耗时比较。
  - 请求体大小设上限；配置写入前做结构与必填字段校验；写入均为原子替换。
  - 不再发送 Access-Control-Allow-Origin: *（管理页面与接口同源，无需 CORS）。
"""

import json
import os
import re
import sys
import gzip
import hmac
import time
import base64
import subprocess
import http.server
import urllib.parse
from pathlib import Path
from datetime import datetime, timedelta
from io import BytesIO

# 从 .env 文件加载环境变量（如果存在）
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# ── 路径初始化（在 main() 中调用 _init_paths 完成）──
SERVER_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = None
_CONFIG_DIR = None
_DATA_DIR = None
_STATE_DIR = None
_REPORT_DIR = None
_SETTINGS_PATH = None
_SOURCES_PATH = None
_CATEGORIES_PATH = None
_SECRETS_PATH = None
_PIPELINE_LOG_PATH = None

_pipeline_proc: "subprocess.Popen | None" = None
_FAVORITES = None          # FavoritesStore，在 _init_paths 中创建
_ANNOTATIONS = None        # AnnotationStore，在 _init_paths 中创建

# ── 常量 ──
MAX_BODY_BYTES = 4 * 1024 * 1024          # 单个请求体上限 4MB
MAX_AUTH_FAILURES = 10                    # 同一 IP 连续认证失败上限
AUTH_LOCKOUT_SECONDS = 300                # 触发上限后的锁定时长

# 静态文件白名单：仅这些前缀/文件可被直接下载
_STATIC_ALLOW_EXACT = frozenset({"server/config.html", "server/bookmarks.html"})
_STATIC_ALLOW_PREFIXES = ("reports/",)


def _init_paths(project_dir: str | None = None):
    global _PROJECT_DIR, _CONFIG_DIR, _DATA_DIR, _STATE_DIR, _REPORT_DIR
    global _SETTINGS_PATH, _SOURCES_PATH, _CATEGORIES_PATH, _SECRETS_PATH
    global _PIPELINE_LOG_PATH, _FAVORITES
    global _ANNOTATIONS

    _PROJECT_DIR = Path(project_dir).resolve() if project_dir else SERVER_DIR.parent
    # 确保 pipeline 模块可导入
    if str(_PROJECT_DIR) not in sys.path:
        sys.path.insert(0, str(_PROJECT_DIR))
    _CONFIG_DIR = _PROJECT_DIR / "config"
    _DATA_DIR = _PROJECT_DIR / "data"
    _STATE_DIR = _DATA_DIR / "state"
    _REPORT_DIR = _PROJECT_DIR / "reports"
    _SETTINGS_PATH = _CONFIG_DIR / "settings.json"
    _SOURCES_PATH = _CONFIG_DIR / "source_config.yaml"
    _CATEGORIES_PATH = _CONFIG_DIR / "categories.json"
    _SECRETS_PATH = _CONFIG_DIR / "secrets.json"
    _PIPELINE_LOG_PATH = _DATA_DIR / "pipeline_run.log"

    # 收藏模块：独立目录 + 规则文件；图片上限沿用 settings.images.max_bytes
    from favorites import FavoritesStore
    max_image_bytes = 5 * 1024 * 1024
    try:
        images_cfg = json.loads(_SETTINGS_PATH.read_text(encoding="utf-8")).get("images") or {}
        max_image_bytes = int(images_cfg.get("max_bytes", max_image_bytes))
    except (OSError, ValueError, TypeError):
        pass
    _FAVORITES = FavoritesStore(
        favorites_dir=_DATA_DIR / "favorites",
        rules_path=_CONFIG_DIR / "favorite_tags.json",
        reports_dir=_REPORT_DIR,
        max_image_bytes=max_image_bytes,
    )

    # 选文标注：追加式 JSONL，存放规则调优的"人判"证据。
    # 不参与管道，写接口沿用后台 Basic Auth + 同源校验。
    from pipeline.annotations import AnnotationStore
    _ANNOTATIONS = AnnotationStore(_DATA_DIR / "state" / "annotations")


# ── Read/Write helpers ──

class ConfigValidationError(ValueError):
    """配置内容未通过校验"""


def _atomic_text(path: Path, content: str):
    """原子写入文本，避免写入中途崩溃留下半截配置"""
    from pipeline.utils import atomic_write_text
    atomic_write_text(path, content)


def _deep_merge(base: dict, patch: dict) -> dict:
    """递归合并配置：只覆盖 patch 中出现的键，其余原样保留。"""
    out = dict(base) if isinstance(base, dict) else {}
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def read_yaml(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def write_yaml(path: Path, content: str) -> bool:
    try:
        _atomic_text(path, content)
        return True
    except Exception as e:
        print(f"[CONFIG] 写入失败 {path.name}: {e}")
        return False


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_json(path: Path, data: dict) -> bool:
    try:
        from pipeline.utils import atomic_write
        atomic_write(path, data, indent=2)
        return True
    except Exception as e:
        print(f"[CONFIG] 写入失败 {path.name}: {e}")
        return False


def send_json(handler, data, status=200):
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.end_headers()
        handler.wfile.write(body)
    except OSError:
        pass  # 客户端断开连接，忽略


# ── API 密钥 / 接口凭证 ──
# 后台只回传“是否已配置”，永不回传明文。写入统一落 config/secrets.json，
# 不进入 settings.json；页面留空表示不修改，清除必须显式提交。
_CREDENTIAL_SPEC = {
    "deepseek_api_key": {
        "label": "DeepSeek API Key", "group": "ai",
        "secret": "deepseek_api_key",
        "aliases": ("DEEPSEEK_API_KEY",),
        "nested": ("deepseek", "api_key"),
        "env": ("DEEPSEEK_API_KEY",),
    },
    "baidu_appid": {
        "label": "百度翻译 APPID", "group": "translate",
        "secret": "baidu_appid",
        "aliases": ("BAIDU_APPID", "BAIDU_APP_ID"),
        "env": ("BAIDU_APPID", "BAIDU_APP_ID"),
    },
    "baidu_key": {
        "label": "百度翻译密钥", "group": "translate",
        "secret": "baidu_key",
        "aliases": ("BAIDU_KEY", "BAIDU_SECRET_KEY"),
        "env": ("BAIDU_KEY", "BAIDU_SECRET_KEY"),
    },
    "scholar_api_key": {
        "label": "Semantic Scholar API Key", "group": "optional",
        "secret": "scholar_api_key",
        "aliases": ("SCHOLAR_API_KEY",),
        "env": ("SCHOLAR_API_KEY",),
    },
    "github_token": {
        "label": "GitHub Token", "group": "optional",
        "secret": "github_token",
        "aliases": ("GITHUB_TOKEN",),
        "env": ("GITHUB_TOKEN",),
    },
}


def _credential_secret_keys(spec: dict) -> tuple[str, ...]:
    return tuple(dict.fromkeys((spec["secret"],) + tuple(spec.get("aliases") or ())))


def _read_secret_value(data: dict, spec: dict) -> str:
    """从 secrets 字典里取某个凭证；兼容历史大写键与嵌套写法。"""
    for key in _credential_secret_keys(spec):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    nested = spec.get("nested")
    if nested:
        node = data
        for part in nested:
            node = node.get(part) if isinstance(node, dict) else None
        if isinstance(node, str) and node.strip():
            return node.strip()
    return ""


def _read_credentials_for_write() -> dict:
    """读取现有 secrets；文件存在但损坏时报错，避免覆盖未知密钥。"""
    if not _SECRETS_PATH.exists():
        return {}
    try:
        data = json.loads(_SECRETS_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ConfigValidationError(
            "config/secrets.json 不是合法 JSON，已拒绝写入以免覆盖现有密钥；"
            f"请先修复该文件（{type(exc).__name__}）") from exc
    if not isinstance(data, dict):
        raise ConfigValidationError("config/secrets.json 顶层必须是对象，已拒绝写入")
    return data


def _model_key_name(value) -> str:
    from pipeline.ai.config import normalize_model_name
    try:
        return normalize_model_name(value)
    except ValueError as exc:
        raise ConfigValidationError(str(exc)) from exc


def _credential_status() -> dict:
    """只返回配置状态，绝不返回密钥明文。"""
    data: dict = {}
    file_error = ""
    if _SECRETS_PATH.exists():
        try:
            loaded = json.loads(_SECRETS_PATH.read_text(encoding="utf-8"))
            data = loaded if isinstance(loaded, dict) else {}
            if not isinstance(loaded, dict):
                file_error = "config/secrets.json 顶层不是对象"
        except Exception as exc:
            file_error = f"config/secrets.json 读取失败：{type(exc).__name__}"

    from pipeline.ai.config import read_ai_key, read_model_keys

    fields = {}
    for field_id, spec in _CREDENTIAL_SPEC.items():
        secret_value = (read_ai_key(data) if field_id == "deepseek_api_key"
                        else _read_secret_value(data, spec))
        env_value = ""
        for name in spec.get("env") or ():
            value = os.environ.get(name, "")
            if isinstance(value, str) and value.strip():
                env_value = value.strip()
                break
        if secret_value and env_value:
            source = "both"
        elif secret_value:
            source = "secrets"
        elif env_value:
            source = "env"
        else:
            source = "none"
        fields[field_id] = {
            "label": spec["label"],
            "group": spec["group"],
            "secret_configured": bool(secret_value),
            "env_configured": bool(env_value),
            "configured": bool(secret_value or env_value),
            "source": source,
        }
    model_keys = {name: {"configured": True}
                  for name in read_model_keys(data)}
    return {
        "ok": True,
        "fields": fields,
        "ai_model_keys": model_keys,
        "storage": "config/secrets.json",
        "file_error": file_error,
        "clear_supported": True,
    }


def _validate_credential_value(value: str) -> str:
    if not isinstance(value, str):
        raise ConfigValidationError("密钥值必须是字符串")
    value = value.strip()
    if not value:
        raise ConfigValidationError("密钥值不能为空")
    if len(value) > 4096:
        raise ConfigValidationError("密钥值过长（上限 4096 字符）")
    # 密钥/Token 只允许可打印 ASCII；拒绝换行、空格等会破坏 .json/HTTP 头的字符。
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in value):
        raise ConfigValidationError("密钥值包含非法字符（仅允许可打印 ASCII）")
    return value


def _save_secrets_file(data: dict) -> None:
    """原子写入 secrets.json；把权限/磁盘错误转成可展示的校验错误。"""
    from pipeline.utils import atomic_write
    try:
        _SECRETS_PATH.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(_SECRETS_PATH, data, indent=2)
    except OSError as exc:
        raise ConfigValidationError(
            f"写入 config/secrets.json 失败：{exc.strerror or exc}") from exc
    try:
        os.chmod(_SECRETS_PATH, 0o600)
    except OSError:
        pass


def _write_credentials(values: dict, clear: list,
                       ai_model_keys: dict | None = None,
                       clear_ai_model_keys: list | None = None) -> dict:
    if values is None:
        values = {}
    if clear is None:
        clear = []
    if ai_model_keys is None:
        ai_model_keys = {}
    if clear_ai_model_keys is None:
        clear_ai_model_keys = []
    if not isinstance(values, dict):
        raise ConfigValidationError("values 必须是对象")
    if not isinstance(clear, list) or not all(isinstance(x, str) for x in clear):
        raise ConfigValidationError("clear 必须是字符串数组")
    if not isinstance(ai_model_keys, dict):
        raise ConfigValidationError("ai_model_keys 必须是对象")
    if (not isinstance(clear_ai_model_keys, list)
            or not all(isinstance(x, str) for x in clear_ai_model_keys)):
        raise ConfigValidationError("clear_ai_model_keys 必须是字符串数组")
    unknown = [x for x in list(values) + list(clear) if x not in _CREDENTIAL_SPEC]
    if unknown:
        raise ConfigValidationError(f"未知的密钥字段: {sorted(set(unknown))}")

    data = _read_credentials_for_write()
    updated, cleared = [], []
    for field_id in clear:
        spec = _CREDENTIAL_SPEC[field_id]
        for key in _credential_secret_keys(spec):
            data.pop(key, None)
        nested = spec.get("nested")
        if nested:
            node = data
            for part in nested[:-1]:
                node = node.get(part) if isinstance(node, dict) else None
            if isinstance(node, dict):
                node.pop(nested[-1], None)
        cleared.append(field_id)
    for field_id, raw_value in values.items():
        spec = _CREDENTIAL_SPEC[field_id]
        data[spec["secret"]] = _validate_credential_value(raw_value)
        updated.append(field_id)

    existing_model_keys = data.get("ai_model_keys")
    model_key_map = dict(existing_model_keys) if isinstance(existing_model_keys, dict) else {}
    cleared_models, updated_models = [], []
    for raw_name in clear_ai_model_keys:
        name = _model_key_name(raw_name)
        if name in model_key_map:
            model_key_map.pop(name, None)
            cleared_models.append(name)
    for raw_name, raw_key in ai_model_keys.items():
        name = _model_key_name(raw_name)
        model_key_map[name] = _validate_credential_value(raw_key)
        updated_models.append(name)
    if model_key_map:
        data["ai_model_keys"] = model_key_map
    else:
        data.pop("ai_model_keys", None)

    if updated or cleared or updated_models or cleared_models:
        _save_secrets_file(data)
    status = _credential_status()
    status.update({"updated": updated, "cleared": cleared,
                   "updated_model_keys": updated_models,
                   "cleared_model_keys": cleared_models})
    return status


def _import_env_credentials() -> dict:
    """把 .env / 环境变量里已有的密钥复制到 secrets.json（不返回明文）。"""
    data = _read_credentials_for_write()
    imported = []
    for field_id, spec in _CREDENTIAL_SPEC.items():
        if _read_secret_value(data, spec):
            continue
        for name in spec.get("env") or ():
            value = os.environ.get(name, "")
            if not isinstance(value, str) or not value.strip():
                continue
            data[spec["secret"]] = _validate_credential_value(value)
            imported.append(field_id)
            break
    if imported:
        _save_secrets_file(data)
    status = _credential_status()
    status.update({"imported": imported})
    return status


def _ai_feedback_latest(path=None, limit: int = 5000) -> dict[str, dict]:
    """读取报告页 AI 建议反馈，按条目取最新一次（accept / ignore）。

    与后台摘要对比反馈共用同一个 jsonl；这里只挑报告页按钮写下的两类 action，
    并保留最近一次，供页面回显“已采纳 / 已忽略”。
    """
    path = Path(path) if path else (_STATE_DIR / "ai_feedback.jsonl")
    if not path.exists():
        return {}
    latest: dict[str, dict] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return {}
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        item_id = str(row.get("item_id") or "").strip()
        action = str(row.get("action") or "").strip()
        if not item_id or action not in ("accept", "ignore"):
            continue
        latest[item_id] = {
            "action": action,
            "ts": str(row.get("ts") or ""),
            "edition": str(row.get("edition") or ""),
        }
    return latest


_FAVORITE_PATH_RE = re.compile(r"^/api/favorites/([0-9a-f]{16})$")


def _favorite_id_from_path(path: str) -> str | None:
    """从 /api/favorites/<16 位编号> 中取出编号；不匹配返回 None"""
    match = _FAVORITE_PATH_RE.match(path or "")
    return match.group(1) if match else None


def read_body(handler) -> str:
    """读取请求体，带大小上限（防超大请求打爆内存）"""
    raw_len = handler.headers.get("Content-Length")
    if raw_len is None:
        return ""
    try:
        length = int(raw_len)
    except (TypeError, ValueError):
        raise ConfigValidationError(f"非法的 Content-Length: {raw_len!r}")
    if length <= 0:
        return ""
    if length > MAX_BODY_BYTES:
        raise ConfigValidationError(
            f"请求体过大（{length} 字节，上限 {MAX_BODY_BYTES} 字节）")
    return handler.rfile.read(length).decode("utf-8")


# ── 配置校验 ──

_ALLOWED_TYPES = frozenset({"rss", "api", "scraper"})


def validate_sources_yaml(text: str) -> list[dict]:
    """校验信源配置：必须是合法 YAML 且含非空 sources 列表，每条含 name/url。

    此前只判断“写成功没有”，一次误保存即可让后续每次运行都在第 1 步崩溃。
    """
    import yaml

    if not text or not text.strip():
        raise ConfigValidationError("内容为空，拒绝写入（这会导致管道第 1 步崩溃）")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ConfigValidationError(f"YAML 语法错误: {e}") from e
    if not isinstance(data, dict):
        raise ConfigValidationError("根节点必须是映射，且包含 sources 字段")
    sources = data.get("sources")
    if not isinstance(sources, list) or not sources:
        raise ConfigValidationError("sources 必须是列表且不能为空")

    seen = set()
    for i, s in enumerate(sources):
        pos = f"第 {i + 1} 条信源"
        if not isinstance(s, dict):
            raise ConfigValidationError(f"{pos}不是映射结构")
        name = s.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ConfigValidationError(f"{pos}缺少 name")
        if name in seen:
            raise ConfigValidationError(f"信源名称重复: {name}")
        seen.add(name)
        url = s.get("url")
        if not isinstance(url, str) or not url.strip():
            raise ConfigValidationError(f"信源「{name}」缺少 url")
        if not url.startswith(("http://", "https://")):
            raise ConfigValidationError(f"信源「{name}」的 url 必须以 http:// 或 https:// 开头")
        stype = s.get("type", "rss")
        if stype not in _ALLOWED_TYPES:
            raise ConfigValidationError(f"信源「{name}」的 type 非法: {stype}")
        lang = s.get("language")
        if lang is not None and (not isinstance(lang, str) or not lang.strip()):
            raise ConfigValidationError(f"信源「{name}」的 language 非法: {lang!r}")
    return sources


# settings.json 允许的字段与其类型（白名单，防止把密钥等任意键写进配置文件）
_ALLOWED_SETTINGS_SPEC = {
    "dedup": {"similarity_threshold": int, "max_days": int,
              "near_dup_hamming": int, "window_hours": int,
              "ledger_ttl_days": int, "near_dup_enabled": bool,
              "ledger_enabled": bool},
    # 抓取限速：同一主机并发上限与请求间隔（改动需重启进程生效）
    "fetch": {"min_host_interval_seconds": (int, float),
              "max_per_host_concurrency": int,
              "host_concurrency": dict,
              "feed_cache_gzip": bool},
    # 正文抽取：兜底开关 + 单请求硬截止/抓取并发（2026-12-12 提速）
    "fulltext": {"fallback_enabled": bool,
                 "wayback_fallback": bool,
                 "timeout": (int, float), "concurrency": int},
    # 正文图片本地化：开关、体积/数量/并发限制与本地保留天数
    "images": {"enabled": bool, "max_bytes": int, "max_per_article": int,
               "timeout": (int, float), "concurrency": int,
               "retention_days": int},
    # 产物预压缩：关闭时必须同时删除旧 .gz，见 pipeline.utils.precompress
    "output": {"precompress": bool},
    # translate.only_displayed 只翻最终上屏的条目（省额度）；cache_enabled/retry_times/
    # cache_max_entries 控制译文落盘缓存与失败重试（2026-11-10）。
    "translate": {"timeout": (int, float), "fields": list,
                  "provider": str,
                  "only_displayed": bool, "cache_enabled": bool,
                  "retry_times": int, "cache_max_entries": int},
    # 摘要长度（报告「摘要」栏）。short_categories 里的分类用 short_max_chars，
    # 其余用 max_chars；min_chars 低于则退化为"原文节选"。
    "summary": {"max_chars": int, "short_max_chars": int, "min_chars": int,
                "short_categories": list},
    # 日报滚动窗口（2026-11-11 日更改造）：是否把近 N 天已收录条目合并进来、
    # 窗口天数与窗口级单源上限。report.rolling 是二级嵌套，单独用
    # _sanitize_rolling() 校验（见下方调用处），否则会被当作未声明键丢弃。
    "report": {"rolling": dict},
    # 读者画像：展示总量上限（滚动窗口下的首页上限）
    "reader_profile": {
        "max_total_items": int,
    },
    # 质量信号：信源权威、深度、商业噪声、单源配额
    "quality": {
        "authority_multipliers": dict,
        "depth_bonus_max": (int, float),
        "commercial_penalty_max": (int, float),
        "series_penalty": (int, float),
        "source_tiers": dict,
        "quotas": dict,
    },
    # AI 增强段：密钥不在 settings 里，只保留运行参数与任务模式。
    "ai": {
        "enabled": bool,
        "provider": str,
        "model": str,
        "base_url": str,
        "thinking": bool,
        "temperature": (int, float),
        "timeout": (int, float),
        "concurrency": int,
        "max_retries": int,
        "daily_budget_yuan": (int, float),
        "max_input_chars": int,
        "cache_ttl_days": int,
        "tasks": dict,
        "models": list,
        "task_models": dict,
        "thresholds": dict,
    },
}

# translate.fields 允许的取值（与 translator.SUPPORTED_FIELDS 保持一致）
_TRANSLATE_FIELDS = ("title", "summary", "ai_summary")


def _sanitize_rolling(rolling: dict) -> dict:
    """校验 report.rolling（二级嵌套，无法用 _ALLOWED_SETTINGS_SPEC 表达）。"""
    if not isinstance(rolling, dict):
        raise ConfigValidationError("report.rolling 必须是对象")
    clean: dict = {}
    for rkey, rtype in (("enabled", bool), ("window_days", int),
                        ("max_per_source", int), ("max_per_series", int),
                        ("fresh_quota", int),
                        ("fresh_hours", int), ("fresh_first", bool)):
        if rkey not in rolling:
            continue
        rval = rolling[rkey]
        if rtype is bool:
            if not isinstance(rval, bool):
                raise ConfigValidationError(f"report.rolling.{rkey} 类型不正确")
        elif isinstance(rval, bool) or not isinstance(rval, int):
            raise ConfigValidationError(f"report.rolling.{rkey} 类型不正确")
        clean[rkey] = rval
    # max_per_source / max_per_series 的 0 表示「不限」
    for rkey, lo, hi in (("window_days", 1, 90),
                         ("max_per_source", 0, 200),
                         ("max_per_series", 0, 200),
                         ("fresh_quota", 0, 120),
                         ("fresh_hours", 1, 336)):
        rval = clean.get(rkey)
        if rval is not None and not (lo <= rval <= hi):
            raise ConfigValidationError(
                f"report.rolling.{rkey} 必须在 {lo}-{hi} 之间")
    return clean


def _sanitize_ai_models(models: list) -> list[dict]:
    """校验模型清单：每项 {name, label?, provider?, base_url?}，密钥不在此处。"""
    from pipeline.ai.config import (MAX_BASE_URL_LEN, MAX_MODELS,
                                    MAX_MODEL_LABEL_LEN, SUPPORTED_PROVIDERS,
                                    normalize_model_name)
    if not isinstance(models, list):
        raise ConfigValidationError("ai.models 必须是数组")
    if len(models) > MAX_MODELS:
        raise ConfigValidationError(f"ai.models 最多 {MAX_MODELS} 个模型")
    clean_models: list[dict] = []
    seen: set[str] = set()
    for item in models:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            raise ConfigValidationError("ai.models 的条目必须是对象")
        try:
            name = normalize_model_name(item.get("name"))
        except ValueError as exc:
            raise ConfigValidationError(f"ai.models.name 无效: {exc}") from exc
        if name in seen:
            raise ConfigValidationError(f"ai.models 存在重复模型名: {name}")
        seen.add(name)
        entry: dict = {"name": name}
        label = item.get("label")
        if label is not None:
            if not isinstance(label, str):
                raise ConfigValidationError(f"ai.models[{name}].label 必须是字符串")
            label = label.strip()
            if len(label) > MAX_MODEL_LABEL_LEN:
                raise ConfigValidationError(
                    f"ai.models[{name}].label 过长（上限 {MAX_MODEL_LABEL_LEN} 字）")
            if label:
                entry["label"] = label
        provider = item.get("provider")
        if provider is not None:
            if not isinstance(provider, str):
                raise ConfigValidationError(f"ai.models[{name}].provider 必须是字符串")
            provider = provider.strip().lower()
            if provider:
                if provider not in SUPPORTED_PROVIDERS:
                    raise ConfigValidationError(
                        f"ai.models[{name}].provider 只支持 "
                        + "/".join(SUPPORTED_PROVIDERS))
                entry["provider"] = provider
        base_url = item.get("base_url")
        if base_url is not None:
            if not isinstance(base_url, str):
                raise ConfigValidationError(f"ai.models[{name}].base_url 必须是字符串")
            base_url = base_url.strip()
            if base_url:
                if not (base_url.startswith("http://") or base_url.startswith("https://")):
                    raise ConfigValidationError(
                        f"ai.models[{name}].base_url 必须以 http:// 或 https:// 开头")
                if len(base_url) > MAX_BASE_URL_LEN or any(ch.isspace() for ch in base_url):
                    raise ConfigValidationError(
                        f"ai.models[{name}].base_url 过长或包含空白字符")
                entry["base_url"] = base_url.rstrip("/")
        clean_models.append(entry)
    return clean_models


def _sanitize_ai(ai: dict) -> dict:
    """AI 段的二级嵌套校验：任务模式、阈值与数值范围。"""
    from pipeline.ai.config import (SUPPORTED_PROVIDERS, TASK_NAMES,
                                    normalize_model_name)
    if not isinstance(ai, dict):
        raise ConfigValidationError("ai 必须是对象")
    clean = dict(ai)
    clean.pop("shadow_mode", None)
    provider = str(clean.get("provider") or "deepseek").strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise ConfigValidationError(
            "ai.provider 只支持 " + "/".join(SUPPORTED_PROVIDERS))
    clean["provider"] = provider
    if "base_url" in clean:
        base_url = str(clean.get("base_url") or "").strip()
        if not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise ConfigValidationError("ai.base_url 必须以 http:// 或 https:// 开头")
        if len(base_url) > 500 or any(ch.isspace() for ch in base_url):
            raise ConfigValidationError("ai.base_url 过长或包含空白字符")
        clean["base_url"] = base_url.rstrip("/")
    for key, lo, hi in (("temperature", 0, 2), ("timeout", 5, 180),
                        ("concurrency", 1, 16), ("max_retries", 0, 5),
                        ("daily_budget_yuan", 0.1, 100),
                        ("max_input_chars", 1000, 50000),
                        ("cache_ttl_days", 0, 365)):
        if key not in clean:
            continue
        value = clean[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigValidationError(f"ai.{key} 类型不正确")
        if not (lo <= value <= hi):
            raise ConfigValidationError(f"ai.{key} 必须在 {lo}-{hi} 之间")
    tasks = clean.get("tasks")
    if tasks is not None:
        if not isinstance(tasks, dict):
            raise ConfigValidationError("ai.tasks 必须是对象")
        allowed = set(TASK_NAMES)
        clean_tasks = {}
        for key, value in tasks.items():
            if key not in allowed:
                continue
            mode = str(value).lower()
            if mode == "shadow":
                mode = "on"   # 旧配置兼容：影子模式已取消
            if mode not in ("off", "on"):
                raise ConfigValidationError(f"ai.tasks.{key} 只能是 off/on")
            clean_tasks[key] = mode
        clean["tasks"] = clean_tasks
    models = clean.get("models")
    if models is not None:
        clean["models"] = _sanitize_ai_models(models)
    task_models = clean.get("task_models")
    if task_models is not None:
        if not isinstance(task_models, dict):
            raise ConfigValidationError("ai.task_models 必须是对象")
        allowed_tasks = set(TASK_NAMES)
        clean_models = {}
        for key, value in task_models.items():
            if key not in allowed_tasks:
                continue
            if value is None:
                continue
            if not isinstance(value, str):
                raise ConfigValidationError(
                    f"ai.task_models.{key} 必须是字符串")
            if not value.strip():
                continue
            try:
                model = normalize_model_name(value)
            except ValueError as exc:
                raise ConfigValidationError(
                    f"ai.task_models.{key} 无效: {exc}") from exc
            clean_models[key] = model
        clean["task_models"] = clean_models
    thresholds = clean.get("thresholds")
    if thresholds is not None:
        if not isinstance(thresholds, dict):
            raise ConfigValidationError("ai.thresholds 必须是对象")
        ranges = {"review_min": (0, 100), "review_max": (0, 100),
                  "quality_mark_below": (0, 100),
                  "category_min_confidence": (0, 1),
                  "dedup_auto_merge": (0, 1),
                  "dedup_max_pairs": (0, 500)}
        clean_thresholds = {}
        for key, (lo, hi) in ranges.items():
            if key not in thresholds:
                continue
            value = thresholds[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ConfigValidationError(f"ai.thresholds.{key} 类型不正确")
            if not (lo <= value <= hi):
                raise ConfigValidationError(
                    f"ai.thresholds.{key} 必须在 {lo}-{hi} 之间")
            clean_thresholds[key] = value
        if (clean_thresholds.get("review_min") is not None
                and clean_thresholds.get("review_max") is not None
                and clean_thresholds["review_min"] > clean_thresholds["review_max"]):
            raise ConfigValidationError("ai.thresholds.review_min 不能大于 review_max")
        clean["thresholds"] = clean_thresholds
    return clean


def sanitize_settings(raw: dict) -> dict:
    """按白名单裁剪并校验设置项，丢弃未声明的键（含历史遗留的密钥字段）"""
    if not isinstance(raw, dict):
        raise ConfigValidationError("settings 必须是对象")
    out: dict = {}
    for key, spec in _ALLOWED_SETTINGS_SPEC.items():
        if key not in raw:
            continue
        val = raw[key]
        if isinstance(spec, dict):
            if not isinstance(val, dict):
                raise ConfigValidationError(f"{key} 必须是对象")
            sub = {}
            for sk, stype in spec.items():
                if sk not in val:
                    continue
                sv = val[sk]
                # bool 是 int 的子类：声明为 bool 的字段按 bool 校验，
                # 声明为数值的字段则排除 bool。
                if stype is bool:
                    if not isinstance(sv, bool):
                        raise ConfigValidationError(f"{key}.{sk} 类型不正确")
                elif isinstance(sv, bool) or not isinstance(sv, stype):
                    raise ConfigValidationError(f"{key}.{sk} 类型不正确")
                sub[sk] = sv
            out[key] = sub
        else:
            if not isinstance(val, spec) or isinstance(val, bool):
                raise ConfigValidationError(f"{key} 类型不正确")
            out[key] = val

    dedup = out.get("dedup", {})
    thr = dedup.get("similarity_threshold")
    if thr is not None and not (0 <= thr <= 100):
        raise ConfigValidationError("dedup.similarity_threshold 必须在 0-100 之间")
    days = dedup.get("max_days")
    if days is not None and not (1 <= days <= 365):
        raise ConfigValidationError("dedup.max_days 必须在 1-365 之间")
    for dkey, lo, hi in (("near_dup_hamming", 0, 64),
                         ("window_hours", 1, 720),
                         ("ledger_ttl_days", 1, 365)):
        dval = dedup.get(dkey)
        if dval is not None and not (lo <= dval <= hi):
            raise ConfigValidationError(f"dedup.{dkey} 必须在 {lo}-{hi} 之间")

    images_cfg = out.get("images", {})
    for ikey, lo, hi in (("max_bytes", 64 * 1024, 20 * 1024 * 1024),
                         ("max_per_article", 0, 50),
                         ("concurrency", 1, 16),
                         ("retention_days", 1, 365)):
        ival = images_cfg.get(ikey)
        if ival is not None and not (lo <= ival <= hi):
            raise ConfigValidationError(f"images.{ikey} 必须在 {lo}-{hi} 之间")
    itimeout = images_cfg.get("timeout")
    if itimeout is not None and not (1 <= itimeout <= 60):
        raise ConfigValidationError("images.timeout 必须在 1-60 之间")

    fetch_cfg = out.get("fetch", {})
    interval = fetch_cfg.get("min_host_interval_seconds")
    if interval is not None and not (0 <= interval <= 60):
        raise ConfigValidationError("fetch.min_host_interval_seconds 必须在 0-60 之间")
    concurrency = fetch_cfg.get("max_per_host_concurrency")
    if concurrency is not None and not (1 <= concurrency <= 16):
        raise ConfigValidationError("fetch.max_per_host_concurrency 必须在 1-16 之间")

    translate = out.get("translate", {})
    fields = translate.get("fields")
    if fields is not None:
        if not fields:
            raise ConfigValidationError("translate.fields 不能为空数组")
        bad = [f for f in fields if f not in _TRANSLATE_FIELDS]
        if bad:
            raise ConfigValidationError(
                f"translate.fields 含不支持的字段 {bad}，"
                f"可选: {list(_TRANSLATE_FIELDS)}")
    tprovider = translate.get("provider")
    if tprovider is not None:
        if str(tprovider).lower() not in ("baidu", "tencent"):
            raise ConfigValidationError("translate.provider 目前只支持 baidu")
        # 腾讯云 TMT 接口已失效：旧配置自动归一为百度，后续不再提供切换。
        translate["provider"] = "baidu"
    tretry = translate.get("retry_times")
    if tretry is not None and not (0 <= tretry <= 5):
        raise ConfigValidationError("translate.retry_times 必须在 0-5 之间")
    tmax = translate.get("cache_max_entries")
    if tmax is not None and not (100 <= tmax <= 200000):
        raise ConfigValidationError("translate.cache_max_entries 必须在 100-200000 之间")

    summary = out.get("summary", {})
    for skey, lo, hi in (("max_chars", 100, 2000),
                         ("short_max_chars", 100, 2000),
                         ("min_chars", 20, 500)):
        sval = summary.get(skey)
        if sval is not None and not (lo <= sval <= hi):
            raise ConfigValidationError(f"summary.{skey} 必须在 {lo}-{hi} 之间")
    short_cats = summary.get("short_categories")
    if short_cats is not None and not all(
            isinstance(x, str) and x.strip() for x in short_cats):
        raise ConfigValidationError("summary.short_categories 必须是字符串数组")

    profile = out.get("reader_profile", {})
    # max_total_items 的 0 表示「不限」
    for pkey, lo, hi in (("max_total_items", 0, 10000),):
        pval = profile.get(pkey)
        if pval is not None and not (lo <= pval <= hi):
            raise ConfigValidationError(f"reader_profile.{pkey} 必须在 {lo}-{hi} 之间")

    if "report" in out:
        out["report"]["rolling"] = _sanitize_rolling(out["report"].get("rolling") or {})

    quality = out.get("quality", {})
    for qkey, lo, hi in (("depth_bonus_max", 0, 300),
                         ("commercial_penalty_max", 0, 500),
                         ("series_penalty", 0, 200)):
        qval = quality.get(qkey)
        if qval is not None and not (lo <= qval <= hi):
            raise ConfigValidationError(f"quality.{qkey} 必须在 {lo}-{hi} 之间")

    if "ai" in out:
        out["ai"] = _sanitize_ai(out["ai"])
    return out


def validate_scoring_config(cfg: dict) -> None:
    """校验评分关键词配置结构（该文件直接决定报告收录质量）"""
    if not isinstance(cfg, dict):
        raise ConfigValidationError("评分配置必须是对象")
    for tier in ("strong", "medium", "weak"):
        node = cfg.get(tier)
        if not isinstance(node, dict):
            raise ConfigValidationError(f"缺少 {tier} 配置段")
        weight = node.get("weight")
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise ConfigValidationError(f"{tier}.weight 必须是数字")
        kws = node.get("keywords")
        if not isinstance(kws, list):
            raise ConfigValidationError(f"{tier}.keywords 必须是数组")
        for i, kw in enumerate(kws):
            if not isinstance(kw, dict):
                raise ConfigValidationError(f"{tier}.keywords[{i}] 必须是对象")
            text = kw.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ConfigValidationError(f"{tier}.keywords[{i}] 缺少 text")
            # type 只允许 core/normal：评分器用 type=core 判定中词档位，
            # 写成其他值会让关键词静默失效。
            kw_type = kw.get("type")
            if kw_type is not None and kw_type not in ("core", "normal"):
                raise ConfigValidationError(
                    f"{tier}.keywords[{i}] 的 type 只能是 core 或 normal")
            for field in ("categories", "content_types"):
                vals = kw.get(field)
                if vals is None:
                    continue
                if (not isinstance(vals, list)
                        or not all(isinstance(x, str) and x.strip() for x in vals)):
                    raise ConfigValidationError(
                        f"{tier}.keywords[{i}].{field} 必须是字符串数组")
    thresholds = cfg.get("thresholds")
    if not isinstance(thresholds, dict):
        raise ConfigValidationError("缺少 thresholds 配置段")
    accept = thresholds.get("accept_threshold")
    review = thresholds.get("review_threshold")
    for label, val in (("accept_threshold", accept), ("review_threshold", review)):
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ConfigValidationError(f"thresholds.{label} 必须是数字")
        if not (0 <= val <= 100):
            raise ConfigValidationError(f"thresholds.{label} 必须在 0-100 之间")
    if review > accept:
        raise ConfigValidationError(
            f"review_threshold({review}) 不能大于 accept_threshold({accept})")
    min_strong = thresholds.get("min_strong_for_accept")
    if min_strong is not None:
        if isinstance(min_strong, bool) or not isinstance(min_strong, int):
            raise ConfigValidationError("thresholds.min_strong_for_accept 必须是整数")
        if not (0 <= min_strong <= 20):
            raise ConfigValidationError(
                "thresholds.min_strong_for_accept 必须在 0-20 之间（0 表示不启用该门槛）")


# ── 认证配置（从环境变量读取，留空则不启用）──
_CONFIG_USER = os.environ.get("CONFIG_USERNAME", "")
_CONFIG_PASS = os.environ.get("CONFIG_PASSWORD", "")
_AUTH_ENABLED = bool(_CONFIG_USER and _CONFIG_PASS)

# 认证失败记录：ip -> {"fails": int, "locked_until": float}
_auth_failures: dict[str, dict] = {}


def _client_ip(handler) -> str:
    try:
        return handler.client_address[0]
    except Exception:
        return "unknown"


def _auth_locked(ip: str) -> float:
    """返回剩余锁定秒数，0 表示未锁定"""
    rec = _auth_failures.get(ip)
    if not rec:
        return 0.0
    remain = rec.get("locked_until", 0) - time.time()
    return remain if remain > 0 else 0.0


def _record_auth_failure(ip: str):
    rec = _auth_failures.setdefault(ip, {"fails": 0, "locked_until": 0.0})
    rec["fails"] += 1
    if rec["fails"] >= MAX_AUTH_FAILURES:
        rec["locked_until"] = time.time() + AUTH_LOCKOUT_SECONDS
        rec["fails"] = 0
        print(f"[CONFIG] 认证失败次数过多，已锁定来源 {ip} {AUTH_LOCKOUT_SECONDS} 秒")


def _record_auth_success(ip: str):
    _auth_failures.pop(ip, None)


def _send_401(handler, message: str = "认证失败"):
    body = json.dumps({"ok": False, "error": message}, ensure_ascii=False).encode("utf-8")
    handler.send_response(401)
    handler.send_header("WWW-Authenticate", 'Basic realm="Config Server"')
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _send_429(handler, remain: float):
    body = json.dumps(
        {"ok": False, "error": f"认证失败次数过多，请 {int(remain) + 1} 秒后重试"},
        ensure_ascii=False).encode("utf-8")
    handler.send_response(429)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _check_auth(handler) -> bool:
    """验证 HTTP Basic Auth，未通过时返回 401"""
    if not _AUTH_ENABLED:
        return True

    ip = _client_ip(handler)
    remain = _auth_locked(ip)
    if remain > 0:
        _send_429(handler, remain)
        return False

    auth = handler.headers.get("Authorization", "")
    if not auth.startswith("Basic "):
        _record_auth_failure(ip)
        _send_401(handler)
        return False
    try:
        decoded = base64.b64decode(auth[len("Basic "):], validate=True).decode("utf-8")
        user, _, pwd = decoded.partition(":")
        # 固定耗时比较，避免通过响应时间推断用户名/密码
        user_ok = hmac.compare_digest(user, _CONFIG_USER)
        pass_ok = hmac.compare_digest(pwd, _CONFIG_PASS)
        if user_ok and pass_ok:
            _record_auth_success(ip)
            return True
    except Exception:
        pass
    _record_auth_failure(ip)
    _send_401(handler)
    return False


# ── Request Handler ──

class ConfigHandler(http.server.SimpleHTTPRequestHandler):
    # 公开 API 模式（8093）：只放行收藏/标注路由，不提供配置、管道与报告静态文件。
    # 本机配置后台仍用默认 False，功能不变。
    public_only = False
    PUBLIC_GET_EXACT = frozenset({
        "/bookmarks", "/api/favorites", "/api/favorites/export",
        "/api/annotations", "/api/annotations/export", "/favicon.ico",
        "/api/ai_feedback",
    })
    PUBLIC_GET_PREFIXES = ("/api/favorites/assets/",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(_PROJECT_DIR), **kwargs)

    def log_message(self, fmt, *args):
        """收敛访问日志，避免把含凭据的内容打进日志"""
        sys.stderr.write("[CONFIG] %s - %s\n" % (self.address_string(), fmt % args))

    def do_OPTIONS(self):
        # 管理页面与接口同源，无需跨域许可；不再回 Access-Control-Allow-Origin: *
        self.send_response(204)
        self.send_header("Allow", "GET, PUT, POST, DELETE, OPTIONS")
        self.end_headers()

    def _safe_call(self, fn):
        """执行 API 方法，捕获所有异常避免服务器崩溃"""
        try:
            if not _check_auth(self):
                return
            fn()
        except ConfigValidationError as e:
            send_json(self, {"ok": False, "error": str(e)}, 400)
        except OSError:
            pass  # 客户端断开连接
        except Exception as e:
            print(f"[CONFIG ERROR] {self.path}: {e}")
            import traceback
            traceback.print_exc()
            try:
                send_json(self, {"ok": False, "error": f"服务器内部错误: {e}"}, 500)
            except OSError:
                pass  # 客户端已断开，忽略

    # ── 静态文件白名单 ──

    @staticmethod
    def _static_allowed(rel_posix: str) -> bool:
        if rel_posix in _STATIC_ALLOW_EXACT:
            return True
        return any(rel_posix.startswith(p) for p in _STATIC_ALLOW_PREFIXES)

    def _resolve_request_path(self) -> str | None:
        """把请求路径解析为项目内的相对 posix 路径；不在项目内返回 None"""
        parsed = urllib.parse.urlparse(self.path)
        try:
            abs_path = Path(self.translate_path(parsed.path)).resolve()
        except Exception:
            return None
        try:
            rel = abs_path.relative_to(Path(_PROJECT_DIR).resolve())
        except ValueError:
            return None
        return rel.as_posix()

    def _guard_static(self) -> bool:
        """白名单校验 + 禁止目录列举；通过返回 True"""
        rel = self._resolve_request_path()
        if rel is None or not self._static_allowed(rel):
            self.send_error(403, "Forbidden")
            return False
        abs_path = (Path(_PROJECT_DIR) / rel)
        if abs_path.is_dir():
            # 不提供目录列举（会暴露日报文件名与目录结构）
            self.send_error(403, "Forbidden")
            return False
        return True

    # ── Gzip 压缩 ──
    _COMPRESS_TYPES = frozenset([
        "text/html", "text/css", "text/javascript", "application/javascript",
        "application/json", "text/plain", "application/xml",
    ])

    @staticmethod
    def _is_report_path(path: Path) -> bool:
        """判断是否为日报文件，用于添加缓存头"""
        name = path.name
        return name.startswith("Security_Reports") or name.startswith("data_")

    def _gz_path(self, path: Path) -> Path | None:
        """如果存在预压缩文件且客户端接受 gzip，返回 .gz 路径"""
        gz = path.with_name(path.name + ".gz")
        if gz.exists() and "gzip" in self.headers.get("Accept-Encoding", ""):
            # 只认比原文件新的 .gz：旧副本会让浏览器永远拿到上一版报告
            try:
                if gz.stat().st_mtime >= path.stat().st_mtime:
                    return gz
            except OSError:
                return None
        return None

    def _serve_file(self, file_path: Path, ctype: str = None):
        """直接返回文件内容（优先预压缩，回退实时压缩或原始）"""
        if not file_path.exists():
            return False
        if ctype is None:
            ext = file_path.suffix.lower()
            ctype = {
                ".html": "text/html; charset=utf-8",
                ".json": "application/json; charset=utf-8",
            }.get(ext, "text/html; charset=utf-8")

        # 优先返回预压缩文件
        pre_gz = self._gz_path(file_path)
        if pre_gz is not None:
            data = pre_gz.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Vary", "Accept-Encoding")
            if self._is_report_path(file_path):
                self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            self.wfile.write(data)
            return True

        # 回退：读取原始文件
        accept_gzip = "gzip" in self.headers.get("Accept-Encoding", "")
        try:
            raw = file_path.read_bytes()
        except OSError:
            return False

        if accept_gzip and len(raw) > 512:
            buf = BytesIO()
            with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=1) as gz:
                gz.write(raw)
            compressed = buf.getvalue()
            if len(compressed) < len(raw):
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(compressed)))
                self.send_header("Vary", "Accept-Encoding")
                if self._is_report_path(file_path):
                    self.send_header("Cache-Control", "public, max-age=3600")
                self.end_headers()
                self.wfile.write(compressed)
                return True

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        if self._is_report_path(file_path):
            self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        self.wfile.write(raw)
        return True

    def _public_route_allowed(self, method: str, path: str) -> bool:
        if not self.public_only:
            return True
        if method == "GET":
            return (path in self.PUBLIC_GET_EXACT
                    or path.startswith(self.PUBLIC_GET_PREFIXES)
                    or bool(_favorite_id_from_path(path)))
        if method in ("PUT", "DELETE"):
            return bool(_favorite_id_from_path(path))
        if method == "POST":
            return path in ("/api/favorites", "/api/annotations", "/api/ai_feedback")
        return False

    def send_head(self):
        if self.public_only:
            path = urllib.parse.urlparse(self.path).path.rstrip("/")
            if path == "/bookmarks":
                self._serve_file(_PROJECT_DIR / "server" / "bookmarks.html")
            else:
                self.send_error(404, "Not Found")
            return None
        if not self._guard_static():
            return None
        path = self.translate_path(self.path)
        # 只对实际存在的文件启用压缩
        if os.path.isfile(path):
            ctype = self.guess_type(path)
            accept_encoding = self.headers.get("Accept-Encoding", "")
            if ctype in self._COMPRESS_TYPES and "gzip" in accept_encoding:
                return self._send_compressed(path, ctype)
        return super().send_head()

    def do_HEAD(self):
        """HEAD 与 GET 走同一套认证与白名单校验"""
        self._safe_call(lambda: self.send_head())

    def _send_compressed(self, path: str, ctype: str):
        file_path = Path(path)
        cache_header = "public, max-age=3600" if self._is_report_path(file_path) else "no-cache"
        # 优先返回预压缩文件
        pre_gz = self._gz_path(file_path)
        if pre_gz is not None:
            data = pre_gz.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype + "; charset=utf-8" if "text/html" in ctype else ctype)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache_header)
            self.send_header("Vary", "Accept-Encoding")
            self.end_headers()
            return BytesIO(data)

        try:
            with open(path, "rb") as f:
                raw = f.read()
            buf = BytesIO()
            with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=1) as gz:
                gz.write(raw)
            compressed = buf.getvalue()
        except OSError:
            return super().send_head()

        # 如果压缩后反而更大，不压缩
        if len(compressed) >= len(raw):
            return super().send_head()

        self.send_response(200)
        self.send_header("Content-Type", ctype + "; charset=utf-8" if ctype == "text/html" else ctype)
        self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(compressed)))
        self.send_header("Cache-Control", cache_header)
        self.send_header("Vary", "Accept-Encoding")
        self.end_headers()
        return BytesIO(compressed)

    def do_GET(self):
        self._safe_call(self._do_get_impl)

    def do_PUT(self):
        self._safe_call(self._do_put_impl)

    def do_POST(self):
        self._safe_call(self._do_post_impl)

    def do_DELETE(self):
        self._safe_call(self._do_delete_impl)

    def _do_get_impl(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        if not self._public_route_allowed("GET", path):
            send_json(self, {"error": "Not found"}, 404)
            return

        # 根路径：单份响应式报告
        if path == "" or path == "/":
            report_path = _PROJECT_DIR / "reports" / "Security_Reports.html"
            if report_path.exists():
                self._serve_file(report_path)
                return
            # 回退到桌面版
            desktop = _PROJECT_DIR / "reports" / "Security_Reports.html"
            if desktop.exists():
                self._serve_file(desktop)
                return
            self.send_response(302)
            self.send_header("Location", "server/config.html")
            self.end_headers()
            return

        # /bookmarks 快捷路径（收藏页）
        if path == "/bookmarks":
            bookmarks = _PROJECT_DIR / "server" / "bookmarks.html"
            if not self._serve_file(bookmarks):
                self.send_error(404, "Not Found")
            return

        # /config.html 快捷路径：直接返回页面，不做跳转。
        # 通过 Caddy 的 /admin/* 访问时路径前缀已被剥离，若仍发绝对跳转
        # /server/config.html，浏览器会跳回站点根路径导致 404。
        if path == "/config.html":
            config_page = _PROJECT_DIR / "server" / "config.html"
            if not self._serve_file(config_page):
                self.send_error(404, "Not Found")
            return

        # 旧移动版链接兼容：单 HTML 后统一重定向到同一份报告
        if path == "/reports/Security_Reports_mobile.html":
            self.send_response(302)
            self.send_header("Location", "/reports/Security_Reports.html")
            self.end_headers()
            return

        # ── API routes ──
        if path == "/api/config/sources":
            return self._get_sources()
        elif path == "/api/config/settings":
            return self._get_settings()
        elif path == "/api/config/credentials":
            return self._get_credentials()
        elif path == "/api/pipeline/status":
            return self._pipeline_status()
        elif path == "/api/config/category_order":
            return self._get_category_order()
        elif path == "/api/config/source_status":
            return self._get_source_status()
        elif path == "/api/config/translation_status":
            return self._get_translation_status()
        elif path == "/api/config/ai_status":
            return self._get_ai_status()
        elif path == "/api/config/ai_run_report":
            return self._get_ai_run_report()
        elif path == "/api/config/ai_prompts":
            return self._get_ai_prompts()
        elif path == "/api/config/insights":
            return self._get_insights()

        # ── 报告页 AI 建议反馈（只读回显；写接口在 POST）──
        if path == "/api/ai_feedback":
            return self._get_ai_feedback()

        # ── 选文标注 API（只读列表 + 导出；写接口在 POST）──
        if path == "/api/annotations":
            return self._get_annotations()
        if path == "/api/annotations/export":
            return self._export_annotations(parsed)

        # ── 收藏 API ──
        if path == "/api/favorites":
            return self._get_favorites()
        if path == "/api/favorites/export":
            return self._export_favorites(parsed)
        if path.startswith("/api/favorites/assets/"):
            return self._get_favorite_asset(path)
        favorite_id = _favorite_id_from_path(path)
        if favorite_id:
            return self._get_favorite(favorite_id)

        # 未知 API 一律 404，不落到静态文件目录
        if path.startswith("/api/"):
            send_json(self, {"error": "Not found"}, 404)
            return

        # ── favicon.ico ──
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return

        # ── Static files（白名单校验在 send_head 中执行）──
        return super().do_GET()

    def _do_put_impl(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        if not self._public_route_allowed("PUT", path):
            send_json(self, {"error": "Not found"}, 404)
            return

        if path == "/api/config/sources":
            return self._put_sources()
        elif path == "/api/config/settings":
            return self._put_settings()
        elif path == "/api/config/credentials":
            return self._put_credentials()
        elif path == "/api/config/category_order":
            return self._put_category_order()
        elif path == "/api/config/ai_prompts":
            return self._put_ai_prompts()

        favorite_id = _favorite_id_from_path(path)
        if favorite_id:
            return self._put_favorite(favorite_id)

        send_json(self, {"error": "Not found"}, 404)

    def _do_post_impl(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        if not self._public_route_allowed("POST", path):
            send_json(self, {"error": "Not found"}, 404)
            return

        if path == "/api/pipeline/run":
            return self._run_pipeline()
        if path == "/api/favorites":
            return self._post_favorite()
        if path == "/api/annotations":
            return self._post_annotation()
        if path == "/api/ai_feedback":
            return self._post_ai_feedback()
        if path == "/api/config/ai_feedback":
            return self._post_ai_feedback()
        if path == "/api/config/credentials/import_env":
            return self._post_import_env_credentials()
        if path == "/api/config/ai_test":
            return self._post_ai_test()
        if path == "/api/config/ai_prompts/rollback":
            return self._post_ai_prompt_rollback()

        send_json(self, {"error": "Not found"}, 404)

    def _do_delete_impl(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        if not self._public_route_allowed("DELETE", path):
            send_json(self, {"error": "Not found"}, 404)
            return

        favorite_id = _favorite_id_from_path(path)
        if favorite_id:
            return self._delete_favorite(favorite_id)

        send_json(self, {"error": "Not found"}, 404)

    # ── API Implementations ──

    def _get_sources(self):
        text = read_yaml(_SOURCES_PATH)
        send_json(self, {"ok": True, "yaml": text})

    def _put_sources(self):
        data = json.loads(read_body(self))
        text = data.get("yaml", "")
        sources = validate_sources_yaml(text)   # 校验不通过会抛 ConfigValidationError
        ok = write_yaml(_SOURCES_PATH, text)
        send_json(self, {"ok": ok, "count": len(sources)})

    def _get_settings(self):
        cfg = read_json(_SETTINGS_PATH)
        send_json(self, {"ok": True, "settings": cfg})

    def _get_credentials(self):
        send_json(self, _credential_status())

    def _put_credentials(self):
        data = json.loads(read_body(self))
        result = _write_credentials(
            data.get("values") or {}, data.get("clear") or [],
            data.get("ai_model_keys") or {},
            data.get("clear_ai_model_keys") or [])
        send_json(self, result)

    def _post_import_env_credentials(self):
        send_json(self, _import_env_credentials())

    def _put_settings(self):
        data = json.loads(read_body(self))
        incoming = data.get("settings", {})
        if not isinstance(incoming, dict):
            raise ConfigValidationError("settings 必须是对象")
        # 与现有配置深合并后再校验：后台页面只编辑少数字段，
        # 直接整份覆盖会抹掉滚动窗口/图片/抓取限速等其他段落。
        existing = read_json(_SETTINGS_PATH)
        merged = _deep_merge(existing if isinstance(existing, dict) else {}, incoming)
        settings = sanitize_settings(merged)
        ok = write_json(_SETTINGS_PATH, settings)
        send_json(self, {"ok": ok, "settings": settings})

    def _get_category_order(self):
        data = read_json(_CATEGORIES_PATH)
        rows = data.get("categories") if isinstance(data, dict) else data
        order = [r.get("name") for r in (rows or [])
                 if isinstance(r, dict) and r.get("report_visible", True)]
        send_json(self, {"ok": True, "order": order})

    def _put_category_order(self):
        data = json.loads(read_body(self))
        order = data.get("order", [])
        if not isinstance(order, list) or not order or not all(
                isinstance(x, str) and x.strip() for x in order):
            raise ConfigValidationError("order 必须是非空字符串数组")
        cfg = read_json(_CATEGORIES_PATH)
        rows = cfg.get("categories") if isinstance(cfg, dict) else cfg
        if not isinstance(rows, list) or not rows:
            raise ConfigValidationError("categories.json 结构异常，拒绝写入")
        by_name = {r.get("name"): r for r in rows if isinstance(r, dict)}
        unknown = [x for x in order if x not in by_name]
        if unknown:
            raise ConfigValidationError(f"未知分类: {unknown}")
        ordered = [by_name[x] for x in order]
        ordered += [r for r in rows if isinstance(r, dict) and r.get("name") not in order]
        payload = {"version": cfg.get("version", 1), "categories": ordered} if isinstance(cfg, dict) else {"version": 1, "categories": ordered}
        ok = write_json(_CATEGORIES_PATH, payload)
        send_json(self, {"ok": ok})

    def _get_source_status(self):
        """信源观测：今日抓取状态 + 跨轮健康 + 滚动窗口产出。

        fetch_status.json 只记录“本轮实际抓过的源”，周更源未到期时不在其中，
        只看它会把周更源全显示成“未抓取”。这里合并 source_health 的
        last_success / last_error，并按滚动库统计窗口内产出，用来区分
        “抓取失败”与“抓到了但没内容”两种完全不同的情况。
        """
        status = read_json(_DATA_DIR / "fetch_status.json") or {}
        health = read_json(_DATA_DIR / "source_health.json") or {}
        health.pop("__meta__", None)

        window_days = 14
        try:
            rolling_cfg = (read_json(_SETTINGS_PATH).get("report") or {}).get("rolling") or {}
            window_days = int(rolling_cfg.get("window_days", 14) or 14)
        except Exception:
            pass

        counts = {}
        rolling = read_json(_STATE_DIR / "rolling_items.json") or {}
        items = rolling.get("items") if isinstance(rolling, dict) else []
        if isinstance(items, list):
            cutoff = (datetime.now() - timedelta(days=window_days)).isoformat()
            for it in items:
                if not isinstance(it, dict):
                    continue
                first_seen = str(it.get("first_seen") or "")
                if first_seen and first_seen < cutoff:
                    continue
                name = it.get("source_name")
                if name:
                    counts[name] = counts.get(name, 0) + 1

        send_json(self, {"ok": True, "status": status, "health": health,
                         "yield": counts, "window_days": window_days})

    def _get_translation_status(self):
        """最近一次翻译运行的实际渠道与统计（只读）。

        配置里的 translate.provider 是“下次运行值”，data/translation_status.json
        是“上次实际运行值”。后台两者都展示，避免把配置值当成已生效结果。
        """
        status_path = _DATA_DIR / "translation_status.json"
        status = read_json(status_path)
        mtime = ""
        try:
            mtime = datetime.fromtimestamp(
                status_path.stat().st_mtime).isoformat(timespec="seconds")
        except OSError:
            pass
        send_json(self, {"ok": bool(status), "status": status or None,
                         "mtime": mtime})

    def _get_ai_status(self):
        """AI 运行状态：配置、今日用量、上次各任务统计、最近错误。"""
        from pipeline.ai.status import public_status
        send_json(self, {"ok": True, **public_status()})

    def _get_ai_run_report(self):
        """AI 运行账本（只读）：最近一次、近 N 次流水与进行中快照。"""
        from pipeline.ai.ledger import read_report
        send_json(self, {"ok": True, **read_report(7)})

    def _get_ai_prompts(self):
        """六项任务的当前提示词、版本与上一版。"""
        from pipeline.ai.prompts import prompt_admin_payload
        send_json(self, {"ok": True, **prompt_admin_payload()})

    def _get_insights(self):
        """标注 / AI 反馈 / AI 运行账本的只读洞察（无写接口）。"""
        from pipeline.insights import build_insights
        send_json(self, build_insights())

    def _put_ai_prompts(self):
        from pipeline.ai.prompts import save_prompt
        data = json.loads(read_body(self))
        task = str(data.get("task") or "").strip()
        try:
            row = save_prompt(task, data.get("prompt"))
        except ValueError as exc:
            raise ConfigValidationError(str(exc)) from exc
        send_json(self, {"ok": True, "task": row,
                         "version": row["version"],
                         "changed": True})

    def _post_ai_prompt_rollback(self):
        from pipeline.ai.prompts import rollback_prompt
        data = json.loads(read_body(self))
        task = str(data.get("task") or "").strip()
        try:
            row = rollback_prompt(task)
        except ValueError as exc:
            raise ConfigValidationError(str(exc)) from exc
        send_json(self, {"ok": True, "task": row,
                         "version": row["version"],
                         "rolled_back": True})

    def _get_ai_feedback(self):
        items = _ai_feedback_latest()
        send_json(self, {"ok": True, "items": items, "count": len(items)})

    def _post_ai_feedback(self):
        data = json.loads(read_body(self))
        item_id = str(data.get("item_id") or "").strip()
        action = str(data.get("action") or "").strip()
        allowed = {"accept", "ignore", "needs_fix"}
        if not item_id or action not in allowed:
            raise ConfigValidationError("item_id/action 非法")
        row = {"ts": datetime.now().isoformat(timespec="seconds"),
               "item_id": item_id, "action": action,
               "note": str(data.get("note") or "")[:500]}
        edition = str(data.get("edition") or "").strip()
        if edition:
            row["edition"] = edition[:40]
        ai_verdict = str(data.get("ai_verdict") or "").strip()
        if ai_verdict in ("include", "exclude", "uncertain"):
            row["ai_verdict"] = ai_verdict
        source = str(data.get("source") or "").strip()
        if source:
            row["source"] = source[:40]
        path = _STATE_DIR / "ai_feedback.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        send_json(self, {"ok": True})

    def _post_ai_test(self):
        from pipeline.ai.client import test_connection
        data = self._read_json_body(self)
        model = str(data.get("model") or "").strip()
        ok, message = test_connection(model=model or None)
        send_json(self, {"ok": ok, "message": message})

    def _pipeline_status(self):
        global _pipeline_proc
        running = _pipeline_proc is not None and _pipeline_proc.poll() is None
        log_text = ""
        try:
            if _PIPELINE_LOG_PATH.exists():
                log_text = _PIPELINE_LOG_PATH.read_text(encoding="utf-8", errors="replace")
        except Exception:
            pass
        # 只回传尾部，避免长时间运行后日志无限增长
        lines = log_text.strip().split("\n")[-500:]
        send_json(self, {
            "ok": True,
            "running": running,
            "log": lines,
        })

    def _run_pipeline(self):
        global _pipeline_proc
        if _pipeline_proc is not None and _pipeline_proc.poll() is None:
            send_json(self, {"ok": False, "error": "管道正在运行中"}, 409)
            return

        # 清空并初始化日志文件
        _DATA_DIR.mkdir(parents=True, exist_ok=True)
        try:
            _atomic_text(_PIPELINE_LOG_PATH,
                         f"[{datetime.now().isoformat()}] 管道启动...\n")
        except Exception as e:
            send_json(self, {"ok": False, "error": f"日志初始化失败: {e}"}, 500)
            return

        proc = subprocess.Popen(
            [sys.executable, "-u", "app.py", "--run"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, cwd=str(_PROJECT_DIR),
        )
        _pipeline_proc = proc

        def drain():
            """将子进程 stdout 实时写入日志文件"""
            try:
                with open(_PIPELINE_LOG_PATH, "a", encoding="utf-8") as log_f:
                    for line in iter(proc.stdout.readline, ""):
                        log_f.write(line)
                        log_f.flush()
                    proc.wait()
                    log_f.write(f"[{datetime.now().isoformat()}] 退出码: {proc.returncode}\n")
            except Exception as e:
                try:
                    with open(_PIPELINE_LOG_PATH, "a", encoding="utf-8") as log_f:
                        log_f.write(f"[{datetime.now().isoformat()}] 管道错误: {e}\n")
                except OSError:
                    pass
            finally:
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        import threading
        t = threading.Thread(target=drain, daemon=True)
        t.start()

        send_json(self, {"ok": True, "message": "管道已启动"})

    # ── 收藏 API ──

    def _require_same_origin_write(self) -> bool:
        """收藏的写接口要求同源 + 自定义头，阻断跨站伪造请求"""
        if self.headers.get("X-Requested-With") != "XMLHttpRequest":
            send_json(self, {"ok": False, "error": "缺少同源请求标识"}, 403)
            return False
        origin = self.headers.get("Origin")
        if origin:
            try:
                origin_host = urllib.parse.urlsplit(origin).netloc
            except ValueError:
                origin_host = ""
            if origin_host != self.headers.get("Host", ""):
                send_json(self, {"ok": False, "error": "拒绝跨站请求"}, 403)
                return False
        return True

    @staticmethod
    def _read_json_body(handler) -> dict:
        raw = read_body(handler)
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except ValueError as e:
            raise ConfigValidationError(f"JSON 格式错误: {e}") from e
        if not isinstance(data, dict):
            raise ConfigValidationError("请求体必须是 JSON 对象")
        return data

    def _get_favorites(self):
        items, tags = _FAVORITES.list_meta()
        send_json(self, {"ok": True, "total": len(items), "items": items, "tags": tags})

    def _get_favorite(self, favorite_id: str):
        record = _FAVORITES.get(favorite_id)
        if record is None:
            send_json(self, {"ok": False, "error": "收藏不存在"}, 404)
            return
        send_json(self, {"ok": True, "item": record})

    def _post_favorite(self):
        if not self._require_same_origin_write():
            return
        payload = self._read_json_body(self)
        item = payload.get("item")
        if not isinstance(item, dict):
            raise ConfigValidationError("缺少 item 字段")
        try:
            record, created = _FAVORITES.save(item)
        except ValueError as e:
            raise ConfigValidationError(str(e)) from e
        send_json(self, {"ok": True, "created": created,
                         "item": _FAVORITES.meta(record)}, 201 if created else 200)

    def _put_favorite(self, favorite_id: str):
        if not self._require_same_origin_write():
            return
        payload = self._read_json_body(self)
        tags = payload.get("tags") if "tags" in payload else None
        note = payload.get("note") if "note" in payload else None
        if tags is not None and not isinstance(tags, list):
            raise ConfigValidationError("tags 必须是数组")
        if note is not None and not isinstance(note, str):
            raise ConfigValidationError("note 必须是字符串")
        try:
            record = _FAVORITES.update(favorite_id, tags=tags, note=note)
        except KeyError:
            send_json(self, {"ok": False, "error": "收藏不存在"}, 404)
            return
        send_json(self, {"ok": True, "item": _FAVORITES.meta(record)})

    def _delete_favorite(self, favorite_id: str):
        if not self._require_same_origin_write():
            return
        if not _FAVORITES.delete(favorite_id):
            send_json(self, {"ok": False, "error": "收藏不存在"}, 404)
            return
        send_json(self, {"ok": True, "removed": True})

    # ── 选文标注 API ──

    @staticmethod
    def _annotator_name() -> str:
        """标注人：有认证时用登录名，本地未启用认证时记为 local。"""
        return _CONFIG_USER if (_AUTH_ENABLED and _CONFIG_USER) else "local"

    def _get_annotations(self):
        items = _ANNOTATIONS.latest()
        send_json(self, {
            "ok": True,
            "annotator": self._annotator_name(),
            "reasons": _ANNOTATIONS.reasons(),
            "legacy_labels": _ANNOTATIONS.legacy_labels(),
            "today": _ANNOTATIONS.today_counts(),
            "total": len(items),
            "items": items,
        })

    def _post_annotation(self):
        if not self._require_same_origin_write():
            return
        payload = self._read_json_body(self)
        try:
            record = _ANNOTATIONS.append(payload, annotator=self._annotator_name())
        except ValueError as e:
            raise ConfigValidationError(str(e)) from e
        send_json(self, {"ok": True, "record": record,
                         "today": _ANNOTATIONS.today_counts()})

    def _export_annotations(self, parsed):
        query = urllib.parse.parse_qs(parsed.query)
        month = (query.get("month") or [""])[0].strip()
        try:
            body = _ANNOTATIONS.export_jsonl(month or None).encode("utf-8")
        except ValueError as e:
            raise ConfigValidationError(str(e)) from e
        stamp = month or datetime.now().strftime("%Y-%m")
        filename = f"annotations_{stamp}.jsonl"
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _get_favorite_asset(self, path: str):
        raw = path[len("/api/favorites/assets/"):]
        parts = raw.split("/")
        if len(parts) != 2:
            self.send_error(404, "Not Found")
            return
        favorite_id, filename = urllib.parse.unquote(parts[0]), urllib.parse.unquote(parts[1])
        try:
            asset = _FAVORITES.asset_path(favorite_id, filename)
        except ValueError:
            self.send_error(404, "Not Found")
            return
        if not asset.is_file():
            self.send_error(404, "Not Found")
            return
        try:
            data = asset.read_bytes()
        except OSError:
            self.send_error(404, "Not Found")
            return
        self.send_response(200)
        self.send_header("Content-Type", _FAVORITES.asset_content_type(filename))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=31536000")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(data)
        except OSError:
            pass

    def _export_favorites(self, parsed):
        query = urllib.parse.parse_qs(parsed.query)
        fmt = (query.get("format") or ["md"])[0].lower()
        stamp = datetime.now().strftime("%Y%m%d")
        if fmt == "json":
            body = _FAVORITES.export_json().encode("utf-8")
            ctype = "application/json; charset=utf-8"
            filename = f"favorites_{stamp}.json"
        elif fmt in ("md", "markdown"):
            body = _FAVORITES.export_markdown().encode("utf-8")
            ctype = "text/markdown; charset=utf-8"
            filename = f"favorites_{stamp}.md"
        else:
            send_json(self, {"ok": False, "error": "不支持的导出格式"}, 400)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


class ConfigHTTPServer(http.server.ThreadingHTTPServer):
    # 客户端异常断开时不让处理线程堆积（原代码把 socket accept 超时误当作防线程残留）
    daemon_threads = True
    allow_reuse_address = True


def configure_auth():
    """从环境变量/项目 .env 读取 Basic Auth；两个服务入口共用。"""
    global _CONFIG_USER, _CONFIG_PASS, _AUTH_ENABLED
    try:
        from dotenv import load_dotenv
        load_dotenv(_PROJECT_DIR / ".env", override=False)
    except ImportError:
        pass
    _CONFIG_USER = os.environ.get("CONFIG_USERNAME", "")
    _CONFIG_PASS = os.environ.get("CONFIG_PASSWORD", "")
    _AUTH_ENABLED = bool(_CONFIG_USER and _CONFIG_PASS)


def main():
    import argparse
    parser = argparse.ArgumentParser(description="安全管理后台配置服务器")
    parser.add_argument("--project-dir", default=None,
                        help="项目根目录路径（默认自动检测）")
    parser.add_argument("--host", default="0.0.0.0",
                        help="监听地址（默认 0.0.0.0；置于反向代理后建议 127.0.0.1）")
    parser.add_argument("port", nargs="?", default=8090, type=int,
                        help="监听端口（默认 8090）")
    args = parser.parse_args()

    _init_paths(args.project_dir)
    port = args.port

    # 显式从项目目录加载 .env（进程启动时的 cwd 可能不是项目根）
    configure_auth()

    if _AUTH_ENABLED:
        print(f"[CONFIG] 认证已启用（用户: {_CONFIG_USER}）")
    else:
        print("[CONFIG] 警告: 认证未启用，请设置 CONFIG_USERNAME/CONFIG_PASSWORD 环境变量")
        print("[CONFIG] 当前配置: 任何可访问此端口的人均可完全控制配置")
        print("[CONFIG] 静态文件已限制为白名单（管理页面 + 日报产物），密钥与源码不可直接下载")

    if _PROJECT_DIR != SERVER_DIR.parent:
        print(f"[CONFIG] 注意: 项目目录被指定为 {_PROJECT_DIR}")

    server = ConfigHTTPServer((args.host, port), ConfigHandler)
    print(f"[CONFIG] 监听地址: {args.host}:{port}")
    print(f"[CONFIG] 管理后台: http://localhost:{port}/config.html")
    print(f"[CONFIG] 项目目录: {_PROJECT_DIR}")
    print(f"[CONFIG] API:       http://localhost:{port}/api/config/sources")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[CONFIG] 已停止")
        server.server_close()


if __name__ == "__main__":
    main()
