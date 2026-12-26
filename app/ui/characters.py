"""多角色与 System Prompt 管理模块（从 ui/server.py 拆分）。"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from fastapi import APIRouter, HTTPException, Request


def normalize_system_prompt(value: Any, max_chars: int = 8000) -> str:
    if not isinstance(value, str):
        raise ValueError("System Prompt 必须是文本。")
    prompt = value.strip()
    if len(prompt) < 20:
        raise ValueError("System Prompt 至少需要二十个字符。")
    if len(prompt) > max_chars:
        raise ValueError(f"System Prompt 不能超过 {max_chars} 个字符。")
    return prompt


def editor_profile(payload, prompt):
    profile = payload.get("profile")
    if not profile:
        return {}
    if not isinstance(profile, dict):
        raise ValueError("角色档案格式错误。")
    allowed = ("raw", "background", "voice", "bond", "examples", "avoid")
    fields = {k: profile.get(k, "") for k in allowed}
    if any(not isinstance(v, str) for v in fields.values()) or sum(map(len, fields.values())) > len(prompt):
        raise ValueError("角色档案内容无效或过长。")
    return fields


def remember_version(entry):
    entry["previous"] = {k: entry[k] for k in ("label", "system_prompt", "profile") if k in entry}


def normalize_character_name(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("角色名称必须是文本。")
    name = value.strip()
    if not name:
        raise ValueError("请填写角色名称。")
    if len(name) > 40:
        raise ValueError("角色名称不能超过 40 个字符。")
    return name


def system_prompt_update_event(prompt: str) -> dict[str, Any]:
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "instructions": prompt,
        },
    }


def create_characters_router(
    *,
    get_characters_file: Callable[[], Path],
    get_default_character: Callable[[], str],
    get_max_prompt_chars: Callable[[], int],
    read_json_fn: Callable[[Path], dict[str, Any]],
    write_json_fn: Callable[[Path, dict[str, Any]], None],
    read_state_fn: Callable[[], dict[str, Any]],
    write_state_fn: Callable[[dict[str, Any]], None],
    on_character_activated: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
) -> tuple[APIRouter, dict[str, Callable[..., Any]]]:
    """构建角色管理路由与共享辅助函数。"""

    def active_character_id() -> str:
        characters = read_json_fn(get_characters_file())
        saved = str(read_state_fn().get("active_character") or "").strip()
        if saved and isinstance(characters.get(saved), dict):
            return saved
        default_char = get_default_character()
        if isinstance(characters.get(default_char), dict):
            return default_char
        for key, val in characters.items():
            if isinstance(val, dict):
                return str(key)
        return default_char

    def persist_active_character_id(char_id: str) -> None:
        state = read_state_fn()
        state["active_character"] = char_id
        write_state_fn(state)

    def list_characters_payload() -> dict[str, Any]:
        characters = read_json_fn(get_characters_file())
        active_id = active_character_id()
        items: list[dict[str, Any]] = []
        for cid, entry in characters.items():
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("label") or cid).strip() or str(cid)
            prompt = str(entry.get("system_prompt") or "").strip()
            items.append(
                {
                    "id": str(cid),
                    "name": name,
                    "prompt": prompt,
                    "profile": entry.get("profile", {}),
                    "previous": entry.get("previous"),
                    "active": str(cid) == active_id,
                }
            )
        return {"activeId": active_id, "items": items}

    def current_system_prompt() -> str:
        characters = read_json_fn(get_characters_file())
        character = characters.get(active_character_id(), {})
        return str(character.get("system_prompt", "")).strip()

    def persist_system_prompt(prompt: str) -> None:
        cfg_file = get_characters_file()
        characters = read_json_fn(cfg_file)
        cid = active_character_id()
        character = characters.setdefault(cid, {"label": cid})
        if character.get("system_prompt") != prompt:
            remember_version(character)
            character.pop("profile", None)
            character["system_prompt"] = prompt
        write_json_fn(cfg_file, characters)

    router = APIRouter()

    @router.put("/api/system-prompt")
    async def update_system_prompt(request: Request) -> dict[str, Any]:
        try:
            payload = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None

        try:
            prompt = normalize_system_prompt(
                payload.get("prompt") if isinstance(payload, dict) else None,
                max_chars=get_max_prompt_chars(),
            )
            persist_system_prompt(prompt)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except (OSError, json.JSONDecodeError) as error:
            raise HTTPException(status_code=500, detail=f"保存 System Prompt 失败：{error}") from error

        return {
            "ok": True,
            "prompt": prompt,
            "characters": len(prompt),
            "characterList": list_characters_payload(),
        }

    @router.get("/api/characters")
    async def get_characters() -> dict[str, Any]:
        return list_characters_payload()

    @router.post("/api/characters")
    async def create_character(request: Request) -> dict[str, Any]:
        try:
            payload = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="请求格式无效。")
        try:
            name = normalize_character_name(payload.get("name"))
            prompt = normalize_system_prompt(
                payload.get("prompt"), max_chars=get_max_prompt_chars()
            )
            profile = editor_profile(payload, prompt)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        activate = bool(payload.get("activate", True))
        cfg_file = get_characters_file()
        characters = read_json_fn(cfg_file)
        char_id = f"char_{uuid.uuid4().hex[:8]}"
        characters[char_id] = {
            "label": name,
            "system_prompt": prompt,
            "profile": profile,
        }
        write_json_fn(cfg_file, characters)
        extra: dict[str, Any] = {}
        if activate:
            persist_active_character_id(char_id)
            if on_character_activated is not None:
                extra = await on_character_activated(char_id)
        return {
            "ok": True,
            "id": char_id,
            "characters": list_characters_payload(),
            "systemPrompt": current_system_prompt(),
            **extra,
        }

    @router.put("/api/characters/{char_id}")
    async def update_character(char_id: str, request: Request) -> dict[str, Any]:
        try:
            payload = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="请求格式无效。")

        cfg_file = get_characters_file()
        characters = read_json_fn(cfg_file)
        entry = characters.get(char_id)
        if not isinstance(entry, dict):
            raise HTTPException(status_code=404, detail="找不到该角色。")

        try:
            before = entry.copy()
            if "name" in payload:
                entry["label"] = normalize_character_name(payload.get("name"))
            if "prompt" in payload:
                entry["system_prompt"] = normalize_system_prompt(
                    payload.get("prompt"), max_chars=get_max_prompt_chars()
                )
                entry["profile"] = editor_profile(payload, entry["system_prompt"])
            if entry != before:
                remember_version(before)
                entry["previous"] = before["previous"]
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        write_json_fn(cfg_file, characters)
        extra: dict[str, Any] = {}
        if bool(payload.get("activate", False)):
            persist_active_character_id(char_id)
            if on_character_activated is not None:
                extra = await on_character_activated(char_id)
        return {
            "ok": True,
            "id": char_id,
            "characters": list_characters_payload(),
            "systemPrompt": current_system_prompt(),
            **extra,
        }

    @router.post("/api/characters/{char_id}/activate")
    async def activate_character(char_id: str) -> dict[str, Any]:
        characters = read_json_fn(get_characters_file())
        if not isinstance(characters.get(char_id), dict):
            raise HTTPException(status_code=404, detail="找不到该角色。")
        persist_active_character_id(char_id)
        extra: dict[str, Any] = {}
        if on_character_activated is not None:
            extra = await on_character_activated(char_id)
        return {
            "ok": True,
            "id": char_id,
            "characters": list_characters_payload(),
            "systemPrompt": current_system_prompt(),
            **extra,
        }

    @router.delete("/api/characters/{char_id}")
    async def delete_character(char_id: str) -> dict[str, Any]:
        cfg_file = get_characters_file()
        characters = read_json_fn(cfg_file)
        valid_ids = [k for k, v in characters.items() if isinstance(v, dict)]
        if char_id not in valid_ids:
            raise HTTPException(status_code=404, detail="找不到该角色。")
        if len(valid_ids) <= 1:
            raise HTTPException(status_code=400, detail="至少保留一个角色，无法删除最后一个角色。")

        characters.pop(char_id, None)
        write_json_fn(cfg_file, characters)
        extra: dict[str, Any] = {}
        if active_character_id() == char_id or active_character_id() not in characters:
            next_id = next(k for k, v in characters.items() if isinstance(v, dict))
            persist_active_character_id(next_id)
            if on_character_activated is not None:
                extra = await on_character_activated(next_id)
        return {
            "ok": True,
            "characters": list_characters_payload(),
            "systemPrompt": current_system_prompt(),
            **extra,
        }

    helpers = {
        "active_character_id": active_character_id,
        "persist_active_character_id": persist_active_character_id,
        "list_characters_payload": list_characters_payload,
        "current_system_prompt": current_system_prompt,
        "persist_system_prompt": persist_system_prompt,
    }
    return router, helpers
