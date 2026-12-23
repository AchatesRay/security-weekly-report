"""OpenAI 兼容客户端（支持 deepseek / openai 协议）。

AI 任务调用统一走这里：预算预检 → 缓存 → HTTP → JSON 解析 → 记账 → 审计。
调用失败抛 ``AIError``，由任务层统一捕获并回退，绝不让管道中止。
"""

from __future__ import annotations

import json
import time

import httpx

from . import audit, budget
from .cache import AICache, cache_key
from .config import effective_mode, resolve_model_runtime
from .prompts import build_user_prompt, get_prompt_version, get_system_prompt
from .schemas import parse_json_object


class AIError(RuntimeError):
    pass


def _headers(api_key: str) -> dict:
    return {"Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json"}


def _endpoint(base_url: str) -> str:
    return str(base_url or "").rstrip("/") + "/chat/completions"


def _build_chat_body(model: str, messages: list[dict], *,
                     max_tokens: int, temperature: float,
                     provider: str | None) -> dict:
    body = {
        "model": model,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "max_tokens": int(max_tokens),
        "temperature": float(temperature),
        "stream": False,
    }
    if str(provider or "") == "deepseek":
        body["thinking"] = {"type": "disabled"}
    return body


def _post_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    with httpx.Client(timeout=timeout) as client:
        response = client.post(url, json=payload, headers=headers)
    if response.status_code >= 400:
        detail = response.text[:300].replace("\n", " ")
        raise AIError(f"HTTP {response.status_code}: {detail}")
    try:
        return response.json()
    except ValueError as exc:
        raise AIError("响应不是合法 JSON") from exc


def test_connection(config: dict | None = None,
                    model: str | None = None) -> tuple[bool, str]:
    from .config import load_ai_config

    cfg = config or load_ai_config()
    spec = resolve_model_runtime(cfg, model=model) if model else resolve_model_runtime(cfg)
    if not spec.get("api_key"):
        return False, "未配置 API Key（请在「AI 设置」页填写全局密钥，或为该模型单独配置）"
    payload = _build_chat_body(
        spec["model"],
        [{"role": "system", "content": "只输出 JSON。"},
         {"role": "user", "content": '返回 {"ok":true}'}],
        max_tokens=20, temperature=0, provider=spec.get("provider"))
    url = _endpoint(spec["base_url"])
    try:
        data = _post_json(url, payload, _headers(spec["api_key"]),
                          float(cfg.get("timeout", 60)))
        content = (data.get("choices") or [{}])[0].get(
            "message", {}).get("content", "")
        parse_json_object(content)
        return True, f"连接成功（{spec['model']}）"
    except Exception as exc:  # noqa: BLE001 — 测试连接要把错误原样告诉后台
        return False, f"{type(exc).__name__}: {exc}"


def chat_json(task: str, payload: dict, *, max_tokens: int = 600,
              config: dict | None = None, cache: AICache | None = None,
              ledger: budget.BudgetLedger | None = None,
              item_ids: list[str] | None = None,
              raise_errors: bool = True,
              temperature: float | None = None) -> dict | None:
    """执行一次 JSON 任务。

    返回 None 表示任务关闭、预算不足或（raise_errors=False 时）调用失败。
    """
    from .config import load_ai_config

    cfg = config or load_ai_config()
    mode = effective_mode(cfg, task)
    if not cfg.get("enabled") or mode == "off":
        return None
    spec = resolve_model_runtime(cfg, task=task)
    model = spec["model"]
    if not spec.get("api_key"):
        if raise_errors:
            raise AIError("未配置 API Key")
        return None

    cache = cache or AICache()
    ledger = ledger or budget.BudgetLedger()
    system = get_system_prompt(task)
    user = build_user_prompt(task, payload)
    prompt_version = get_prompt_version(task)
    temp = float(cfg.get("temperature", 0.2)
                 if temperature is None else temperature)
    # 分任务模型路由：模型名参与缓存键，切换某个任务的模型只失效该任务缓存。
    # 若该模型配了独立协议/地址，把路由也纳入缓存键，避免同名模型指向
    # 不同端点时复用旧结果；使用全局配置时保持原缓存键不变。
    route_tag = []
    if spec.get("provider") != str(cfg.get("provider") or "deepseek"):
        route_tag.append(str(spec.get("provider") or ""))
    if spec["base_url"].rstrip("/") != str(cfg.get("base_url") or "").rstrip("/"):
        route_tag.append(spec["base_url"])
    cache_model = model + ("|" + "|".join(route_tag) if route_tag else "")
    key = cache_key(task, prompt_version, cache_model,
                    {"system": system, "user": user, "temperature": temp})

    cached = cache.get(key, int(cfg.get("cache_ttl_days", 30)))
    if cached is not None:
        audit.append({"event": "cache_hit", "task": task, "mode": mode,
                      "model": model, "item_ids": item_ids or []})
        return cached

    estimate = budget.worst_case_cost(len(system) + len(user), max_tokens)
    if not ledger.reserve(estimate, float(cfg.get("daily_budget_yuan", 3.0))):
        audit.append({"event": "budget_exhausted", "task": task,
                      "model": model, "estimate_yuan": estimate})
        return None

    body = _build_chat_body(
        model,
        [{"role": "system", "content": system},
         {"role": "user", "content": user}],
        max_tokens=max_tokens, temperature=temp,
        provider=spec.get("provider"))
    url = _endpoint(spec["base_url"])
    started = time.monotonic()
    last_error = None
    attempts = int(cfg.get("max_retries", 2)) + 1
    data = None
    for attempt in range(attempts):
        try:
            data = _post_json(url, body, _headers(spec["api_key"]),
                              float(cfg.get("timeout", 60)))
            break
        except Exception as exc:  # noqa: BLE001 — 网络错误统一按失败处理
            if isinstance(exc, AIError):
                last_error = exc
                text = str(exc)
                retryable = text.startswith("HTTP 429") or text.startswith("HTTP 5")
            else:
                last_error = AIError(f"{type(exc).__name__}: {exc}")
                retryable = True
            if attempt + 1 < attempts and retryable:
                time.sleep(min(4, 1.5 ** attempt))
                continue
            break

    elapsed = round(time.monotonic() - started, 3)
    if data is None:
        ledger.release(estimate)
        audit.append({"event": "error", "task": task, "mode": mode,
                      "model": model, "elapsed": elapsed,
                      "error": str(last_error or "未知错误"),
                      "item_ids": item_ids or []})
        if raise_errors:
            raise AIError(str(last_error or "调用失败"))
        return None

    choice = {}
    try:
        choice = (data.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content") or ""
        if str(choice.get("finish_reason") or "") == "length":
            raise ValueError("输出被 max_tokens 截断")
        parsed = parse_json_object(content)
    except Exception as exc:
        ledger.release(estimate)
        audit.append({"event": "error", "task": task, "mode": mode,
                      "model": model, "elapsed": elapsed,
                      "error": f"解析失败: {exc}",
                      "finish_reason": choice.get("finish_reason"),
                      "item_ids": item_ids or []})
        if raise_errors:
            raise AIError(f"JSON 解析失败: {exc}") from exc
        return None

    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    in_tokens = int(usage.get("prompt_tokens") or 0)
    out_tokens = int(usage.get("completion_tokens") or 0)
    hit = int(usage.get("prompt_cache_hit_tokens") or 0)
    cost = budget.cost_yuan(in_tokens, out_tokens, hit)
    ledger.settle(task, estimate, usage, cost)
    cache.set(key, parsed)
    audit.append({"event": "call", "task": task, "mode": mode,
                  "model": data.get("model") or model,
                  "requested_model": model,
                  "prompt_version": prompt_version,
                  "elapsed": elapsed, "input_tokens": in_tokens,
                  "output_tokens": out_tokens, "cache_hit_tokens": hit,
                  "cost_yuan": cost, "item_ids": item_ids or [],
                  "finish_reason": choice.get("finish_reason")})
    return parsed
