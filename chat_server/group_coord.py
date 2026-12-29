"""In-memory group coordination: soft anti-collision and emergency breaker."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any

from .config import ServerConfig
from .errors import ApiError


class GroupCoordinator:
    """Tracks typing Bot speakers, bot streaks, and the feed flood valve."""

    def __init__(
        self,
        config: ServerConfig | int | None = None,
        *,
        emergency_max_bot_streak: int | None = None,
        feed_bot_post_hourly_limit: int | None = None,
        typing_ttl_seconds: float = 20.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        cfg: ServerConfig | None
        if isinstance(config, int):
            cfg = None
            if emergency_max_bot_streak is None:
                emergency_max_bot_streak = config
        else:
            cfg = config
        if emergency_max_bot_streak is None:
            emergency_max_bot_streak = (
                cfg.emergency_max_bot_streak
                if cfg is not None
                else 15
            )
        if feed_bot_post_hourly_limit is None:
            feed_bot_post_hourly_limit = (
                cfg.feed_bot_post_hourly_limit if cfg is not None else 6
            )
        self.emergency_max_bot_streak = int(emergency_max_bot_streak)
        self.feed_bot_post_hourly_limit = int(feed_bot_post_hourly_limit)
        self.typing_ttl_seconds = float(typing_ttl_seconds)
        self._clock = clock or time.time

        # conversation_id -> {bot_id: expiry timestamp}
        self.in_flight_speakers: dict[str, dict[str, float]] = {}
        self._speaker_since: dict[str, dict[str, int]] = {}
        self._speaker_names: dict[str, dict[str, str]] = {}

        # conversation_id -> consecutive Bot messages since last human message
        self.bots_since_last_user: dict[str, int] = {}
        # conversation_id -> rolling last 4 bot message texts
        self._recent_bot_texts: dict[str, deque[str]] = {}
        # bot_id -> creation timestamps within the rolling hour
        self._feed_post_times: dict[str, deque[float]] = {}

    # ------------------------------------------------------------------
    # Typing / in-flight speakers
    # ------------------------------------------------------------------
    def set_typing(
        self,
        conv_id: str,
        bot_id: str,
        is_typing: bool,
        ttl_seconds: float | None = None,
        display_name: str | None = None,
    ) -> None:
        if not is_typing:
            self.clear_in_flight(conv_id, bot_id)
            return
        self._cleanup_in_flight(conv_id)
        now = self._clock()
        ttl = (
            self.typing_ttl_seconds
            if ttl_seconds is None
            else float(ttl_seconds)
        )
        conv_speakers = self.in_flight_speakers.setdefault(conv_id, {})
        existing_expiry = conv_speakers.get(bot_id)
        conv_since = self._speaker_since.setdefault(conv_id, {})
        if existing_expiry is None or existing_expiry <= now:
            conv_since[bot_id] = int(now * 1000)
        if display_name:
            self._speaker_names.setdefault(conv_id, {})[bot_id] = display_name
        conv_speakers[bot_id] = now + max(ttl, 0.0)

    def clear_in_flight(self, conv_id: str, bot_id: str) -> None:
        speakers = self.in_flight_speakers.get(conv_id)
        if speakers is not None:
            speakers.pop(bot_id, None)
            if not speakers:
                self.in_flight_speakers.pop(conv_id, None)
        since = self._speaker_since.get(conv_id)
        if since is not None:
            since.pop(bot_id, None)
            if not since:
                self._speaker_since.pop(conv_id, None)
        names = self._speaker_names.get(conv_id)
        if names is not None:
            names.pop(bot_id, None)
            if not names:
                self._speaker_names.pop(conv_id, None)

    def clear_bot_in_flight(self, bot_id: str) -> list[str]:
        """Clear one Bot's typing/in-flight marker across every conversation."""

        affected: list[str] = []
        for conv_id in list(self.in_flight_speakers.keys()):
            speakers = self.in_flight_speakers.get(conv_id)
            if speakers and bot_id in speakers:
                self.clear_in_flight(conv_id, bot_id)
                affected.append(conv_id)
        return affected

    def _cleanup_in_flight(self, conv_id: str) -> None:
        speakers = self.in_flight_speakers.get(conv_id)
        if not speakers:
            if speakers is not None:
                self.in_flight_speakers.pop(conv_id, None)
            return
        now = self._clock()
        expired = [
            bot_id
            for bot_id, expiry in speakers.items()
            if expiry <= now
        ]
        for bot_id in expired:
            self.clear_in_flight(conv_id, bot_id)

    def get_in_flight_speakers(
        self, conv_id: str, exclude_bot_id: str | None = None
    ) -> list[dict[str, Any]]:
        self._cleanup_in_flight(conv_id)
        speakers = self.in_flight_speakers.get(conv_id) or {}
        since_map = self._speaker_since.get(conv_id) or {}
        names = self._speaker_names.get(conv_id) or {}
        result: list[dict[str, Any]] = []
        for bot_id in sorted(speakers, key=lambda b: (since_map.get(b, 0), b)):
            if exclude_bot_id and bot_id == exclude_bot_id:
                continue
            result.append(
                {
                    "botId": bot_id,
                    "displayName": names.get(bot_id, bot_id),
                    "since": int(since_map.get(bot_id, int(self._clock() * 1000))),
                }
            )
        return result

    # ------------------------------------------------------------------
    # Streak tracking & emergency breaker
    # ------------------------------------------------------------------
    def record_user_message(self, conv_id: str) -> None:
        self.bots_since_last_user[conv_id] = 0
        self._recent_bot_texts.pop(conv_id, None)

    def record_bot_message(
        self, conv_id: str, bot_id: str, text: str | None
    ) -> None:
        self.clear_in_flight(conv_id, bot_id)
        self.bots_since_last_user[conv_id] = (
            self.bots_since_last_user.get(conv_id, 0) + 1
        )
        recent = self._recent_bot_texts.setdefault(
            conv_id, deque(maxlen=4)
        )
        recent.append("" if text is None else str(text))

    def get_bots_since_last_user(self, conv_id: str) -> int:
        return int(self.bots_since_last_user.get(conv_id, 0))

    def check_emergency_breaker(
        self,
        conv_id: str,
        bot_id: str,
        text: str | None = "",
        *,
        is_autonomous: bool = True,
        max_streak: int | None = None,
    ) -> ApiError | None:
        if not is_autonomous:
            return None
        limit = (
            self.emergency_max_bot_streak
            if max_streak is None
            else int(max_streak)
        )
        streak = self.get_bots_since_last_user(conv_id)
        if limit > 0 and streak >= limit:
            return ApiError(
                "EMERGENCY_BREAKER",
                f"群聊已连续出现 {streak} 条 Bot 消息，触发极端异常安全熔断；"
                "等待下一次人类发言后自动恢复",
                429,
            )
        recent = self._recent_bot_texts.get(conv_id)
        if recent is not None and len(recent) >= 4:
            last_four = list(recent)[-4:]
            if len(set(last_four)) == 1:
                return ApiError(
                    "EMERGENCY_BREAKER",
                    "检测到同群连续重复的 Bot 消息死循环，触发极端异常安全熔断；"
                    "等待下一次人类发言后自动恢复",
                    429,
                )
        return None

    def raise_if_emergency_breaker(
        self,
        conv_id: str,
        bot_id: str,
        text: str | None = "",
        *,
        is_autonomous: bool = True,
        max_streak: int | None = None,
    ) -> None:
        error = self.check_emergency_breaker(
            conv_id,
            bot_id,
            text,
            is_autonomous=is_autonomous,
            max_streak=max_streak,
        )
        if error is not None:
            raise error

    # ------------------------------------------------------------------
    # Public feed Bot posting flood valve
    # ------------------------------------------------------------------
    def _prune_feed_posts(self, bot_id: str, now: float) -> deque[float]:
        times = self._feed_post_times.setdefault(bot_id, deque())
        cutoff = now - 3600.0
        while times and times[0] <= cutoff:
            times.popleft()
        return times

    def check_feed_rate_limit(self, bot_id: str) -> ApiError | None:
        now = self._clock()
        times = self._prune_feed_posts(bot_id, now)
        if len(times) >= self.feed_bot_post_hourly_limit:
            return ApiError(
                "RATE_LIMITED",
                "动态发布过于频繁，请稍后再试",
                429,
            )
        return None

    def record_feed_post(self, bot_id: str) -> None:
        now = self._clock()
        times = self._prune_feed_posts(bot_id, now)
        times.append(now)

    # Backwards-friendly alias used by some callers.
    note_feed_post = record_feed_post
