"""LLM 语音识别同音错别字实时纠偏模块（从 ui/server.py 拆分）。"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

import httpx
from fastapi import APIRouter, Request

logger = logging.getLogger("cyber_companion_ui")

_asr_correct_client: httpx.AsyncClient | None = None

_ASR_CORRECT_SYSTEM_PROMPT = (
    "你是中文口语语音识别（ASR）同音别字纠错器。"
    "任务：仅修正用户口语转写中明显的同音错别字、方言谐音字（例如北方/天津口语“怕嘛的”误作“怕骂的”、“椅背”误作“蚁背”）以及明显缺失的标点。"
    "严格遵守："
    "1. 严禁回答用户的话，严禁续写、评论或解释；"
    "2. 严禁改写原意或把口语润色成书面语，保留原有口语语气词；"
    "3. 如果没有明显错别字，原样输出；"
    "4. 只输出纠错后的纯文本，不要任何引号、前缀或说明。"
)


def _get_asr_correct_client() -> httpx.AsyncClient:
    global _asr_correct_client
    if _asr_correct_client is None or _asr_correct_client.is_closed:
        _asr_correct_client = httpx.AsyncClient(timeout=2.5)
    return _asr_correct_client


def create_asr_correct_router(
    *,
    get_active_provider: Callable[[], dict[str, Any] | None],
    get_hotwords: Callable[[], list[str]] | None = None,
) -> APIRouter:
    router = APIRouter()

    @router.post("/api/asr-correct")
    async def asr_correct(request: Request) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            payload = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {"text": "", "changed": False, "ms": 0.0}
        original = str(payload.get("text") or "").strip()
        if len(original) <= 2:
            return {"text": original, "changed": False, "ms": 0.0}

        provider = get_active_provider()
        if provider is None or not provider.get("api_key") or not provider.get("base_url"):
            return {"text": original, "changed": False, "ms": 0.0}

        sys_prompt = _ASR_CORRECT_SYSTEM_PROMPT
        if get_hotwords is not None:
            try:
                words = [w.strip() for w in (get_hotwords() or []) if w and w.strip()]
                if words:
                    sys_prompt += (
                        "已知专有名词（人名/昵称，遇到同音或近音错字时优先纠正为以下写法）："
                        + "、".join(words[:12])
                        + "。"
                    )
            except Exception:  # noqa: BLE001
                pass

        base_url = str(provider["base_url"]).rstrip("/")
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {provider['api_key']}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": provider.get("model") or "",
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": original},
            ],
            "temperature": 0.0,
            "max_tokens": max(80, len(original) * 2 + 24),
            "thinking": {"type": "disabled"},
            "stream": False,
        }
        try:
            client = _get_asr_correct_client()
            resp = await client.post(url, headers=headers, json=body)
            if resp.status_code == 400 and "thinking" in body:
                body.pop("thinking", None)
                resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            data = resp.json()
            corrected = str(data["choices"][0]["message"]["content"] or "").strip()
            # 去除模型偶尔多加的成对外引号
            if (
                len(corrected) >= 2
                and corrected[0] in ('"', "“", "'")
                and corrected[-1] in ('"', "”", "'")
                and original[0] not in ('"', "“", "'")
            ):
                corrected = corrected[1:-1].strip()
            # 防跑偏：空串、换行或字数偏差过大时回退原文
            if (
                not corrected
                or "\n" in corrected
                or abs(len(corrected) - len(original)) > max(4, int(len(original) * 0.35))
            ):
                corrected = original
        except Exception as exc:  # noqa: BLE001
            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.debug("ASR 纠错跳过 (%.0fms): %s", elapsed_ms, exc)
            return {"text": original, "changed": False, "ms": round(elapsed_ms, 1)}

        elapsed_ms = (time.perf_counter() - t0) * 1000
        changed = corrected != original
        if changed:
            logger.info("ASR 纠错 (%.0fms): %s -> %s", elapsed_ms, original, corrected)
        else:
            logger.info("ASR 纠错无改动 (%.0fms): %s", elapsed_ms, original)
        return {"text": corrected, "changed": changed, "ms": round(elapsed_ms, 1)}

    return router
