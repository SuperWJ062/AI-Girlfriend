"""Windows 原生 Ditto-TalkingHead 对口型服务（兼容 HeyGem /easy/submit 与 /easy/query 接口）。

监听 127.0.0.1:8383，无需修改 app/ui/server.py 即可无缝接入现有界面：
- /code/data/...   -> app/heygem-data/...
- /code/output/... -> app/output/...
- 输出写入 app/heygem-data/temp/<task_code>-r.mp4
"""

from __future__ import annotations

import gc
import hashlib
import json
import logging
import os
from pathlib import Path
import queue
import sys
import threading
import time
from typing import Any

import cv2
from fastapi import FastAPI, Query
from pydantic import BaseModel
import torch
import uvicorn

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("ditto-server")

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
BUNDLE_ROOT = APP_ROOT.parent
DATA_ROOT = APP_ROOT / "heygem-data"
OUTPUT_ROOT = APP_ROOT / "output"
TEMP_ROOT = DATA_ROOT / "temp"
DITTO_SRC = APP_ROOT / "ditto-talkinghead"
MODEL_ROOT = BUNDLE_ROOT / "AI-Girlfriend-Models" / "lipsync" / "ditto-talkinghead"
DATA_MODEL_ROOT = MODEL_ROOT / "ditto_pytorch"
CFG_PKL = MODEL_ROOT / "ditto_cfg" / "v0.4_hubert_cfg_pytorch.pkl"

if str(DITTO_SRC) not in sys.path:
    sys.path.insert(0, str(DITTO_SRC))

# 确保 ffmpeg 在 PATH 最前面
ffmpeg_dir = str(BUNDLE_ROOT / "runtime" / "ffmpeg")
if ffmpeg_dir not in os.environ.get("PATH", ""):
    os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")

from inference import run as ditto_run  # type: ignore  # noqa: E402
from stream_pipeline_offline import StreamSDK  # type: ignore  # noqa: E402

app = FastAPI(title="Ditto Native Lipsync Server")

_sdk: StreamSDK | None = None
_sdk_lock = threading.Lock()
_render_lock = threading.Lock()
_loading_flag = False
_tasks: dict[str, dict[str, Any]] = {}
_tasks_lock = threading.Lock()
_job_queue: queue.Queue[dict[str, Any]] = queue.Queue()

# 可通过环境变量微调：张嘴/表情幅度、扩散步数、眨眼间隔（帧）
# exp=0.55 + steps=20 + smo_k_d=3：保持清脆辅音同步，同时明显收小张嘴幅度
EXP_SCALE = float(os.getenv("DITTO_EXP_SCALE", "0.55"))
POSE_SCALE = float(os.getenv("DITTO_POSE_SCALE", "0.70"))
SAMPLING_STEPS = int(os.getenv("DITTO_SAMPLING_STEPS", "20"))
SMO_K_D = int(os.getenv("DITTO_SMO_K_D", "3"))
BLINK_OPEN_FRAMES = int(os.getenv("DITTO_BLINK_OPEN_FRAMES", "45"))


def _resolve_media_path(raw: str) -> Path:
    text = (raw or "").strip()
    if not text:
        raise ValueError("空的媒体路径")
    normalized = text.replace("\\", "/")
    if normalized.startswith("/code/data/"):
        candidate = DATA_ROOT / normalized.removeprefix("/code/data/").lstrip("/")
    elif normalized.startswith("/code/output/"):
        candidate = OUTPUT_ROOT / normalized.removeprefix("/code/output/").lstrip("/")
    else:
        candidate = Path(text)
    resolved = candidate.resolve()
    # 限制在项目数据/输出目录内
    allowed = (DATA_ROOT.resolve(), OUTPUT_ROOT.resolve())
    if not any(resolved == root or root in resolved.parents for root in allowed):
        raise ValueError(f"媒体路径不在允许目录内：{resolved}")
    if not resolved.exists():
        raise FileNotFoundError(f"找不到媒体文件：{resolved}")
    return resolved


def _prepare_avatar_image(media_path: Path) -> Path:
    """若是视频，抽取并缓存首帧高清图供 Ditto 快速稳定驱动（含自然眨眼与头部微动）。"""
    ext = media_path.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        return media_path
    TEMP_ROOT.mkdir(parents=True, exist_ok=True)
    stat = media_path.stat()
    key = hashlib.sha1(f"{media_path}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:12]
    cached = TEMP_ROOT / f"_ditto_avatar_{key}.png"
    if cached.exists() and cached.stat().st_size > 0:
        return cached
    cap = cv2.VideoCapture(str(media_path))
    ret, frame = cap.read()
    cap.release()
    if not ret or frame is None:
        raise RuntimeError(f"无法读取角色视频首帧：{media_path}")
    cv2.imwrite(str(cached), frame)
    return cached


def _get_sdk() -> StreamSDK:
    global _sdk
    if _sdk is not None:
        return _sdk
    with _sdk_lock:
        if _sdk is None:
            t0 = time.perf_counter()
            logger.info("正在加载 Ditto-TalkingHead 模型（GPU=%s）...", torch.cuda.is_available())
            _sdk = StreamSDK(str(CFG_PKL), str(DATA_MODEL_ROOT))
            logger.info("Ditto 模型加载完成，耗时 %.2fs", time.perf_counter() - t0)
    return _sdk


def _worker_loop() -> None:
    while True:
        job = _job_queue.get()
        task_code = job["code"]
        t0 = time.perf_counter()
        try:
            with _tasks_lock:
                _tasks[task_code]["progress"] = 10
                _tasks[task_code]["msg"] = "正在生成口型"

            audio_path = _resolve_media_path(job["audio_url"])
            video_path = _resolve_media_path(job["video_url"])
            source_img = _prepare_avatar_image(video_path)

            TEMP_ROOT.mkdir(parents=True, exist_ok=True)
            out_name = f"{task_code}-r.mp4"
            out_path = TEMP_ROOT / out_name

            more_kwargs = {
                "setup_kwargs": {
                    "sampling_timesteps": SAMPLING_STEPS,
                    "smo_k_d": SMO_K_D,
                    "delta_eye_open_n": BLINK_OPEN_FRAMES,
                    "use_d_keys": {
                        "exp": EXP_SCALE,
                        "pitch": POSE_SCALE,
                        "yaw": POSE_SCALE,
                        "roll": POSE_SCALE,
                        "t": POSE_SCALE,
                    },
                }
            }

            with _render_lock:
                sdk = _get_sdk()
                with _tasks_lock:
                    _tasks[task_code]["progress"] = 35

                ditto_run(sdk, str(audio_path), str(source_img), str(out_path), more_kwargs=more_kwargs)

            if not out_path.exists() or out_path.stat().st_size == 0:
                raise RuntimeError("Ditto 渲染未生成有效视频文件")

            elapsed = time.perf_counter() - t0
            logger.info("任务 %s 渲染完成，耗时 %.2fs -> %s", task_code, elapsed, out_path)
            with _tasks_lock:
                _tasks[task_code].update(
                    {
                        "status": 2,
                        "progress": 100,
                        "result": f"/{out_name}",
                        "msg": "任务完成",
                    }
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("任务 %s 失败：%s", task_code, exc)
            with _tasks_lock:
                _tasks[task_code].update(
                    {
                        "status": 3,
                        "progress": 0,
                        "result": "",
                        "msg": str(exc),
                    }
                )
        finally:
            _job_queue.task_done()


class SubmitRequest(BaseModel):
    audio_url: str
    video_url: str
    code: str
    chaofen: int = 0
    watermark_switch: int = 0
    pn: int = 0


def _is_lipsync_enabled_in_state() -> bool:
    state_file = DATA_ROOT / "state.json"
    if not state_file.exists():
        return True
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        val = state.get("lipsync_enabled")
        return True if val is None else bool(val)
    except Exception:  # noqa: BLE001
        return True


def _unload_sdk() -> bool:
    """安全卸载 Ditto 模型与 ONNX/PyTorch 显存缓存。"""
    global _sdk
    with _render_lock:
        with _sdk_lock:
            if _sdk is None:
                return False
            logger.info("正在卸载 Ditto 数字人模型并释放显存...")
            old = _sdk
            _sdk = None
            try:
                if hasattr(old, "_source_info_cache"):
                    old._source_info_cache.clear()
            except Exception:  # noqa: BLE001
                pass
            del old
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
        logger.info("Ditto 数字人模型已卸载，显存已释放")
        return True


def _warmup_sdk_and_avatar() -> None:
    global _loading_flag
    _loading_flag = True
    try:
        with _render_lock:
            sdk = _get_sdk()
            state_file = DATA_ROOT / "state.json"
            if not state_file.exists():
                return

            state = json.loads(state_file.read_text(encoding="utf-8"))
            avatar_name = (state.get("avatar") or "").strip()
            if not avatar_name:
                return
            avatar_path = DATA_ROOT / "input" / avatar_name
            if not avatar_path.exists():
                return
            source_img = _prepare_avatar_image(avatar_path)
            t0 = time.perf_counter()
            # 直接预热并写入 sdk._source_info_cache，无临时视频、无线程副作用
            crop_scale = float(sdk.default_kwargs.get("crop_scale", 2.3))
            crop_kwargs = {
                "crop_scale": crop_scale,
                "crop_vx_ratio": sdk.default_kwargs.get("crop_vx_ratio", 0),
                "crop_vy_ratio": sdk.default_kwargs.get("crop_vy_ratio", -0.125),
                "crop_flag_do_rot": sdk.default_kwargs.get("crop_flag_do_rot", True),
            }
            source_info = sdk.avatar_registrar(str(source_img), max_dim=1920, n_frames=-1, **crop_kwargs)
            if not hasattr(sdk, "_source_info_cache"):
                sdk._source_info_cache = {}
            sdk._source_info_cache[(str(source_img), 1920, -1, crop_scale)] = source_info
            logger.info("当前角色底板特征预热完成（耗时 %.2fs）", time.perf_counter() - t0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("角色底板预热跳过：%s", exc)
    finally:
        _loading_flag = False


@app.on_event("startup")
def _on_startup() -> None:
    threading.Thread(target=_worker_loop, name="ditto-worker", daemon=True).start()
    if _is_lipsync_enabled_in_state():
        # 数字人开关开启时才预热加载模型，关闭时保持 0 显存占用待命
        threading.Thread(target=_warmup_sdk_and_avatar, name="ditto-warmup", daemon=True).start()
    else:
        logger.info("当前数字人开关为关闭状态，跳过模型加载（0 显存待命）")


@app.post("/unload")
def unload_model() -> dict[str, Any]:
    threading.Thread(target=_unload_sdk, name="ditto-unload", daemon=True).start()
    return {"ok": True, "unloading": True}


@app.post("/load")
def load_model() -> dict[str, Any]:
    if _sdk is not None:
        return {"ok": True, "loaded": True}
    if not _loading_flag:
        threading.Thread(target=_warmup_sdk_and_avatar, name="ditto-load", daemon=True).start()
    return {"ok": True, "loading": True}


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "engine": "ditto-talkinghead-native",
        "ready": _sdk is not None,
        "loading": _loading_flag,
        "cuda": torch.cuda.is_available(),
        "exp_scale": EXP_SCALE,
        "sampling_steps": SAMPLING_STEPS,
        "blink_open_frames": BLINK_OPEN_FRAMES,
    }


@app.post("/easy/submit")
def submit(req: SubmitRequest) -> dict[str, Any]:
    with _tasks_lock:
        _tasks[req.code] = {
            "code": req.code,
            "status": 1,
            "progress": 0,
            "result": "",
            "msg": "已排队",
        }
    _job_queue.put(req.model_dump())
    return {"code": 10000, "data": {}, "msg": "success", "success": True}


@app.get("/easy/query")
def query(code: str = Query(...)) -> dict[str, Any]:
    with _tasks_lock:
        task = _tasks.get(code)
        if task is None:
            return {"code": 10004, "data": {}, "msg": "任务不存在", "success": True}
        data = dict(task)
        # 终态查询后清理，避免内存积累
        if data["status"] in (2, 3):
            _tasks.pop(code, None)
    return {"code": 10000, "data": data, "msg": "", "success": True}


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8383)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
