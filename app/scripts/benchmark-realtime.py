"""Offline foreground media benchmark. No LLM calls. Run with the bundled Python."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

APP = Path(__file__).resolve().parents[1]
RUNTIME = APP.parent / "runtime"
CASES = [(768, 8), (768, 6), (768, 4), (640, 8), (640, 6), (512, 6)]


def synth(folder):
    sys.path.insert(0, str(APP / "omnivoice"))
    import server as voice
    from fastapi.testclient import TestClient
    voice._voices_dir = APP / "voices"
    voice._model_dir = APP.parent / "AI-Girlfriend-Models/tts/omnivoice"
    voice._default_voice = "苏晚-单句"
    with TestClient(voice.app) as client:
        for i, text in enumerate(["你好，今天过得怎么样？", "今天晚上我们一起去散步吧。", "明天上午十点，记得提醒我去参加面试。"]):
            start = time.perf_counter()
            r = client.post("/tts", json={"text": text, "speed": 0.85})
            r.raise_for_status()
            (folder / f"{i}.wav").write_bytes(r.content)
            print("TTS", i, round(time.perf_counter() - start, 3), flush=True)


def render(folder, repeats):
    sys.path.insert(0, str(APP / "ditto-server"))
    import worker as w
    w.TEMP_ROOT = w.OUTPUT_ROOT = folder
    state = json.loads((w.DATA_ROOT / "state.json").read_text(encoding="utf-8"))
    profile = state.get("character_profiles", {}).get(state.get("active_character"), {})
    name = profile.get("avatars", {}).get("video", {}).get("filename") or state["avatar"]
    src = w._resolve_media_path(str(w.DATA_ROOT / "input" / name))
    sdk = w.StreamSDK(str(w.CFG_PKL), str(w.DATA_MODEL_ROOT))
    w._warmup_avatar(sdk)
    for idx in range(-1, repeats * 3):
        wav = folder / f"{max(0, idx) % 3}.wav"
        code = f"{w.MAX_SIZE}-{w.SAMPLING_STEPS}-{idx}"
        w.torch.cuda.reset_peak_memory_stats()
        start = time.perf_counter()
        w._handle_render(sdk, dict(code=code, video_url=str(src), audio_url=str(wav)))
        elapsed = time.perf_counter() - start
        path = folder / f"{code}-r.mp4"
        cap = w.cv2.VideoCapture(str(path))
        fps = cap.get(w.cv2.CAP_PROP_FPS)
        width = int(cap.get(w.cv2.CAP_PROP_FRAME_WIDTH))
        frames = 0
        while cap.grab():
            frames += 1
        cap.release()
        if not frames or not fps:
            raise RuntimeError(f"No playable frames for {code}")
        row = dict(size=w.MAX_SIZE, steps=w.SAMPLING_STEPS, index=idx, width=width,
                   seconds=elapsed, frames=frames, fps=frames / elapsed, ratio=elapsed * fps / frames,
                   torch_peak_mib=w.torch.cuda.max_memory_allocated() / 2**20,
                   audio=hashlib.sha256(wav.read_bytes()).hexdigest())
        with (folder / "results.jsonl").open("a", encoding="utf-8") as out:
            print(json.dumps(row), file=out)
        Path(str(path) + ".tmp.mp4").unlink(missing_ok=True)
        if idx < 0 or idx >= 3:
            path.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--matrix", action="store_true", help="compare all six settings")
    parser.add_argument("--video", action="store_true", help="use video driver for motion footage")
    parser.add_argument("--child", choices=["synth", "render"])
    parser.add_argument("--folder", type=Path)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    if args.child == "synth":
        return synth(args.folder)
    if args.child == "render":
        return render(args.folder, args.repeats)
    folder = APP / "output" / time.strftime("benchmark-%Y%m%d-%H%M%S")
    folder.mkdir(parents=True)
    print(folder, flush=True)
    site = RUNTIME / "python311/Lib/site-packages"
    env = dict(os.environ, PYTHONUTF8="1", DITTO_VIDEO_MODE=str(int(args.video)))
    env["PATH"] = os.pathsep.join(map(str, [RUNTIME / "ffmpeg", site / "torch/lib", env["PATH"]]))
    def run(stage, overlay, tag):
        env["PYTHONPATH"] = os.pathsep.join(map(str, [RUNTIME / overlay, site]))
        with (folder / (tag + ".log")).open("w") as log:
            subprocess.run([sys.executable, __file__, "--child", stage, "--folder", str(folder),
                            "--repeats", str(args.repeats)], env=env, check=True, stdout=log, stderr=log)
    run("synth", "omni-overlay", "tts")
    for size, steps in CASES if args.matrix else CASES[:1]:
        env.update(DITTO_MAX_SIZE=str(size), DITTO_SAMPLING_STEPS=str(steps))
        run("render", "ditto-overlay", f"{size}-{steps}")
        rows = [json.loads(line) for line in (folder / "results.jsonl").read_text().splitlines()]
        ratios = [r["ratio"] for r in rows if (r["size"], r["steps"]) == (size, steps) and r["index"] >= 0]
        print(size, steps, "median RTF", round(statistics.median(ratios), 3), flush=True)


if __name__ == "__main__":
    main()
