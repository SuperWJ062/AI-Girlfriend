"""实时环境上下文：本机时间 + 当地实时天气（带后台缓存，不拖慢对话）。"""

from __future__ import annotations

from datetime import datetime
import json
import logging
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger("dsh-bridge.realtime")

_WEEKDAYS_ZH = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

_WMO_WEATHER_ZH: dict[int, str] = {
    0: "晴",
    1: "大部晴朗",
    2: "多云",
    3: "阴",
    45: "有雾",
    48: "冻雾",
    51: "毛毛雨",
    53: "小毛毛雨",
    55: "浓毛毛雨",
    56: "轻冻毛毛雨",
    57: "冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "轻冻雨",
    67: "冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴小冰雹",
    99: "雷阵雨伴冰雹",
}


def _period_of_day(hour: int) -> str:
    if hour < 5:
        return "凌晨"
    if hour < 7:
        return "清晨"
    if hour < 9:
        return "早上"
    if hour < 12:
        return "上午"
    if hour < 14:
        return "中午"
    if hour < 18:
        return "下午"
    if hour < 19:
        return "傍晚"
    if hour < 23:
        return "晚上"
    return "深夜"


def format_current_time(now: datetime | None = None) -> str:
    dt = now or datetime.now()
    weekday = _WEEKDAYS_ZH[dt.weekday()]
    period = _period_of_day(dt.hour)
    return f"{dt.year}年{dt.month}月{dt.day}日 {weekday} {dt.hour:02d}:{dt.minute:02d}（{period}）"


def describe_wmo_code(code: Any) -> str:
    try:
        return _WMO_WEATHER_ZH.get(int(code), "未知天气")
    except (TypeError, ValueError):
        return "未知天气"


def _http_get_json(url: str, timeout: float = 5.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AI-Girlfriend-V2/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class WeatherCache:
    """免 API Key 的实时天气缓存（基于 Open-Meteo），对话时读缓存零延迟。"""

    def __init__(
        self,
        city: str = "天津市",
        latitude: float | None = 39.1256,
        longitude: float | None = 117.1909,
        ttl_seconds: float = 1200.0,
        retry_seconds: float = 300.0,
    ) -> None:
        self.city = city or "天津市"
        self.latitude = latitude
        self.longitude = longitude
        self.ttl_seconds = max(60.0, float(ttl_seconds))
        self.retry_seconds = max(30.0, float(retry_seconds))
        self._lock = threading.Lock()
        self._summary: str = ""
        self._updated_at: float = 0.0
        self._last_attempt: float = 0.0
        self._refreshing: bool = False

    def _ensure_coordinates(self) -> tuple[float, float]:
        if self.latitude is not None and self.longitude is not None:
            return self.latitude, self.longitude
        query = urllib.parse.urlencode({
            "name": self.city,
            "count": 1,
            "language": "zh",
            "format": "json",
        })
        data = _http_get_json(f"https://geocoding-api.open-meteo.com/v1/search?{query}")
        results = data.get("results") or []
        if not results:
            raise ValueError(f"找不到城市坐标: {self.city}")
        self.latitude = float(results[0]["latitude"])
        self.longitude = float(results[0]["longitude"])
        return self.latitude, self.longitude

    def _fetch_summary(self) -> str:
        lat, lon = self._ensure_coordinates()
        query = urllib.parse.urlencode({
            "latitude": f"{lat:.4f}",
            "longitude": f"{lon:.4f}",
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m",
            "daily": "temperature_2m_max,temperature_2m_min,weather_code",
            "timezone": "Asia/Shanghai",
            "forecast_days": 1,
        })
        data = _http_get_json(f"https://api.open-meteo.com/v1/forecast?{query}")
        current = data.get("current") or {}
        daily = data.get("daily") or {}

        weather = describe_wmo_code(current.get("weather_code"))
        parts = [f"{self.city}当前天气：{weather}"]

        temp = current.get("temperature_2m")
        apparent = current.get("apparent_temperature")
        if temp is not None and apparent is not None:
            parts.append(f"气温 {temp}°C（体感 {apparent}°C）")
        elif temp is not None:
            parts.append(f"气温 {temp}°C")

        humidity = current.get("relative_humidity_2m")
        if humidity is not None:
            parts.append(f"湿度 {humidity}%")

        wind = current.get("wind_speed_10m")
        if wind is not None:
            parts.append(f"风速 {wind} km/h")

        t_min = (daily.get("temperature_2m_min") or [None])[0]
        t_max = (daily.get("temperature_2m_max") or [None])[0]
        if t_min is not None and t_max is not None:
            parts.append(f"今日气温 {t_min}°C ~ {t_max}°C")

        return "，".join(parts)

    def refresh_sync(self) -> str:
        with self._lock:
            self._last_attempt = time.monotonic()
        try:
            summary = self._fetch_summary()
            with self._lock:
                self._summary = summary
                self._updated_at = time.monotonic()
            logger.info("天气缓存已更新：%s", summary)
            return summary
        except Exception as exc:  # noqa: BLE001
            logger.warning("实时天气获取失败（%s），将稍后重试", exc)
            return self._summary

    def trigger_refresh_async(self) -> None:
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True

        def _worker() -> None:
            try:
                self.refresh_sync()
            finally:
                with self._lock:
                    self._refreshing = False

        threading.Thread(target=_worker, name="weather-refresh", daemon=True).start()

    def get_summary(self) -> str:
        now = time.monotonic()
        with self._lock:
            summary = self._summary
            age = now - self._updated_at if self._updated_at else float("inf")
            since_attempt = now - self._last_attempt if self._last_attempt else float("inf")

        if not summary:
            if since_attempt >= self.retry_seconds:
                self.trigger_refresh_async()
            return ""

        if age >= self.ttl_seconds and since_attempt >= self.retry_seconds:
            self.trigger_refresh_async()
        return summary


def _natural_rhythm_hint(now: datetime | None = None) -> str:
    dt = now or datetime.now().astimezone()
    h = dt.hour
    if 0 <= h < 5:
        return "此时已是深夜/凌晨，氛围安静私密，适合轻声陪聊或哄睡"
    if 5 <= h < 9:
        return "此时是清晨，刚醒来不久，氛围轻松清爽"
    if 9 <= h < 12:
        return "此时是上午，精神不错，适合轻松闲聊"
    if 12 <= h < 14:
        return "此时是中午饭点前后，氛围松弛随意"
    if 14 <= h < 18:
        return "此时是下午，比较悠闲，适合陪他聊天解闷"
    if 18 <= h < 21:
        return "此时是傍晚到晚间，一天忙完放松下来"
    return "此时是夜晚，氛围温柔放松，适合自在聊心事或亲密互动"


def build_realtime_context(weather_cache: WeatherCache | None = None, now: datetime | None = None) -> str:
    parts = [f"当前真实时间：{format_current_time(now)}"]
    if weather_cache is not None:
        weather = weather_cache.get_summary()
        if weather:
            parts.append(weather)
    parts.append(_natural_rhythm_hint(now))
    return "。".join(parts) + "。"
