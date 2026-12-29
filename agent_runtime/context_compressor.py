"""Step-hysteresis context compaction (80% high -> 35% low watermark).

Compaction happens rarely: only when the current epoch estimate reaches the
high watermark.  It then opens a fresh epoch, freezes a new Zone A from the
latest persona/memory/skills files, stores a structured LLM summary as Zone B's
fixed prefix, and migrates a clean tail of complete events into the new epoch.
Tool-call/tool-result pairs are never split at the cutoff.
"""

from __future__ import annotations

import inspect
import json
import math
import re
import time
from collections.abc import Mapping
from typing import Any

from .llm_client import LLMResponse, LLMUsage
from .prompt_builder import PromptBuilder, format_event_line, render_event_message

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

SUMMARY_SYSTEM_PROMPT = (
    "你是对话归档助手。请把旧摘要与较早的历史记录压缩成结构化中文摘要，"
    "保留核心事实、人物关系、约定事项、跨渠道未完话题与重要偏好；"
    "不要编造，不要遗漏未完成承诺。请使用简洁 Markdown，并包含以下小节："
    "## 核心事实\n## 人物关系\n## 约定与待办\n## 跨渠道未完话题"
)


def _epoch_field(epoch: Any, name: str, default: Any = None) -> Any:
    if isinstance(epoch, Mapping):
        return epoch.get(name, default)
    return getattr(epoch, name, default)


def _event_field(event: Any, name: str, default: Any = None) -> Any:
    if isinstance(event, Mapping):
        return event.get(name, default)
    return getattr(event, name, default)


def _estimate_text(text: str) -> float:
    if not text:
        return 0.0
    cjk = len(_CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    return cjk / 1.5 + other / 4.0


def _estimate_content(content: Any) -> float:
    if content is None:
        return 0.0
    if isinstance(content, str):
        return _estimate_text(content)
    if isinstance(content, list):
        total = 0.0
        for part in content:
            if isinstance(part, str):
                total += _estimate_text(part)
            elif isinstance(part, Mapping):
                if part.get("type") == "image_url" or "image_url" in part:
                    total += 256.0
                else:
                    total += _estimate_text(str(part.get("text", "")))
        return total
    return _estimate_text(str(content))


class ContextCompressor:
    """Token estimator and high/low watermark epoch compactor."""

    def estimate_tokens(self, messages: list[dict[str, Any]]) -> int:
        total = 0.0
        for message in messages:
            if not isinstance(message, Mapping):
                continue
            total += 4.0
            total += _estimate_text(str(message.get("role", "")))
            total += _estimate_content(message.get("content"))
            if message.get("name"):
                total += _estimate_text(str(message.get("name")))
            if message.get("tool_call_id"):
                total += _estimate_text(str(message.get("tool_call_id")))
            tool_calls = message.get("tool_calls")
            if tool_calls:
                try:
                    serialized = json.dumps(
                        tool_calls,
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    )
                except (TypeError, ValueError):
                    serialized = str(tool_calls)
                total += _estimate_text(serialized)
        if not messages:
            return 0
        return max(1, math.ceil(total))

    # ------------------------------------------------------------------
    # Grouping / selection helpers
    # ------------------------------------------------------------------
    @staticmethod
    def _event_has_tool_calls(event: Any) -> bool:
        raw = _event_field(event, "tool_calls")
        if raw is None:
            raw = _event_field(event, "tool_calls_json")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                return False
        return isinstance(raw, list) and len(raw) > 0

    @classmethod
    def _group_units(cls, events: list[Any]) -> list[list[Any]]:
        """Group events so a cutoff can never split tool_call/tool pairs."""

        units: list[list[Any]] = []
        index = 0
        total = len(events)
        while index < total:
            event = events[index]
            role = str(_event_field(event, "role") or "")
            if role == "assistant" and cls._event_has_tool_calls(event):
                unit = [event]
                index += 1
                while index < total and str(_event_field(events[index], "role") or "") == "tool":
                    unit.append(events[index])
                    index += 1
                units.append(unit)
                continue
            if role == "tool":
                unit = [event]
                index += 1
                while index < total and str(_event_field(events[index], "role") or "") == "tool":
                    unit.append(events[index])
                    index += 1
                units.append(unit)
                continue
            units.append([event])
            index += 1
        return units

    def _unit_tokens(self, unit: list[Any]) -> int:
        return sum(
            self.estimate_tokens([render_event_message(event)]) for event in unit
        )

    def _build_estimate_messages(
        self, epoch: Any, events: list[Any]
    ) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": str(_epoch_field(epoch, "frozen_zone_a", ""))}
        ]
        summary = str(_epoch_field(epoch, "summary_text", "") or "").strip()
        if summary:
            messages.append(
                {"role": "user", "content": f"[对话历史摘要]\n{summary}"}
            )
        for event in events:
            messages.append(render_event_message(event))
        return messages

    @staticmethod
    def _summary_messages(old_summary: str, archived_events: list[Any]) -> list[dict[str, Any]]:
        lines = [format_event_line(event) for event in archived_events]
        history_text = "\n".join(lines) if lines else "（无更早历史）"
        user_text = (
            f"【旧摘要】\n{old_summary.strip() if old_summary.strip() else '（无）'}\n\n"
            f"【需要归档的历史】\n{history_text}"
        )
        return [
            {"role": "system", "content": SUMMARY_SYSTEM_PROMPT},
            {"role": "user", "content": user_text},
        ]

    @staticmethod
    def _fallback_summary(old_summary: str, archived_events: list[Any]) -> str:
        bullets = [
            f"- {format_event_line(event)[:180]}"
            for event in archived_events[-30:]
        ]
        sections: list[str] = []
        if old_summary.strip():
            sections.append(old_summary.strip())
        if bullets:
            sections.append("## 核心事实\n" + "\n".join(bullets))
        if not sections:
            sections.append("## 核心事实\n- （暂无可归档的历史内容）")
        return "\n\n".join(sections)

    async def _merge_summary(
        self,
        llm: Any,
        existing_summary: str,
        extra_events: list[Any],
    ) -> tuple[str, LLMUsage, bool]:
        merge_messages = self._summary_messages(existing_summary, extra_events)
        usage = LLMUsage()
        try:
            generated, usage = await self._call_llm(llm, merge_messages)
        except Exception:  # noqa: BLE001 - fall back to deterministic merge
            generated = ""
        if not generated.strip():
            return (
                self._fallback_summary(existing_summary, extra_events).strip(),
                usage,
                True,
            )
        return generated.strip(), usage, False

    @staticmethod
    async def _call_llm(
        llm: Any, messages: list[dict[str, Any]]
    ) -> tuple[str, LLMUsage]:
        try:
            result = llm.complete(messages, json_mode=False)
        except TypeError:
            result = llm.complete(messages)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, LLMResponse):
            return str(result.content or ""), result.usage
        if isinstance(result, str):
            return result, LLMUsage()
        if isinstance(result, Mapping):
            content = result.get("content") or ""
            raw_usage = result.get("usage")
            usage = raw_usage if isinstance(raw_usage, LLMUsage) else LLMUsage()
            return str(content), usage
        content = getattr(result, "content", None)
        usage = getattr(result, "usage", None)
        return str(content or ""), usage if isinstance(usage, LLMUsage) else LLMUsage()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    async def maybe_compact(
        self,
        store: Any,
        workspace: Any,
        skill_manager: Any,
        llm: Any,
        llm_config: Any,
        *,
        force: bool = False,
    ) -> bool:
        return await self._maybe_compact(
            store, workspace, skill_manager, llm, llm_config, force=force
        )

    async def _maybe_compact(
        self,
        store: Any,
        workspace: Any,
        skill_manager: Any,
        llm: Any,
        llm_config: Any,
        *,
        force: bool = False,
    ) -> bool:
        epoch = store.get_current_epoch()
        if epoch is None:
            return False
        old_epoch_id = int(_epoch_field(epoch, "epoch_id", 1))
        events = store.list_epoch_events(old_epoch_id, None)

        estimate_messages = self._build_estimate_messages(epoch, events)
        # Include the volatile Zone C (pending deltas / timestamp / directive)
        # so the trigger matches what the next LLM call would actually send.
        try:
            rendered = PromptBuilder.build_messages(
                store, [], turn_directive=None, now_ms=int(time.time() * 1000)
            )
            zone_c_content = rendered[-1].get("content") if rendered else ""
            if zone_c_content:
                estimate_messages.append({"role": "user", "content": zone_c_content})
            estimated_before = max(
                self.estimate_tokens(estimate_messages),
                self.estimate_tokens(rendered),
            )
        except Exception:  # noqa: BLE001 - estimation must never abort a turn
            estimated_before = self.estimate_tokens(estimate_messages)
        context_window = int(llm_config.context_window_tokens)
        high_ratio = float(getattr(llm_config, "high_watermark_ratio", 0.80))
        low_ratio = float(getattr(llm_config, "low_watermark_ratio", 0.35))
        high_threshold = context_window * high_ratio
        if not force and estimated_before < high_threshold:
            return False

        low_budget = int(context_window * low_ratio)
        old_summary = str(_epoch_field(epoch, "summary_text", "") or "")
        new_zone_a = PromptBuilder.build_zone_a(workspace, skill_manager)
        zone_a_tokens = self.estimate_tokens(
            [{"role": "system", "content": new_zone_a}]
        )

        units = self._group_units(events)
        old_summary_tokens = (
            self.estimate_tokens(
                [{"role": "user", "content": f"[对话历史摘要]\n{old_summary}"}]
            )
            if old_summary.strip()
            else 0
        )
        summary_reserve = max(200, old_summary_tokens + 40)
        tail_budget = max(0, low_budget - zone_a_tokens - summary_reserve)
        kept_units: list[list[Any]] = []
        used = 0
        for unit in reversed(units):
            unit_tokens = self._unit_tokens(unit)
            if not kept_units:
                kept_units.append(unit)
                used += unit_tokens
                continue
            if used + unit_tokens <= tail_budget:
                kept_units.append(unit)
                used += unit_tokens
            else:
                break
        kept_units.reverse()

        kept_count = sum(len(unit) for unit in kept_units)
        kept_start_index = max(0, len(events) - kept_count)
        archived_events = events[:kept_start_index]
        kept_events = events[kept_start_index:]

        usage = LLMUsage()
        summary_text = old_summary
        summary_fallback = False
        if archived_events or old_summary.strip():
            summary_messages = self._summary_messages(old_summary, archived_events)
            try:
                generated, usage = await self._call_llm(llm, summary_messages)
            except Exception:  # noqa: BLE001 - fall back to deterministic summary
                generated = ""
            if not generated.strip():
                generated = self._fallback_summary(old_summary, archived_events)
                summary_fallback = True
            summary_text = generated.strip()
        elif not summary_text.strip():
            summary_text = "## 核心事实\n- （暂无可归档的历史内容）"

        # Final hysteresis guard: account for the freshly generated summary and
        # drop the earliest kept units if the new epoch still exceeds the low
        # watermark.  Any unit popped here must be folded back into the summary
        # (re-summarising) so no historical message is silently lost.
        def _summary_tokens(text: str) -> int:
            if not text:
                return 0
            return self.estimate_tokens(
                [{"role": "user", "content": f"[对话历史摘要]\n{text}"}]
            )

        summary_tokens = _summary_tokens(summary_text)

        def _total_tokens() -> int:
            return zone_a_tokens + summary_tokens + sum(
                self._unit_tokens(unit) for unit in kept_units
            )

        extra_trimmed_events: list[Any] = []
        merge_rounds = 0
        merge_llm_attempted = False
        while len(kept_units) > 1 and _total_tokens() > low_budget:
            newly_popped: list[Any] = []
            while len(kept_units) > 1 and _total_tokens() > low_budget:
                newly_popped.extend(kept_units.pop(0))
            if not newly_popped:
                break
            extra_trimmed_events.extend(newly_popped)
            if not merge_llm_attempted:
                # Exactly one extra LLM merge pass for units popped by the
                # hysteresis guard; fall back deterministically on failure.
                summary_text, extra_usage, used_fallback = await self._merge_summary(
                    llm, summary_text, newly_popped
                )
                merge_llm_attempted = True
                summary_fallback = summary_fallback or used_fallback
                usage = LLMUsage(
                    prompt_tokens=usage.prompt_tokens + extra_usage.prompt_tokens,
                    cached_tokens=usage.cached_tokens + extra_usage.cached_tokens,
                    completion_tokens=(
                        usage.completion_tokens + extra_usage.completion_tokens
                    ),
                )
            else:
                # Any further over-budget units are folded into the summary
                # deterministically so no historical message is ever lost and
                # without repeatedly hitting the LLM.
                summary_text = self._fallback_summary(
                    summary_text, newly_popped
                ).strip()
                summary_fallback = True
            summary_tokens = _summary_tokens(summary_text)
            merge_rounds += 1

        kept_events = [event for unit in kept_units for event in unit]
        kept_seqs = {int(_event_field(event, "seq")) for event in kept_events if _event_field(event, "seq") is not None}
        archived_events = [
            event
            for event in events
            if _event_field(event, "seq") is not None
            and int(_event_field(event, "seq")) not in kept_seqs
        ]
        # Preserve any events without seq in the archived segment as well.
        if not kept_events:
            archived_events = list(events)
        start_seq = (
            int(_event_field(kept_events[0], "seq"))
            if kept_events
            else (
                int(_event_field(events[-1], "seq")) + 1
                if events
                else int(_epoch_field(epoch, "start_seq", 0) or 0)
            )
        )
        keep_from_seq = (
            int(_event_field(kept_events[0], "seq")) if kept_events else None
        )
        estimated_after = zone_a_tokens + summary_tokens + sum(
            self._unit_tokens(unit) for unit in kept_units
        )
        store.apply_compaction(
            old_epoch_id,
            new_zone_a,
            summary_text,
            start_seq,
            keep_from_seq,
            prompt_tokens=usage.prompt_tokens,
            cached_tokens=usage.cached_tokens,
            completion_tokens=usage.completion_tokens,
            detail={
                "archived_events": len(archived_events),
                "kept_events": len(kept_events),
                "estimated_tokens_before": estimated_before,
                "estimated_tokens_after": estimated_after,
                "context_window_tokens": context_window,
                "high_watermark_tokens": high_threshold,
                "low_watermark_tokens": low_budget,
                "extra_trimmed_events": len(extra_trimmed_events),
                "summary_merge_rounds": merge_rounds,
                "summary_fallback": summary_fallback,
            },
        )
        return True

    compact_epoch = maybe_compact
    compact_if_needed = maybe_compact


__all__ = ["ContextCompressor"]
