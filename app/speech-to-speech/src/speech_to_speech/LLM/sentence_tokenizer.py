"""Sentence splitting for Chinese and English punctuation without runtime downloads."""

from __future__ import annotations

import re


# 匹配中英文句末标点（保留标点在句尾）
_SENTENCE_BOUNDARY = re.compile(r"(?<=[。！？；!?;\n])|(?<=\.\s)")


def sent_tokenize(text: str) -> list[str]:
    """按中英文标点切分流式文本，保留末尾未完结片段。"""
    if not text:
        return []
    parts = [p for p in _SENTENCE_BOUNDARY.split(text) if p]
    return parts if parts else [text]
