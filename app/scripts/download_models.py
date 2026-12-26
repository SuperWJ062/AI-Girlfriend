#!/usr/bin/env python3
"""AI Girlfriend 自动模型下载器。

自动下载项目所需的全部 6 个开源免费本地模型（合计约 7.77 GB）到 AI-Girlfriend-Models/ 目录：
  1. Ditto-TalkingHead (HuggingFace: digital-avatar/ditto-talkinghead)
  2. OmniVoice TTS     (HuggingFace: k2-fsa/OmniVoice)
  3. Paraformer-zh STT (ModelScope:  iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch)
  4. CT-Punc 标点恢复   (ModelScope:  iic/punc_ct-transformer_cn-en-common-vocab471067-large)
  5. Multilingual-E5   (HuggingFace: intfloat/multilingual-e5-small)
  6. Silero VAD        (GitHub:      snakers4/silero-vad)

支持断点续传、已存在跳过、国内镜像加速（--mirror）以及完整性检查（--check）。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODELS_ROOT = ROOT / "AI-Girlfriend-Models"

MODEL_SPECS = [
    {
        "id": "ditto",
        "name": "Ditto-TalkingHead (实时数字人驱动，~2.16 GB)",
        "source": "huggingface",
        "repo_id": "digital-avatar/ditto-talkinghead",
        "target": MODELS_ROOT / "lipsync" / "ditto-talkinghead",
        "allow_patterns": ["ditto_cfg/*", "ditto_pytorch/*"],
        "sentinel": "ditto_pytorch/models/lmdm_v0.4_hubert.pth",
    },
    {
        "id": "omnivoice",
        "name": "OmniVoice (零样本声音克隆 TTS，~3.04 GB)",
        "source": "huggingface",
        "repo_id": "k2-fsa/OmniVoice",
        "target": MODELS_ROOT / "tts" / "omnivoice",
        "allow_patterns": None,
        "sentinel": "model.safetensors",
    },
    {
        "id": "paraformer",
        "name": "Paraformer-zh (阿里达摩院中文语音识别，~1.0 GB)",
        "source": "modelscope",
        "repo_id": "iic/speech_seaco_paraformer_large_asr_nat-zh-cn-16k-common-vocab8404-pytorch",
        "target": MODELS_ROOT / "stt" / "paraformer-zh",
        "sentinel": "model.pt",
    },
    {
        "id": "ct-punc",
        "name": "CT-Punc (中文实时标点恢复，~1.1 GB)",
        "source": "modelscope",
        "repo_id": "iic/punc_ct-transformer_cn-en-common-vocab471067-large",
        "target": MODELS_ROOT / "stt" / "ct-punc",
        "sentinel": "model.pt",
    },
    {
        "id": "e5-small",
        "name": "Multilingual-E5-Small (长期记忆语义向量，~470 MB)",
        "source": "huggingface",
        "repo_id": "intfloat/multilingual-e5-small",
        "target": MODELS_ROOT / "memory" / "multilingual-e5-small",
        "allow_patterns": [
            "config.json",
            "model.safetensors",
            "sentencepiece.bpe.model",
            "special_tokens_map.json",
            "tokenizer.json",
            "tokenizer_config.json",
        ],
        "sentinel": "model.safetensors",
    },
    {
        "id": "silero-vad",
        "name": "Silero VAD (语音活动检测与断句，~12 MB)",
        "source": "github_zip",
        "url": "https://github.com/snakers4/silero-vad/archive/refs/heads/master.zip",
        "mirror_urls": [
            "https://ghfast.top/https://github.com/snakers4/silero-vad/archive/refs/heads/master.zip",
            "https://github.com/snakers4/silero-vad/archive/refs/heads/master.zip",
        ],
        "target": MODELS_ROOT / "vad" / "silero-vad",
        "sentinel": "hubconf.py",
    },
]


def is_ready(spec: dict) -> bool:
    target: Path = spec["target"]
    sentinel = target / spec["sentinel"]
    return sentinel.exists() and sentinel.stat().st_size > 0


def download_hf(spec: dict) -> None:
    from huggingface_hub import snapshot_download

    target: Path = spec["target"]
    target.mkdir(parents=True, exist_ok=True)
    kwargs = {
        "repo_id": spec["repo_id"],
        "local_dir": str(target),
        "resume_download": True,
    }
    if spec.get("allow_patterns"):
        kwargs["allow_patterns"] = spec["allow_patterns"]
    snapshot_download(**kwargs)


def download_ms(spec: dict) -> None:
    from modelscope.hub.snapshot_download import snapshot_download

    target: Path = spec["target"]
    target.mkdir(parents=True, exist_ok=True)
    snapshot_download(
        model_id=spec["repo_id"],
        local_dir=str(target),
    )


def download_github_zip(spec: dict, use_mirror: bool) -> None:
    target: Path = spec["target"]
    urls = spec["mirror_urls"] if use_mirror else [spec["url"]]
    last_err: Exception | None = None

    with tempfile.TemporaryDirectory() as tmpdir:
        zip_path = Path(tmpdir) / "repo.zip"
        for url in urls:
            try:
                print(f"    下载: {url}")
                req = urllib.request.Request(url, headers={"User-Agent": "AI-Girlfriend-Installer/1.0"})
                with urllib.request.urlopen(req, timeout=60) as resp, open(zip_path, "wb") as fh:
                    shutil.copyfileobj(resp, fh)
                last_err = None
                break
            except Exception as exc:
                last_err = exc
                print(f"    [警告] 该地址下载失败 ({exc})，尝试备用地址...")
        if last_err is not None:
            raise last_err

        extract_dir = Path(tmpdir) / "extracted"
        with zipfile.ZipFile(zip_path, "r") as zf:
            zf.extractall(extract_dir)

        subdirs = [p for p in extract_dir.iterdir() if p.is_dir()]
        src_dir = subdirs[0] if len(subdirs) == 1 else extract_dir
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src_dir, target)


def main() -> int:
    parser = argparse.ArgumentParser(description="下载 AI Girlfriend 所需的全部本地开源模型")
    parser.add_argument("--mirror", action="store_true", help="启用国内 HuggingFace 镜像 (hf-mirror.com)")
    parser.add_argument("--check", action="store_true", help="仅检查模型是否已就绪，不执行下载")
    parser.add_argument(
        "--only",
        nargs="+",
        choices=[m["id"] for m in MODEL_SPECS],
        help="仅下载指定的模型 ID",
    )
    args = parser.parse_args()

    # 确保下载阶段不处于离线模式，并接入 Windows 系统根证书库（解决部分网络下 xethub/HF SSL 校验失败）
    os.environ.pop("HF_HUB_OFFLINE", None)
    os.environ.pop("TRANSFORMERS_OFFLINE", None)
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass
    if args.mirror and not os.environ.get("HF_ENDPOINT"):
        os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"

    selected = [m for m in MODEL_SPECS if not args.only or m["id"] in args.only]

    if args.check:
        all_ok = True
        print(f"模型目录: {MODELS_ROOT}\n")
        for spec in selected:
            ready = is_ready(spec)
            status = "[已就绪]" if ready else "[缺失]  "
            print(f"  {status} {spec['id']:<12} -> {spec['target'].relative_to(ROOT)}")
            if not ready:
                all_ok = False
        return 0 if all_ok else 1

    print("=" * 64)
    print("  AI Girlfriend 本地开源模型自动下载（共 6 个模型，约 7.77 GB）")
    if os.environ.get("HF_ENDPOINT"):
        print(f"  HuggingFace 镜像: {os.environ['HF_ENDPOINT']}")
    print("=" * 64)

    failed: list[tuple[str, str]] = []
    for idx, spec in enumerate(selected, 1):
        print(f"\n[{idx}/{len(selected)}] {spec['name']}")
        if is_ready(spec):
            print(f"  -> 已存在，跳过 ({spec['target'].relative_to(ROOT)})")
            continue
        try:
            if spec["source"] == "huggingface":
                download_hf(spec)
            elif spec["source"] == "modelscope":
                download_ms(spec)
            elif spec["source"] == "github_zip":
                download_github_zip(spec, use_mirror=args.mirror)
            if is_ready(spec):
                print("  -> 下载完成")
            else:
                raise RuntimeError(f"下载完成但未找到校验文件: {spec['sentinel']}")
        except Exception as exc:
            print(f"  -> [失败] {exc}", file=sys.stderr)
            failed.append((spec["id"], str(exc)))

    print("\n" + "=" * 64)
    if failed:
        print("以下模型下载失败，可重新运行安装脚本继续（支持断点续传）：")
        for mid, msg in failed:
            print(f"  - {mid}: {msg}")
        return 1

    print("全部模型已就绪！现在可以双击「一键启动-Ditto原生数字人.cmd」启动。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
