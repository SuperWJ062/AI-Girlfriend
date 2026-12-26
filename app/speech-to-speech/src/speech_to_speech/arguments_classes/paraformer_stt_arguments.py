from dataclasses import dataclass, field
from typing import Optional


@dataclass
class ParaformerSTTHandlerArguments:
    paraformer_stt_model_name: str = field(
        default="paraformer-zh",
        metadata={
            "help": "The pretrained model or local model directory to use. Default is 'paraformer-zh'."
        },
    )
    paraformer_stt_device: str = field(
        default="cuda",
        metadata={"help": "The device type on which the model will run. Default is 'cuda' for GPU acceleration."},
    )
    paraformer_stt_punc_model: Optional[str] = field(
        default=None,
        metadata={
            "help": "Optional punctuation restoration model name or local directory (e.g. ct-punc)."
        },
    )
    paraformer_stt_language: Optional[str] = field(
        default="zh",
        metadata={"help": "Language code attached to emitted transcriptions. Default is 'zh'."},
    )
