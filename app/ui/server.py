"""Web UI gateway for Realtime speech and selectable avatar rendering."""

from __future__ import annotations

import asyncio
import array
import base64
import io
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import time
import uuid
import wave
from contextlib import suppress
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import httpx
import websockets
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError

from ui.affinity import Affinity
from ui import llm_providers as _llm_providers
from ui.asr_correct import create_asr_correct_router
from ui.backup import create_backup_router
from ui.characters import (
    create_characters_router,
    normalize_character_name,
    normalize_system_prompt as _normalize_system_prompt_impl,
    system_prompt_update_event,
)
from ui.voices import (
    ALLOWED_VOICE_SUFFIXES,
    MAX_VOICE_AUDIO_BYTES,
    MAX_VOICE_SECONDS,
    create_voices_router,
    normalize_voice_name,
)

ROOT = Path(__file__).resolve().parents[1]
MODELS_ROOT = ROOT.parent / "AI-Girlfriend-Models"
STATIC_ROOT = Path(__file__).resolve().parent / "static"
DATA_ROOT = ROOT / "heygem-data"
INPUT_ROOT = DATA_ROOT / "input"
TEMP_ROOT = DATA_ROOT / "temp"
RESULT_ROOT = DATA_ROOT / "result"
OUTPUT_ROOT = ROOT / "output"
OUTPUT_AUDIO_ROOT = OUTPUT_ROOT / "audio"
OUTPUT_VIDEO_ROOT = OUTPUT_ROOT / "video"
LIVEACT_RESULT_ROOT = OUTPUT_ROOT / "liveact"
STATE_FILE = DATA_ROOT / "state.json"
LLM_PROVIDER_FILE = DATA_ROOT / "llm-provider.json"
AFFINITY_FILE = DATA_ROOT / "affinity.json"
VOICES_ROOT = ROOT / "voices"
OMNIVOICE_URL = os.getenv("OMNIVOICE_URL", "http://127.0.0.1:8791")
affinity = Affinity(AFFINITY_FILE)
_affinity_pool: dict[str, Affinity] = {}
CHARACTERS_CONFIG_FILE = ROOT / "config" / "characters.json"


def current_affinity(char_id: str | None = None) -> Affinity:
    """按角色返回独立好感度实例：默认角色沿用顶层 affinity.json，其余角色独立分桶。"""
    cid = str(char_id or active_character_id() or CHARACTER).strip() or CHARACTER
    if cid == "xiaoman":
        return affinity
    safe_cid = re.sub(r"[^a-zA-Z0-9_-]+", "", cid) or "default"
    inst = _affinity_pool.get(safe_cid)
    if inst is None:
        inst = Affinity(DATA_ROOT / "characters" / safe_cid / "affinity.json")
        _affinity_pool[safe_cid] = inst
    return inst

REALTIME_URL = os.getenv("CYBER_REALTIME_URL", "ws://127.0.0.1:8766/v1/realtime")
_realtime_url = urlsplit(REALTIME_URL)
REALTIME_POOL_URL = os.getenv(
    "CYBER_REALTIME_POOL_URL",
    (
        f"{'https' if _realtime_url.scheme == 'wss' else 'http'}://"
        f"{_realtime_url.netloc}{_realtime_url.path.rsplit('/', 1)[0]}/pool"
    ),
)
HEYGEM_URL = os.getenv("CYBER_HEYGEM_URL", "http://127.0.0.1:8383")
LIVEACT_URL = os.getenv("CYBER_LIVEACT_URL", "http://127.0.0.1:8390")
LLM_HEALTH_URL = os.getenv("CYBER_LLM_HEALTH_URL", "http://127.0.0.1:8080/health")
LOCAL_LLM_API_BASE_URL = os.getenv(
    "CYBER_LLM_API_BASE_URL",
    "http://127.0.0.1:8080/v1",
)
LOCAL_LLM_SERVER = Path(
    os.getenv(
        "CYBER_LLM_SERVER",
        str(ROOT / "llama.cpp" / "llama-server.exe"),
    )
)
LOCAL_LLM_MODEL = Path(
    os.getenv(
        "CYBER_LLM_MODEL",
        str(
            MODELS_ROOT
            / "llm"
            / "qwen3.5-9b-GGUF"
            / "Qwen_Qwen3.5-9B-Q5_K_M.gguf"
        ),
    )
)
LOCAL_LLM_PORT = int(os.getenv("CYBER_LLM_PORT", "8080"))
STARTUP_LOCAL_LLM_PID = int(os.getenv("CYBER_LLM_PID", "0") or "0")
REALTIME_PORT = int(os.getenv("CYBER_REALTIME_PORT", "8766"))
HEYGEM_PORT = int(os.getenv("CYBER_HEYGEM_PORT", "8383"))
LIVEACT_PORT = int(os.getenv("CYBER_LIVEACT_PORT", "8390"))
LIVEACT_TIMEOUT_SECONDS = int(os.getenv("CYBER_LIVEACT_TIMEOUT_SECONDS", "3600"))
CHARACTER = os.getenv("CYBER_CHARACTER", "xiaoman")
HEYGEM_ENABLED = os.getenv("CYBER_HEYGEM_ENABLED", "1") == "1"
# 图片驱动（云端 LiveAct）已移除：我们只做视频驱动
LIVEACT_ENABLED = False
DEFAULT_AVATAR_SOURCE = Path(
    os.getenv(
        "CYBER_DEFAULT_AVATAR",
        str(INPUT_ROOT / "avatar-demo.mp4"),
    )
)
SAMPLE_RATE = 16000
MAX_AVATAR_BYTES = 2 * 1024 * 1024 * 1024
MAX_AVATAR_IMAGE_BYTES = 20 * 1024 * 1024
MAX_SYSTEM_PROMPT_CHARACTERS = 16000
HEYGEM_LONG_EDGE = 3840
# 只保留视频驱动
AVATAR_DRIVERS = {"video"}
ALLOWED_VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".webm"}
ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_EXTERNAL_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_EXTERNAL_LLM_MODEL = "deepseek-chat"
LLM_MODEL_PRESETS = [
    "gpt-4o-mini",
    "gpt-4.1-mini",
    "qwen-plus",
    "qwen-turbo",
    "deepseek-chat",
]


def public_engine_text(value: Any) -> str:
    return str(value).replace("HeyGem", "视频驱动")


for directory in (
    INPUT_ROOT,
    TEMP_ROOT,
    RESULT_ROOT,
    OUTPUT_AUDIO_ROOT,
    OUTPUT_VIDEO_ROOT,
    LIVEACT_RESULT_ROOT,
):
    directory.mkdir(parents=True, exist_ok=True)

logger = logging.getLogger("ui")

app = FastAPI(title="AI Girlfriend", docs_url=None, redoc_url=None)
heygem_lock = asyncio.Lock()
liveact_lock = asyncio.Lock()
llm_runtime_lock = asyncio.Lock()
rendered_jobs: dict[str, Path] = {}
live_jobs: dict[str, Path] = {}
local_llm_process: subprocess.Popen[bytes] | None = None
startup_local_llm_pid = STARTUP_LOCAL_LLM_PID
active_chat_client: Any | None = None
active_chat_client_id = ""
SHUTDOWN_ON_CLOSE = os.getenv("CYBER_SHUTDOWN_ON_CLOSE", "0") == "1"
SHUTDOWN_GRACE_SECONDS = float(os.getenv("CYBER_SHUTDOWN_GRACE_SECONDS", "5.0"))
MANAGED_PIDS_FILE = DATA_ROOT / "runtime" / "managed-pids.json"
_shutdown_timer_task: asyncio.Task[None] | None = None


@app.middleware("http")
async def prevent_stale_frontend_assets(request: Request, call_next):
    response = await call_next(request)
    if request.url.path in {"/", "/index.html"} or request.url.path.endswith((".js", ".css")):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


def read_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(state: dict[str, Any]) -> None:
    STATE_FILE.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def read_json_config(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json_config(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


# ── 语言模型：多提供方（我们改的）──────────────────────────────
# 原版只有"本地 Qwen / 一个三方 API"两选一。改成可以存多个提供方，各自带
# Base URL / Key / 模型，点一个就切过去——参考 DSH 那套模型设置的做法。
#
# 注意我们这套架构里所有请求最终都走本机的 DSH bridge（它负责记忆），
# 用户在这里选的 Base URL 是**上游厂商**的地址，会通过请求头转给 bridge，
# 由 bridge 转交给 DSH。所以这里不再有"本地 Qwen"那一档。
DSH_BRIDGE_URL = os.getenv("CYBER_DSH_BRIDGE_URL", "http://127.0.0.1:8790/v1")


def default_llm_provider_config() -> dict[str, Any]:
    return _llm_providers.default_llm_provider_config()


def read_llm_provider_config() -> dict[str, Any]:
    return _llm_providers.read_llm_provider_config(LLM_PROVIDER_FILE, read_json_config)


def public_llm_provider_config() -> dict[str, Any]:
    """给前端看的版本：密钥只报告有无，不回传内容。"""
    return _llm_providers.public_llm_provider_config(read_llm_provider_config(), LLM_MODEL_PRESETS)


def active_llm_provider() -> dict[str, Any] | None:
    return _llm_providers.active_llm_provider(read_llm_provider_config())


def normalize_llm_base_url(value: Any) -> str:
    return _llm_providers.normalize_llm_base_url(value)


def apply_provider_action(payload: dict[str, Any]) -> dict[str, Any]:
    """按前端发来的动作改提供方列表，返回新的配置。"""
    return _llm_providers.apply_provider_action(read_llm_provider_config(), payload)


def persist_llm_provider_config(config: dict[str, Any]) -> None:
    _llm_providers.persist_llm_provider_config(LLM_PROVIDER_FILE, config, write_json_config)


# 新会话开场时，下一次请求要不要带上"你们处到哪一步了"。
# 由 WebSocket 连上时置位（见 chat_socket），发出去一次就清掉。
_affinity_opening_pending = False

# 当前用户附带的“情境图”视觉上下文（由多模态 API 静默理解后缓存）。
# 不会主动触发回复，而是自然融入接下来用户说的每一句话里，直到用户点 × 移除或换图。
_active_scene: dict[str, Any] | None = None

# 角色自身外形与穿搭缓存：
# 1. 写入 app/config/avatar_appearance.txt（专门的提示词文件，随时可查看或手动微调）
# 2. 按文件名缓存在 state.json["avatar_appearance"]（同一角色视频只识别一次，换新视频自动重算并覆盖 txt）
APPEARANCE_CACHE_KEY = "avatar_appearance"
APPEARANCE_PROMPT_FILE = ROOT / "config" / "avatar_appearance.txt"
_appearance_tasks: dict[str, asyncio.Task[None]] = {}


_VISUAL_SECTION_HEADER = "【当前画面外貌与穿搭】"
_BODY_SECTION_HEADER = "【基础身体档案】"
_DEFAULT_BODY_SECTION = (
    "【基础身体档案】\n"
    "- 身高：165cm 左右\n"
    "- 体重与胖瘦：偏瘦纤细，约 47kg，骨架偏小，肩颈线条明显\n"
    "- 身材特点：匀称偏纤细，腰细腿长，气质清瘦柔和\n"
    "- 眼镜与配饰：平时戴细框圆形眼镜，戴小巧白色珍珠耳钉\n"
    "- 皮肤与细节：肤色白皙偏暖，长发柔顺"
)


def write_appearance_prompt_file(summary: str) -> None:
    """更新【当前画面外貌与穿搭】段落，同时保留用户自定义的【基础身体档案】。"""
    APPEARANCE_PROMPT_FILE.parent.mkdir(parents=True, exist_ok=True)
    body_section = _DEFAULT_BODY_SECTION
    if APPEARANCE_PROMPT_FILE.exists():
        try:
            existing = APPEARANCE_PROMPT_FILE.read_text(encoding="utf-8")
            idx = existing.find(_BODY_SECTION_HEADER)
            if idx != -1:
                body_section = existing[idx:].strip()
        except OSError:
            pass
    content = f"{_VISUAL_SECTION_HEADER}\n{summary.strip()}\n\n{body_section}\n"
    APPEARANCE_PROMPT_FILE.write_text(content, encoding="utf-8")


def cached_avatar_appearance(path: Path | None = None) -> str:
    target = path or current_avatar()
    if target is None:
        return ""
    # 优先读提示词文件（支持用户手动修改），前提是当前视频已有记录
    cache = read_state().get(APPEARANCE_CACHE_KEY)
    if isinstance(cache, dict):
        val = cache.get(target.name)
        if isinstance(val, str) and val.strip():
            if APPEARANCE_PROMPT_FILE.exists():
                try:
                    file_text = APPEARANCE_PROMPT_FILE.read_text(encoding="utf-8").strip()
                    if file_text:
                        return file_text
                except OSError:
                    pass
            return val.strip()
    return ""


def _extract_avatar_frame_data_url(path: Path) -> str:
    """从角色视频（或图片）抽取首帧并压缩为 JPEG Data URL。"""
    if path.suffix.lower() in ALLOWED_IMAGE_SUFFIXES:
        return _compress_scene_image(path.read_bytes())
    import cv2

    cap = cv2.VideoCapture(str(path))
    ok, frame = cap.read()
    cap.release()
    if not ok or frame is None:
        raise RuntimeError(f"无法读取角色视频首帧：{path.name}")
    ok_enc, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
    if not ok_enc:
        raise RuntimeError("首帧编码失败")
    return _compress_scene_image(buf.tobytes())


async def _refresh_avatar_appearance(path: Path) -> None:
    try:
        if cached_avatar_appearance(path):
            return
        provider = active_llm_provider()
        if provider is None or not provider.get("api_key"):
            return
        data_url = await asyncio.to_thread(_extract_avatar_frame_data_url, path)
        bridge_root = DSH_BRIDGE_URL.rstrip("/")
        if bridge_root.endswith("/v1"):
            bridge_root = bridge_root[:-3]
        vision_url = f"{bridge_root}/vision/scene"
        headers = {
            "Authorization": f"Bearer {provider.get('api_key', '')}",
            "Content-Type": "application/json",
            "X-Upstream-Base-Url": provider.get("base_url", ""),
        }
        # 启动初期 dsh-bridge 可能正在预热，允许短暂重试
        summary = ""
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=40.0) as client:
                    resp = await client.post(
                        vision_url,
                        headers=headers,
                        json={
                            "image_data_url": data_url,
                            "model": provider.get("model", ""),
                            "mode": "self",
                        },
                    )
                if resp.status_code < 400:
                    summary = str(resp.json().get("summary") or "").strip()
                    if summary:
                        break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(2.0 * (attempt + 1))

        if not summary:
            return
        state = read_state()
        cache = state.get(APPEARANCE_CACHE_KEY)
        if not isinstance(cache, dict):
            cache = {}
        cache[path.name] = summary
        state[APPEARANCE_CACHE_KEY] = cache
        write_state(state)
        write_appearance_prompt_file(summary)
        logger.info("角色外形与穿搭已识别并写入 %s（%d 字）", APPEARANCE_PROMPT_FILE.name, len(summary))
    except Exception:  # noqa: BLE001
        logger.debug("角色外形识别跳过：%s", path.name, exc_info=True)
    finally:
        _appearance_tasks.pop(path.name, None)


def schedule_avatar_appearance_refresh(path: Path | None = None) -> None:
    target = path or current_avatar()
    if target is None or not target.exists():
        return
    if cached_avatar_appearance(target):
        return
    existing = _appearance_tasks.get(target.name)
    if existing is not None and not existing.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _appearance_tasks[target.name] = loop.create_task(_refresh_avatar_appearance(target))


def mark_affinity_opening() -> None:
    global _affinity_opening_pending
    _affinity_opening_pending = True


def active_role_snapshot() -> tuple[str, str]:
    roles = list_characters_payload()
    active = next((item for item in roles["items"] if item["active"]), None)
    if not active or not active["prompt"]:
        raise HTTPException(409, "当前角色缺少人设，请先保存角色。")
    return active["id"], active["prompt"]


def prepare_llm_payload(payload: dict[str, Any], provider: dict[str, Any],
                        *, role: tuple[str, str] | None = None) -> dict[str, Any]:
    """背景独立传递，用户原话及管线附加指令保持原样。"""
    global _affinity_opening_pending
    prepared = dict(payload)
    # The speech service can restore its launch-time instructions on reconnect.
    # DSH maintains per-character history; only send the saved persona and user input.
    cid, prompt = role or active_role_snapshot()
    prepared["messages"] = [{"role": "system", "content": prompt}] + [
        m for m in (payload.get("messages") or []) if isinstance(m, dict) and m.get("role") == "user"
    ]
    prepared["model"] = provider.get("model", "")
    # 每轮都附带当前亲近阶段指令（走 envelope，不触发 DSH 重启），确保手动切换或自然升级立刻持续生效
    prepared["companion_context"] = current_affinity(cid).opening_context()
    _affinity_opening_pending = False
    if _active_scene and _active_scene.get("summary"):
        used = int(_active_scene.get("used_turns", 0))
        prefix = "用户刚发给你看的现场画面：" if used == 0 else "用户当前所处的现场画面（刚才发给你的照片）："
        prepared["visual_context"] = prefix + str(_active_scene["summary"])
        _active_scene["used_turns"] = used + 1
    if not cached_avatar_appearance():
        schedule_avatar_appearance_refresh()
    prepared.pop("chat_template_kwargs", None)
    prepared.pop("reasoning_effort", None)
    return prepared


def pipeline_warmup_response(payload: dict[str, Any]) -> dict[str, Any] | None:
    messages = payload.get("messages")
    is_pipeline_warmup = (
        payload.get("stream") is not True
        and messages
        == [
            {"role": "system", "content": "You are a helpful assistant"},
            {"role": "user", "content": "Hello"},
        ]
    )
    if not is_pipeline_warmup:
        return None
    return {
        "id": f"chatcmpl-warmup-{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "created": 0,
        "model": "warmup",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Hello!"},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
    }


def llm_completion_target(provider: dict[str, Any], *, char_id: str | None = None) -> tuple[str, dict[str, str]]:
    """请求一律发给本机的 DSH bridge——记忆在它那儿。

    用户选的上游厂商地址走请求头带过去，由 bridge 转交给 DSH；
    密钥照 OpenAI 的惯例放 Authorization。
    """
    endpoint = DSH_BRIDGE_URL.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"
    headers = {
        "Authorization": f"Bearer {provider.get('api_key', '')}",
        "Content-Type": "application/json",
        "X-Upstream-Base-Url": provider.get("base_url", ""),
        "X-Upstream-Label": provider.get("label", ""),
        # 以服务端保存的开关为准，bridge 用它选择本轮回复篇幅。
        "X-Companion-Output-Mode": "digital-human" if lipsync_enabled() else "voice-only",
        # 传递当前激活角色 ID，DSH Bridge 据此物理隔离每个角色的记忆库与会话
        "X-Character-Id": char_id or active_character_id(),
    }
    return endpoint, headers


def normalize_system_prompt(value: Any) -> str:
    return _normalize_system_prompt_impl(value, max_chars=MAX_SYSTEM_PROMPT_CHARACTERS)


async def _on_character_activated(char_id: str) -> dict[str, Any]:
    """切换角色时同步该角色绑定的音色、形象、待机视频与独立好感度。"""
    global _active_scene, _hotwords_cache
    _active_scene = None
    _hotwords_cache = ("", 0.0, [])
    state = read_state()
    profiles = state.get("character_profiles")
    prof = profiles.get(char_id) if isinstance(profiles, dict) else None
    bound_voice = str(prof.get("voice") or "").strip() if isinstance(prof, dict) else ""
    if bound_voice and (VOICES_ROOT / bound_voice).is_dir():
        try:
            await omnivoice_set_voice(bound_voice)
        except HTTPException:
            logger.debug("切换角色时语音服务未就绪，稍后生效：%s", bound_voice)
    if not cached_avatar_appearance():
        schedule_avatar_appearance_refresh()
    mark_affinity_opening()
    return {
        "avatar": avatar_payload(),
        "idleVideo": idle_video_payload(),
        "affinity": current_affinity(char_id).state(),
        "voice": bound_voice,
    }


_characters_router, _char_helpers = create_characters_router(
    get_characters_file=lambda: CHARACTERS_CONFIG_FILE,
    get_default_character=lambda: CHARACTER,
    get_max_prompt_chars=lambda: MAX_SYSTEM_PROMPT_CHARACTERS,
    read_json_fn=read_json_config,
    write_json_fn=write_json_config,
    read_state_fn=read_state,
    write_state_fn=write_state,
    on_character_activated=_on_character_activated,
)
active_character_id = _char_helpers["active_character_id"]
persist_active_character_id = _char_helpers["persist_active_character_id"]
list_characters_payload = _char_helpers["list_characters_payload"]
current_system_prompt = _char_helpers["current_system_prompt"]
persist_system_prompt = _char_helpers["persist_system_prompt"]
app.include_router(_characters_router)


def ensure_default_avatar() -> None:
    state = read_state()
    if current_avatar(state, "video") is not None:
        return
    if not DEFAULT_AVATAR_SOURCE.exists():
        return

    target = INPUT_ROOT / "avatar-demo.mp4"
    if not target.exists():
        shutil.copy2(DEFAULT_AVATAR_SOURCE, target)
    avatars = state.setdefault("avatars", {})
    avatars["video"] = {
        "filename": target.name,
        "original_name": DEFAULT_AVATAR_SOURCE.name,
    }
    state["avatar"] = target.name
    state["original_name"] = DEFAULT_AVATAR_SOURCE.name
    write_state(state)


def current_avatar_driver(state: dict[str, Any] | None = None) -> str:
    state = state or read_state()
    stored = str(state.get("avatar_driver", "video")).strip().lower()
    return "image" if stored in {"image", "liveact"} else "video"


def normalize_avatar_driver(value: Any) -> str:
    driver = str(value or "").strip().lower()
    if driver not in AVATAR_DRIVERS:
        raise ValueError("口型方案必须选择视频驱动或图片驱动。")
    return driver


def persist_avatar_driver(driver: str) -> None:
    state = read_state()
    state["avatar_driver"] = normalize_avatar_driver(driver)
    write_state(state)


def _char_profile_entry(state: dict[str, Any], char_id: str | None = None) -> dict[str, Any]:
    cid = str(char_id or active_character_id() or CHARACTER).strip() or CHARACTER
    profiles = state.get("character_profiles")
    if isinstance(profiles, dict) and isinstance(profiles.get(cid), dict):
        return profiles[cid]
    return {}


def bind_character_voice(voice_name: str, cid: str) -> None:
    """把选定/上传的音色绑定到当前激活角色。"""
    state = read_state()
    profiles = state.setdefault("character_profiles", {})
    prof = profiles.setdefault(cid, {})
    prof["voice"] = voice_name
    write_state(state)


def avatar_state(
    state: dict[str, Any] | None = None,
    driver: str | None = None,
) -> dict[str, str]:
    state = state or read_state()
    selected = normalize_avatar_driver(driver or current_avatar_driver(state))
    prof = _char_profile_entry(state)
    prof_avatars = prof.get("avatars") if isinstance(prof.get("avatars"), dict) else {}
    stored = prof_avatars.get(selected, {})
    if isinstance(stored, dict) and stored.get("filename"):
        return {
            "filename": str(stored["filename"]),
            "original_name": str(stored.get("original_name", "")),
        }
    avatars = state.get("avatars", {})
    stored = avatars.get(selected, {}) if isinstance(avatars, dict) else {}
    if selected == "video" and (not isinstance(stored, dict) or not stored.get("filename")):
        stored = avatars.get("heygem", {}) if isinstance(avatars, dict) else {}
    if isinstance(stored, dict) and stored.get("filename"):
        return {
            "filename": str(stored["filename"]),
            "original_name": str(stored.get("original_name", "")),
        }
    if selected == "video" and state.get("avatar"):
        return {
            "filename": str(state["avatar"]),
            "original_name": str(state.get("original_name", "")),
        }
    return {}


def current_avatar(
    state: dict[str, Any] | None = None,
    driver: str | None = None,
) -> Path | None:
    filename = Path(avatar_state(state, driver).get("filename", "")).name
    if not filename:
        return None
    candidate = INPUT_ROOT / filename
    return candidate if candidate.exists() else None


# ── 画面焦点（我们加的）──────────────────────────────────────────────
# 舞台是竖高的，素材是横幅，object-fit: cover 会裁掉左右两边。默认居中裁，
# 人物偏在画面一侧时就会被切到边上，甚至切掉半张脸。
#
# 所以按素材里人脸的实际位置算一个 object-position，让脸落在舞台中间。
# 结果缓存在 state.json 里，同一个文件只算一次。
FOCUS_CACHE_KEY = "media_focus"


def media_focus(path: Path) -> dict[str, float]:
    """返回 {"x": 0~1, "y": 0~1}：素材里人脸中心的相对位置。"""
    state = read_state()
    cache = state.get(FOCUS_CACHE_KEY)
    if not isinstance(cache, dict):
        cache = {}
    hit = cache.get(path.name)
    if isinstance(hit, dict) and "x" in hit and "y" in hit:
        return {"x": float(hit["x"]), "y": float(hit["y"])}

    focus = {"x": 0.5, "y": 0.5}
    try:
        import cv2  # 只在这里用，缺了就退回居中

        # opencv-python-headless 5.x 不再随包提供 haar 级联，所以我们自己带一份。
        # 找不到就退回 opencv 自带路径（旧版本有），再找不到就居中裁。
        bundled = Path(__file__).resolve().parent / "assets" / "haarcascade_frontalface_default.xml"
        cascade_path = str(bundled) if bundled.exists() else (
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        )
        cascade = cv2.CascadeClassifier(cascade_path)
        if cascade.empty():
            raise RuntimeError(f"级联文件加载失败：{cascade_path}")
        capture = cv2.VideoCapture(str(path))
        centers: list[tuple[float, float]] = []
        index = 0
        while index < 90 and len(centers) < 12:
            ok, frame = capture.read()
            if not ok:
                break
            if index % 7 == 0:
                height, width = frame.shape[:2]
                faces = cascade.detectMultiScale(
                    cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), 1.2, 5, minSize=(40, 40)
                )
                if len(faces):
                    x, y, w, h = max(faces, key=lambda r: r[2] * r[3])
                    centers.append(((x + w / 2) / width, (y + h / 2) / height))
            index += 1
        capture.release()
        if centers:
            focus = {
                "x": round(sum(c[0] for c in centers) / len(centers), 4),
                "y": round(sum(c[1] for c in centers) / len(centers), 4),
            }
    except Exception:  # noqa: BLE001
        logger.debug("人脸定位失败，画面按居中裁剪：%s", path.name, exc_info=True)

    cache[path.name] = focus
    state[FOCUS_CACHE_KEY] = cache
    write_state(state)
    return focus


def avatar_payload(driver: str | None = None) -> dict[str, Any] | None:
    state = read_state()
    selected = normalize_avatar_driver(driver or current_avatar_driver(state))
    path = current_avatar(state, selected)
    if path is None:
        return None
    stored = avatar_state(state, selected)
    return {
        "name": stored.get("original_name") or path.name,
        "url": f"/media/avatar/{path.name}",
        "kind": selected,
        "driver": selected,
        "focus": media_focus(path),
    }


def idle_video_state(state: dict[str, Any] | None = None) -> dict[str, str]:
    state = state or read_state()
    prof = _char_profile_entry(state)
    stored = prof.get("idle_video") if isinstance(prof.get("idle_video"), dict) else None
    if not stored or not stored.get("filename"):
        stored = state.get("idle_video", {})
    if not isinstance(stored, dict) or not stored.get("filename"):
        return {}
    return {
        "filename": str(stored["filename"]),
        "original_name": str(stored.get("original_name", "")),
    }


def current_idle_video(state: dict[str, Any] | None = None) -> Path | None:
    filename = Path(idle_video_state(state).get("filename", "")).name
    if not filename:
        return None
    candidate = INPUT_ROOT / filename
    return candidate if candidate.exists() else None


def idle_video_payload() -> dict[str, Any] | None:
    state = read_state()
    path = current_idle_video(state)
    if path is None:
        return None
    stored = idle_video_state(state)
    return {
        "name": stored.get("original_name") or path.name,
        "url": f"/media/avatar/{path.name}",
        "kind": "video",
        "focus": media_focus(path),
    }


BUNDLED_FFMPEG = ROOT.parent / "runtime" / "ffmpeg" / "ffmpeg.exe"


def resolve_ffmpeg() -> str | None:
    """先用整合包自带的，找不到才退回 PATH。

    自带优先而不是 PATH 优先：用户机器上那个可能是任意版本、任意编译选项，
    甚至是别的软件塞进 PATH 的残缺构建。自带这份是我们验过能转的。
    环境变量 AI_GIRLFRIEND_FFMPEG 可以指定别的路径，优先级最高。
    """
    override = os.getenv("AI_GIRLFRIEND_FFMPEG", "").strip()
    if override and Path(override).is_file():
        return override
    if BUNDLED_FFMPEG.is_file():
        return str(BUNDLED_FFMPEG)
    return shutil.which("ffmpeg")


FFMPEG_MISSING = (
    "找不到 ffmpeg。整合包应该自带一份在 runtime\\ffmpeg\\ffmpeg.exe，"
    "缺了的话去 ffmpeg.org 下一个，或用环境变量 AI_GIRLFRIEND_FFMPEG 指向它。"
)


async def normalize_heygem_video(source: Path, target: Path) -> None:
    """Create a browser-friendly MP4; long edge capped at HEYGEM_LONG_EDGE, never upscaled."""
    ffmpeg = resolve_ffmpeg()
    if ffmpeg is None:
        raise RuntimeError(FFMPEG_MISSING)

    # 只缩不放：长边超过上限才缩，小视频保持原样（否则 1080p 会被强行放大到上限）
    scale = (
        f"scale='if(gte(iw,ih),min(iw,{HEYGEM_LONG_EDGE}),-2)':"
        f"'if(gte(iw,ih),-2,min(ih,{HEYGEM_LONG_EDGE}))':flags=lanczos"
    )
    process = await asyncio.create_subprocess_exec(
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-vf",
        scale,
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "15",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(target),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=30 * 60)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise RuntimeError("视频驱动素材转码超过三十分钟。") from None
    if process.returncode != 0 or not target.exists() or target.stat().st_size == 0:
        message = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"视频无法解码或转码：{message or 'ffmpeg 未生成输出'}")


def normalize_liveact_image(source: Path, target: Path) -> None:
    """Decode and re-encode a single portrait image without metadata."""
    try:
        with Image.open(source) as opened:
            opened.load()
            width, height = opened.size
            if width < 1 or height < 1:
                raise ValueError("图片尺寸无效。")
            if width * height > 64_000_000:
                raise ValueError("图片像素过大，请使用不超过 6400 万像素的图片。")
            image = opened.convert("RGB")
            image.save(target, format="PNG", optimize=True)
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise RuntimeError(f"图片无法解码：{error}") from error


async def tcp_ready(host: str, port: int) -> bool:
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=0.8,
        )
        writer.close()
        await writer.wait_closed()
        return True
    except (OSError, asyncio.TimeoutError):
        return False


def _cancel_shutdown_timer() -> None:
    global _shutdown_timer_task
    if _shutdown_timer_task is not None and not _shutdown_timer_task.done():
        _shutdown_timer_task.cancel()
    _shutdown_timer_task = None


def _kill_managed_sibling_processes() -> None:
    pids: list[int] = []
    if MANAGED_PIDS_FILE.exists():
        try:
            data = json.loads(MANAGED_PIDS_FILE.read_text(encoding="utf-8"))
            raw = data.get("pids") or []
            pids = [int(p) for p in raw if isinstance(p, int) and p > 0 and p != os.getpid()]
        except Exception:  # noqa: BLE001
            pids = []
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
    for pid in pids:
        try:
            subprocess.run(
                [taskkill, "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
                timeout=3,
                check=False,
            )
        except Exception:  # noqa: BLE001
            pass


def _schedule_browser_close_shutdown() -> None:
    global _shutdown_timer_task
    if not SHUTDOWN_ON_CLOSE:
        return
    _cancel_shutdown_timer()

    async def _grace_and_exit() -> None:
        try:
            await asyncio.sleep(SHUTDOWN_GRACE_SECONDS)
            if active_chat_client is not None:
                return
            logger.info("浏览器已关闭（%.1fs 内无重连），正在退出全部后台服务...", SHUTDOWN_GRACE_SECONDS)
            _kill_managed_sibling_processes()
            os._exit(0)
        except asyncio.CancelledError:
            return

    _shutdown_timer_task = asyncio.create_task(_grace_and_exit())


async def claim_chat_client(
    client: Any,
    client_id: str,
) -> tuple[bool, Any | None]:
    global active_chat_client, active_chat_client_id

    if not client_id:
        return False, None
    _cancel_shutdown_timer()
    previous = active_chat_client
    active_chat_client = client
    active_chat_client_id = client_id
    return True, previous if previous is not client else None


async def release_chat_client(client: Any) -> None:
    global active_chat_client, active_chat_client_id

    if active_chat_client is client:
        active_chat_client = None
        active_chat_client_id = ""
        _schedule_browser_close_shutdown()


async def wait_for_realtime_slot(timeout_seconds: float = 15.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    async with httpx.AsyncClient(timeout=1.0) as client:
        while time.monotonic() < deadline:
            try:
                response = await client.get(REALTIME_POOL_URL)
                payload = response.json()
                if (
                    response.is_success
                    and int(payload.get("in_use", 0)) < int(payload.get("size", 1))
                ):
                    return True
            except (httpx.HTTPError, TypeError, ValueError):
                pass
            await asyncio.sleep(0.15)
    return False


async def run_bidirectional(*directions: Awaitable[None]) -> None:
    tasks = [asyncio.create_task(direction) for direction in directions]
    done, pending = await asyncio.wait(
        tasks,
        return_when=asyncio.FIRST_COMPLETED,
    )
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    for task in done:
        task.result()


async def llm_ready() -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.2) as client:
            response = await client.get(LLM_HEALTH_URL)
            return response.is_success and response.json().get("status") == "ok"
    except (httpx.HTTPError, ValueError):
        return False


def local_llm_command() -> list[str]:
    return [
        str(LOCAL_LLM_SERVER),
        "-m",
        str(LOCAL_LLM_MODEL),
        "--host",
        "127.0.0.1",
        "--port",
        str(LOCAL_LLM_PORT),
        "-ngl",
        "all",
        "-c",
        "8192",
        "-np",
        "1",
        "-fa",
        "on",
        "--temp",
        "0.7",
        "--top-p",
        "0.8",
        "--top-k",
        "20",
        "--repeat-penalty",
        "1.08",
        "--reasoning",
        "off",
        "--reasoning-format",
        "deepseek",
    ]


def terminate_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def terminate_startup_llm_process(process_id: int) -> None:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    process_list = subprocess.run(
        [
            "tasklist",
            "/FI",
            f"PID eq {process_id}",
            "/FO",
            "CSV",
            "/NH",
        ],
        capture_output=True,
        text=True,
        timeout=5,
        creationflags=flags,
        check=False,
    )
    if "llama-server.exe" not in process_list.stdout.lower():
        raise RuntimeError("无法确认本地 Qwen 进程归属，请使用一键启动重新启动。")
    stopped = subprocess.run(
        ["taskkill", "/PID", str(process_id), "/T", "/F"],
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=flags,
        check=False,
    )
    if stopped.returncode != 0:
        raise RuntimeError("本地 Qwen 进程未能正常卸载。")


async def start_local_llm() -> None:
    global local_llm_process

    if await llm_ready():
        return
    if not LOCAL_LLM_SERVER.is_file():
        raise RuntimeError(f"缺少本地 LLM 服务：{LOCAL_LLM_SERVER}")
    if not LOCAL_LLM_MODEL.is_file():
        raise RuntimeError(f"缺少本地 Qwen 模型：{LOCAL_LLM_MODEL}")

    log_root = ROOT / "logs"
    log_root.mkdir(parents=True, exist_ok=True)
    stdout_log = (log_root / "ui-llama.stdout.log").open("ab")
    stderr_log = (log_root / "ui-llama.stderr.log").open("ab")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        process = subprocess.Popen(
            local_llm_command(),
            cwd=ROOT,
            stdout=stdout_log,
            stderr=stderr_log,
            creationflags=flags,
        )
    except OSError as error:
        raise RuntimeError(f"本地 Qwen 启动失败：{error}") from error
    finally:
        stdout_log.close()
        stderr_log.close()
    local_llm_process = process

    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            local_llm_process = None
            raise RuntimeError("本地 Qwen 启动失败，请查看 logs/ui-llama.stderr.log。")
        if await llm_ready():
            return
        await asyncio.sleep(0.5)

    await asyncio.to_thread(terminate_process, process)
    local_llm_process = None
    raise RuntimeError("等待本地 Qwen 启动超时。")


async def stop_local_llm() -> None:
    global local_llm_process, startup_local_llm_pid

    process = local_llm_process
    if process is not None:
        await asyncio.to_thread(terminate_process, process)
        local_llm_process = None
    elif startup_local_llm_pid:
        if not await llm_ready():
            startup_local_llm_pid = 0
            return
        await asyncio.to_thread(
            terminate_startup_llm_process,
            startup_local_llm_pid,
        )
        startup_local_llm_pid = 0
    elif await llm_ready():
        raise RuntimeError("无法确认本地 Qwen 进程归属，请使用一键启动重新启动。")
    else:
        return

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if not await llm_ready():
            return
        await asyncio.sleep(0.25)
    raise RuntimeError("本地 Qwen 已退出，但模型端口仍未释放。")


async def apply_llm_provider_runtime(config: dict[str, Any]) -> None:
    """本地 Qwen 那一档已移除：模型一律走外部厂商，经 DSH bridge 转发。

    保留这个函数是为了兼容调用点；顺手确保本地 llama.cpp 不会残留占显存。
    """
    async with llm_runtime_lock:
        await stop_local_llm()


async def heygem_ready() -> bool:
    return HEYGEM_ENABLED and await tcp_ready("127.0.0.1", HEYGEM_PORT)


async def liveact_ready() -> bool:
    if not LIVEACT_ENABLED:
        return False
    try:
        async with httpx.AsyncClient(timeout=3) as client:
            response = await client.get(f"{LIVEACT_URL}/health")
        if response.status_code != 200:
            return False
        payload = response.json()
        return payload.get("status") == "ok"
    except (httpx.HTTPError, ValueError):
        return False


async def service_status() -> dict[str, Any]:
    local_llm, realtime, heygem_active, liveact_active = await asyncio.gather(
        llm_ready(),
        tcp_ready("127.0.0.1", REALTIME_PORT),
        heygem_ready(),
        liveact_ready(),
    )
    provider = active_llm_provider()
    driver = current_avatar_driver()
    llm = bool(provider and provider.get("base_url") and provider.get("api_key") and provider.get("model"))
    memory = {"status": "error", "message": "记忆服务未连接"}
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(DSH_BRIDGE_URL.rstrip("/").removesuffix("/v1") + "/health")
            response.raise_for_status()
            bridge = response.json()
            memory = bridge.get("memory", {"status": "pending", "message": "等待检查记忆"})
            llm = llm and bool(bridge.get("ok"))
    except (httpx.HTTPError, ValueError):
        llm = False
    return {
        "llm": llm,
        "memory": memory,
        "local_llm": local_llm,
        "llm_provider": (provider or {}).get("label", ""),
        "realtime": realtime,
        "heygem": heygem_active,
        "heygem_active": heygem_active,
        "liveact": liveact_active,
        "liveact_active": liveact_active,
        "avatar_driver": driver,
        "avatar_driver_ready": liveact_active if driver == "image" else heygem_active,
    }


@app.on_event("startup")
async def startup() -> None:
    migrate_legacy_outputs()
    ensure_default_avatar()
    cleanup_ephemeral_media(keep_videos=6, keep_audios=0, min_age_seconds=0.0)
    schedule_avatar_appearance_refresh()


@app.on_event("shutdown")
async def shutdown() -> None:
    global local_llm_process

    process = local_llm_process
    if process is not None:
        await asyncio.to_thread(terminate_process, process)
        local_llm_process = None


@app.get("/api/config")
async def get_config() -> dict[str, Any]:
    driver = current_avatar_driver()
    chars_payload = list_characters_payload()
    active_item = next((c for c in chars_payload["items"] if c["active"]), None)
    return {
        "character": {
            "id": chars_payload["activeId"],
            "name": active_item["name"] if active_item else chars_payload["activeId"],
            "subtitle": "本地陪伴实验 / LOCAL PRESENCE",
        },
        "characters": chars_payload,
        "avatar": avatar_payload(driver),
        "idleVideo": idle_video_payload(),
        "systemPrompt": current_system_prompt(),
        "llmProvider": public_llm_provider_config(),
        "affinity": current_affinity().state(),
        "lipsync": {
            "driver": driver,
            "enabled": lipsync_enabled(),   # 前端以这个为准，不看自己的 localStorage
            "options": [{"id": "video", "label": "视频驱动"}],
        },
        "services": await service_status(),
        "audio": {
            "sampleRate": SAMPLE_RATE,
            "chunkMs": 320,
        },
    }


@app.put("/api/avatar-driver")
async def update_avatar_driver(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None
    try:
        driver = normalize_avatar_driver(
            payload.get("driver") if isinstance(payload, dict) else None
        )
        persist_avatar_driver(driver)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except OSError as error:
        raise HTTPException(status_code=500, detail=f"保存口型方案失败：{error}") from error
    return {
        "ok": True,
        "driver": driver,
        "avatar": avatar_payload(driver),
        "services": await service_status(),
    }


# 多角色与 System Prompt 路由已拆至 ui/characters.py 并通过 _characters_router 注册


@app.put("/api/llm-provider")
async def update_llm_provider(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None

    previous = read_llm_provider_config()
    try:
        config = apply_provider_action(payload)
        await apply_llm_provider_runtime(config)
        persist_llm_provider_config(config)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except OSError as error:
        with suppress(RuntimeError):
            await apply_llm_provider_runtime(previous)
        raise HTTPException(status_code=500, detail=f"保存 LLM 配置失败：{error}") from error

    return {
        "ok": True,
        "llmProvider": public_llm_provider_config(),
        "localLlmLoaded": False,
    }


@app.post("/api/role-preview")
async def role_preview(request: Request):
    """Single-turn audition. Never create a DSH session or update relationship data."""
    provider = active_llm_provider()
    if not provider or not provider.get("api_key"):
        raise HTTPException(503, "请先配置 API 语言模型。")
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("试聊请求格式错误。")
        prompt = normalize_system_prompt(body.get("prompt"))
        line = body.get("line")
        if not isinstance(line, str) or not 0 < len(line.strip()) <= 500:
            raise ValueError("请输入 1 至 500 字的试聊台词。")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    target, headers = llm_completion_target(provider)
    try:
        async with httpx.AsyncClient(timeout=60, trust_env=False) as client:
            result = await client.post(target.removesuffix("/chat/completions") + "/audition",
                                       headers=headers, json={"model": provider["model"], "messages": [
                                           {"role": "system", "content": prompt},
                                           {"role": "user", "content": line.strip()}]})
            result.raise_for_status()
            return {"reply": result.json()["reply"]}
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(502, "试聊失败，请检查对话服务和 API 设置。") from exc


@app.post("/api/llm/v1/chat/completions")
async def proxy_llm_chat_completions(request: Request) -> Response:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="LLM 请求必须是 JSON 对象。")

    warmup = pipeline_warmup_response(payload)
    if warmup is not None:
        return Response(
            content=json.dumps(warmup, ensure_ascii=False),
            media_type="application/json",
        )

    provider = active_llm_provider()
    if not provider or not provider.get("api_key"):
        raise HTTPException(status_code=503, detail="还没有配置语言模型：到设置里填一个提供方的 API Key。")
    role = active_role_snapshot()
    prepared = prepare_llm_payload(payload, provider, role=role)
    target, headers = llm_completion_target(provider, char_id=role[0])
    timeout = httpx.Timeout(240.0, connect=15.0)

    if prepared.get("stream") is True:
        client = httpx.AsyncClient(timeout=timeout)
        try:
            upstream = await client.send(
                client.build_request("POST", target, headers=headers, json=prepared),
                stream=True,
            )
        except httpx.RequestError as error:
            await client.aclose()
            raise HTTPException(
                status_code=502,
                detail=f"LLM 服务连接失败：{type(error).__name__}",
            ) from error
        if not upstream.is_success:
            error_body = await upstream.aread()
            await upstream.aclose()
            await client.aclose()
            return Response(
                content=error_body,
                status_code=upstream.status_code,
                media_type=upstream.headers.get("content-type", "application/json"),
            )

        current_affinity(role[0]).record_turn()

        async def stream_body():
            try:
                async for chunk in upstream.aiter_raw():
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        return StreamingResponse(
            stream_body(),
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type", "text/event-stream"),
        )

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            upstream = await client.post(target, headers=headers, json=prepared)
    except httpx.RequestError as error:
        raise HTTPException(
            status_code=502,
            detail=f"LLM 服务连接失败：{type(error).__name__}",
        ) from error
    # 只有真答上来了才记分：上游报错那次不算相处过
    if upstream.is_success:
        current_affinity(role[0]).record_turn()
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        media_type=upstream.headers.get("content-type", "application/json"),
    )


def checked_active_role(request: Request) -> str:
    cid = active_character_id()
    if request.headers.get("X-Character-Id", cid) != cid:
        raise HTTPException(409, "当前角色已更换，请刷新后再操作。")
    return cid


@app.api_route("/api/memory", methods=["GET"])
@app.api_route("/api/memory/{memory_path:path}", methods=["GET", "POST", "DELETE"])
async def memory_proxy(request: Request, memory_path: str = "") -> Response:
    if memory_path not in ("", "search", "facts") and not re.fullmatch(r"facts/\d+", memory_path):
        raise HTTPException(404, "未知记忆操作")
    target = DSH_BRIDGE_URL.rstrip("/").removesuffix("/v1") + "/memory"
    if memory_path:
        target += "/" + memory_path
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.request(
                request.method,
                target,
                params=request.query_params,
                content=await request.body(),
                headers={
                    "Content-Type": "application/json",
                    "X-Character-Id": checked_active_role(request),
                },
            )
        return Response(response.content, status_code=response.status_code, media_type="application/json")
    except httpx.HTTPError:
        raise HTTPException(503, "记忆服务暂不可用，请稍后重试。") from None


@app.post("/api/reset")
async def reset_memory(request: Request) -> Response:
    """彻底重置当前角色记忆：转发到 dsh-bridge 的 /reset 并清零该角色好感度与缓存。"""
    global _active_scene, _hotwords_cache
    cid = checked_active_role(request)
    target = DSH_BRIDGE_URL.rstrip("/").removesuffix("/v1") + "/reset"
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(target, headers={"X-Character-Id": cid})
        if response.is_success:
            _active_scene = None
            _hotwords_cache = ("", 0.0, [])
            mark_affinity_opening()
            aff_state: dict[str, Any] | None = None
            try:
                aff_state = current_affinity(cid).reset()
            except Exception:
                pass
            try:
                body = response.json()
                if isinstance(body, dict):
                    if aff_state is not None:
                        body["affinity"] = aff_state
                    return Response(
                        json.dumps(body, ensure_ascii=False),
                        status_code=response.status_code,
                        media_type="application/json",
                    )
            except ValueError:
                pass
        return Response(response.content, status_code=response.status_code, media_type="application/json")
    except httpx.HTTPError:
        raise HTTPException(503, "记忆服务暂不可用，请稍后重试。") from None


_hotwords_cache: tuple[str, float, list[str]] = ("", 0.0, [])


def asr_hotwords() -> list[str]:
    """提取当前角色名 + 记忆里的用户名字，作为 ASR 纠偏动态热词（15 秒缓存）。"""
    global _hotwords_cache
    cid = active_character_id()
    now = time.monotonic()
    if _hotwords_cache[0] == cid and (now - _hotwords_cache[1]) < 15.0:
        return list(_hotwords_cache[2])

    words: list[str] = []
    seen: set[str] = set()

    def _add(w: str) -> None:
        cleaned = w.strip()
        if 1 < len(cleaned) <= 10 and cleaned not in seen:
            seen.add(cleaned)
            words.append(cleaned)

    try:
        chars = read_json_config(CHARACTERS_CONFIG_FILE)
        entry = chars.get(cid) if isinstance(chars, dict) else None
        if isinstance(entry, dict):
            label = str(entry.get("label") or "").strip()
            if label:
                _add(label.split("·")[0].strip())
            prompt = str(entry.get("system_prompt") or "")
            m = re.search(r"你是([\u4e00-\u9fa5A-Za-z]{2,8})[，,。！!\s]", prompt)
            if m:
                _add(m.group(1))
    except Exception:
        pass

    # 从当前角色的长期记忆库读取用户姓名/称呼（只读、轻量）
    dsh_home = ROOT / "dsh-bridge" / "dsh-home"
    db_path = (
        dsh_home / "long-term-memory.sqlite"
        if cid == "xiaoman"
        else dsh_home / "characters" / re.sub(r"[^a-zA-Z0-9_-]+", "", cid) / "long-term-memory.sqlite"
    )
    if db_path.is_file():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=0.5) as conn:
                rows = conn.execute(
                    "SELECT key, value FROM facts WHERE status='active' AND (key LIKE '%名%' OR key LIKE '%称呼%' OR key LIKE '%叫%') LIMIT 8"
                ).fetchall()
            for _k, val in rows:
                _add(str(val or ""))
        except Exception:
            pass

    _hotwords_cache = (cid, now, words)
    return list(words)


# ASR 错别字纠偏路由已拆至 ui/asr_correct.py
app.include_router(
    create_asr_correct_router(
        get_active_provider=active_llm_provider,
        get_hotwords=asr_hotwords,
    )
)
# 个人数据一键导出备份路由（ui/backup.py）
app.include_router(
    create_backup_router(
        get_app_root=lambda: ROOT,
        get_data_root=lambda: DATA_ROOT,
    )
)


@app.post("/api/client-bye")
async def client_bye() -> dict[str, Any]:
    if SHUTDOWN_ON_CLOSE and active_chat_client is None:
        _schedule_browser_close_shutdown()
    return {"ok": True}


@app.get("/api/affinity")
async def get_affinity() -> dict[str, Any]:
    return current_affinity().state()


@app.put("/api/affinity/level")
async def set_affinity_level(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None
    raw_level = payload.get("level")
    if isinstance(raw_level, bool) or not isinstance(raw_level, int):
        raise HTTPException(status_code=400, detail="请提供有效的亲近度等级序号。")
    try:
        updated = current_affinity().set_level(raw_level)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    mark_affinity_opening()
    logger.info("亲近度手动切换 -> %s (level=%s, char=%s)", updated.get("levelName"), raw_level, active_character_id())
    return updated


@app.put("/api/affinity/enabled")
async def set_affinity_enabled(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None
    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="请提供有效的布尔值 enabled。")
    updated = current_affinity().set_enabled(enabled)
    mark_affinity_opening()
    logger.info("亲近度开关 -> %s (char=%s)", "开启" if enabled else "关闭", active_character_id())
    return updated



# ── 参考音色（已拆至 ui/voices.py）──────────────────────────────
_voices_router, _voice_helpers = create_voices_router(
    get_voices_root=lambda: VOICES_ROOT,
    get_omnivoice_url=lambda: OMNIVOICE_URL,
    resolve_ffmpeg_fn=resolve_ffmpeg,
    ffmpeg_missing_msg=FFMPEG_MISSING,
    on_voice_selected=bind_character_voice,
    check_role=checked_active_role,
    get_bindings=lambda: {k: v.get("voice", "") for k, v in read_state().get("character_profiles", {}).items() if isinstance(v, dict)},
)
voice_entries = _voice_helpers["voice_entries"]
omnivoice_active_voice = _voice_helpers["omnivoice_active_voice"]
omnivoice_set_voice = _voice_helpers["omnivoice_set_voice"]
normalize_reference_audio = _voice_helpers["normalize_reference_audio"]
app.include_router(_voices_router)


@app.get("/api/status")
async def get_status() -> dict[str, Any]:
    return await service_status()


@app.post("/api/llm/load")
async def report_resident_llm() -> dict[str, Any]:
    """Compatibility response for pages opened before Qwen became resident."""
    return {"ok": True, "managed": False, "status": "resident"}


async def normalize_image_to_avatar_video(source: Path, target: Path) -> None:
    """将单张人像图片转为 2 秒 25fps 标准 H.264 MP4（供浏览器展示与 Ditto 单图驱动）。"""
    ffmpeg = resolve_ffmpeg()
    if ffmpeg is None:
        raise RuntimeError(FFMPEG_MISSING)
    # 先用 Pillow 纠正 EXIF 旋转并统一成 RGB PNG，避免手机竖拍照片横过来
    prepared = target.with_suffix(".prep.png")
    try:
        def _prep() -> None:
            with Image.open(source) as img:
                from PIL import ImageOps
                img = ImageOps.exif_transpose(img).convert("RGB")
                w, h = img.size
                max_side = 1280
                if max(w, h) > max_side:
                    ratio = max_side / float(max(w, h))
                    w, h = max(2, int(w * ratio)), max(2, int(h * ratio))
                    img = img.resize((w, h), Image.Resampling.LANCZOS)
                w, h = w - (w % 2), h - (h % 2)
                if (w, h) != img.size:
                    img = img.crop((0, 0, max(2, w), max(2, h)))
                img.save(prepared, format="PNG")
        await asyncio.to_thread(_prep)
    except (UnidentifiedImageError, OSError) as exc:
        prepared.unlink(missing_ok=True)
        raise RuntimeError(f"无法读取该图片文件：{exc}") from exc

    try:
        process = await asyncio.create_subprocess_exec(
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-loop",
            "1",
            "-framerate",
            "25",
            "-i",
            str(prepared),
            "-t",
            "2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-an",
            str(target),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=60)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError("图片转码超时。") from None
        if process.returncode != 0 or not target.exists() or target.stat().st_size == 0:
            detail = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"图片转码失败：{detail or 'ffmpeg 未生成有效输出'}")
    finally:
        prepared.unlink(missing_ok=True)


@app.post("/api/avatar")
async def upload_avatar(
    request: Request,
    filename: str = Query(..., min_length=1, max_length=240),
    driver: str | None = Query(None),
) -> dict[str, Any]:
    try:
        selected = normalize_avatar_driver(driver or current_avatar_driver())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    cid = checked_active_role(request)
    original = Path(filename).name
    suffix = Path(original).suffix.lower()
    is_photo = suffix in ALLOWED_IMAGE_SUFFIXES
    allowed_suffixes = ALLOWED_IMAGE_SUFFIXES | ALLOWED_VIDEO_SUFFIXES
    if suffix not in allowed_suffixes:
        raise HTTPException(
            status_code=415,
            detail="支持 MP4、MOV、M4V、WebM 视频，或 JPG、PNG、WebP 单张图片。",
        )

    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(original).stem).strip("-") or "avatar"
    if selected == "image":
        target = INPUT_ROOT / f"image-{stem[:40]}-{uuid.uuid4().hex[:8]}.png"
    elif is_photo:
        # photo- 前缀告知 Ditto worker 自动切换为单图驱动（带自然头部微动与眨眼）
        target = INPUT_ROOT / f"photo-{stem[:40]}-{uuid.uuid4().hex[:8]}.mp4"
    else:
        target = INPUT_ROOT / f"{selected}-{stem[:40]}-{uuid.uuid4().hex[:8]}.mp4"
    partial = target.with_suffix(target.suffix + ".upload")
    total = 0
    material_saved = False
    maximum_bytes = MAX_AVATAR_IMAGE_BYTES if is_photo else MAX_AVATAR_BYTES
    try:
        with partial.open("wb") as output:
            async for chunk in request.stream():
                total += len(chunk)
                if total > maximum_bytes:
                    maximum_label = "20MB" if is_photo else "2GB"
                    raise HTTPException(
                        status_code=413,
                        detail=f"素材不能超过 {maximum_label}。",
                    )
                output.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="上传的素材为空。")
        try:
            if selected == "image":
                await asyncio.to_thread(normalize_liveact_image, partial, target)
            elif is_photo:
                await normalize_image_to_avatar_video(partial, target)
            else:
                await normalize_heygem_video(partial, target)
            material_saved = True
        except RuntimeError as error:
            raise HTTPException(status_code=415, detail=str(error)) from error
    finally:
        if partial.exists():
            partial.unlink()
        if not material_saved and target.exists():
            target.unlink()

    state = read_state()
    profiles = state.setdefault("character_profiles", {})
    prof = profiles.setdefault(cid, {})
    prof_avatars = prof.setdefault("avatars", {})
    prof_avatars[selected] = {"filename": target.name, "original_name": original}
    # 上传单张照片作为角色影像时，自动同步设为当前角色的待机画面，省去重复上传
    if is_photo and selected == "video":
        prof["idle_video"] = {"filename": target.name, "original_name": original}
    if cid == "xiaoman":
        avatars = state.setdefault("avatars", {})
        avatars[selected] = {"filename": target.name, "original_name": original}
        if selected == "video":
            state["avatar"] = target.name
            state["original_name"] = original
            if is_photo:
                state["idle_video"] = {"filename": target.name, "original_name": original}
    state["avatar_driver"] = selected
    write_state(state)
    schedule_avatar_appearance_refresh(target)
    resp_payload: dict[str, Any] = {
        "ok": True,
        "driver": selected,
        "isPhoto": is_photo,
        "avatar": avatar_payload(selected),
    }
    if is_photo and selected == "video":
        resp_payload["idleVideo"] = idle_video_payload()
    return resp_payload


@app.post("/api/idle-video")
async def upload_idle_video(
    request: Request,
    filename: str = Query(..., min_length=1, max_length=240),
) -> dict[str, Any]:
    cid = checked_active_role(request)
    original = Path(filename).name
    suffix = Path(original).suffix.lower()
    is_photo = suffix in ALLOWED_IMAGE_SUFFIXES
    if suffix not in (ALLOWED_VIDEO_SUFFIXES | ALLOWED_IMAGE_SUFFIXES):
        raise HTTPException(
            status_code=415,
            detail="待机影像支持 MP4、MOV、M4V、WebM 视频，或 JPG、PNG、WebP 图片。",
        )

    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(original).stem).strip("-") or "idle"
    prefix = "idle-photo" if is_photo else "idle"
    target = INPUT_ROOT / f"{prefix}-{stem[:40]}-{uuid.uuid4().hex[:8]}.mp4"
    partial = target.with_suffix(".mp4.upload")
    total = 0
    material_saved = False
    maximum_bytes = MAX_AVATAR_IMAGE_BYTES if is_photo else MAX_AVATAR_BYTES
    try:
        with partial.open("wb") as output:
            async for chunk in request.stream():
                total += len(chunk)
                if total > maximum_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"待机素材不能超过 {'20MB' if is_photo else '2GB'}。",
                    )
                output.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="上传的待机素材为空。")
        try:
            if is_photo:
                await normalize_image_to_avatar_video(partial, target)
            else:
                await normalize_heygem_video(partial, target)
            material_saved = True
        except RuntimeError as error:
            raise HTTPException(status_code=415, detail=str(error)) from error
    finally:
        if partial.exists():
            partial.unlink()
        if not material_saved and target.exists():
            target.unlink()

    state = read_state()
    profiles = state.setdefault("character_profiles", {})
    prof = profiles.setdefault(cid, {})
    prof["idle_video"] = {
        "filename": target.name,
        "original_name": original,
    }
    if cid == "xiaoman":
        state["idle_video"] = {
            "filename": target.name,
            "original_name": original,
        }
    write_state(state)
    return {"ok": True, "idleVideo": idle_video_payload()}


@app.get("/media/avatar/{filename}")
async def avatar_media(filename: str) -> FileResponse:
    safe_name = Path(filename).name
    path = INPUT_ROOT / safe_name
    if safe_name != filename or not path.exists():
        raise HTTPException(status_code=404)
    return FileResponse(path)


@app.get("/media/live/{task_code}")
async def live_media(task_code: str):
    """Read only registered clips. Reopen between reads so Windows can archive the file."""
    if task_code in rendered_jobs:
        return await result_media(task_code)
    if task_code not in live_jobs:
        raise HTTPException(404)

    async def fragments():
        offset = 0
        while True:
            complete = task_code in rendered_jobs
            path = rendered_jobs.get(task_code) or live_jobs.get(task_code)
            if path is None:
                return
            try:
                with path.open("rb") as file:
                    file.seek(offset)
                    block = file.read(256 * 1024)
            except (FileNotFoundError, PermissionError):
                fallback = rendered_jobs.get(task_code)
                if fallback is not None and fallback != path:
                    continue
                if complete:
                    return
                await asyncio.sleep(0.025)
                continue
            if block:
                offset += len(block)
                yield block
            elif complete:
                return
            else:
                await asyncio.sleep(0.025)

    return StreamingResponse(fragments(), media_type="video/mp4", headers={"Cache-Control": "no-store"})


@app.get("/media/result/{task_code}")
async def result_media(task_code: str) -> FileResponse:
    path = rendered_jobs.get(task_code)
    if path is None or not path.exists():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="video/mp4")


# ── 口型分段（我们加的）────────────────────────────────────────────────
# 原版是等整段回复说完，存成一个完整音频，再一次性渲染整段口型视频。
# 延迟 = 全部 TTS 时间 + 全部视频生成时间，串在一起，回复越长等得越久，
# 输入框在这期间一直是灰的。
#
# 使用 OmniVoice 句末事件。旧版语音服务没有事件时才依赖间隔。
STREAM_SEGMENTS = os.getenv("CYBER_STREAM_SEGMENTS", "0") == "1"
SEGMENT_MIN_SECONDS = float(os.getenv("CYBER_SEGMENT_SECONDS", "3.2"))
SEGMENT_SEARCH_SECONDS = 1.0      # 在目标长度前后这个范围里找最安静的点
SEGMENT_SILENCE_WINDOW = 0.06     # 判静音用的窗口长度


def find_silence_split(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> int:
    """在 PCM16 里找一个适合切段的静音点，返回字节偏移；不该切就返回 0。

    只在 [SEGMENT_MIN_SECONDS - 搜索范围, SEGMENT_MIN_SECONDS + 搜索范围] 里找，
    取能量最低的窗口中点。攒够的音频不足一段就返回 0，交给调用方继续攒。
    """
    samples = len(pcm) // 2
    target = int(SEGMENT_MIN_SECONDS * sample_rate)
    if samples < target:
        return 0

    span = int(SEGMENT_SEARCH_SECONDS * sample_rate)
    window = max(1, int(SEGMENT_SILENCE_WINDOW * sample_rate))
    lo = max(window, target - span)
    hi = min(samples - window, target + span)
    if hi <= lo:
        return target * 2      # 找不到搜索区间就按目标长度硬切

    data = array.array("h")
    data.frombytes(pcm[: hi * 2 + window * 2])

    best_pos, best_energy = lo, None
    step = max(1, window // 3)
    for pos in range(lo, hi, step):
        chunk = data[pos : pos + window]
        energy = sum(abs(v) for v in chunk) / len(chunk)
        if best_energy is None or energy < best_energy:
            best_energy, best_pos = energy, pos
    return (best_pos + window // 2) * 2


def cleanup_ephemeral_media(
    *,
    keep_videos: int = 12,
    keep_audios: int = 8,
    min_age_seconds: float = 120.0,
) -> None:
    """滚动清理临时音视频碎片，只保留最近少量文件供当前轮「重播」使用。"""
    now = time.time()

    def _prune_dir(folder: Path, patterns: tuple[str, ...], keep: int, protect_prefix: str = "") -> set[Path]:
        removed: set[Path] = set()
        if not folder.exists():
            return removed
        files: list[Path] = []
        for pat in patterns:
            files.extend(folder.glob(pat))
        unique = [f for f in set(files) if f.is_file() and not (protect_prefix and f.name.startswith(protect_prefix))]
        unique.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in unique[keep:]:
            try:
                if now - stale.stat().st_mtime >= min_age_seconds:
                    stale.unlink(missing_ok=True)
                    removed.add(stale)
            except OSError:
                pass
        return removed

    removed_videos = _prune_dir(OUTPUT_VIDEO_ROOT, ("reply-*.mp4",), keep_videos)
    if removed_videos:
        for code, path in list(rendered_jobs.items()):
            if path in removed_videos or not path.exists():
                rendered_jobs.pop(code, None)

    _prune_dir(OUTPUT_AUDIO_ROOT, ("reply-*.wav",), keep_audios)
    _prune_dir(TEMP_ROOT, ("*.mp4", "*.wav", "*.tmp*"), keep=0, protect_prefix="_ditto_avatar_")


def save_response_audio(audio: bytes, turn_id: str) -> Path:
    OUTPUT_AUDIO_ROOT.mkdir(parents=True, exist_ok=True)
    path = OUTPUT_AUDIO_ROOT / f"reply-{turn_id}.wav"
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(audio)
    return path


def container_path(path: Path) -> str:
    resolved = path.resolve()
    for root, container_root in (
        (DATA_ROOT, "/code/data"),
        (OUTPUT_ROOT, "/code/output"),
    ):
        try:
            relative = resolved.relative_to(root.resolve())
        except ValueError:
            continue
        return f"{container_root}/{relative.as_posix()}"
    raise ValueError(f"媒体文件不在容器挂载目录中：{path}")


def archive_heygem_result(source: Path, task_code: str, *, keep_source: bool = False) -> Path:
    OUTPUT_VIDEO_ROOT.mkdir(parents=True, exist_ok=True)
    target = OUTPUT_VIDEO_ROOT / f"reply-{task_code}.mp4"
    tmp_target = OUTPUT_VIDEO_ROOT / f".reply-{task_code}.{uuid.uuid4().hex[:8]}.tmp.mp4"
    try:
        shutil.copy2(str(source), str(tmp_target))
        os.replace(tmp_target, target)
    finally:
        tmp_target.unlink(missing_ok=True)
    if not keep_source:
        with suppress(OSError):
            source.unlink(missing_ok=True)
    cleanup_ephemeral_media()
    return target


def resolve_liveact_result(task_code: str, reported: str | None) -> Path | None:
    candidates = [LIVEACT_RESULT_ROOT / f"{task_code}.mp4"]
    if reported:
        candidates.insert(0, LIVEACT_RESULT_ROOT / Path(reported).name)
    for candidate in candidates:
        try:
            candidate.resolve().relative_to(LIVEACT_RESULT_ROOT.resolve())
        except ValueError:
            continue
        if candidate.exists():
            return candidate
    return None


async def download_liveact_result(task_code: str) -> Path:
    LIVEACT_RESULT_ROOT.mkdir(parents=True, exist_ok=True)
    target = LIVEACT_RESULT_ROOT / f"{task_code}.mp4"
    partial = target.with_suffix(".mp4.part")
    try:
        async with httpx.AsyncClient(timeout=300) as client:
            async with client.stream(
                "GET",
                f"{LIVEACT_URL}/result/{task_code}",
            ) as response:
                response.raise_for_status()
                with partial.open("wb") as output:
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        output.write(chunk)
        if not partial.exists() or partial.stat().st_size == 0:
            raise RuntimeError("云端图片驱动返回了空的视频文件。")
        partial.replace(target)
        return target
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def available_migration_target(target: Path) -> Path:
    if not target.exists():
        return target
    index = 1
    while True:
        candidate = target.with_name(f"{target.stem}-legacy-{index}{target.suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def migrate_legacy_outputs() -> None:
    """Move conversation outputs created by older versions into output/."""
    OUTPUT_AUDIO_ROOT.mkdir(parents=True, exist_ok=True)
    OUTPUT_VIDEO_ROOT.mkdir(parents=True, exist_ok=True)

    for source in INPUT_ROOT.glob("reply-*.wav"):
        target = available_migration_target(OUTPUT_AUDIO_ROOT / source.name)
        shutil.move(str(source), str(target))

    task_video_pattern = re.compile(r"([0-9a-f]{32})-r\.mp4", re.IGNORECASE)
    for legacy_root in (TEMP_ROOT, RESULT_ROOT):
        if not legacy_root.exists():
            continue
        for source in legacy_root.glob("*-r.mp4"):
            match = task_video_pattern.fullmatch(source.name)
            if match is None:
                continue
            target = available_migration_target(
                OUTPUT_VIDEO_ROOT / f"reply-{match.group(1)}.mp4"
            )
            shutil.move(str(source), str(target))


def resolve_heygem_result(task_code: str, reported: str | None) -> Path | None:
    candidates: list[Path] = []
    if reported:
        normalized = reported.replace("\\", "/")
        if normalized.startswith("/code/data/"):
            normalized = normalized.removeprefix("/code/data/")
        candidates.append(DATA_ROOT / normalized.lstrip("/"))
    candidates.extend(
        [
            TEMP_ROOT / f"{task_code}-r.mp4",
            RESULT_ROOT / f"{task_code}-r.mp4",
            DATA_ROOT / f"{task_code}-r.mp4",
        ]
    )
    for path in candidates:
        try:
            path.resolve().relative_to(DATA_ROOT.resolve())
        except ValueError:
            continue
        if path.exists():
            return path
    return None


async def wait_for_stable_file(path: Path, timeout: float = 30.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    interval = 0.06
    required_checks = 1
    previous_size = -1
    stable_checks = 0
    while asyncio.get_running_loop().time() < deadline:
        if path.exists():
            size = path.stat().st_size
            if size > 0 and (required_checks == 1 or size == previous_size):
                stable_checks += 1
                if stable_checks >= required_checks:
                    return True
            else:
                stable_checks = 0
            previous_size = size
        await asyncio.sleep(interval)
    return False


async def render_heygem_lipsync(
    audio_path: Path,
    transcript: str,
    notify: Callable[[dict[str, Any]], Awaitable[None]],
    segment: int = 0,
    final: bool = True,
) -> None:
    avatar = current_avatar()
    if avatar is None:
        await notify(
            {
                "type": "lipsync.skipped",
                "segment": segment,
                "final": final,
                "engine": "heygem",
                "reason": "请先为视频驱动选择角色视频。",
            }
        )
        return

    if not HEYGEM_ENABLED:
        await notify(
            {
                "type": "lipsync.skipped",
                "segment": segment,
                "final": final,
                "engine": "heygem",
                "reason": "本次启动未启用视频驱动服务。",
            }
        )
        return

    task_code = uuid.uuid4().hex
    await notify(
        {
            "type": "lipsync.queued",
                "segment": segment,
                "final": final,
            "engine": "heygem",
            "task": task_code,
            "transcript": transcript,
        }
    )

    async def _run_job() -> None:
        output_path: Path | None = None
        failure: Exception | None = None
        payload = {
            "audio_url": container_path(audio_path),
            "video_url": container_path(avatar),
            "code": task_code,
            "chaofen": 1,
            "watermark_switch": 0,
            "pn": 0,
        }
        live_path = TEMP_ROOT / f"{task_code}-r.mp4"
        progressive = os.getenv("DITTO_FRAGMENT_MP4") == "1"
        poll_interval = 0.06 if progressive else 0.12
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                if STREAM_SEGMENTS:
                    # 仅锁住提交顺序（<5ms），让后续分段立刻进入 Ditto 内部 FIFO 队列，消除 GPU 空窗
                    async with heygem_lock:
                        response = await client.post(f"{HEYGEM_URL}/easy/submit", json=payload)
                else:
                    response = await client.post(f"{HEYGEM_URL}/easy/submit", json=payload)
                response.raise_for_status()
                submitted = response.json()
                if submitted.get("code") not in (None, 10000):
                    raise RuntimeError(submitted.get("msg") or f"提交失败：{submitted}")

            await notify(
                {
                    "type": "lipsync.started",
                    "segment": segment,
                    "final": final,
                    "engine": "heygem",
                    "task": task_code,
                }
            )
            deadline = asyncio.get_running_loop().time() + 30 * 60
            missing_checks = 0
            async with httpx.AsyncClient(timeout=10) as client:
                while asyncio.get_running_loop().time() < deadline:
                    query = await client.get(
                        f"{HEYGEM_URL}/easy/query",
                        params={"code": task_code},
                    )
                    query.raise_for_status()
                    result = query.json()
                    if result.get("code") != 10000:
                        if result.get("code") == 10004:
                            missing_checks += 1
                            if missing_checks >= 20:
                                raise RuntimeError("视频驱动任务未建立或已经丢失。")
                            await asyncio.sleep(poll_interval)
                            continue
                        if result.get("code") in (9999, 10002, 10003):
                            raise RuntimeError(result.get("msg") or "视频驱动渲染失败。")
                        await asyncio.sleep(poll_interval)
                        continue

                    missing_checks = 0
                    data = result.get("data") or {}
                    status = data.get("status")
                    if (progressive and status == 1 and task_code not in live_jobs
                            and live_path.exists() and live_path.stat().st_size > 8192):
                        live_jobs[task_code] = live_path
                        await notify({"type": "lipsync.done", "segment": segment, "final": final,
                                      "engine": "heygem", "task": task_code,
                                      "url": f"/media/live/{task_code}", "streaming": True})
                    if task_code not in live_jobs:
                        await notify({
                            "type": "lipsync.progress", "segment": segment, "final": final,
                            "engine": "heygem", "task": task_code, "progress": data.get("progress"),
                            "message": data.get("msg") or "正在生成口型",
                        })
                    if status == 2:
                        output_path = resolve_heygem_result(task_code, data.get("result"))
                        if output_path is None:
                            raise RuntimeError("视频驱动已完成，但没有找到输出视频。")
                        if not await wait_for_stable_file(output_path):
                            raise RuntimeError("视频驱动输出视频尚未写入完成。")
                        break
                    if status == 3:
                        raise RuntimeError(data.get("msg") or "视频驱动渲染失败。")
                    await asyncio.sleep(poll_interval)

                if output_path is None:
                    raise TimeoutError("视频驱动渲染超过三十分钟。")
        except asyncio.CancelledError:
            with suppress(httpx.HTTPError):
                async with httpx.AsyncClient(timeout=1, trust_env=False) as client:
                    await client.post(f"{HEYGEM_URL}/easy/cancel", params={"code": task_code})
            raise
        except (
            httpx.HTTPError,
            OSError,
            RuntimeError,
            TimeoutError,
            ValueError,
        ) as error:
            failure = error

        if failure is not None:
            await notify(
                {
                    "type": "lipsync.error",
                    "segment": segment,
                    "final": final,
                    "engine": "heygem",
                    "task": task_code,
                    "message": public_engine_text(failure),
                }
            )
            return

        if output_path is None:
            await notify(
                {
                    "type": "lipsync.error",
                    "segment": segment,
                    "final": final,
                    "engine": "heygem",
                    "task": task_code,
                    "message": "视频驱动没有返回成片。",
                }
            )
            return

        was_live = task_code in live_jobs
        archived_path = archive_heygem_result(output_path, task_code, keep_source=was_live)
        rendered_jobs[task_code] = archived_path
        if was_live:
            with suppress(OSError):
                output_path.unlink(missing_ok=True)
            return
        await notify(
            {
                "type": "lipsync.done",
                "segment": segment,
                "final": final,
                "engine": "heygem",
                "task": task_code,
                "url": f"/media/result/{task_code}",
            }
        )

    try:
        if STREAM_SEGMENTS:
            await _run_job()
        else:
            async with heygem_lock:
                await _run_job()
    finally:
        live_jobs.pop(task_code, None)


async def render_liveact_lipsync(
    audio_path: Path,
    transcript: str,
    notify: Callable[[dict[str, Any]], Awaitable[None]],
    segment: int = 0,
    final: bool = True,
) -> None:
    avatar = current_avatar(driver="image")
    if avatar is None:
        await notify(
            {
                "type": "lipsync.skipped",
                "segment": segment,
                "final": final,
                "engine": "image",
                "reason": "请先为图片驱动选择一张角色图片。",
            }
        )
        return
    if not LIVEACT_ENABLED:
        await notify(
            {
                "type": "lipsync.skipped",
                "segment": segment,
                "final": final,
                "engine": "image",
                "reason": "本次启动未启用图片驱动服务。",
            }
        )
        return
    if not await liveact_ready():
        await notify(
            {
                "type": "lipsync.skipped",
                "segment": segment,
                "final": final,
                "engine": "image",
                "reason": "图片驱动服务尚未就绪。",
            }
        )
        return

    task_code = uuid.uuid4().hex
    await notify(
        {
            "type": "lipsync.queued",
                "segment": segment,
                "final": final,
            "engine": "image",
            "task": task_code,
            "transcript": transcript,
        }
    )

    async with liveact_lock:
        output_path: Path | None = None
        failure: Exception | None = None
        try:
            async with httpx.AsyncClient(timeout=60) as client:
                with avatar.open("rb") as image_file, audio_path.open("rb") as audio_file:
                    response = await client.post(
                        f"{LIVEACT_URL}/start_stream",
                        data={
                            "task_id": task_code,
                            "main_prompt": (
                                "A person speaks naturally to the camera with subtle "
                                "facial expressions and gentle head movement."
                            ),
                            "prompt_json": "[]",
                            "fps": "24",
                            "stream_with_audio": "false",
                        },
                        files={
                            "img_file": (avatar.name, image_file, "image/png"),
                            "audio_file": (audio_path.name, audio_file, "audio/wav"),
                        },
                    )
                response.raise_for_status()
                submitted = response.json()
                if submitted.get("status") != "success":
                    raise RuntimeError(
                        submitted.get("message") or f"提交失败：{submitted}"
                    )

            await notify(
                {
                    "type": "lipsync.started",
                "segment": segment,
                "final": final,
                    "engine": "image",
                    "task": task_code,
                }
            )
            deadline = asyncio.get_running_loop().time() + LIVEACT_TIMEOUT_SECONDS
            async with httpx.AsyncClient(timeout=20) as client:
                while asyncio.get_running_loop().time() < deadline:
                    response = await client.get(
                        f"{LIVEACT_URL}/task_status/{task_code}"
                    )
                    response.raise_for_status()
                    data = response.json()
                    status = str(data.get("status", "")).lower()
                    await notify(
                        {
                            "type": "lipsync.progress",
                "segment": segment,
                "final": final,
                            "engine": "image",
                            "task": task_code,
                            "progress": {
                                "done": data.get("generated_chunks"),
                                "total": data.get("total_chunks"),
                            },
                            "message": data.get("message") or "正在生成口型",
                        }
                    )
                    if status == "finished" or (
                        data.get("is_done") and not data.get("error")
                    ):
                        output_path = resolve_liveact_result(
                            task_code,
                            data.get("final_video_path"),
                        )
                        if output_path is None:
                            output_path = await download_liveact_result(task_code)
                        if not await wait_for_stable_file(output_path):
                            raise RuntimeError(
                                "图片驱动输出视频尚未写入完成。"
                            )
                        break
                    if status in {"failed", "error"} or data.get("error"):
                        raise RuntimeError(
                            data.get("error")
                            or data.get("message")
                            or "图片驱动渲染失败。"
                        )
                    await asyncio.sleep(1)
                if output_path is None:
                    raise TimeoutError("图片驱动渲染超时。")
        except (
            httpx.HTTPError,
            OSError,
            RuntimeError,
            TimeoutError,
            ValueError,
        ) as error:
            failure = error

        if failure is not None:
            await notify(
                {
                    "type": "lipsync.error",
                "segment": segment,
                "final": final,
                    "engine": "image",
                    "task": task_code,
                    "message": str(failure),
                }
            )
            return
        if output_path is None:
            await notify(
                {
                    "type": "lipsync.error",
                "segment": segment,
                "final": final,
                    "engine": "image",
                    "task": task_code,
                    "message": "图片驱动没有返回成片。",
                }
            )
            return

        archived_path = archive_heygem_result(output_path, task_code)
        rendered_jobs[task_code] = archived_path
        await notify(
            {
                "type": "lipsync.done",
                "segment": segment,
                "final": final,
                "engine": "image",
                "task": task_code,
                "url": f"/media/result/{task_code}",
            }
        )


# 数字人开关。前端那个「数字人」按钮切的就是它——关掉之后不再提交渲染，
# 浏览器直接播语音管线推过来的 PCM，一轮从十几秒缩到两三秒。
#
# 存在 state.json 里而不是内存变量：内存变量一重启就回到"开"，
# 而前端那边记着"关"，于是界面显示关掉了、后台还在吭哧吭哧渲染。
# 现在以服务端为准，/api/config 会把它带给前端。
def lipsync_enabled() -> bool:
    value = read_state().get("lipsync_enabled")
    return True if value is None else bool(value)


def persist_lipsync_enabled(enabled: bool) -> None:
    state = read_state()
    state["lipsync_enabled"] = bool(enabled)
    write_state(state)


async def _sync_lipsync_engine_memory(enabled: bool) -> None:
    """通知原生 Ditto 引擎按开关动态加载或卸载显存模型（WSL2 HeyGem 不支持时静默忽略）。"""
    if not HEYGEM_ENABLED:
        return
    endpoint = f"{HEYGEM_URL.rstrip('/')}/{'load' if enabled else 'unload'}"
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(endpoint)
    except httpx.HTTPError:
        pass


@app.put("/api/lipsync-enabled")
async def update_lipsync_enabled(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None
    enabled = bool(payload.get("enabled", True))
    persist_lipsync_enabled(enabled)
    logger.info("数字人开关 -> %s", "开" if enabled else "关")
    if not enabled:
        # 关闭时立即同步完成子进程终止（<50ms），接口返回时显存即已彻底归零
        await _sync_lipsync_engine_memory(False)
    else:
        asyncio.create_task(_sync_lipsync_engine_memory(True))
    return {"ok": True, "enabled": enabled}


def _compress_scene_image(raw: bytes) -> str:
    """将用户上传的情境图缩放至长边 <= 1024px 并转为 JPEG Data URL，兼顾清晰度与速度。"""
    try:
        with Image.open(io.BytesIO(raw)) as img:
            img.load()
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            elif img.mode == "L":
                img = img.convert("RGB")
            max_edge = 1024
            if max(img.size) > max_edge:
                img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=85, optimize=True)
            b64 = base64.b64encode(out.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{b64}"
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"无法读取这张图片：{exc}") from exc


@app.post("/api/scene-image")
async def upload_scene_image(request: Request) -> dict[str, Any]:
    """接收一张情境图，静默发给当前多模态 API 理解环境，并挂入后续对话上下文。"""
    global _active_scene
    raw = await request.body()
    if not raw:
        raise HTTPException(status_code=400, detail="图片内容为空。")
    if len(raw) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片不能超过 15 MB。")

    provider = active_llm_provider()
    if provider is None or not provider.get("api_key"):
        raise HTTPException(status_code=503, detail="请先在设置中配置有效的语言模型 API Key。")

    data_url = await asyncio.to_thread(_compress_scene_image, raw)
    bridge_root = DSH_BRIDGE_URL.rstrip("/")
    if bridge_root.endswith("/v1"):
        bridge_root = bridge_root[:-3]
    vision_url = f"{bridge_root}/vision/scene"
    headers = {
        "Authorization": f"Bearer {provider.get('api_key', '')}",
        "Content-Type": "application/json",
        "X-Upstream-Base-Url": provider.get("base_url", ""),
    }
    try:
        async with httpx.AsyncClient(timeout=40.0) as client:
            resp = await client.post(
                vision_url,
                headers=headers,
                json={"image_data_url": data_url, "model": provider.get("model", "")},
            )
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"无法连接视觉理解服务：{exc}") from exc

    if resp.status_code >= 400:
        detail = ""
        try:
            detail = str(resp.json().get("detail") or "")
        except ValueError:
            detail = resp.text[:240]
        raise HTTPException(status_code=resp.status_code, detail=detail or "图片理解失败。")

    data = resp.json()
    summary = str(data.get("summary") or "").strip()
    if not summary:
        raise HTTPException(status_code=502, detail="模型没有返回画面理解内容。")

    scene_id = uuid.uuid4().hex[:10]
    _active_scene = {
        "id": scene_id,
        "summary": summary,
        "updated_at": time.time(),
        "used_turns": 0,
    }
    logger.info("已更新情境图（id=%s，%d 字）", scene_id, len(summary))
    return {"ok": True, "id": scene_id}


@app.delete("/api/scene-image")
async def clear_scene_image() -> dict[str, Any]:
    global _active_scene
    _active_scene = None
    return {"ok": True}


async def render_selected_lipsync(
    audio_path: Path,
    transcript: str,
    notify: Callable[[dict[str, Any]], Awaitable[None]],
    segment: int = 0,
    final: bool = True,
) -> None:
    if not lipsync_enabled():
        # 纯对话模式：前端已经在播声音了，这里什么都不做，
        # 连 skipped 事件都不发——发了前端会以为"本该有口型但失败了"。
        return
    await render_heygem_lipsync(audio_path, transcript, notify, segment=segment, final=final)


@app.websocket("/ws/chat")
async def chat_socket(client: WebSocket) -> None:
    await client.accept()
    client_id = str(client.query_params.get("client_id", "")).strip()[:128]
    claimed, displaced = await claim_chat_client(client, client_id)
    if not claimed:
        await client.close(code=4001, reason="A newer browser tab owns the voice session")
        return
    if displaced is not None:
        with suppress(Exception):
            await displaced.close(
                code=4001,
                reason="Voice session moved to a newer browser tab",
            )

    # 新会话开始：把当前等级定格，并让下一次请求带上一句"你们处到哪一步了"。
    # 注意它走的是 prompt 前缀不是人设——人设一变 DSH 就重启，记忆会跟着没。
    current_affinity().begin_session()
    mark_affinity_opening()

    send_lock = asyncio.Lock()
    render_tasks: set[asyncio.Task[None]] = set()
    cancelled = False
    media_turn = ""

    async def notify(payload: dict[str, Any]) -> None:
        async with send_lock:
            await client.send_json(payload)

    try:
        if not await wait_for_realtime_slot():
            await notify(
                {
                    "type": "gateway.error",
                    "message": "声音会话仍在释放，请稍后重试。",
                }
            )
            await client.close(code=1013, reason="Realtime session slot is busy")
            return

        async with websockets.connect(
            REALTIME_URL,
            additional_headers=[("Authorization", "Bearer local")],
            max_size=2**24,
        ) as upstream:
            first = json.loads(await asyncio.wait_for(upstream.recv(), timeout=15))
            await upstream.send(json.dumps(system_prompt_update_event(current_system_prompt()), ensure_ascii=False))
            await notify(first)

            async def browser_to_realtime() -> None:
                nonlocal cancelled
                while True:
                    message = await client.receive_json()
                    message_type = message.get("type")
                    if message_type == "system.prompt.set":
                        try:
                            prompt = normalize_system_prompt(current_system_prompt())
                        except ValueError as error:
                            await notify(
                                {
                                    "type": "gateway.error",
                                    "message": str(error),
                                }
                            )
                            continue
                        await upstream.send(
                            json.dumps(
                                system_prompt_update_event(prompt),
                                ensure_ascii=False,
                            )
                        )
                        await notify(
                            {
                                "type": "system.prompt.changed",
                                "characters": len(prompt),
                            }
                        )
                    elif message_type == "user.text":
                        text = str(message.get("text", "")).strip()
                        if not text:
                            continue
                        for task in tuple(render_tasks):
                            task.cancel()
                        await upstream.send(
                            json.dumps(
                                {
                                    "type": "conversation.item.create",
                                    "item": {
                                        "id": f"msg_{uuid.uuid4().hex}",
                                        "type": "message",
                                        "role": "user",
                                        "content": [{"type": "input_text", "text": text}],
                                    },
                                },
                                ensure_ascii=False,
                            )
                        )
                        await upstream.send(json.dumps({"type": "response.create"}))
                    elif message_type in {
                        "input_audio_buffer.append",
                        "input_audio_buffer.commit",
                        "input_audio_buffer.clear",
                        "response.cancel",
                    }:
                        if message_type == "response.cancel":
                            cancelled = True
                            for task in tuple(render_tasks):
                                task.cancel()
                            if message.get("playback_only"):
                                continue
                        await upstream.send(json.dumps(message))

            async def realtime_to_browser() -> None:
                nonlocal cancelled, media_turn
                response_audio = bytearray()
                cues: list[dict[str, Any]] = []
                transcript_parts: list[str] = []
                segment_index = 0
                sentence_flush_task: asyncio.Task[None] | None = None
                # Older pipelines lack an explicit audio boundary event.
                SENTENCE_GAP_SECONDS = 0.28
                MIN_SENTENCE_PCM_BYTES = int(SAMPLE_RATE * 2 * 0.8)  # 至少 0.8 秒避免过短零碎段

                def cancel_sentence_flush() -> None:
                    nonlocal sentence_flush_task
                    if sentence_flush_task is not None and not sentence_flush_task.done():
                        sentence_flush_task.cancel()
                    sentence_flush_task = None

                def dispatch_segment(
                    pcm: bytes,
                    text: str,
                    final: bool,
                    explicit_segment: int | None = None,
                ) -> None:
                    """把一段完整标点句的音频丢去渲染口型，不阻塞音频流继续往下收。"""
                    nonlocal segment_index
                    if not pcm:
                        return
                    seg = segment_index if explicit_segment is None else explicit_segment
                    turn_id = uuid.uuid4().hex
                    audio_path = save_response_audio(pcm, turn_id)
                    owner = media_turn
                    segment_cues = cues.copy()
                    cues.clear()
                    async def publish(payload):
                        if not cancelled and owner == media_turn:
                            if payload.get("type") == "lipsync.done":
                                payload = {**payload, "cues": segment_cues}
                            await notify({**payload, "media_turn": owner})
                    task = asyncio.create_task(
                        render_selected_lipsync(
                            audio_path, text, publish,
                            segment=seg, final=final,
                        )
                    )
                    render_tasks.add(task)
                    task.add_done_callback(render_tasks.discard)
                    segment_index = seg + 1

                def schedule_sentence_flush() -> None:
                    nonlocal sentence_flush_task
                    cancel_sentence_flush()

                    async def _flush_after_gap() -> None:
                        await asyncio.sleep(SENTENCE_GAP_SECONDS)
                        if not cancelled and len(response_audio) >= MIN_SENTENCE_PCM_BYTES:
                            chunk = bytes(response_audio)
                            response_audio.clear()
                            dispatch_segment(chunk, "", final=False)

                    sentence_flush_task = asyncio.create_task(_flush_after_gap())

                while True:
                    event = json.loads(await upstream.recv())
                    event_type = event.get("type", "")
                    if event_type == "response.created":
                        cancelled = False
                        media_turn = uuid.uuid4().hex
                        event["media_turn"] = media_turn
                        for task in tuple(render_tasks):
                            task.cancel()
                        cancel_sentence_flush()
                        response_audio.clear()
                        cues.clear()
                        transcript_parts.clear()
                        segment_index = 0
                    elif cancelled and event_type.startswith("response."):
                        cancel_sentence_flush()
                        response_audio.clear()
                        continue
                    elif event_type == "input_audio_buffer.speech_started":
                        if render_tasks or response_audio:
                            cancel_sentence_flush()
                            response_audio.clear()
                            cues.clear()
                            transcript_parts.clear()
                            segment_index = 0
                            for task in tuple(render_tasks):
                                task.cancel()
                        await notify(event)
                        continue
                    elif event_type == "response.done" and (event.get("response") or {}).get("status") == "cancelled":
                        cancel_sentence_flush()
                        response_audio.clear()
                        cues.clear()
                        transcript_parts.clear()
                        segment_index = 0
                        for task in tuple(render_tasks):
                            task.cancel()
                        await notify(event)
                        await notify({"type": "lipsync.cancelled", "media_turn": media_turn})
                        continue
                    elif event_type == "response.audio.sentence_end":
                        cancel_sentence_flush()
                        if STREAM_SEGMENTS and lipsync_enabled() and len(response_audio) >= MIN_SENTENCE_PCM_BYTES:
                            dispatch_segment(bytes(response_audio), "", final=False)
                            response_audio.clear()
                        continue
                    elif event_type in ("response.output_audio.delta", "response.audio.delta"):
                        delta = event.get("delta", "")
                        if delta and lipsync_enabled():
                            sentence = event.get("sentence_text")
                            if sentence:
                                cues.append({"start": len(response_audio) / (2 * SAMPLE_RATE), "text": sentence})
                            response_audio.extend(base64.b64decode(delta))
                            if STREAM_SEGMENTS and not cues:
                                schedule_sentence_flush()
                    elif event_type in (
                        "response.output_audio_transcript.done",
                        "response.audio_transcript.done",
                    ):
                        text = event.get("transcript", "")
                        if text:
                            transcript_parts.append(text)

                    await notify(event)

                    if event_type == "response.done":
                        cancel_sentence_flush()
                    if event_type == "response.done" and not lipsync_enabled():
                        response_audio.clear()
                        cues.clear()
                        continue
                    if event_type == "response.done" and response_audio:
                        seg = segment_index if STREAM_SEGMENTS else 0
                        dispatch_segment(
                            bytes(response_audio),
                            "".join(transcript_parts).strip(),
                            final=True,
                            explicit_segment=seg,
                        )
                        response_audio = bytearray()
                        transcript_parts = []
                        segment_index = 0
                    elif event_type == "response.done" and segment_index > 0:
                        # 前面分段已经把全部音频发出去了，告知前端最后一个有效段号
                        await notify(
                            {
                                "type": "lipsync.turn_end",
                                "media_turn": media_turn,
                                "last_segment": segment_index - 1,
                            }
                        )
                        segment_index = 0
                    elif event_type == "response.done":
                        await notify(
                            {
                                "type": "lipsync.skipped",
                                "segment": 0,
                                "final": True,
                                "engine": current_avatar_driver(),
                                "reason": "本轮没有收到可用于口型的声音。",
                            }
                        )
                        segment_index = 0

            await run_bidirectional(browser_to_realtime(), realtime_to_browser())
    except WebSocketDisconnect:
        pass
    except (OSError, asyncio.TimeoutError, websockets.ConnectionClosed) as error:
        with suppress(Exception):
            await notify({"type": "gateway.error", "message": str(error)})
    finally:
        await release_chat_client(client)
        for task in render_tasks:
            task.cancel()
        if render_tasks:
            await asyncio.gather(*render_tasks, return_exceptions=True)
        with suppress(Exception):
            await client.close()


app.mount("/", StaticFiles(directory=STATIC_ROOT, html=True), name="static")
