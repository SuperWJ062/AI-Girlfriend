"""参考音色（OmniVoice 克隆）管理模块（从 ui/server.py 拆分）。"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi.responses import FileResponse
from fastapi import APIRouter, HTTPException, Query, Request

MAX_VOICE_AUDIO_BYTES = 30 * 1024 * 1024
MAX_VOICE_SECONDS = 20          # 参考音频超过这个长度会被截断
ALLOWED_VOICE_SUFFIXES = (".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac", ".webm")
_VOICE_NAME_FORBIDDEN = re.compile(r"[\\/:*?\"<>|\x00-\x1f]")


def normalize_voice_name(value: Any) -> str:
    """音色名就是文件夹名，得挡住路径穿越和奇怪字符。"""
    name = str(value or "").strip()
    if not name:
        raise ValueError("音色需要一个名字。")
    if len(name) > 40:
        raise ValueError("音色名不能超过 40 个字。")
    if _VOICE_NAME_FORBIDDEN.search(name) or name in {".", ".."} or name.startswith("."):
        raise ValueError("音色名里不能有路径符号，也不能用点开头。")
    return name


def create_voices_router(
    *,
    get_voices_root: Callable[[], Path],
    get_omnivoice_url: Callable[[], str],
    resolve_ffmpeg_fn: Callable[[], str | None],
    ffmpeg_missing_msg: str,
    on_voice_selected: Callable[[str, str], None],
    check_role: Callable[[Request], str],
    get_bindings: Callable[[], dict[str, str]],
) -> tuple[APIRouter, dict[str, Callable[..., Any]]]:
    def voice_entries() -> list[dict[str, Any]]:
        """扫 voices/ 下所有带参考音频的目录。没有音频的目录不算数。"""
        voices_root = get_voices_root()
        if not voices_root.is_dir():
            return []
        entries: list[dict[str, Any]] = []
        for folder in sorted(voices_root.iterdir()):
            if not folder.is_dir() or folder.name.startswith("."):
                continue
            audio = next(
                (f for f in sorted(folder.iterdir()) if f.suffix.lower() in ALLOWED_VOICE_SUFFIXES),
                None,
            )
            if audio is None:
                continue
            ref_text = ""
            text_file = folder / "ref_text.txt"
            if text_file.exists():
                try:
                    ref_text = text_file.read_text(encoding="utf-8").strip()
                except OSError:
                    ref_text = ""
            entries.append({"name": folder.name, "refText": ref_text, "bytes": audio.stat().st_size})
        return entries

    async def omnivoice_active_voice() -> str:
        """问旁挂服务当前用的是哪个。它没起来就返回空，不影响列表显示。"""
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(4.0)) as client:
                response = await client.get(f"{get_omnivoice_url().rstrip('/')}/voices")
            if response.is_success:
                return str(response.json().get("active", "") or "")
        except (httpx.RequestError, json.JSONDecodeError, ValueError):
            pass
        return ""

    async def omnivoice_set_voice(name: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8.0)) as client:
                response = await client.post(
                    f"{get_omnivoice_url().rstrip('/')}/voices/active", json={"name": name}
                )
        except httpx.RequestError as error:
            raise HTTPException(
                status_code=502,
                detail=f"语音服务没连上，音色没切成：{type(error).__name__}",
            ) from error
        if not response.is_success:
            detail = "语音服务拒绝了这个音色。"
            try:
                detail = str(response.json().get("detail", detail))
            except (json.JSONDecodeError, ValueError):
                pass
            raise HTTPException(status_code=response.status_code, detail=detail)

    async def normalize_reference_audio(source: Path, target: Path) -> None:
        """统一成 16k 单声道 PCM。"""
        ffmpeg = resolve_ffmpeg_fn()
        if ffmpeg is None:
            raise RuntimeError(ffmpeg_missing_msg)
        process = await asyncio.create_subprocess_exec(
            ffmpeg, "-y", "-v", "error",
            "-i", str(source),
            "-vn",
            "-t", str(MAX_VOICE_SECONDS),
            "-ac", "1",
            "-ar", "16000",
            "-c:a", "pcm_s16le",
            str(target),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=180)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise RuntimeError("参考音频转码超时。") from None
        if process.returncode != 0 or not target.exists() or target.stat().st_size == 0:
            message = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"这段音频解不开：{message or 'ffmpeg 没有输出'}")

    router = APIRouter()

    @router.get("/api/voices")
    async def get_voices(request: Request) -> dict[str, Any]:
        cid = check_role(request)
        return {"voices": voice_entries(), "active": await omnivoice_active_voice(), "bound": get_bindings().get(cid, "")}

    @router.get("/api/voice/preview")
    async def preview_voice(name: str) -> FileResponse:
        if any(entry["name"] == name for entry in voice_entries()):
            folder = get_voices_root() / name
            for audio in sorted(folder.iterdir()):
                if audio.is_file() and audio.suffix.lower() in ALLOWED_VOICE_SUFFIXES and audio.resolve().is_relative_to(get_voices_root().resolve()):
                    return FileResponse(audio, headers={"Cache-Control": "no-store"})
        raise HTTPException(404, "参考音频不存在。")

    @router.post("/api/voice")
    async def upload_voice(
        request: Request,
        name: str = Query(..., min_length=1, max_length=40),
        filename: str = Query(..., min_length=1, max_length=240),
        ref_text: str = Query(..., min_length=1, max_length=400),
    ) -> dict[str, Any]:
        try:
            voice_name = normalize_voice_name(name)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

        transcript = ref_text.strip()
        if not transcript:
            raise HTTPException(status_code=422, detail="得填上这段录音里说的原话，一个字都不能差。")

        suffix = Path(filename).suffix.lower()
        if suffix not in ALLOWED_VOICE_SUFFIXES:
            raise HTTPException(status_code=415, detail="参考音频支持 WAV、MP3、FLAC、M4A、OGG、AAC。")

        voices_root = get_voices_root()
        voices_root.mkdir(parents=True, exist_ok=True)
        staging = voices_root / f".upload-{uuid.uuid4().hex[:8]}{suffix}"
        total = 0
        try:
            with staging.open("wb") as output:
                async for chunk in request.stream():
                    total += len(chunk)
                    if total > MAX_VOICE_AUDIO_BYTES:
                        raise HTTPException(status_code=413, detail="参考音频不能超过 30MB。")
                    output.write(chunk)
            if total == 0:
                raise HTTPException(status_code=400, detail="上传的音频是空的。")

            folder = voices_root / voice_name
            folder.mkdir(parents=True, exist_ok=True)
            converted = folder / f".ref-{uuid.uuid4().hex[:8]}.wav"
            try:
                await normalize_reference_audio(staging, converted)
            except RuntimeError as error:
                converted.unlink(missing_ok=True)
                raise HTTPException(status_code=422, detail=str(error)) from error

            try:
                cid = check_role(request)
                if any(owner != cid and bound == voice_name for owner, bound in get_bindings().items()):
                    raise HTTPException(409, "其他角色正在使用这个音色，请换个名称。")
            except HTTPException:
                converted.unlink(missing_ok=True)
                raise
            for old in folder.iterdir():
                if old.suffix.lower() in ALLOWED_VOICE_SUFFIXES and old != converted:
                    old.unlink(missing_ok=True)
            os.replace(converted, folder / "ref_audio.wav")
            (folder / "ref_text.txt").write_text(transcript, encoding="utf-8")
        finally:
            staging.unlink(missing_ok=True)

        cid = check_role(request)
        await omnivoice_set_voice(voice_name)
        on_voice_selected(voice_name, cid)
        return {"ok": True, "voices": voice_entries(), "active": voice_name, "bound": voice_name}

    @router.put("/api/voice")
    async def activate_voice(request: Request) -> dict[str, Any]:
        try:
            payload = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(status_code=400, detail="请求内容不是有效的 JSON。") from None
        try:
            voice_name = normalize_voice_name((payload or {}).get("name"))
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if not (get_voices_root() / voice_name).is_dir():
            raise HTTPException(status_code=404, detail=f"没有叫「{voice_name}」的音色。")
        cid = check_role(request)
        await omnivoice_set_voice(voice_name)
        on_voice_selected(voice_name, cid)
        return {"ok": True, "voices": voice_entries(), "active": voice_name, "bound": voice_name}

    @router.delete("/api/voice")
    async def delete_voice(request: Request, name: str = Query(..., min_length=1, max_length=40)) -> dict[str, Any]:
        try:
            voice_name = normalize_voice_name(name)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        cid = check_role(request)
        if voice_name in get_bindings().values():
            raise HTTPException(409, "仍有角色绑定这个音色，请先为其更换音色。")
        folder = get_voices_root() / voice_name
        if not folder.is_dir():
            raise HTTPException(status_code=404, detail=f"没有叫「{voice_name}」的音色。")
        remaining = [item for item in voice_entries() if item["name"] != voice_name]
        if not remaining:
            raise HTTPException(status_code=409, detail="这是最后一个音色了，删掉她就没声音了。")
        shutil.rmtree(folder, ignore_errors=True)
        active = await omnivoice_active_voice()
        if active == voice_name or not active:
            await omnivoice_set_voice(remaining[0]["name"])
            active = remaining[0]["name"]
        return {"ok": True, "voices": remaining, "active": active, "bound": get_bindings().get(cid, "")}

    helpers = {
        "voice_entries": voice_entries,
        "omnivoice_active_voice": omnivoice_active_voice,
        "omnivoice_set_voice": omnivoice_set_voice,
        "normalize_reference_audio": normalize_reference_audio,
    }
    return router, helpers
