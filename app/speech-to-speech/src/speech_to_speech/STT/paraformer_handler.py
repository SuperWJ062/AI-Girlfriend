from __future__ import annotations

import logging
import os
import re
import threading
import time
from typing import Any, Iterator, Optional

import numpy as np
import torch
from rich.console import Console

from speech_to_speech.pipeline.handler_types import STTIn, STTOut
from speech_to_speech.pipeline.messages import PartialTranscription, Transcription
from speech_to_speech.STT.base_stt_handler import BaseSTTHandler

logger = logging.getLogger(__name__)
console = Console()

# 去除中文字符之间多余的空格，但保留英文单词之间的空格
_CJK_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])")


def _clean_paraformer_text(text: str) -> str:
    return _CJK_SPACE_RE.sub("", text.strip())


class ParaformerSTTHandler(BaseSTTHandler):
    """
    Handles the Speech To Text generation using a Paraformer model (FunASR).
    The default for this model is set to Chinese (paraformer-zh).
    """

    def setup(
        self,
        model_name: str = "paraformer-zh",
        device: str = "cuda",
        punc_model: Optional[str] = None,
        language: Optional[str] = "zh",
        gen_kwargs: dict[str, Any] = {},
    ) -> None:
        self.device = device
        self.language = language or "zh"
        self.gen_kwargs = dict(gen_kwargs) if gen_kwargs else {}
        self._punc_model: Any = None
        self._punc_thread: Optional[threading.Thread] = None
        self._asr_correct_enabled = os.getenv("AI_GIRLFRIEND_ASR_CORRECT", "1").strip() not in ("0", "false", "False")
        self._asr_correct_url = os.getenv("AI_GIRLFRIEND_ASR_CORRECT_URL", "http://127.0.0.1:7860/api/asr-correct").strip()
        self._http_client: Any = None
        if self._asr_correct_enabled and self._asr_correct_url:
            try:
                import httpx
                self._http_client = httpx.Client(timeout=2.5)
            except Exception:
                self._http_client = None

        resolved_model = os.path.abspath(model_name) if os.path.exists(model_name) else model_name
        resolved_punc = (
            (os.path.abspath(punc_model) if os.path.exists(punc_model) else punc_model)
            if punc_model
            else None
        )

        try:
            from funasr import AutoModel
        except ModuleNotFoundError as exc:
            raise ModuleNotFoundError(
                "Paraformer STT requires the optional 'paraformer' extra. "
                "Install it with `pip install funasr`."
            ) from exc

        logger.info("Loading Paraformer STT model: %s (device=%s)", resolved_model, device)
        self.model = AutoModel(
            model=resolved_model,
            device=device,
            disable_update=True,
        )
        self.warmup()

        if resolved_punc:
            self._punc_thread = threading.Thread(
                target=self._load_punc_async,
                args=(AutoModel, resolved_punc, device),
                name="paraformer-punc-loader",
                daemon=True,
            )
            self._punc_thread.start()

    def _load_punc_async(self, auto_model_cls: Any, punc_path: str, device: str) -> None:
        t0 = time.perf_counter()
        try:
            logger.info("Background loading punctuation model: %s", punc_path)
            punc = auto_model_cls(
                model=punc_path,
                device=device,
                disable_update=True,
            )
            # 轻量预热一次，避免首句加标点卡顿
            _ = punc.generate(input="你好", disable_pbar=True)
            self._punc_model = punc
            logger.info("Punctuation model ready in %.2fs", time.perf_counter() - t0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Background punctuation model load failed (will continue without punc): %s", exc)

    def warmup(self) -> None:
        logger.info(f"Warming up {self.__class__.__name__}")

        dummy_input = np.zeros(8000, dtype=np.float32)
        if self.device == "cuda" and torch.cuda.is_available():
            start_event = torch.cuda.Event(enable_timing=True)
            end_event = torch.cuda.Event(enable_timing=True)
            torch.cuda.synchronize()
            start_event.record()
            _ = self.model.generate(input=dummy_input, batch_size_s=300, disable_pbar=True)
            end_event.record()
            torch.cuda.synchronize()
            logger.info(
                f"{self.__class__.__name__}: warmed up! time: {start_event.elapsed_time(end_event) * 1e-3:.3f} s"
            )
        else:
            _ = self.model.generate(input=dummy_input, batch_size_s=300, disable_pbar=True)

    def process(self, vad_audio: STTIn) -> Iterator[STTOut]:
        logger.debug("infering paraformer...")

        is_progressive = getattr(vad_audio, "mode", None) == "progressive"
        audio = vad_audio.audio
        if audio is None or len(audio) == 0:
            pred_text = ""
        else:
            if audio.dtype != np.float32:
                audio = audio.astype(np.float32)
            res = self.model.generate(
                input=audio,
                batch_size_s=300,
                disable_pbar=True,
                **self.gen_kwargs,
            )
            raw_text = res[0].get("text", "") if res and isinstance(res[0], dict) else ""
            pred_text = _clean_paraformer_text(raw_text)

            punc = self._punc_model
            if pred_text and not is_progressive and punc is not None:
                try:
                    punc_res = punc.generate(input=pred_text, disable_pbar=True)
                    punc_text = punc_res[0].get("text", "") if punc_res and isinstance(punc_res[0], dict) else ""
                    if punc_text:
                        pred_text = _clean_paraformer_text(punc_text)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Punctuation restoration skipped: %s", exc)

            if pred_text and not is_progressive and self._http_client is not None and len(pred_text) > 2:
                t_corr = time.perf_counter()
                try:
                    resp = self._http_client.post(self._asr_correct_url, json={"text": pred_text})
                    if resp.status_code == 200:
                        data = resp.json()
                        corrected = str(data.get("text") or "").strip()
                        corr_ms = (time.perf_counter() - t_corr) * 1000
                        if corrected and corrected != pred_text:
                            logger.info("ASR LLM 纠错 (%.0fms): %s -> %s", corr_ms, pred_text, corrected)
                            pred_text = corrected
                        else:
                            logger.info("ASR LLM 纠错无改动 (%.0fms)", corr_ms)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("ASR LLM correction skipped: %s", exc)

        if hasattr(torch, "mps") and hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            torch.mps.empty_cache()

        logger.debug("finished paraformer inference")
        console.print(f"[yellow]USER: {pred_text}")

        if is_progressive:
            yield PartialTranscription(
                text=pred_text,
                turn_id=vad_audio.turn_id,
                turn_revision=vad_audio.turn_revision,
            )
            return

        yield Transcription(
            text=pred_text,
            language_code=self.language,
            turn_id=vad_audio.turn_id,
            turn_revision=vad_audio.turn_revision,
            speech_stopped_at_s=vad_audio.created_at_s,
        )
