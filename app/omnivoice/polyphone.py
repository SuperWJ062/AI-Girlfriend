"""多音字语音替换模块（最长匹配 + JSON 配置热加载）。

只在喂给 OmniVoice 合成语音前替换，界面字幕与长期记忆保持原始简体中文不变。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import threading

logger = logging.getLogger("omnivoice.polyphone")

DEFAULT_RULES_PATH = Path(__file__).resolve().parent / "polyphone_rules.json"


class PolyphoneReplacer:
    def __init__(self, rules_path: Path = DEFAULT_RULES_PATH) -> None:
        self.rules_path = Path(rules_path)
        self._lock = threading.Lock()
        self._mtime: float = -1.0
        self._rules: dict[str, str] = {}
        self._pattern: re.Pattern[str] | None = None

    def _reload_if_needed(self) -> None:
        try:
            mtime = self.rules_path.stat().st_mtime
        except OSError:
            return
        if mtime == self._mtime:
            return
        with self._lock:
            if mtime == self._mtime:
                return
            try:
                raw = json.loads(self.rules_path.read_text(encoding="utf-8"))
                rules_obj = raw.get("rules", raw) if isinstance(raw, dict) else {}
                rules = {
                    str(k).strip(): str(v).strip()
                    for k, v in rules_obj.items()
                    if str(k).strip() and not str(k).startswith("_") and str(v).strip()
                }
                if rules:
                    # 按词长降序排列，保证长词优先匹配（如“干什么”优先于“干”）
                    keys = sorted(rules.keys(), key=len, reverse=True)
                    self._pattern = re.compile("|".join(re.escape(k) for k in keys))
                else:
                    self._pattern = None
                self._rules = rules
                self._mtime = mtime
                logger.info("已加载 %d 条多音字替换规则（%s）", len(rules), self.rules_path.name)
            except Exception as exc:  # noqa: BLE001
                logger.warning("加载多音字规则失败（%s）：%s", self.rules_path, exc)

    def apply(self, text: str) -> str:
        if not text:
            return text
        self._reload_if_needed()
        pattern = self._pattern
        if pattern is None:
            return text
        rules = self._rules
        return pattern.sub(lambda m: rules[m.group(0)], text)


_default_replacer = PolyphoneReplacer()


def apply_polyphone_rules(text: str) -> str:
    return _default_replacer.apply(text)
