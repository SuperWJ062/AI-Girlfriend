"""语言模型多提供方配置管理（从 ui/server.py 拆分）。"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit


def default_llm_provider_config() -> dict[str, Any]:
    return {"active": "", "providers": []}


def read_llm_provider_config(
    provider_file: Path,
    read_json_fn: Callable[[Path], dict[str, Any]],
) -> dict[str, Any]:
    if not provider_file.exists():
        return default_llm_provider_config()
    try:
        saved = read_json_fn(provider_file)
    except (OSError, json.JSONDecodeError):
        return default_llm_provider_config()
    if not isinstance(saved, dict):
        return default_llm_provider_config()

    # 兼容旧格式（单一 provider），自动升级成列表
    if "providers" not in saved and saved.get("base_url"):
        legacy = {
            "id": "legacy",
            "label": "已有配置",
            "base_url": str(saved.get("base_url", "")),
            "api_key": str(saved.get("api_key", "")),
            "model": str(saved.get("model", "")),
            "custom": True,
        }
        return {"active": "legacy", "providers": [legacy]}

    providers = [p for p in saved.get("providers", []) if isinstance(p, dict) and p.get("id")]
    active = str(saved.get("active", ""))
    if providers and not any(p["id"] == active for p in providers):
        active = providers[0]["id"]
    return {"active": active, "providers": providers}


def public_llm_provider_config(
    config: dict[str, Any],
    presets: Any,
) -> dict[str, Any]:
    """给前端看的版本：密钥只报告有无，不回传内容。"""
    return {
        "active": config["active"],
        "providers": [
            {
                "id": p["id"],
                "label": p.get("label", p["id"]),
                "baseUrl": p.get("base_url", ""),
                "model": p.get("model", ""),
                "custom": bool(p.get("custom")),
                "hasApiKey": bool(p.get("api_key")),
            }
            for p in config["providers"]
        ],
        "presets": presets,
    }


def active_llm_provider(config: dict[str, Any]) -> dict[str, Any] | None:
    for provider in config["providers"]:
        if provider["id"] == config["active"]:
            return provider
    return None


def normalize_llm_base_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Base URL 必须是文本。")
    base_url = value.strip().rstrip("/")
    if not base_url or len(base_url) > 2048:
        raise ValueError("Base URL 不能为空或超过 2048 个字符。")
    parsed = urlsplit(base_url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Base URL 必须是有效的 HTTP(S) API 地址。")
    return base_url


def apply_provider_action(
    config: dict[str, Any],
    payload: dict[str, Any],
) -> dict[str, Any]:
    """按前端发来的动作改提供方列表，返回新的配置。"""
    providers: list[dict[str, Any]] = config["providers"]
    action = str(payload.get("action", "upsert"))
    target = str(payload.get("id", "")).strip()

    def find(pid: str) -> dict[str, Any] | None:
        return next((p for p in providers if p["id"] == pid), None)

    if action == "activate":
        if not find(target):
            raise ValueError("要启用的提供方不存在。")
        config["active"] = target

    elif action == "remove":
        if not find(target):
            raise ValueError("要删除的提供方不存在。")
        providers[:] = [p for p in providers if p["id"] != target]
        if config["active"] == target:
            config["active"] = providers[0]["id"] if providers else ""

    elif action == "clear-key":
        provider = find(target)
        if not provider:
            raise ValueError("提供方不存在。")
        provider["api_key"] = ""

    elif action == "upsert":
        base_url = normalize_llm_base_url(payload.get("baseUrl"))
        model = str(payload.get("model", "")).strip()
        if not model or len(model) > 200 or any(c.isspace() for c in model):
            raise ValueError("模型名称不能为空或包含空格。")

        label = str(payload.get("label", "")).strip()
        pid = target or re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or uuid.uuid4().hex[:8]

        provider = find(pid)
        if provider is None:
            provider = {"id": pid, "api_key": ""}
            providers.append(provider)
        provider["label"] = label or provider.get("label") or pid
        provider["base_url"] = base_url
        provider["model"] = model
        provider["custom"] = bool(payload.get("custom", provider.get("custom", False)))

        api_key = payload.get("apiKey")
        if isinstance(api_key, str) and api_key.strip():
            if len(api_key) > 4096:
                raise ValueError("API Key 不能超过 4096 个字符。")
            provider["api_key"] = api_key.strip()
        if not provider["api_key"]:
            raise ValueError("请先填写 API Key。")

        if payload.get("activate", True):
            config["active"] = pid

    else:
        raise ValueError(f"未知操作：{action}")

    return config


def persist_llm_provider_config(
    provider_file: Path,
    config: dict[str, Any],
    write_json_fn: Callable[[Path, dict[str, Any]], None],
) -> None:
    provider_file.parent.mkdir(parents=True, exist_ok=True)
    write_json_fn(provider_file, config)
