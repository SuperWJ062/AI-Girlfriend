"""模拟「按住说话」：说完只给 2.1s 静音 + commit（和前端松开按钮完全一致）。"""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path

import numpy as np
import soundfile as sf
import websockets
from scipy.signal import resample_poly

ROOT = Path(__file__).resolve().parents[1]
INPUT_WAV = ROOT / "artifacts" / "tts-smoke.wav"
URL = "ws://127.0.0.1:8766/v1/realtime"
SAMPLE_RATE = 16000
CHUNK_SAMPLES = 320
# 与前端 stopRecording 完全一致的尾部静音
TAIL_SILENCE_MS = 500 + 1600


def load_input() -> bytes:
    audio, source_rate = sf.read(INPUT_WAV, always_2d=True)
    mono = audio.mean(axis=1)
    # 掐掉之前冒烟补的 12s 静音，只留前 ~2.8s 语音
    keep = int(len(mono) * 0.19)
    mono = mono[:keep]
    if source_rate != SAMPLE_RATE:
        mono = resample_poly(mono, SAMPLE_RATE, source_rate)
    return (np.clip(mono, -1.0, 1.0) * 32767).astype(np.int16).tobytes()


async def main() -> None:
    input_audio = load_input()
    tail = np.zeros(int(SAMPLE_RATE * TAIL_SILENCE_MS / 1000), dtype=np.int16).tobytes()

    async with websockets.connect(
        URL, additional_headers=[("Authorization", "Bearer local")], max_size=2**24
    ) as socket:
        await asyncio.wait_for(socket.recv(), timeout=10)  # session.created

        async def send(pcm: bytes) -> None:
            chunk_bytes = CHUNK_SAMPLES * 2
            for offset in range(0, len(pcm), chunk_bytes):
                chunk = pcm[offset : offset + chunk_bytes].ljust(chunk_bytes, b"\0")
                await socket.send(json.dumps({
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(chunk).decode(),
                }))

        await send(input_audio)
        await send(tail)
        await socket.send(json.dumps({"type": "input_audio_buffer.commit"}))

        transcript = ""
        done = False
        deadline = asyncio.get_event_loop().time() + 90
        while not done and asyncio.get_event_loop().time() < deadline:
            event = json.loads(await asyncio.wait_for(socket.recv(), timeout=90))
            etype = event.get("type", "")
            if etype == "conversation.item.input_audio_transcription.completed":
                transcript = event.get("transcript", "")
                done = True
            elif etype == "response.done":
                done = True
        print("RESULT_TRANSCRIPT=", transcript)
        print("VERDICT=", "PASS" if ("回来" in transcript and "你好" in transcript) else "TRUNCATED")


if __name__ == "__main__":
    asyncio.run(main())