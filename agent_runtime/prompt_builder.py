"""Three-zone, prefix-stable prompt rendering.

Zone A  : immutable per-epoch system prompt (``frozen_zone_a`` in SQLite)
Zone B  : fixed summary + append-only deterministic history of the epoch
Zone C  : volatile tail — current wall-clock time, mid-epoch deltas, the
          numbered current batch, optional images and ``<turn_directive>``

Only the final Zone C message changes from turn to turn, which keeps the
KV-cache prefix byte-for-byte stable within an epoch.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import time
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from .bot_workspace import BotWorkspace

CORE_RULES = """[CORE RULES]
- 保持真实自然的好友沟通方式，严禁客服腔、公文体和“作为AI”表述。
- 内部推理与工具决策仅在幕后完成，绝不输出任何内心独白或“本轮不发言”提示。
- 遵循下方 AGENT 规则与 SOUL 个性设定。"""

DEFAULT_TURN_DIRECTIVE = "action: 自然地回应；不适合发言时保持沉默。"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _field(event: Any, name: str, default: Any = None) -> Any:
    if isinstance(event, Mapping):
        return event.get(name, default)
    return getattr(event, name, default)


def _format_clock(ts_ms: int | None) -> str:
    if ts_ms is None:
        return "--:--"
    try:
        dt = datetime.fromtimestamp(int(ts_ms) / 1000).astimezone()
    except (OverflowError, OSError, ValueError):
        return "--:--"
    return dt.strftime("%H:%M")


def _format_datetime(ts_ms: int) -> str:
    dt = datetime.fromtimestamp(int(ts_ms) / 1000).astimezone()
    tz_name = dt.tzname() or "LOCAL"
    return dt.strftime(f"%Y-%m-%d %H:%M:%S {tz_name} (%z)")


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _attachments_of(event: Any) -> list[Any]:
    parsed = _field(event, "attachments")
    if isinstance(parsed, list):
        return parsed
    parsed = _parse_json(_field(event, "attachments_json"), [])
    return parsed if isinstance(parsed, list) else []


def format_event_line(event: Any, index: int | None = None) -> str:
    """Deterministic one-line rendering of an event for Zone B / Zone C."""

    ts = _field(event, "ts")
    try:
        ts_int = int(ts) if ts is not None else None
    except (TypeError, ValueError):
        ts_int = None
    clock = _format_clock(ts_int)
    label = str(
        _field(event, "channel_label")
        or _field(event, "channel_id")
        or "未知渠道"
    )
    sender = str(
        _field(event, "sender_name")
        or _field(event, "sender_id")
        or "未知"
    )
    content = str(_field(event, "content") or "").strip()
    attachments = _attachments_of(event)
    if attachments:
        names: list[str] = []
        for attachment in attachments:
            if isinstance(attachment, Mapping):
                name = (
                    attachment.get("filename")
                    or attachment.get("name")
                    or attachment.get("id")
                    or "附件"
                )
                names.append(str(name))
            else:
                names.append(str(attachment))
        suffix = f"（附件: {', '.join(names)}）"
        content = f"{content}{suffix}" if content else suffix
    prefix = f"[#{index}] " if index is not None else ""
    return f"{prefix}[{clock} | {label} | {sender}]: {content}"


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _normalize_tool_calls(
    raw_calls: Any, *, seq: int | None = None
) -> list[dict[str, Any]]:
    if isinstance(raw_calls, str):
        try:
            raw_calls = json.loads(raw_calls)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw_calls, list):
        return []
    normalized: list[dict[str, Any]] = []
    for index, raw_call in enumerate(raw_calls):
        if not isinstance(raw_call, Mapping):
            continue
        function = raw_call.get("function")
        if not isinstance(function, Mapping):
            function = {}
        call_id = raw_call.get("id") or function.get("id") or (
            f"call_{seq}_{index + 1}" if seq is not None else f"call_{index + 1}"
        )
        name = function.get("name") or raw_call.get("name") or ""
        if "arguments" in function:
            arguments = function.get("arguments")
        elif "arguments_json" in raw_call:
            arguments = raw_call.get("arguments_json")
        else:
            arguments = raw_call.get("arguments", "{}")
        if arguments is None:
            arguments_text = "{}"
        elif isinstance(arguments, str):
            arguments_text = arguments
        else:
            arguments_text = _canonical_json(arguments)
        normalized.append(
            {
                "id": str(call_id),
                "type": "function",
                "function": {
                    "name": str(name),
                    "arguments": arguments_text,
                },
            }
        )
    return normalized


def render_event_message(event: Any) -> dict[str, Any]:
    """Render one historical ``session_events`` row into a chat message."""

    role = str(_field(event, "role") or "user")
    content_line = format_event_line(event)
    if role == "assistant":
        # Assistant history MUST stay bare: no timestamps/channel/sender
        # prefixes, otherwise the model starts mimicking that format outbound.
        message: dict[str, Any] = {
            "role": "assistant",
            "content": str(_field(event, "content") or ""),
        }
        raw_tool_calls = _field(event, "tool_calls")
        if raw_tool_calls is None:
            raw_tool_calls = _field(event, "tool_calls_json")
        seq = _field(event, "seq")
        tool_calls = _normalize_tool_calls(
            raw_tool_calls, seq=int(seq) if seq is not None else None
        )
        if tool_calls:
            message["tool_calls"] = tool_calls
        return message
    if role == "tool":
        seq = _field(event, "seq")
        tool_call_id = _field(event, "tool_call_id") or (
            f"call_seq_{seq}" if seq is not None else "call_unknown"
        )
        tool_content = str(_field(event, "content") or "")
        tool_name = _field(event, "tool_name")
        message = {
            "role": "tool",
            "tool_call_id": str(tool_call_id),
            "content": tool_content,
        }
        if tool_name:
            message["name"] = str(tool_name)
        return message
    return {"role": "user", "content": content_line}


def _directive_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return _canonical_json(value)
    return str(value)


def _render_turn_directive(turn_directive: Any) -> str:
    if isinstance(turn_directive, Mapping):
        inner = " | ".join(
            f"{key}={_directive_value(value)}"
            for key, value in turn_directive.items()
            if value is not None
        )
    elif isinstance(turn_directive, str):
        stripped = turn_directive.strip()
        if stripped.startswith("<turn_directive>") and stripped.endswith(
            "</turn_directive>"
        ):
            return stripped
        inner = stripped
    elif turn_directive is None:
        inner = DEFAULT_TURN_DIRECTIVE
    else:
        inner = str(turn_directive)
    if not inner:
        inner = DEFAULT_TURN_DIRECTIVE
    return f"<turn_directive>\n{inner}\n</turn_directive>"


def _iter_attachment_items(attachments: Any) -> Iterable[Any]:
    if attachments is None:
        return
    if isinstance(attachments, str):
        yield attachments
        return
    if isinstance(attachments, Mapping):
        if any(
            key in attachments
            for key in ("url", "data_uri", "path", "image_path", "file_path", "base64")
        ):
            yield attachments
            return
        for value in attachments.values():
            yield from _iter_attachment_items(value)
        return
    if isinstance(attachments, (list, tuple)):
        for item in attachments:
            if isinstance(item, (list, tuple)) and not (
                len(item) == 2 and isinstance(item[1], str) and item[0] in {"path", "url"}
            ):
                yield from _iter_attachment_items(item)
            else:
                yield item


def _file_to_data_uri(path: Path) -> str | None:
    try:
        if not path.is_file():
            return None
        data = path.read_bytes()
    except OSError:
        return None
    mime = mimetypes.guess_type(str(path))[0] or "image/png"
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _attachment_to_url(attachment: Any) -> str | None:
    if isinstance(attachment, str):
        stripped = attachment.strip()
        if not stripped:
            return None
        if stripped.startswith(("data:", "http://", "https://")):
            return stripped
        uri = _file_to_data_uri(Path(stripped))
        return uri if uri is not None else stripped
    if isinstance(attachment, Mapping):
        for key in ("data_uri", "url", "image_url"):
            value = attachment.get(key)
            if isinstance(value, Mapping):
                value = value.get("url")
            if isinstance(value, str) and value.strip():
                return _attachment_to_url(value.strip())
        for key in ("path", "image_path", "file_path"):
            value = attachment.get(key)
            if isinstance(value, str) and value.strip():
                uri = _file_to_data_uri(Path(value.strip()))
                if uri is not None:
                    return uri
        raw_b64 = attachment.get("base64") or attachment.get("data")
        if isinstance(raw_b64, str) and raw_b64.strip():
            mime = str(attachment.get("mime_type") or "image/png")
            if raw_b64.startswith("data:"):
                return raw_b64
            return f"data:{mime};base64,{raw_b64.strip()}"
    return None


def _render_pending_deltas(deltas: list[Any]) -> str:
    lines: list[str] = []
    for delta in deltas:
        if isinstance(delta, str):
            text = delta.strip()
        else:
            text = _canonical_json(delta)
        if text:
            lines.append(f"- {text}")
    if not lines:
        return ""
    return "[本 Epoch 增量更新]\n" + "\n".join(lines)


def _render_batch(batch_events: list[Any]) -> str:
    lines = [
        format_event_line(event, index=index)
        for index, event in enumerate(batch_events, start=1)
    ]
    if not lines:
        return ""
    return "[本轮消息]\n" + "\n".join(lines)


class PromptBuilder:
    """Builds the unique-system, prefix-stable message list for one LLM call."""

    format_event_line = staticmethod(format_event_line)
    render_event_message = staticmethod(render_event_message)

    def __init__(
        self,
        workspace: Any = None,
        skill_manager: Any = None,
        store: Any = None,
    ) -> None:
        # Stored for caller convenience; the core builders are pure static
        # functions so they can be used on the class or on an instance.
        self.workspace = workspace
        self.skill_manager = skill_manager
        self.store = store

    @staticmethod
    def build_zone_a(workspace: Any, skill_manager: Any = None) -> str:
        if isinstance(workspace, BotWorkspace):
            agent = workspace.read_agent_md()
            soul = workspace.read_soul_md()
            memory = workspace.read_memory_md()
            user = workspace.read_user_md()
        elif workspace is not None:
            root = Path(workspace)
            def _read(name: str) -> str:
                path = root / name
                try:
                    return path.read_text(encoding="utf-8") if path.is_file() else ""
                except OSError:
                    return ""
            agent = _read("AGENT.md")
            soul = _read("SOUL.md")
            memory = _read("MEMORY.md")
            user = _read("USER.md")
        else:
            agent = soul = memory = user = ""

        index_text = ""
        if skill_manager is not None:
            renderer = getattr(skill_manager, "render_zone_a_index", None)
            if callable(renderer):
                index_text = str(renderer() or "").strip()
            elif isinstance(skill_manager, (str, Path)):
                skills_path = Path(skill_manager)
                if skills_path.name != "skills":
                    skills_path = skills_path / "skills"
                registry_file = skills_path / "registry.json"
                if registry_file.is_file():
                    try:
                        registry = json.loads(
                            registry_file.read_text(encoding="utf-8")
                        )
                        entries = [
                            meta
                            for meta in registry.get("skills", {}).values()
                            if isinstance(meta, dict)
                            and meta.get("status") == "active"
                        ]
                        entries.sort(key=lambda item: str(item.get("slug", "")))
                        index_text = "\n".join(
                            f"- {entry.get('slug')}: {entry.get('summary', '')}"
                            for entry in entries
                        )
                    except (OSError, ValueError):
                        index_text = ""
        if not index_text:
            index_text = "- （暂无活跃技能）"

        sections = [
            CORE_RULES,
            f"[AGENT]\n{agent.strip()}",
            f"[SOUL]\n{soul.strip()}",
            f"[MEMORY SNAPSHOT]\n{memory.strip()}",
            f"[USER PROFILE]\n{user.strip()}",
            f"[SKILLS INDEX]\n{index_text}",
        ]
        return "\n\n".join(sections)

    @staticmethod
    def build_messages(
        store: Any,
        current_batch_events: list[Any] | None = None,
        turn_directive: Any = None,
        attachments: Any = None,
        *,
        now_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        batch_events = list(current_batch_events or [])
        timestamp = _now_ms() if now_ms is None else int(now_ms)

        epoch = store.get_current_epoch()
        if epoch is None:
            epoch_id = store.create_epoch("", "", 0)
            epoch = store.get_current_epoch()
            if epoch is None:  # pragma: no cover - defensive
                epoch = {"epoch_id": epoch_id, "frozen_zone_a": "", "summary_text": ""}
        frozen_zone_a = str(epoch.get("frozen_zone_a", ""))
        summary_text = str(epoch.get("summary_text") or "").strip()
        epoch_id = int(epoch.get("epoch_id", 1))

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": frozen_zone_a}
        ]
        if summary_text:
            messages.append(
                {
                    "role": "user",
                    "content": f"[对话历史摘要]\n{summary_text}",
                }
            )

        watermark = int(store.get_last_processed_seq())
        history_events = store.list_epoch_events(epoch_id, watermark)
        batch_seqs: set[int] = set()
        for event in batch_events:
            seq = _field(event, "seq")
            if seq is not None:
                try:
                    batch_seqs.add(int(seq))
                except (TypeError, ValueError):
                    pass
        for event in history_events:
            seq = _field(event, "seq")
            if seq is not None:
                try:
                    if int(seq) in batch_seqs:
                        continue
                except (TypeError, ValueError):
                    pass
            messages.append(render_event_message(event))

        # Zone C: wall-clock time + mid-epoch deltas + numbered batch + images
        # + recency anchor turn directive.
        zone_c_sections: list[str] = [
            f"当前时间：{_format_datetime(timestamp)}"
        ]
        deltas = store.get_zone_c_deltas()
        if deltas:
            rendered_deltas = _render_pending_deltas(deltas)
            if rendered_deltas:
                zone_c_sections.append(rendered_deltas)
        rendered_batch = _render_batch(batch_events)
        if rendered_batch:
            zone_c_sections.append(rendered_batch)
        zone_c_sections.append(_render_turn_directive(turn_directive))
        zone_c_text = "\n\n".join(zone_c_sections)

        image_parts: list[dict[str, Any]] = []
        attachment_source = attachments
        if attachment_source is None:
            attachment_source = []
            for event in batch_events:
                attachment_source.extend(_attachments_of(event))
        for item in _iter_attachment_items(attachment_source):
            url = _attachment_to_url(item)
            if url:
                image_parts.append(
                    {"type": "image_url", "image_url": {"url": url}}
                )
        if image_parts:
            content: Any = [
                {"type": "text", "text": zone_c_text},
                *image_parts,
            ]
        else:
            content = zone_c_text
        messages.append({"role": "user", "content": content})
        return messages


build_zone_a = PromptBuilder.build_zone_a
build_messages = PromptBuilder.build_messages

__all__ = [
    "CORE_RULES",
    "PromptBuilder",
    "build_messages",
    "build_zone_a",
    "format_event_line",
    "render_event_message",
]
