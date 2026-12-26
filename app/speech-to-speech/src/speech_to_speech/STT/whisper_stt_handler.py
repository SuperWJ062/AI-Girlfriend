from __future__ import annotations

import logging
import re
from copy import copy
from typing import Any, Iterator, Optional

import numpy as np
import torch
from rich.console import Console
from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

from speech_to_speech.pipeline.handler_types import STTIn, STTOut
from speech_to_speech.pipeline.messages import PartialTranscription, Transcription
from speech_to_speech.STT.base_stt_handler import BaseSTTHandler

logger = logging.getLogger(__name__)
console = Console()

# ── Whisper 底噪幻觉过滤 ─────────────────────────────────────
# Whisper large-v3 对安静/底噪/风扇声的音频段会硬编出「字幕组」风格的句子
# （实测输出过「中文字幕志愿者 杨茜茜」）。这些不是用户说的话，放进对话
# 会打断正在播放的回复并污染记忆。命中即丢弃：下游 transcription_notifier
# 对空转写只补完成事件、不会触发 LLM，所以丢弃是安全的。
_WHISPER_HALLUCINATION_RE = re.compile(
    r"^\s*(?:"
    r"中文字幕|字幕(?:组|由|提供|制作)|谢谢(?:观看|收看)|请(?:订阅|点赞|关注)|更多(?:精彩|视频)|"
    r"翻译:?|时间轴|校对:?|后期:?|压制:?|"
    r"thank you(?: for watching)?|please subscribe|amara\.org|subtitles? by|"
    r"]\s*(?:music|applause|silence)\s*\["
    r")",
    re.IGNORECASE,
)


def _is_hallucination(text: str) -> bool:
    return bool(text.strip()) and bool(_WHISPER_HALLUCINATION_RE.match(text))


SUPPORTED_LANGUAGES = [
    "en",
    "fr",
    "es",
    "zh",
    "ja",
    "ko",
    "hi",
    "de",
    "pt",
    "pl",
    "it",
    "nl",
]


class WhisperSTTHandler(BaseSTTHandler):
    """
    Handles the Speech To Text generation using a Whisper model.
    """

    def setup(
        self,
        model_name: str = "distil-whisper/distil-large-v3",
        device: str = "cuda",
        torch_dtype: str = "float16",
        compile_mode: Optional[str] = None,
        language: Optional[str] = None,
        gen_kwargs: dict[str, Any] = {},
    ) -> None:
        self.device = device
        self.torch_dtype = getattr(torch, torch_dtype)
        self.compile_mode = compile_mode
        self.gen_kwargs = gen_kwargs
        self.start_language = language
        self.last_language = language if language != "auto" else None
        if self.last_language is not None:
            self.gen_kwargs["language"] = self.last_language

        self.processor = AutoProcessor.from_pretrained(model_name)
        self.model = AutoModelForSpeechSeq2Seq.from_pretrained(
            model_name,
            torch_dtype=self.torch_dtype,
        ).to(device)

        # 中文口语识别优化：引导简体中文、中文标点与日常口语用词，降低同音别字率
        self._zh_prompt_ids = None
        if self.last_language == "zh":
            try:
                self._zh_prompt_ids = self.processor.get_prompt_ids(
                    "以下是普通话日常简体中文聊天对话，使用规范简体字和中文标点符号。",
                    return_tensors="pt",
                ).to(self.device)
            except Exception:
                self._zh_prompt_ids = None

        # compile
        if self.compile_mode:
            self.model.generation_config.cache_implementation = "static"
            self.model.forward = torch.compile(self.model.forward, mode=self.compile_mode, fullgraph=True)
        self.warmup()

    def prepare_model_inputs(self, audio: np.ndarray) -> torch.Tensor:
        input_features = self.processor(audio, sampling_rate=16000, return_tensors="pt").input_features
        input_features = input_features.to(self.device, dtype=self.torch_dtype)

        return input_features

    def warmup(self) -> None:
        logger.info(f"Warming up {self.__class__.__name__}")

        # 2 warmup steps for no compile or compile mode with CUDA graphs capture
        n_steps = 1 if self.compile_mode == "default" else 2
        dummy_input = torch.randn(
            (1, self.model.config.num_mel_bins, 3000),
            dtype=self.torch_dtype,
            device=self.device,
        )
        if self.compile_mode not in (None, "default"):
            # generating more tokens than previously will trigger CUDA graphs capture
            # one should warmup with a number of generated tokens above max tokens targeted for subsequent generation
            # hence, having min_new_tokens < max_new_tokens in the future doesn't make sense
            warmup_gen_kwargs = {
                "min_new_tokens": self.gen_kwargs["max_new_tokens"],  # Yes, assign max_new_tokens to min_new_tokens
                "max_new_tokens": self.gen_kwargs["max_new_tokens"],
                **self.gen_kwargs,
            }
        else:
            warmup_gen_kwargs = self.gen_kwargs

        if self.device == "cuda":
            start_event = torch.cuda.Event(enable_timing=True)
            end_event = torch.cuda.Event(enable_timing=True)
            torch.cuda.synchronize()
            start_event.record()

        for _ in range(n_steps):
            _ = self.model.generate(dummy_input, **warmup_gen_kwargs)

        if self.device == "cuda":
            end_event.record()
            torch.cuda.synchronize()

            logger.info(
                f"{self.__class__.__name__}:  warmed up! time: {start_event.elapsed_time(end_event) * 1e-3:.3f} s"
            )

    def process(self, vad_audio: STTIn) -> Iterator[STTOut]:
        logger.debug("infering whisper...")

        input_features = self.prepare_model_inputs(vad_audio.audio)
        is_progressive = getattr(vad_audio, "mode", None) == "progressive"
        call_kwargs = copy(self.gen_kwargs)
        if self._zh_prompt_ids is not None:
            call_kwargs["prompt_ids"] = self._zh_prompt_ids
        # 最终定稿转写使用 beam search (num_beams=3) 结合整句上下文选词，大幅减少“椅背/蚁背”类同音别字；
        # 说话中途的 progressive 实时预览保持快速贪心解码。
        if not is_progressive and not self.compile_mode:
            call_kwargs.setdefault("num_beams", 3)
        pred_ids = self.model.generate(input_features, **call_kwargs)
        if self.start_language not in (None, "auto"):
            language_code = self.last_language or self.start_language
        else:
            language_code = None
            if pred_ids.ndim >= 2 and pred_ids.shape[1] > 1:
                token = self.processor.tokenizer.decode(pred_ids[0, 1])
                if token.startswith("<|") and token.endswith("|>"):
                    language_code = token[2:-2]

            if language_code not in SUPPORTED_LANGUAGES:
                logger.warning("Whisper detected unsupported or missing language token: %s", language_code)
                if self.last_language is not None:
                    gen_kwargs = copy(self.gen_kwargs)
                    gen_kwargs["language"] = self.last_language
                    language_code = self.last_language
                    pred_ids = self.model.generate(input_features, **gen_kwargs)
            else:
                self.last_language = language_code

        pred_text = self.processor.batch_decode(pred_ids, skip_special_tokens=True, decode_with_timestamps=False)[0]

        if _is_hallucination(pred_text):
            logger.warning("Whisper 底噪幻觉已丢弃: %s", pred_text.strip()[:60])
            pred_text = ""

        logger.debug("finished whisper inference")
        console.print(f"[yellow]USER: {pred_text}")
        logger.debug(f"Language Code Whisper: {language_code}")

        if self.start_language == "auto" and language_code:
            language_code += "-auto"

        # ── 渐进式碎片不得触发 LLM / 提交回合 ──────────────────────
        # VAD 在"确认说话开始"后会把说话中累积的音频按 progressive 模式
        # 持续喂给 STT（用于界面实时显示）。原版这里无差别 yield 最终
        # Transcription —— 开头 0.2 秒的小碎片被 Whisper 瞎猜成"您好"后
        # 直接提交回合，用户后面说的全部按 stale 丢弃。实测表现就是
        # "只听两个字，后面的话根本不听"。
        # PartialTranscription 的设计注释明确：只给显示，不转发 LLM。
        # 只有 VAD 软结束（mode="final"）产出的才是真正要说的话。
        if getattr(vad_audio, "mode", None) == "progressive":
            yield PartialTranscription(
                text=pred_text,
                turn_id=vad_audio.turn_id,
                turn_revision=vad_audio.turn_revision,
            )
            return

        yield Transcription(
            text=pred_text,
            language_code=language_code,
            turn_id=vad_audio.turn_id,
            turn_revision=vad_audio.turn_revision,
            speech_stopped_at_s=vad_audio.created_at_s,
        )
