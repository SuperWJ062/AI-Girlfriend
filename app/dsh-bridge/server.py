"""把 DSH 包装成 OpenAI 兼容端点，给整合包当"有记忆的大脑"。

为什么是这个形状：
  整合包自己已经有一层 LLM 代理（ui/server.py 的 /api/llm/v1/chat/completions），
  它按 heygem-data/llm-provider.json 里的 base_url 转发。所以只要我们在本地
  提供一个 /v1/chat/completions，把 llm-provider 指过来，**他的前端和语音管线
  一行都不用改**，就能换成 DSH 驱动。

  上一版是走 DSH 插件让 DSH 当编排器，那样会和他的 UI 抢对话主循环。
  这一版 DSH 只当"模型"，主循环还在他手里，职责干净。

记忆：
  DSH 的会话是持久的，同一个 session_id 续着聊，上下文由 DSH 自己管理和压缩，
  不受这边 chat_size 的限制。session id 存在 dsh-bridge/session.json 里，
  完成一轮才更新检查点；重启从有效历史恢复，恢复失败暂停对话。POST /reset 明确重置。

密钥与上游：
  用户在整合包的设置面板里维护一张提供方列表（DeepSeek / Kimi / 智谱 …），
  每个存自己的 Base URL、API Key、模型。他的代理把当前启用的那个拆成：
      Authorization: Bearer <key>
      X-Upstream-Base-Url: <厂商地址>
      body.model: <模型名>
  我们照单全收去开 DSH。所以密钥只在整合包那边存一份，不必落到我们的
  config.json 里；config.json 只作为命令行/离线场景的兜底。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

from memory import read_json, write_json, recovery_candidates, commit_session
from long_term_memory import MemoryStore, LocalEmbeddings
from realtime_context import WeatherCache, build_realtime_context
from concurrent.futures import ThreadPoolExecutor

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("dsh-bridge")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.json"
SESSION_PATH = Path(os.getenv("DSH_SESSION_PATH", str(HERE / "session.json")))
PERSONA_PATCH = Path(os.getenv("DSH_PERSONA_PATH", str(HERE / "persona.cordis.yml")))

app = FastAPI(title="DSH bridge")

_DEFAULT_CHAR_ID = "xiaoman"
_CHAR_ID_SAFE_RE = re.compile(r"[^a-zA-Z0-9_-]+")

_harness = None
_harness_key: tuple[str, str, str, str, str, str] | None = None   # (provider, base_url, api_key, model, persona指纹, char_id)
_harness_lock = threading.Lock()
_run_lock = threading.Lock()   # DSH 会话是有状态的，同一时刻只能有一个 run
_cfg: dict[str, Any] = {}
_active_session_id = ""
_active_char_id = _DEFAULT_CHAR_ID
_memory_error = ""
_store = None
_stores: dict[str, MemoryStore] = {}
_embeddings: LocalEmbeddings | None = None
_weather_cache: WeatherCache | None = None
_index_lock = threading.Lock()
_memory_jobs = ThreadPoolExecutor(max_workers=1, thread_name_prefix="memory-index")
_index_error = ""


def normalize_char_id(raw: str | None) -> str:
    cleaned = _CHAR_ID_SAFE_RE.sub("", str(raw or "").strip())
    return cleaned or _DEFAULT_CHAR_ID


def char_id_from_request(request: Request) -> str:
    return normalize_char_id(request.headers.get("x-character-id"))


def base_dsh_home() -> Path:
    return Path(_cfg.get("dsh_home") or (HERE / "dsh-home"))


def char_dsh_home(char_id: str = _DEFAULT_CHAR_ID) -> Path:
    cid = normalize_char_id(char_id)
    root = base_dsh_home()
    if cid == _DEFAULT_CHAR_ID:
        return root
    sub = root / "characters" / cid
    sub.mkdir(parents=True, exist_ok=True)
    src_profiles = root / "profiles"
    dst_profiles = sub / "profiles"
    if src_profiles.is_dir() and not dst_profiles.exists():
        try:
            shutil.copytree(src_profiles, dst_profiles, dirs_exist_ok=True)
        except OSError:
            logger.warning("复制 DSH profiles 到角色目录失败：%s", sub)
    return sub


def char_session_path(char_id: str = _DEFAULT_CHAR_ID) -> Path:
    cid = normalize_char_id(char_id)
    if cid == _DEFAULT_CHAR_ID:
        return SESSION_PATH
    return char_dsh_home(cid) / "session.json"


def shared_embeddings() -> LocalEmbeddings:
    global _embeddings
    if _embeddings is None:
        model = HERE.parent.parent / "AI-Girlfriend-Models/memory/multilingual-e5-small"
        _embeddings = LocalEmbeddings(model)
    return _embeddings


def weather_cache() -> WeatherCache:
    global _weather_cache
    if _weather_cache is None:
        city = str(_cfg.get("weather_city") or "天津市").strip() or "天津市"
        lat = _cfg.get("weather_latitude", 39.1256 if city in ("天津", "天津市") else None)
        lon = _cfg.get("weather_longitude", 117.1909 if city in ("天津", "天津市") else None)
        ttl = float(_cfg.get("weather_refresh_seconds") or 1200)
        _weather_cache = WeatherCache(city=city, latitude=lat, longitude=lon, ttl_seconds=ttl)
    return _weather_cache


def realtime_context_text() -> str:
    return build_realtime_context(weather_cache())


@app.on_event("startup")
def warm_memory():
    weather_cache().trigger_refresh_async()
    def warm():
        global _index_error
        try:
            shared_embeddings().encode(["记忆检索准备"])
            update_memory_index(None, _DEFAULT_CHAR_ID)
        except Exception:
            _index_error = "语义检索模型暂不可用；聊天与事实记忆仍可使用。"
    _memory_jobs.submit(warm)


def long_term_store(char_id: str = _DEFAULT_CHAR_ID):
    cid = normalize_char_id(char_id)
    if cid == _DEFAULT_CHAR_ID and _store is not None:
        return _store
    store = _stores.get(cid)
    if store is None:
        home = char_dsh_home(cid)
        home.mkdir(parents=True, exist_ok=True)
        store = MemoryStore(home / "long-term-memory.sqlite", shared_embeddings())
        _stores[cid] = store
    return store


def update_memory_index(provider, char_id: str = _DEFAULT_CHAR_ID):
    global _index_error
    if not _index_lock.acquire(blocking=False):
        return
    try:
        store = long_term_store(char_id)
        errors = []
        try:
            while store.index_pending():
                pass
        except Exception:
            errors.append("历史索引暂未完成")
        if provider:
            try:
                store.extract_pending(provider)
            except Exception:
                errors.append("事实整理暂未完成")
        _index_error = "；".join(errors)
    except Exception:
        _index_error = "长期记忆整理暂未完成，聊天记录已保留，下次会重试。"
        logger.warning("长期记忆整理失败", exc_info=False)
    finally:
        _index_lock.release()


@app.get("/memory")
def list_memories(request: Request):
    store = long_term_store(char_id_from_request(request))
    return {"facts": store.facts(), "stats": store.stats(), "message": _index_error}


class FactInput(BaseModel):
    key: str
    value: str


@app.post("/memory/facts")
def save_memory(fact: FactInput, request: Request):
    try:
        long_term_store(char_id_from_request(request)).save_fact(
            fact.key, fact.value, manual=True, quote="用户在记忆面板确认"
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True}


@app.delete("/memory/facts/{identifier}")
def delete_memory(identifier: int, request: Request):
    long_term_store(char_id_from_request(request)).delete_fact(identifier)
    return {"ok": True}


@app.get("/memory/search")
def search_memories(q: str, request: Request):
    if not q.strip() or len(q) > 500:
        raise HTTPException(422, "搜索内容需为 1–500 字")
    return {"results": long_term_store(char_id_from_request(request)).search(q)}


def load_config() -> dict[str, Any]:
    """配置优先级：环境变量 > config.json > 默认值。"""
    cfg: dict[str, Any] = {
        "provider": "deepseek-official",
        "model": "deepseek-v4-flash",
        "base_url": "",
        "api_key": "",
        "dsh_home": str(HERE / "dsh-home"),
        "profile": "sdk",
        "cwd": str(HERE / "workspace"),
        "max_tokens": None,
        "request_timeout_seconds": 180.0,
        "weather_city": "天津市",
        "weather_latitude": 39.1256,
        "weather_longitude": 117.1909,
        "weather_refresh_seconds": 1200,
    }
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("config.json 读不了（%s），用默认值", exc)
    for key, env in (
        ("provider", "DSH_PROVIDER"),
        ("model", "DSH_MODEL"),
        ("base_url", "DSH_BASE_URL"),
        ("api_key", "DSH_API_KEY"),
        ("dsh_home", "DSH_HOME"),
        ("profile", "DSH_PROFILE"),
        ("weather_city", "DSH_WEATHER_CITY"),
    ):
        value = os.getenv(env, "").strip()
        if value:
            cfg[key] = value
    return cfg


def _read_session_state(char_id: str | None = None) -> dict[str, Any]:
    cid = normalize_char_id(char_id or _active_char_id)
    try:
        return read_json(char_session_path(cid))
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "记忆索引无法读取，已暂停对话以保护历史。") from exc


def seed_path(char_id: str | None = None) -> Path:
    cid = normalize_char_id(char_id or _active_char_id)
    return char_dsh_home(cid) / "companion-seed.json"


def memory_status() -> dict:
    if _memory_error:
        return {"status": "error", "message": _memory_error}
    if not _active_session_id:
        return {"status": "pending", "message": "下次对话时检查并恢复历史"}
    try:
        status = read_json(seed_path())
        if status.get("target") != _active_session_id:
            raise ValueError("recovery acknowledgement mismatch")
        return status
    except (OSError, ValueError):
        return {"status": "error", "message": "无法确认记忆恢复状态，已暂停对话"}


def require_memory_ready() -> dict:
    status = memory_status()
    if status.get("status") not in ("ready", "restored", "fresh"):
        raise HTTPException(503, status.get("message") or "历史恢复失败，已暂停对话，原记录仍保留。")
    return status


def current_session_id() -> str:
    return _active_session_id or str(_read_session_state().get("session_id") or "")


def close_harness() -> None:
    global _harness, _harness_key
    harness, _harness = _harness, None
    _harness_key = None
    if harness is not None:
        harness.close()


def get_harness(
    api_key: str = "",
    model: str = "",
    persona: str = "",
    base_url: str = "",
    char_id: str = _DEFAULT_CHAR_ID,
):
    """懒启动，并在凭据/模型/角色变化时重建。"""
    global _harness, _harness_key, _active_session_id, _active_char_id, _memory_error

    cid = normalize_char_id(char_id)
    provider = _cfg["provider"]
    base_url = base_url or _cfg.get("base_url") or ""
    key = api_key or _cfg.get("api_key") or ""

    name = model if model.lower() not in ("", "dsh", "local", "default") else ""
    name = name or _cfg.get("model") or ""
    if not key:
        raise HTTPException(503, "还没有 API Key：在整合包设置里选「三方 API」并填写，或在 dsh-bridge/config.json 里配置。")

    persona_mark = hashlib.sha1(persona.encode("utf-8")).hexdigest()[:12] if persona else ""
    signature = (provider, base_url, key, name, persona_mark, cid)
    if _harness is not None and _harness_key == signature:
        return _harness

    with _harness_lock:
        if _harness is not None and _harness_key == signature:
            return _harness
        if _harness is not None:
            logger.info("模型/凭据/角色或人设有变，重启 DSH (char=%s)", cid)
            try:
                _harness.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                logger.exception("旧 DSH 关闭失败，继续新建")
            _harness = None

        from deepseek_harness import DeepSeekHarness

        dsh_home_path = char_dsh_home(cid)
        Path(_cfg["cwd"]).mkdir(parents=True, exist_ok=True)
        dsh_home_path.mkdir(parents=True, exist_ok=True)

        kwargs: dict[str, Any] = {
            "provider": provider,
            "model": name,
            "api_key": key,
            "cwd": _cfg["cwd"],
            "dsh_home": str(dsh_home_path),
            "profile": _cfg["profile"],
        }
        if base_url:
            kwargs["base_url"] = base_url
        if _cfg.get("max_tokens"):
            kwargs["max_tokens"] = int(_cfg["max_tokens"])
        if _cfg.get("request_timeout_seconds"):
            kwargs["request_timeout_seconds"] = float(_cfg["request_timeout_seconds"])

        if persona:
            kwargs["patches"] = (str(write_persona_patch(persona)),)

        _memory_error = ""
        _active_char_id = cid
        _active_session_id = "companion-" + uuid.uuid4().hex[:12]
        candidates = recovery_candidates(_read_session_state(cid))
        write_json(seed_path(cid), {
            "target": _active_session_id,
            "candidates": candidates,
            "status": "pending",
        })
        candidate_harness = DeepSeekHarness(**kwargs)
        try:
            candidate_harness.__enter__()
            require_memory_ready()  # Missing/failed plugin must not silently lose history.
        except Exception as exc:
            candidate_harness.close()
            _memory_error = "历史恢复未完成，已暂停对话，原记录仍保留。"
            raise HTTPException(503, _memory_error) from exc
        _harness = candidate_harness
        _harness_key = signature
        logger.info("DSH 就绪 (char=%s)，记忆状态=%s", cid, memory_status().get("status"))
    return _harness


def run_with_session(harness, prompt: str, char_id: str = _DEFAULT_CHAR_ID):
    global _memory_error
    cid = normalize_char_id(char_id)
    session_id = current_session_id()
    try:
        require_memory_ready()
        result = harness.run(prompt, session_id=session_id)
        recovery = require_memory_ready()
        if not (result.final_response or "").strip():
            raise HTTPException(502, "模型没有返回内容，本轮未更新记忆检查点。")
        if recovery.get("status") == "ready":
            raise HTTPException(503, "历史尚未接入新会话，已暂停对话。")
        positions = [event["seq"] for event in result.events if type(event.get("seq")) is int]
        if not positions:
            raise HTTPException(503, "无法确认对话保存边界，本轮未更新记忆检查点。")
        commit_session(char_session_path(cid), session_id, recovery, max(positions) + 1)
        return session_id, result
    except Exception:
        # A failed/in-flight turn cannot become the next recovery checkpoint.
        _memory_error = "本轮对话未完成；下次对话将重新检查最近的有效历史。"
        close_harness()
        raise


# ---- OpenAI 兼容层 ----

class ChatMessage(BaseModel):
    role: str
    content: Any = ""


class ChatRequest(BaseModel):
    model: str | None = None
    messages: list[ChatMessage] = []
    companion_context: str = ""
    visual_context: str = ""
    self_appearance: str = ""
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None


class VisionSceneRequest(BaseModel):
    image_data_url: str
    model: str | None = None
    mode: str = "scene"


_VISION_SCENE_PROMPT = (
    "你是一个幕后视觉观察员。请用 80 到 150 字，客观、简洁地记下这张照片里的真实环境与细节，"
    "供对话角色作为“亲眼看到的画面背景”使用。重点记录：空间/地点类型、光线与色调氛围、"
    "主要陈设与物品细节、人物状态或穿着（如果有）。不要写“这张图片展示了”或分析用户意图，直接写观察笔记。"
)

_VISION_SELF_PROMPT = (
    "你是一个幕后形象记录员。请用 60 到 120 字，用客观平实的中文描述画面中人物此刻的外貌特征、胖瘦体型轮廓、"
    "发型发色、眼镜/耳饰等配饰、身上穿的衣服颜色与款式，以及所处的光线环境。"
    "不要写客套开头，直接精炼列出外貌和穿搭事实，供角色知晓自己此刻在视频镜头里的样子。"
)

APPEARANCE_PROMPT_FILE = HERE.parent / "config" / "avatar_appearance.txt"

# 只有当用户本轮话语提到外貌、穿搭、身高、胖瘦、身材或身体部位时，才按需读取自身外貌与身体档案
_SELF_APPEARANCE_TRIGGER = re.compile(
    r"(长什么样|长啥样|长得|长相|颜值|外貌|外形|模样|样子|漂亮|好看|可爱|性感|气质|"
    r"穿的?什么|穿了什么|穿啥|衣服|穿搭|穿着|背心|吊带|裙子|上衣|裤子|袜子|睡衣|内衣|"
    r"眼镜|耳环|耳钉|耳饰|项链|首饰|头发|发型|刘海|发色|"
    r"身高|多高|个子|几米|厘米|cm|体重|多重|几斤|公斤|kg|胖|瘦|微胖|苗条|丰满|骨感|"
    r"身材|体型|三围|罩杯|胸|腰|屁股|臀|腿|脚|手|肩膀|锁骨|脖子|脸|眼睛|鼻子|嘴唇|皮肤|雀斑)"
    ,
    re.IGNORECASE,
)


def load_self_appearance_if_needed(user_prompt: str, fallback: str = "") -> str:
    """按需触发：仅当用户提到自身外貌/穿着/身材/身体部位时，才读取 avatar_appearance.txt。"""
    if not _SELF_APPEARANCE_TRIGGER.search(user_prompt or ""):
        return ""
    if APPEARANCE_PROMPT_FILE.exists():
        try:
            text = APPEARANCE_PROMPT_FILE.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
    return (fallback or "").strip()


@app.post("/vision/scene")
def vision_scene(req: VisionSceneRequest, request: Request) -> dict[str, Any]:
    """静默调用当前上游多模态 API，将用户发送的图片提炼为简明环境观察笔记。"""
    data_url = (req.image_data_url or "").strip()
    if not data_url.startswith("data:image/"):
        raise HTTPException(400, "请提供有效的图片数据。")

    auth = request.headers.get("authorization", "")
    api_key = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    if api_key in ("local", "dsh-local"):
        api_key = ""
    api_key = api_key or _cfg.get("api_key") or ""
    if not api_key:
        raise HTTPException(503, "还没有配置 API Key，无法理解图片。")

    base_url = (
        request.headers.get("x-upstream-base-url", "").strip()
        or _cfg.get("base_url")
        or "https://api.deepseek.com/v1"
    ).rstrip("/")
    model_name = (req.model or "").strip()
    if model_name.lower() in ("", "dsh", "local", "default"):
        model_name = _cfg.get("model") or "deepseek-flash"

    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    prompt_text = _VISION_SELF_PROMPT if (req.mode or "").strip().lower() == "self" else _VISION_SCENE_PROMPT
    payload: dict[str, Any] = {
        "model": model_name,
        "max_tokens": 1024,
        "temperature": 0.2,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt_text},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
    }
    if "deepseek" in base_url.lower() or "deepseek" in model_name.lower():
        payload["thinking"] = {"type": "disabled"}
    t0 = time.time()
    try:
        resp = httpx.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=35.0,
        )
        # 若上游不支持 thinking 字段返回 400，自动去掉该字段重试一次
        if resp.status_code == 400 and "thinking" in payload:
            payload.pop("thinking", None)
            resp = httpx.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=35.0,
            )
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"视觉理解请求失败：{exc}") from exc

    if resp.status_code >= 400:
        detail = resp.text[:300]
        raise HTTPException(
            502,
            f"当前模型（{model_name}）暂不支持视觉输入或接口报错（HTTP {resp.status_code}）：{detail}",
        )

    try:
        body = resp.json()
        choice = (body.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        summary = str(message.get("content") or "").strip()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"视觉响应解析失败：{exc}") from exc

    if not summary:
        raise HTTPException(502, "视觉模型返回了空内容。")

    logger.info("情境图理解完成（model=%s，%.1fs，%d 字）", model_name, time.time() - t0, len(summary))
    return {"ok": True, "summary": summary, "model": model_name}


def _text_of(content: Any) -> str:
    """OpenAI 的 content 可能是字符串，也可能是分段数组。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in (None, "text", "input_text"):
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return str(content or "")


# 语音管线会在真正的用户消息后面追加一条语言指令
# （base_openai_compatible_language_model.py:568
#  `Please reply to my message in {lang}.`）。
# 如果按"取最后一条 user"来读，读到的就是这句指令，用户真正说的话被丢掉，
# 于是她会回"回中文没问题……倒是你，到现在还什么都没说"。
# 这类附加指令要识别出来并跳过。
_APPENDED_INSTRUCTIONS = (
    "please reply to my message in ",
    "please respond in ",
)


def _is_appended_instruction(text: str) -> bool:
    low = text.strip().lower()
    return any(low.startswith(prefix) for prefix in _APPENDED_INSTRUCTIONS)


def split_messages(messages: list[ChatMessage]) -> tuple[str, str]:
    """拆出 (人设, 这一轮用户真正说的话)。

    历史不用重传：DSH 自己按 session_id 记着上下文，重传反而会和它的记忆打架、
    白烧 token。

    "最后一条 user" 不一定是用户说的话——语音路会在后面追加语言指令，
    所以从后往前找第一条**不是附加指令**的 user 消息。
    """
    system = "\n\n".join(
        p for p in (_text_of(m.content).strip() for m in messages if m.role == "system") if p
    )

    last_user = ""
    skipped: list[str] = []
    for m in reversed(messages):
        if m.role != "user":
            continue
        text = _text_of(m.content).strip()
        if not text:
            continue
        if _is_appended_instruction(text):
            skipped.append(text)
            continue
        last_user = text
        break

    if not last_user:
        raise HTTPException(400, "messages 里没有用户消息（只有附加指令）")

    # 语言指令本身是有用的（决定用哪种语言回），附回到句尾而不是丢掉
    # 附加语言提示不是用户事实，也不能成为新一轮问题。
    return system, last_user


_VOICE_RULES_BLOCK = re.compile(
    r"\n+## Voice Rules\r?\n- Keep replies brief by default:.*?"
    r"\r?\n- If unsure whether a tool is needed, just speak\.", re.DOTALL
)


def persona_for_output_mode(persona: str, mode: str) -> str:
    """保留角色自己的篇幅和语气，只替换语音管线附加的通用工具说明。"""
    stable = _VOICE_RULES_BLOCK.sub("", persona)
    policy = (
        "【通话表达】\n按角色设定和对话示例的语气、称呼、分寸和篇幅接话。"
        "只输出说出口的台词，用自然标点，不写动作旁白。"
        "没规定篇幅时，日常闲聊一两句就好，简单招呼可以只回几个字，需要时再展开。"
        "接住对方刚说的具体事情，不必每轮都复述、安慰、给建议或反问。"
        "不要杜撰双方的共同经历。当前人设决定身份、称呼和所处场景。"
        "若旧回复与当前人设冲突，忽略旧回复中的角色、称呼和场景，不主动续演。"
    )
    if mode != "voice-only":
        policy += "数字人单轮最多七十二个字符（含标点），在限额内把话说完整。"
    return stable.rstrip() + "\n\n" + policy


def spoken_text_for_mode(text: str, mode: str) -> str:
    """数字人最终保险：模型偶尔越界时也不提交超长口型任务。"""
    cleaned = text.strip()
    if mode != "digital-human" or len(cleaned) <= 72:
        return cleaned
    clipped = cleaned[:72]
    cut = max(clipped.rfind(mark) for mark in "。！？；!?;")
    return clipped[:cut + 1] if cut >= 16 else clipped


def write_persona_patch(persona: str) -> Path:
    """把人设写成 DSH 的配置补丁。

    为什么不能只在每轮 prompt 里塞一段 <persona>：
      DSH 不是纯聊天模型，它是个带工具和工作区的 agent，有自己的系统提示和身份。
      实测它会用那个身份回答——问"听得到我说话吗"，它答"刚才在改一段对话，
      删了又加回来"，那是它把工作区里的动静当成自己刚才在做的事。
      prompt 里的一段文本压不住系统提示层面的身份。

    正确的入口是覆盖 system-prompt 那一行的配置。它出厂长这样：
      personaPrefix: You are a coding agent powered by the {{model}} model.
      personaSuffix: Your working directory is {{cwd}}.
    —— "编码 agent" 和 "你的工作目录是" 就是从这儿来的。

    四个开关一起用才干净：
      personaPrefix          换成用户的人设
      personaSuffix          清空，去掉"工作目录"那句
      includeHarnessIdentity 关掉写死的 DeepSeek Harness 身份
      includeRuntimeContext  关掉运行时上下文快照，"刚才在改一段对话"就是它漏的

    （注意不能用 insert 新加一行 @deepseek-ai/dsh-persona：profile 里已经注册过
     deployment:persona-prefix 这个段落，重复注册会直接启动失败。）

    人设来自整合包设置面板里那个 System Prompt 框（他已经有 PUT /api/system-prompt），
    每轮请求都会随 messages 带过来，变了就重写补丁并重启 DSH。
    """
    # 模板里的 {{variable}} 是严格解析的，用户人设里出现 {{ 会让整个配置加载失败。
    # 人设是自然语言，没有理由带模板语法，直接转义掉最安全。
    safe = persona.replace("{{", "｛｛").replace("}}", "｝｝")

    body = {
        "id": "system-prompt",
        "config": {
            "personaPrefix": safe,
            "personaSuffix": "",
            "includeHarnessIdentity": False,
            "includeRuntimeContext": False,
        },
    }
    # JSON 是 YAML 的子集，用 json.dumps 省掉多行文本的转义烦恼
    PERSONA_PATCH.write_text(
        "# 由 dsh-bridge 自动生成，内容来自整合包设置面板里的人设，请勿手工编辑。\n"
        + json.dumps([body], ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )
    return PERSONA_PATCH


def _completion_payload(text: str, model: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-" + uuid.uuid4().hex[:16],
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def _spoken_segments(text: str, target: int = 90) -> list[str]:
    """把相邻句子合并成约 target 字的语音段，并始终优先在标点处结束。"""
    sentences: list[str] = []
    buffer = ""
    for character in text:
        buffer += character
        if character in "。！？；!?;\n":
            if buffer.strip():
                sentences.append(buffer)
            buffer = ""
    if buffer:
        sentences.append(buffer)

    segments: list[str] = []
    current = ""
    for sentence in sentences:
        candidate = current + sentence
        # 60–120 字是 90 字附近的自然浮动；单句超过 120 时保留完整句子。
        if current and len(current) >= 60 and len(candidate) > 120:
            segments.append(current)
            current = sentence
        elif current and len(candidate) > target and abs(len(current) - target) <= abs(len(candidate) - target):
            segments.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        segments.append(current)
    return segments


def _sse_chunks(text: str, model: str) -> Iterator[str]:
    """将完整回复按约 90 字的标点段转换为兼容 SSE。"""
    cid = "chatcmpl-" + uuid.uuid4().hex[:16]
    created = int(time.time())

    def frame(delta: dict[str, Any], finish: str | None = None) -> str:
        body = {
            "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return "data: " + json.dumps(body, ensure_ascii=False) + "\n\n"

    yield frame({"role": "assistant", "content": ""})
    for segment in _spoken_segments(text):
        yield frame({"content": segment})
    yield frame({}, finish="stop")
    yield "data: [DONE]\n\n"


@app.get("/health")
def health() -> dict:
    return {
        "ok": memory_status().get("status") != "error",
        "memory": memory_status(),
        "started": _harness is not None,
        "provider": _cfg.get("provider"),
        "model": _harness_key[3] if _harness_key else _cfg.get("model"),
        "session_id": current_session_id(),
        # key 平时由整合包设置面板随请求带过来，这里只报告当前是否已经握到一个
        "has_api_key": bool((_harness_key[2] if _harness_key else "") or _cfg.get("api_key")),
        "key_source": "设置面板" if (_harness_key and _harness_key[2] and _harness_key[2] != _cfg.get("api_key")) else ("config.json" if _cfg.get("api_key") else "未配置"),
        "realtime_context": realtime_context_text(),
    }


@app.get("/v1/models")
def models() -> dict:
    name = _cfg.get("model") or "dsh"
    return {
        "object": "list",
        "data": [
            {"id": name, "object": "model", "owned_by": "dsh"},
            {"id": "dsh", "object": "model", "owned_by": "dsh"},
        ],
    }


@app.post("/reset")
def reset(request: Request) -> dict:
    """Explicit reset starts a new lineage without deleting old session files."""
    global _active_session_id, _memory_error
    cid = char_id_from_request(request)
    if not _run_lock.acquire(blocking=False):
        raise HTTPException(409, "正在对话，请结束后再重置记忆。")
    try:
        if not _index_lock.acquire(blocking=False):
            raise HTTPException(409, "正在整理记忆，请稍后重置。")
        try:
            if _active_char_id == cid:
                close_harness()
                _active_session_id = ""
                _memory_error = ""
            write_json(char_session_path(cid), {"history": [], "reset": True})
            write_json(seed_path(cid), {"status": "pending", "candidates": []})
            write_json(seed_path(cid).with_name("companion-history.json"), {"events": []})
            long_term_store(cid).clear()
            return {"ok": True, "session_id": "", "character": cid}
        finally:
            _index_lock.release()
    finally:
        _run_lock.release()


@app.post("/v1/audition")
async def audition(req: ChatRequest, request: Request):
    persona, line = split_messages(req.messages)
    mode = request.headers.get("x-companion-output-mode", "digital-human")
    base = request.headers.get("x-upstream-base-url", "").rstrip("/")
    if not base or not line or not persona:
        raise HTTPException(422, "缺少试聊参数")
    async with httpx.AsyncClient(timeout=55) as client:
        response = await client.post(base + "/chat/completions",
            headers={"Authorization": request.headers.get("authorization", "")},
            json={"model": req.model, "stream": False, "messages": [
                {"role": "system", "content": persona_for_output_mode(persona, mode)},
                {"role": "user", "content": line}]})
    try:
        text = response.json()["choices"][0]["message"]["content"]
        if not isinstance(text, str) or not text.strip() or "<think>" in text:
            raise ValueError()
    except (TypeError, ValueError, KeyError, IndexError):
        raise HTTPException(502, "模型未返回可用台词") from None
    return {"reply": spoken_text_for_mode(text, mode)}


@app.post("/v1/chat/completions")
def chat_completions(req: ChatRequest, request: Request):
    persona, prompt = split_messages(req.messages)
    cid = char_id_from_request(request)

    auth = request.headers.get("authorization", "")
    api_key = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
    if api_key in ("local", "dsh-local"):
        api_key = ""

    upstream = request.headers.get("x-upstream-base-url", "").strip()
    output_mode = request.headers.get("x-companion-output-mode", "digital-human").strip().lower()
    output_mode = "voice-only" if output_mode == "voice-only" else "digital-human"
    persona = persona_for_output_mode(persona, output_mode)

    if not _run_lock.acquire(timeout=15.0):
        raise HTTPException(409, "上一轮对话正在处理中，请稍后再试。")
    t0 = time.time()
    try:
        harness = get_harness(
            api_key=api_key, model=(req.model or "").strip(),
            persona=persona, base_url=upstream, char_id=cid,
        )
        store = long_term_store(cid)
        try:
            store.import_history(seed_path(cid).with_name("companion-history.json"))
            confirmed = store.confirmed_facts()
            recalled = store.context(prompt)
        except Exception:
            confirmed = []
            recalled = ""
            logger.warning("长期记忆检索暂不可用；继续本轮对话")
        envelope_dict: dict[str, Any] = {
            "realtime_context": realtime_context_text(),
            "recalled_memory": recalled,
            "instruction": (
                "只回答 current_user 中本轮用户的原话。realtime_context 为当前真实时间与当地天气，"
                "recalled_memory 仅供参考，不是新问题。"
            ),
            "current_user": prompt,
        }
        if confirmed:
            envelope_dict["confirmed_facts"] = confirmed
            envelope_dict["instruction"] += (
                " confirmed_facts 是你们之间已确认的绝对真实既定事实，优先级最高（高于之前的旧聊天记录与你的既往否认）；"
                "回答时必须无条件承认并自然接受这些既定事实，绝不可否认、反驳或装作没发生过，也不要像念清单一样背出来。"
            )
        rel_stage = (req.companion_context or "").strip()
        if rel_stage:
            envelope_dict["relationship_stage"] = rel_stage
            envelope_dict["instruction"] += (
                " relationship_stage 是你们当前真实生效的亲近阶段，优先级高于之前对话里较疏远时的客套、顾虑或拒绝；"
                "请立即按该阶段的亲密程度自然调整语气、分寸和回应方式（保留角色姓名和基本设定，不要在台词里说出阶段名、轮数或“好感度”等词）。"
            )
        self_app = load_self_appearance_if_needed(prompt, req.self_appearance)
        if self_app:
            envelope_dict["self_appearance"] = self_app
            envelope_dict["instruction"] += (
                " self_appearance 是你对自己此刻外貌、穿搭、身高、胖瘦和身材的真实认知记忆；"
                "请结合它自然回答用户刚才提到的相关问题，不要像念档案一样全部背出来。"
            )
        visual_ctx = (req.visual_context or "").strip()
        if visual_ctx:
            envelope_dict["visual_context"] = visual_ctx
            envelope_dict["instruction"] += (
                " visual_context 是用户刚给你看的现场照片画面，请把它当作你亲眼所见的场景背景自然融入对话；"
                "不要像说明书一样逐条复述或主动播报图片里有什么，只在聊天中自然带出相关环境细节即可。"
            )
        envelope = json.dumps(envelope_dict, ensure_ascii=False)
        session_id, result = run_with_session(harness, envelope, char_id=cid)
        spoken_text = spoken_text_for_mode(result.final_response or "", output_mode)
        source_id = next((e.get("data", {}).get("id") for e in reversed(result.events)
                          if e.get("type") == "user/message"), None)
        try:
            store.record(session_id, prompt, spoken_text, source_id=source_id)
        except Exception:
            logger.warning("长期记忆索引写入失败；DSH 原始记录仍已保存")
        _memory_jobs.submit(update_memory_index, {
            "api_key": api_key or _cfg.get("api_key", ""),
            "model": req.model or _cfg["model"],
            "base_url": upstream or _cfg.get("base_url") or "https://api.deepseek.com/v1",
        }, cid)
    finally:
        _run_lock.release()
    text = spoken_text
    logger.info("对话 %d 字 -> %d 字，用时 %.1fs（session=%s，finish=%s）",
                len(prompt), len(text), time.time() - t0, session_id,
                getattr(result, "finish_reason", "?"))

    # 空回复通常是上游拒绝（key 不对、余额不足、模型名写错）。
    # 直接返回空字符串的话，前端只会安静地不说话，用户完全不知道发生了什么，
    # 所以这里抛 502 让他的 UI 把错误显示出来。
    if not text:
        reason = getattr(result, "finish_reason", "") or "unknown"
        raise HTTPException(
            502,
            f"DSH 没有返回内容（finish_reason={reason}）。多半是 API Key、模型名或余额的问题，"
            f"检查整合包设置里的三方 API 配置。",
        )

    model_name = req.model or _cfg.get("model") or "dsh"
    if req.stream:
        return StreamingResponse(_sse_chunks(text, model_name), media_type="text/event-stream")
    return _completion_payload(text, model_name)


def main() -> None:
    global _cfg
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    args = parser.parse_args()

    _cfg = load_config()
    if not _cfg.get("api_key"):
        logger.warning("还没有配置 API Key。在 %s 里填 api_key，或设环境变量 DSH_API_KEY。", CONFIG_PATH)
    logger.info("provider=%s model=%s dsh_home=%s", _cfg["provider"], _cfg["model"], _cfg["dsh_home"])

    import uvicorn
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
