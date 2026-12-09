"""系统配置加载模块，支持环境变量与测试隔离目录注入。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ProviderType = Literal["deterministic", "ollama", "openai_compat"]

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = PACKAGE_DIR / "data"
DEFAULT_BASE_DATE = "2026-12-07"


@dataclass
class Settings:
    """PMC 智能体运行期配置。"""

    data_dir: Path = DEFAULT_DATA_DIR
    base_date: str = DEFAULT_BASE_DATE
    port: int = 8088
    llm_provider: ProviderType = "deterministic"
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:7b"
    openai_base_url: str = ""
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    llm_timeout_sec: float = 6.0

    # 公网多访客隔离、安全锁与四层防刷爆配额配置
    public_mode: bool = False
    sandbox_isolation: bool = False
    sandbox_ttl_sec: int = 7200
    sandbox_max_active: int = 50
    admin_token: str = ""
    trust_proxy_headers: bool = False

    quota_global_daily_calls: int = 80
    quota_global_daily_tokens: int = 0
    quota_ip_daily_calls: int = 10
    quota_ip_per_minute: int = 3
    quota_global_concurrency: int = 5
    llm_max_steps: int = 4
    llm_max_output_tokens: int = 700
    llm_max_input_chars: int = 500
    llm_max_history_msgs: int = 8
    llm_reasoning_effort: str = "none"
    llm_fast_stream: bool = True


def _parse_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_int(raw: str | None, default: int, minimum: int = 1) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def load_settings(data_dir: Path | None = None) -> Settings:
    """从环境变量加载运行配置，允许测试传入隔离的 data_dir。"""
    raw_dir = os.environ.get("PMC_DATA_DIR")
    resolved_dir = Path(data_dir) if data_dir is not None else (
        Path(raw_dir) if raw_dir else DEFAULT_DATA_DIR
    )
    provider = os.environ.get("LLM_PROVIDER", "deterministic").strip().lower()
    if provider not in ("deterministic", "ollama", "openai_compat"):
        provider = "deterministic"

    port = _parse_int(os.environ.get("PMC_PORT"), 8088, minimum=1)

    timeout_raw = os.environ.get("LLM_TIMEOUT_SEC", "6.0").strip()
    try:
        timeout_sec = max(0.5, float(timeout_raw))
    except ValueError:
        timeout_sec = 6.0

    public_mode = _parse_bool(os.environ.get("PMC_PUBLIC_MODE"), False)
    sandbox_raw = os.environ.get("PMC_SANDBOX_ISOLATION")
    sandbox_isolation = _parse_bool(sandbox_raw, public_mode)

    return Settings(
        data_dir=resolved_dir,
        base_date=os.environ.get("PMC_BASE_DATE", DEFAULT_BASE_DATE).strip() or DEFAULT_BASE_DATE,
        port=port,
        llm_provider=provider,  # type: ignore[arg-type]
        ollama_url=os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").strip().rstrip("/"),
        ollama_model=os.environ.get("OLLAMA_MODEL", "qwen2.5:7b").strip() or "qwen2.5:7b",
        openai_base_url=os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/"),
        openai_api_key=os.environ.get("OPENAI_API_KEY", "").strip(),
        openai_model=os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
        llm_timeout_sec=timeout_sec,
        public_mode=public_mode,
        sandbox_isolation=sandbox_isolation,
        sandbox_ttl_sec=_parse_int(os.environ.get("PMC_SANDBOX_TTL_SEC"), 7200, minimum=30),
        sandbox_max_active=_parse_int(os.environ.get("PMC_SANDBOX_MAX_ACTIVE"), 50, minimum=1),
        admin_token=os.environ.get("PMC_ADMIN_TOKEN", "").strip(),
        trust_proxy_headers=_parse_bool(os.environ.get("PMC_TRUST_PROXY_HEADERS"), False),
        quota_global_daily_calls=_parse_int(os.environ.get("PMC_QUOTA_GLOBAL_DAILY_CALLS"), 80, minimum=0),
        quota_global_daily_tokens=_parse_int(os.environ.get("PMC_QUOTA_GLOBAL_DAILY_TOKENS"), 0, minimum=0),
        quota_ip_daily_calls=_parse_int(os.environ.get("PMC_QUOTA_IP_DAILY_CALLS"), 10, minimum=0),
        quota_ip_per_minute=_parse_int(os.environ.get("PMC_QUOTA_IP_PER_MINUTE"), 3, minimum=1),
        quota_global_concurrency=_parse_int(os.environ.get("PMC_QUOTA_GLOBAL_CONCURRENCY"), 5, minimum=1),
        llm_max_steps=_parse_int(os.environ.get("PMC_LLM_MAX_STEPS"), 4, minimum=1),
        llm_max_output_tokens=_parse_int(os.environ.get("PMC_LLM_MAX_OUTPUT_TOKENS"), 700, minimum=64),
        llm_max_input_chars=_parse_int(os.environ.get("PMC_LLM_MAX_INPUT_CHARS"), 500, minimum=50),
        llm_max_history_msgs=_parse_int(os.environ.get("PMC_LLM_MAX_HISTORY_MSGS"), 8, minimum=0),
        llm_reasoning_effort=os.environ.get("PMC_LLM_REASONING_EFFORT", "none").strip() or "none",
        llm_fast_stream=_parse_bool(os.environ.get("PMC_LLM_FAST_STREAM"), True),
    )
