"""Windows 原生 Ditto-TalkingHead 对口型服务（兼容 HeyGem /easy/submit 与 /easy/query 接口）。

监听 127.0.0.1:8383，主进程不加载任何 GPU 模型（0 显存占用），由独立子进程 worker.py 持有模型：
- 开启数字人开关时拉起 worker.py 并预热底板特征；
- 关闭数字人开关时直接终止 worker.py，操作系统 <50ms 内 100% 回收全部显存，无析构卡顿。
"""

from __future__ import annotations

import atexit
import json
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from typing import Any

from fastapi import FastAPI, Query
from pydantic import BaseModel
import uvicorn

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("ditto-server")

HERE = Path(__file__).resolve().parent
APP_ROOT = HERE.parent
DATA_ROOT = APP_ROOT / "heygem-data"
WORKER_SCRIPT = HERE / "worker.py"

EXP_SCALE = float(os.getenv("DITTO_EXP_SCALE", "0.55"))
SAMPLING_STEPS = int(os.getenv("DITTO_SAMPLING_STEPS", "12"))
BLINK_OPEN_FRAMES = int(os.getenv("DITTO_BLINK_OPEN_FRAMES", "45"))

app = FastAPI(title="Ditto Native Lipsync Server")

_proc_lock = threading.Lock()
_stdin_lock = threading.Lock()
_worker_proc: subprocess.Popen[str] | None = None
_worker_ready = False
_worker_loading = False
_worker_cuda = True
_ready_event = threading.Event()
_job_done_event = threading.Event()

_tasks: dict[str, dict[str, Any]] = {}
_tasks_lock = threading.Lock()
_job_queue: queue.Queue[dict[str, Any]] = queue.Queue()
_active_task_code: str | None = None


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


def _reader_loop(proc: subprocess.Popen[str]) -> None:
    global _worker_ready, _worker_loading, _worker_cuda, _active_task_code
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            ev = msg.get("event")
            if ev == "ready":
                with _proc_lock:
                    if _worker_proc is proc:
                        _worker_ready = True
                        _worker_loading = False
                        _worker_cuda = bool(msg.get("cuda", True))
                        _ready_event.set()
            elif ev == "progress":
                code = msg.get("code")
                with _tasks_lock:
                    if code in _tasks:
                        _tasks[code]["progress"] = msg.get("progress", 10)
                        _tasks[code]["msg"] = msg.get("msg", "正在生成口型")
            elif ev == "done":
                code = msg.get("code")
                with _tasks_lock:
                    if code in _tasks:
                        _tasks[code].update(
                            {
                                "status": 2,
                                "progress": 100,
                                "result": msg.get("result", ""),
                                "msg": msg.get("msg", "任务完成"),
                            }
                        )
                if _active_task_code == code:
                    _active_task_code = None
                    _job_done_event.set()
            elif ev == "cancelled":
                code = msg.get("code")
                with _tasks_lock:
                    _tasks.pop(code, None)
                if _active_task_code == code:
                    _active_task_code = None
                    _job_done_event.set()
            elif ev == "error":
                code = msg.get("code")
                with _tasks_lock:
                    if code in _tasks:
                        _tasks[code].update(
                            {
                                "status": 3,
                                "progress": 0,
                                "result": "",
                                "msg": msg.get("msg", "渲染失败"),
                            }
                        )
                if _active_task_code == code:
                    _active_task_code = None
                    _job_done_event.set()
    finally:
        with _proc_lock:
            if _worker_proc is proc:
                _worker_ready = False
                _worker_loading = False
                _ready_event.set()
        if _active_task_code is not None:
            code = _active_task_code
            _active_task_code = None
            with _tasks_lock:
                if code in _tasks and _tasks[code].get("status") == 1:
                    _tasks[code].update({"status": 3, "progress": 0, "result": "", "msg": "数字人已关闭"})
            _job_done_event.set()


def _ensure_worker_started() -> subprocess.Popen[str]:
    global _worker_proc, _worker_ready, _worker_loading
    with _proc_lock:
        if _worker_proc is not None and _worker_proc.poll() is None:
            return _worker_proc
        _worker_ready = False
        _worker_loading = True
        _ready_event.clear()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            [sys.executable, "-u", str(WORKER_SCRIPT)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,  # 直接继承父进程 stderr -> app/logs/ditto.stderr.log
            text=True,
            encoding="utf-8",
            bufsize=1,
            cwd=str(HERE),
            creationflags=creationflags,
        )
        _worker_proc = proc
        threading.Thread(target=_reader_loop, args=(proc,), name="ditto-ipc-reader", daemon=True).start()
        return proc


def _kill_worker() -> bool:
    """立即终止 GPU 子进程，操作系统毫秒级回收 100% 显存。"""
    global _worker_proc, _worker_ready, _worker_loading, _active_task_code
    t0 = time.perf_counter()
    with _proc_lock:
        proc = _worker_proc
        _worker_proc = None
        _worker_ready = False
        _worker_loading = False
        _ready_event.set()
    if proc is None:
        return False
    if proc.poll() is None:
        logger.info("正在实时卸载 Ditto 数字人模型并释放显存（PID=%s）...", proc.pid)
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:  # noqa: BLE001
            pass
    # 清理尚未执行的排队任务
    while True:
        try:
            queued = _job_queue.get_nowait()
            code = queued.get("code")
            with _tasks_lock:
                if code in _tasks and _tasks[code].get("status") == 1:
                    _tasks[code].update({"status": 3, "progress": 0, "result": "", "msg": "数字人已关闭"})
            _job_queue.task_done()
        except queue.Empty:
            break
    if _active_task_code is not None:
        code = _active_task_code
        _active_task_code = None
        with _tasks_lock:
            if code in _tasks and _tasks[code].get("status") == 1:
                _tasks[code].update({"status": 3, "progress": 0, "result": "", "msg": "数字人已关闭"})
        _job_done_event.set()
    logger.info("Ditto 数字人模型已卸载，显存已释放（耗时 %.3fs）", time.perf_counter() - t0)
    return True


def _dispatch_loop() -> None:
    global _active_task_code
    while True:
        job = _job_queue.get()
        code = job["code"]
        try:
            with _tasks_lock:
                if code not in _tasks:
                    continue
            proc = _ensure_worker_started()
            _ready_event.wait(timeout=180)
            with _proc_lock:
                still_alive = _worker_proc is proc and proc.poll() is None and _worker_ready
            if not still_alive:
                with _tasks_lock:
                    if code in _tasks and _tasks[code].get("status") == 1:
                        _tasks[code].update({"status": 3, "progress": 0, "result": "", "msg": "数字人引擎未就绪或已关闭"})
                continue
            with _tasks_lock:
                if code not in _tasks:
                    continue
                _active_task_code = code
            _job_done_event.clear()
            assert proc.stdin is not None
            with _stdin_lock:
                proc.stdin.write(json.dumps({"cmd": "render", "job": job}, ensure_ascii=False) + "\n")
                proc.stdin.flush()
            _job_done_event.wait()
        except Exception as exc:  # noqa: BLE001
            logger.exception("派发任务 %s 失败：%s", code, exc)
            with _tasks_lock:
                if code in _tasks:
                    _tasks[code].update({"status": 3, "progress": 0, "result": "", "msg": str(exc)})
        finally:
            _job_queue.task_done()


class SubmitRequest(BaseModel):
    audio_url: str
    video_url: str
    code: str
    chaofen: int = 0
    watermark_switch: int = 0
    pn: int = 0


@app.on_event("startup")
def _on_startup() -> None:
    atexit.register(_kill_worker)
    threading.Thread(target=_dispatch_loop, name="ditto-dispatcher", daemon=True).start()
    if _is_lipsync_enabled_in_state():
        _ensure_worker_started()
    else:
        logger.info("当前数字人开关为关闭状态，跳过模型加载（0 显存待命）")


@app.on_event("shutdown")
def _on_shutdown() -> None:
    _kill_worker()


@app.post("/unload")
def unload_model() -> dict[str, Any]:
    unloaded = _kill_worker()
    return {"ok": True, "unloaded": unloaded}


@app.post("/load")
def load_model() -> dict[str, Any]:
    with _proc_lock:
        if _worker_proc is not None and _worker_proc.poll() is None and _worker_ready:
            return {"ok": True, "loaded": True}
    _ensure_worker_started()
    return {"ok": True, "loading": True}


@app.get("/health")
def health() -> dict[str, Any]:
    with _proc_lock:
        alive = _worker_proc is not None and _worker_proc.poll() is None
        ready = alive and _worker_ready
        loading = alive and _worker_loading
    return {
        "ok": True,
        "engine": "ditto-talkinghead-native",
        "ready": ready,
        "loading": loading,
        "cuda": _worker_cuda,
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


@app.post("/easy/cancel")
def cancel(code: str = Query(...)) -> dict[str, Any]:
    # 立刻从排队列表移除，并通知 GPU worker 立即打断当前渲染（不卸载模型，立即衔接下一轮）。
    with _tasks_lock:
        existed = _tasks.pop(code, None) is not None
        is_active = _active_task_code == code
    if is_active:
        with _proc_lock:
            proc = _worker_proc
        if proc is not None and proc.poll() is None and proc.stdin is not None:
            try:
                with _stdin_lock:
                    proc.stdin.write(json.dumps({"cmd": "cancel", "code": code}, ensure_ascii=False) + "\n")
                    proc.stdin.flush()
            except OSError:
                pass
    return {"cancelled": existed or is_active}


@app.get("/easy/query")
def query(code: str = Query(...)) -> dict[str, Any]:
    with _tasks_lock:
        task = _tasks.get(code)
        if task is None:
            return {"code": 10004, "data": {}, "msg": "任务不存在", "success": True}
        data = dict(task)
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
