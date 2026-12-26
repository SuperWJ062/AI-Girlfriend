"""Ditto-TalkingHead GPU 推理子进程（由 app/ditto-server/server.py 管理）。

独立进程持有 PyTorch / ONNX Runtime / MediaPipe CUDA 上下文：
- 关闭数字人开关时，父进程直接终止本子进程，操作系统在 <50ms 内 100% 回收全部显存，
  彻底避免 Windows 下 onnxruntime-gpu / LiteRT 析构卡顿 10~55 秒的问题。
- IPC 协议：父进程通过 stdin 发送 JSON 行，本进程通过保留的独立 fd（原 stdout）返回 JSON 行；
  所有第三方库的 print / C++ stdout 统一重定向到 stderr。
"""

from __future__ import annotations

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

# 先把真正的 IPC stdout 备份到独立 fd，再把 fd 1 重定向到 stderr，
# 防止 StreamSDK / ffmpeg / MediaPipe / onnxruntime 的 print 污染 JSON 协议流。
_ipc_fd = os.dup(1)
os.dup2(2, 1)
_ipc_out = os.fdopen(_ipc_fd, "w", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
logger = logging.getLogger("ditto-worker")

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

ffmpeg_dir = str(BUNDLE_ROOT / "runtime" / "ffmpeg")
if ffmpeg_dir not in os.environ.get("PATH", ""):
    os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")

import cv2  # noqa: E402
import torch  # noqa: E402
from inference import run as ditto_run  # type: ignore  # noqa: E402
from stream_pipeline_offline import StreamSDK  # type: ignore  # noqa: E402

EXP_SCALE = float(os.getenv("DITTO_EXP_SCALE", "0.55"))
POSE_SCALE = float(os.getenv("DITTO_POSE_SCALE", "0.70"))
SAMPLING_STEPS = int(os.getenv("DITTO_SAMPLING_STEPS", "8"))
SMO_K_D = int(os.getenv("DITTO_SMO_K_D", "3"))
BLINK_OPEN_FRAMES = int(os.getenv("DITTO_BLINK_OPEN_FRAMES", "45"))
VIDEO_MODE = os.getenv("DITTO_VIDEO_MODE", "1").strip() not in ("0", "false", "False")
TEMPLATE_N_FRAMES = int(os.getenv("DITTO_TEMPLATE_FRAMES", "150"))
MAX_SIZE = int(os.getenv("DITTO_MAX_SIZE", "768"))

_video_frame_cursors: dict[str, int] = {}
_control_lock = threading.Lock()
_active_task_code: str | None = None
_cancelled_codes: set[str] = set()
_sdk_ref: StreamSDK | None = None


def _emit(payload: dict[str, Any]) -> None:
    _ipc_out.write(json.dumps(payload, ensure_ascii=False) + "\n")
    _ipc_out.flush()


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
    allowed = (DATA_ROOT.resolve(), OUTPUT_ROOT.resolve())
    if not any(resolved == root or root in resolved.parents for root in allowed):
        raise ValueError(f"媒体路径不在允许目录内：{resolved}")
    if not resolved.exists():
        raise FileNotFoundError(f"找不到媒体文件：{resolved}")
    return resolved


def _prepare_avatar_image(media_path: Path) -> Path:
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


def _warmup_avatar(sdk: StreamSDK) -> None:
    try:
        state_file = DATA_ROOT / "state.json"
        if not state_file.exists():
            return
        state = json.loads(state_file.read_text(encoding="utf-8"))
        active_char = (state.get("active_character") or "").strip()
        profiles = state.get("character_profiles") if isinstance(state.get("character_profiles"), dict) else {}
        prof = profiles.get(active_char) if active_char and isinstance(profiles.get(active_char), dict) else {}
        prof_av = (prof.get("avatars") or {}).get("video") if isinstance(prof.get("avatars"), dict) else {}
        avatar_name = (
            (prof_av.get("filename") if isinstance(prof_av, dict) else "")
            or (state.get("avatar") or "")
        ).strip()
        if not avatar_name:
            return
        avatar_path = DATA_ROOT / "input" / avatar_name
        if not avatar_path.exists():
            return
        is_video_file = (
            avatar_path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
            and not avatar_path.name.startswith("photo-")
        )
        use_video_driver = VIDEO_MODE and is_video_file
        source_media = avatar_path if use_video_driver else _prepare_avatar_image(avatar_path)
        n_frames = TEMPLATE_N_FRAMES if use_video_driver else -1
        t0 = time.perf_counter()
        crop_scale = float(sdk.default_kwargs.get("crop_scale", 2.3))
        smo_k_s = int(sdk.default_kwargs.get("smo_k_s", 13))
        crop_kwargs = {
            "crop_scale": crop_scale,
            "crop_vx_ratio": sdk.default_kwargs.get("crop_vx_ratio", 0),
            "crop_vy_ratio": sdk.default_kwargs.get("crop_vy_ratio", -0.125),
            "crop_flag_do_rot": sdk.default_kwargs.get("crop_flag_do_rot", True),
        }
        source_info = sdk.avatar_registrar(str(source_media), max_dim=MAX_SIZE, n_frames=n_frames, **crop_kwargs)
        if len(source_info["x_s_info_lst"]) > 1 and smo_k_s > 1:
            from core.atomic_components.avatar_registrar import smooth_x_s_info_lst  # type: ignore

            source_info["x_s_info_lst"] = smooth_x_s_info_lst(source_info["x_s_info_lst"], smo_k=smo_k_s)
        if not hasattr(sdk, "_source_info_cache"):
            sdk._source_info_cache = {}
        sdk._source_info_cache[(str(source_media), MAX_SIZE, int(n_frames), crop_scale)] = source_info
        logger.info(
            "当前角色底板特征预热完成（mode=%s, frames=%d, 耗时 %.2fs）",
            "video" if use_video_driver else "image",
            len(source_info["x_s_info_lst"]),
            time.perf_counter() - t0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("角色底板预热跳过：%s", exc)


def _handle_render(sdk: StreamSDK, job: dict[str, Any]) -> None:
    global _active_task_code
    task_code = job["code"]
    with _control_lock:
        if task_code in _cancelled_codes:
            _cancelled_codes.discard(task_code)
            _emit({"event": "cancelled", "code": task_code, "msg": "任务已打断"})
            return
        _active_task_code = task_code
    t0 = time.perf_counter()
    out_path: Path | None = None
    try:
        _emit({"event": "progress", "code": task_code, "progress": 10, "msg": "正在生成口型"})
        audio_path = _resolve_media_path(job["audio_url"])
        video_path = _resolve_media_path(job["video_url"])
        is_video_file = (
            video_path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp")
            and not video_path.name.startswith("photo-")
        )
        use_video_driver = VIDEO_MODE and is_video_file
        source_media = video_path if use_video_driver else _prepare_avatar_image(video_path)

        TEMP_ROOT.mkdir(parents=True, exist_ok=True)
        out_name = f"{task_code}-r.mp4"
        out_path = TEMP_ROOT / out_name

        frame_offset = _video_frame_cursors.get(str(source_media), 0) if use_video_driver else 0
        if use_video_driver:
            setup_kwargs: dict[str, Any] = {
                "max_size": MAX_SIZE,
                "sampling_timesteps": SAMPLING_STEPS,
                "smo_k_d": SMO_K_D,
                "template_n_frames": TEMPLATE_N_FRAMES,
                "frame_offset": frame_offset,
                "use_d_keys": {"exp": EXP_SCALE},
            }
        else:
            setup_kwargs = {
                "max_size": MAX_SIZE,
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

        with _control_lock:
            if task_code in _cancelled_codes:
                _cancelled_codes.discard(task_code)
                _emit({"event": "cancelled", "code": task_code, "msg": "任务已打断"})
                return

        _emit({"event": "progress", "code": task_code, "progress": 35, "msg": "正在生成口型"})
        ditto_run(sdk, str(audio_path), str(source_media), str(out_path), more_kwargs={"setup_kwargs": setup_kwargs})

        if getattr(sdk, "cancelled", False) or task_code in _cancelled_codes:
            try:
                out_path.unlink(missing_ok=True)
            except OSError:
                pass
            logger.info("任务 %s 已立即打断，耗时 %.2fs", task_code, time.perf_counter() - t0)
            _emit({"event": "cancelled", "code": task_code, "msg": "任务已打断"})
            return

        if use_video_driver:
            generated_n = int(getattr(sdk, "last_generated_frames", 0) or 0)
            total_src = int(getattr(sdk, "source_info_frames", 0) or 0)
            if generated_n > 0 and total_src > 1:
                period = 2 * (total_src - 1)
                _video_frame_cursors[str(source_media)] = (frame_offset + generated_n) % period

        if not out_path.exists() or out_path.stat().st_size == 0:
            raise RuntimeError("Ditto 渲染未生成有效视频文件")

        elapsed = time.perf_counter() - t0
        logger.info("任务 %s 渲染完成，耗时 %.2fs -> %s", task_code, elapsed, out_path)
        _emit({"event": "done", "code": task_code, "result": f"/{out_name}", "msg": "任务完成"})
    except Exception as exc:  # noqa: BLE001
        if getattr(sdk, "cancelled", False) or task_code in _cancelled_codes:
            if out_path is not None:
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass
            logger.info("任务 %s 已立即打断，耗时 %.2fs", task_code, time.perf_counter() - t0)
            _emit({"event": "cancelled", "code": task_code, "msg": "任务已打断"})
            return
        logger.exception("任务 %s 失败：%s", task_code, exc)
        _emit({"event": "error", "code": task_code, "msg": str(exc)})
    finally:
        with _control_lock:
            if _active_task_code == task_code:
                _active_task_code = None
            _cancelled_codes.discard(task_code)


def main() -> None:
    global _sdk_ref
    t0 = time.perf_counter()
    cuda_ok = torch.cuda.is_available()
    logger.info("正在加载 Ditto-TalkingHead 模型（GPU=%s）...", cuda_ok)
    sdk = StreamSDK(str(CFG_PKL), str(DATA_MODEL_ROOT))
    _sdk_ref = sdk
    logger.info("Ditto 模型加载完成，耗时 %.2fs", time.perf_counter() - t0)
    _warmup_avatar(sdk)
    _emit({"event": "ready", "cuda": cuda_ok})

    job_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def _stdin_loop() -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                cmd = json.loads(line)
            except json.JSONDecodeError:
                continue
            action = cmd.get("cmd")
            if action == "render":
                job_queue.put(cmd["job"])
            elif action == "cancel":
                code = str(cmd.get("code") or "")
                if code:
                    with _control_lock:
                        _cancelled_codes.add(code)
                        should_cancel = (_active_task_code == code)
                    if should_cancel and _sdk_ref is not None:
                        _sdk_ref.cancel()
            elif action == "exit":
                with _control_lock:
                    if _sdk_ref is not None:
                        _sdk_ref.cancel()
                job_queue.put(None)
                break
        job_queue.put(None)

    threading.Thread(target=_stdin_loop, name="ditto-stdin-ctrl", daemon=True).start()

    while True:
        job = job_queue.get()
        if job is None:
            break
        _handle_render(sdk, job)


if __name__ == "__main__":
    main()
