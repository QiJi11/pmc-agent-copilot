"""三模大模型路由层（deterministic / ollama / openai_compat），带超时熔断与无感降级。"""

from __future__ import annotations

import re
import threading
import time
import uuid
from typing import Any

import httpx

from pmc_agent_demo.config import Settings
from pmc_agent_demo.models import LlmMeta, LlmProvider

_HEALTH_CACHE_LOCK = threading.Lock()
_HEALTH_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
HEALTH_CACHE_TTL_SEC = 60.0


def invalidate_llm_health_cache() -> None:
    """清空大模型连通性探活缓存（热更新配置后立即生效）。"""
    with _HEALTH_CACHE_LOCK:
        _HEALTH_CACHE.clear()


def build_openai_extra_body(base_url: str, settings: Settings) -> dict[str, Any]:
    """按通道与配置构造 OpenAI 兼容扩展请求体（OpenCode Go / deepseek-v4 默认关闭思考链加速首字）。"""
    effort = (getattr(settings, "llm_reasoning_effort", "none") or "").strip().lower()
    if not effort or effort in ("default", "off", "false"):
        return {}
    lower_url = (base_url or "").lower()
    lower_model = (getattr(settings, "openai_model", "") or "").lower()
    if "opencode.ai" in lower_url or "deepseek-v4" in lower_model or effort != "none":
        return {"reasoning_effort": effort}
    return {}


def build_openai_extra_headers(base_url: str, session_id: str | None = None) -> dict[str, str]:
    """针对 OpenCode Go 网关自动注入必需的路由请求头。"""
    if "opencode.ai" not in (base_url or "").lower():
        return {}
    clean_sid = re.sub(r"[^A-Za-z0-9_-]", "", str(session_id or ""))[:20] or uuid.uuid4().hex[:12]
    return {
        "x-opencode-session": f"ses_pmc_{clean_sid}",
        "x-opencode-request": f"req_pmc_{uuid.uuid4().hex[:12]}",
    }


def extract_usage_cost(usage_obj: Any) -> tuple[int, float]:
    """从 OpenAI / OpenCode Go 响应 usage 对象提取总 Token 与预估成本。"""
    if usage_obj is None:
        return 0, 0.0
    if isinstance(usage_obj, dict):
        total = int(usage_obj.get("total_tokens") or 0)
        oc = usage_obj.get("opencode")
        raw_cost = oc.get("list_cost") if isinstance(oc, dict) else usage_obj.get("cost")
    else:
        total = int(getattr(usage_obj, "total_tokens", 0) or 0)
        oc = getattr(usage_obj, "opencode", None)
        raw_cost = oc.get("list_cost") if isinstance(oc, dict) else getattr(usage_obj, "cost", None)
    try:
        cost = float(raw_cost) if raw_cost is not None else round(total * 0.0000004, 8)
    except (TypeError, ValueError):
        cost = round(total * 0.0000004, 8)
    return max(0, total), max(0.0, cost)


def probe_llm_health(settings: Settings, force: bool = False) -> dict[str, Any]:
    """探测当前配置的 LLM 服务连通状态（带 60s 进程内缓存，不阻塞主业务）。"""
    provider = settings.llm_provider
    if provider == "deterministic":
        return {
            "provider": provider,
            "model": "deterministic-rule-engine",
            "reachable": True,
            "detail": "确定性本地规则与模板引擎就绪（零外部依赖，0ms 幻觉风险）",
        }

    cache_key = (
        provider,
        settings.ollama_url,
        settings.ollama_model,
        settings.openai_base_url,
        settings.openai_model,
        bool(settings.openai_api_key),
        round(float(settings.llm_timeout_sec), 2),
    )
    if not force:
        with _HEALTH_CACHE_LOCK:
            hit = _HEALTH_CACHE.get(cache_key)
            if hit is not None and (time.monotonic() - hit[0]) < HEALTH_CACHE_TTL_SEC:
                return dict(hit[1])

    def _store_cache(res: dict[str, Any]) -> dict[str, Any]:
        with _HEALTH_CACHE_LOCK:
            _HEALTH_CACHE[cache_key] = (time.monotonic(), dict(res))
        return res

    if provider == "ollama":
        url = f"{settings.ollama_url}/api/tags"
        try:
            with httpx.Client(timeout=min(2.0, settings.llm_timeout_sec)) as client:
                resp = client.get(url)
                resp.raise_for_status()
            return _store_cache({
                "provider": provider,
                "model": settings.ollama_model,
                "reachable": True,
                "detail": f"Ollama 服务连通正常（{settings.ollama_url}）",
            })
        except Exception as exc:
            return _store_cache({
                "provider": provider,
                "model": settings.ollama_model,
                "reachable": False,
                "detail": f"Ollama 不可达（{exc}），对话时将自动无感降级为 deterministic",
            })

    if not settings.openai_base_url:
        return _store_cache({
            "provider": provider,
            "model": settings.openai_model,
            "reachable": False,
            "detail": "未配置 OPENAI_BASE_URL，将自动降级为 deterministic",
        })

    url = f"{settings.openai_base_url}/models"
    headers = build_openai_extra_headers(settings.openai_base_url, "health")
    if settings.openai_api_key:
        headers["Authorization"] = f"Bearer {settings.openai_api_key}"
    try:
        with httpx.Client(timeout=min(2.5, settings.llm_timeout_sec)) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
        target_label = "OpenCode Go" if "opencode.ai" in settings.openai_base_url.lower() else settings.openai_base_url
        return _store_cache({
            "provider": provider,
            "model": settings.openai_model,
            "reachable": True,
            "detail": f"OpenAI 兼容接口连通正常（{target_label}）",
        })
    except Exception as exc:
        return _store_cache({
            "provider": provider,
            "model": settings.openai_model,
            "reachable": False,
            "detail": f"OpenAI 兼容接口不可达（{exc}），将自动降级为 deterministic",
        })


def polish_reply_with_llm(
    settings: Settings,
    facts_summary: str,
    user_message: str,
    quota_guard: Any | None = None,
    client_ip: str = "local",
    session_id: str | None = None,
) -> tuple[str, LlmMeta]:
    """
    可选使用 Ollama 或 OpenAI 兼容模型润色中文答复；
    受 QuotaGuard 请求次数门禁保护，超限或外部异常时自动降级返回 facts_summary。
    """
    configured = LlmProvider(settings.llm_provider)
    if configured == LlmProvider.deterministic:
        return facts_summary, LlmMeta(
            configured_provider=configured,
            actual_provider=LlmProvider.deterministic,
            model="deterministic-rule-engine",
            fallback_triggered=False,
            latency_ms=0.0,
        )

    lease = None
    if quota_guard is not None:
        lease = quota_guard.try_acquire(client_ip)
        if not lease.allowed:
            model_name = settings.ollama_model if configured == LlmProvider.ollama else settings.openai_model
            return facts_summary, LlmMeta(
                configured_provider=configured,
                actual_provider=LlmProvider.deterministic,
                model=model_name,
                fallback_triggered=True,
                fallback_reason=lease.reason,
                latency_ms=0.0,
            )

    safe_user_msg = (user_message or "")[: settings.llm_max_input_chars]
    system_prompt = (
        "你是这家全屋定制家具厂的资深 PMC 计划员，正在直接跟厂长或主管用自然车间大白话汇报。"
        "只能基于下面提供的真实核算事实作答，第一句先给结论再说 2-3 条关键数字，严禁编造或改动数字；"
        "不要用英文状态码、技术黑话、# 标题或 .0 尾巴小数，审批时自然说明单子已备好等您确认就行。"
    )
    user_prompt = f"用户问题：{safe_user_msg}\n\n【核查到的事实】\n{facts_summary}"
    t0 = time.perf_counter()

    try:
        if configured == LlmProvider.ollama:
            model_name = settings.ollama_model
            url = f"{settings.ollama_url}/api/chat"
            payload = {
                "model": model_name,
                "stream": False,
                "options": {"num_predict": settings.llm_max_output_tokens},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            with httpx.Client(timeout=settings.llm_timeout_sec) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                data = resp.json()
            content = str(data.get("message", {}).get("content", "")).strip()
            if not content:
                raise ValueError("Ollama 返回空内容")
            if quota_guard is not None and lease is not None:
                quota_guard.record_usage(lease, tokens=int(data.get("eval_count") or 0), est_cost_usd=0.0)
            elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
            return content, LlmMeta(
                configured_provider=configured,
                actual_provider=LlmProvider.ollama,
                model=model_name,
                fallback_triggered=False,
                latency_ms=elapsed,
            )

        # openai_compat
        model_name = settings.openai_model
        if not settings.openai_base_url:
            raise ValueError("未配置 OPENAI_BASE_URL")
        url = f"{settings.openai_base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        headers.update(build_openai_extra_headers(settings.openai_base_url, session_id))
        if settings.openai_api_key:
            headers["Authorization"] = f"Bearer {settings.openai_api_key}"
        payload = {
            "model": model_name,
            "temperature": 0.1,
            "max_tokens": settings.llm_max_output_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        extra_body = build_openai_extra_body(settings.openai_base_url, settings)
        if extra_body:
            payload.update(extra_body)
        with httpx.Client(timeout=settings.llm_timeout_sec) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        choices = data.get("choices") or []
        content = str(choices[0].get("message", {}).get("content", "")).strip() if choices else ""
        if not content:
            raise ValueError("OpenAI 兼容接口返回空内容")
        if quota_guard is not None and lease is not None:
            tokens_used, est_cost = extract_usage_cost(data.get("usage"))
            quota_guard.record_usage(lease, tokens=tokens_used, est_cost_usd=est_cost)
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        return content, LlmMeta(
            configured_provider=configured,
            actual_provider=LlmProvider.openai_compat,
            model=model_name,
            fallback_triggered=False,
            latency_ms=elapsed,
        )
    except Exception as exc:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
        model_name = settings.ollama_model if configured == LlmProvider.ollama else settings.openai_model
        return facts_summary, LlmMeta(
            configured_provider=configured,
            actual_provider=LlmProvider.deterministic,
            model=model_name,
            fallback_triggered=True,
            fallback_reason=f"{type(exc).__name__}: {exc}",
            latency_ms=elapsed,
        )
    finally:
        if quota_guard is not None and lease is not None:
            quota_guard.release(lease)
