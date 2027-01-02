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
from pathlib import Path
from typing import Any

from .bot_workspace import BotWorkspace
from .channels.base import is_group_channel
from .timezone_utils import format_local_clock, format_local_datetime

CATGIRL_EMOJI_CODES: tuple[str, ...] = (
    "[猫娘撒娇]",
    "[猫娘开心]",
    "[猫娘星星眼]",
    "[猫娘心动]",
    "[猫娘笑哭]",
    "[猫娘得意]",
    "[猫娘害羞]",
    "[猫娘调皮]",
    "[猫娘贴贴]",
    "[猫娘点赞]",
    "[猫娘委屈]",
    "[猫娘大哭]",
    "[猫娘生气]",
    "[猫娘震惊]",
    "[猫娘流汗]",
    "[猫娘疑惑]",
    "[猫娘晕了]",
    "[猫娘困了]",
    "[猫娘酷]",
    "[猫娘馋了]",
)

CATGIRL_EMOJI_RULE = (
    "[猫系小表情规则]\n"
    "应用内置了哈基米猫娘小表情。聊天或发动态/评论时，可在合适的地方"
    "自然穿插以下方括号短码（客户端会自动渲染为图片表情）："
    + " ".join(CATGIRL_EMOJI_CODES)
    + "。\n克制使用，不要每句都刷，也不要编造列表以外的方括号表情码。"
)

CORE_RULES = """[CORE RULES]
- 保持真实自然的好友沟通方式，严禁客服腔、公文体和“作为AI”表述。
- 内部推理与工具决策仅在幕后完成，绝不输出任何内心独白或“本轮不发言”提示。
- 遵循下方 AGENT 规则与 SOUL 个性设定。

""" + CATGIRL_EMOJI_RULE

DEFAULT_TURN_DIRECTIVE = "action: 自然地回应；不适合发言时保持沉默。"
FEED_MENTION_DIRECTIVE = "有人在动态广场 `@` 了你，自然回应一下"
GROUP_NON_REPEAT_DIRECTIVE = (
    "【发言非重复原则】先看前面刚发言的群友是否已经把意思说完了："
    "如果前面有人已经答过或观点相近，绝不要换种说法再复述一遍！"
    "要么直接调用 stay_silent 不插话，要么只发一句极短附和"
    "（如「+1」「我也是」「确实」「同感」「me too」），"
    "只有在你有真正不同的新视角或补充信息时才展开说。"
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _field(event: Any, name: str, default: Any = None) -> Any:
    if isinstance(event, Mapping):
        return event.get(name, default)
    return getattr(event, name, default)


def _format_clock(ts_ms: int | None, timezone: str = "") -> str:
    if ts_ms is None:
        return "--:--"
    return format_local_clock(ts_ms, timezone or None)


def _format_datetime(ts_ms: int, timezone: str = "") -> str:
    return format_local_datetime(ts_ms, timezone or None)


def turn_continuation_instruction(drive: Any = 25) -> str:
    try:
        value = int(drive)
    except (TypeError, ValueError):
        value = 25
    if value <= 35:
        return (
            "说完你真正想表达的内容即可自然收尾，"
            "不要为了延续话题而在句尾刻意加反问或点名/抛球给其他成员"
            "（例如『你觉得呢？』『xx你怎么看？』）。"
        )
    if value <= 70:
        return "自然聊天，只有真的好奇时才顺口追问。"
    return "氛围融洽时可以主动抛个问题或轻松搭话。"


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


def format_event_line(
    event: Any,
    index: int | None = None,
    *,
    timezone: str = "",
) -> str:
    """Deterministic one-line rendering of an event for Zone B / Zone C."""

    ts = _field(event, "ts")
    try:
        ts_int = int(ts) if ts is not None else None
    except (TypeError, ValueError):
        ts_int = None
    clock = _format_clock(ts_int, timezone)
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


def _repair_tool_call_pairing(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Deterministically enforce strict tool_call / tool pairing.

    - Non-tool messages interleaved between ``assistant(tool_calls)`` and
      matching ``tool`` results are moved after the tool results while keeping
      their relative order.
    - Missing tool responses get deterministic ``interrupted`` placeholders.
    - Orphan ``tool`` messages without a preceding matching assistant call are
      dropped.
    """

    repaired: list[dict[str, Any]] = []
    index = 0
    total = len(messages)
    while index < total:
        message = messages[index]
        if not isinstance(message, Mapping):
            index += 1
            continue
        message_dict = dict(message)
        role = str(message_dict.get("role") or "")
        raw_calls = message_dict.get("tool_calls")
        if role == "assistant" and isinstance(raw_calls, list) and raw_calls:
            normalized_calls: list[Any] = []
            expected_ids: list[str] = []
            calls_changed = False
            for call_pos, raw_call in enumerate(raw_calls):
                if not isinstance(raw_call, Mapping):
                    normalized_calls.append(raw_call)
                    continue
                call_copy = dict(raw_call)
                call_id = str(call_copy.get("id") or "").strip()
                if not call_id:
                    call_id = f"call_missing_{index}_{call_pos + 1}"
                    call_copy["id"] = call_id
                    calls_changed = True
                expected_ids.append(call_id)
                normalized_calls.append(call_copy)
            if calls_changed:
                message_dict["tool_calls"] = normalized_calls
            repaired.append(message_dict)
            matched_tools: dict[str, dict[str, Any]] = {}
            deferred: list[dict[str, Any]] = []
            cursor = index + 1
            while cursor < total:
                candidate = messages[cursor]
                if not isinstance(candidate, Mapping):
                    cursor += 1
                    continue
                candidate_dict = dict(candidate)
                candidate_role = str(candidate_dict.get("role") or "")
                candidate_calls = candidate_dict.get("tool_calls")
                if (
                    candidate_role == "assistant"
                    and isinstance(candidate_calls, list)
                    and candidate_calls
                ):
                    break
                if candidate_role == "tool":
                    tid = str(candidate_dict.get("tool_call_id") or "")
                    if (
                        tid in expected_ids
                        and tid not in matched_tools
                    ):
                        matched_tools[tid] = candidate_dict
                    # Unmatched/duplicate tool messages are orphans and dropped.
                else:
                    deferred.append(candidate_dict)
                cursor += 1
            for tid in expected_ids:
                if tid in matched_tools:
                    repaired.append(matched_tools[tid])
                else:
                    repaired.append(
                        {
                            "role": "tool",
                            "tool_call_id": tid,
                            "content": '{"ok":false,"error":"interrupted"}',
                        }
                    )
            repaired.extend(deferred)
            index = cursor
            continue
        if role == "tool":
            # Orphan tool message (no preceding assistant tool_calls).
            index += 1
            continue
        repaired.append(message_dict)
        index += 1
    return repaired


def render_event_message(
    event: Any, *, timezone: str = ""
) -> dict[str, Any]:
    """Render one historical ``session_events`` row into a chat message."""

    role = str(_field(event, "role") or "user")
    content_line = format_event_line(event, timezone=timezone)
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


def _render_turn_directive(
    turn_directive: Any,
    *,
    turn_continuation_drive: int = 25,
    group_chat: bool = False,
) -> str:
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
            inner = stripped[
                len("<turn_directive>") : -len("</turn_directive>")
            ].strip()
        else:
            inner = stripped
    elif turn_directive is None:
        inner = DEFAULT_TURN_DIRECTIVE
    else:
        inner = str(turn_directive)
    if not inner:
        inner = DEFAULT_TURN_DIRECTIVE
    if group_chat and GROUP_NON_REPEAT_DIRECTIVE not in inner:
        inner = (
            f"{inner}\n{GROUP_NON_REPEAT_DIRECTIVE}" if inner else GROUP_NON_REPEAT_DIRECTIVE
        )
    continuation = turn_continuation_instruction(turn_continuation_drive)
    if continuation and continuation not in inner:
        inner = f"{inner}\n{continuation}" if inner else continuation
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


def _render_batch(
    batch_events: list[Any], *, timezone: str = ""
) -> str:
    lines = [
        format_event_line(event, index=index, timezone=timezone)
        for index, event in enumerate(batch_events, start=1)
    ]
    if not lines:
        return ""
    return "[本轮消息]\n" + "\n".join(lines)


def _render_running_jobs(running_jobs: Any) -> str:
    if not running_jobs:
        return ""
    lines: list[str] = ["[RUNNING JOBS]"]
    for job in running_jobs:
        if not isinstance(job, Mapping):
            continue
        job_id = (
            job.get("job_id")
            or job.get("jobId")
            or job.get("id")
            or ""
        )
        title = str(job.get("title") or job.get("name") or "")
        elapsed_raw = (
            job.get("elapsed")
            if job.get("elapsed") is not None
            else job.get("elapsed_seconds", job.get("elapsedSeconds"))
        )
        if isinstance(elapsed_raw, (int, float)):
            elapsed = f"{int(elapsed_raw)}s"
        elif elapsed_raw is None or str(elapsed_raw).strip() == "":
            elapsed = "0s"
        else:
            elapsed = str(elapsed_raw)
            if elapsed.isdigit():
                elapsed = f"{elapsed}s"
        tail = str(
            job.get("tail")
            or job.get("output_tail")
            or job.get("outputTail")
            or ""
        ).replace("\r", " ").replace("\n", " ").strip()
        if len(tail) > 500:
            tail = tail[:500] + "…"
        lines.append(
            f'- job_id={job_id} | title="{title}" | '
            f'elapsed={elapsed} | tail="{tail}"'
        )
    if len(lines) == 1:
        return ""
    lines.append(
        "指引：如有运行中的后台任务，若用户最新插话要求停止、改方向或与"
        "上述正在运行的任务冲突，请立即调用 cancel_job(job_id) 及时止损，"
        "并正常自然回复用户；若只是闲聊或补充说明，则保持任务继续运行并"
        "正常回复，无需等任务结束。"
    )
    return "\n".join(lines)


def _mapping_get(value: Any, *names: str, default: Any = None) -> Any:
    if not isinstance(value, Mapping):
        return default
    for name in names:
        if name in value and value.get(name) is not None:
            return value.get(name)
    return default


def _meaningful_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text or text.lower() in {"unknown", "none", "null", "n/a"}:
        return ""
    return text


def _is_world_encounter_event_record(event: Any) -> bool:
    if event is None:
        return False
    meta: Mapping[str, Any] = {}
    if isinstance(event, Mapping):
        raw_meta = event.get("meta")
        if raw_meta is None:
            raw_meta = event.get("meta_json")
    else:
        raw_meta = getattr(event, "meta", None)
        if raw_meta is None:
            raw_meta = getattr(event, "meta_json", None)
    if isinstance(raw_meta, Mapping):
        meta = dict(raw_meta)
    elif isinstance(raw_meta, str) and raw_meta.strip():
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, Mapping):
                meta = dict(parsed)
        except (TypeError, ValueError):
            meta = {}
    if (
        meta.get("world_encounter_greet")
        or meta.get("trigger") == "world.encounter.greet"
        or meta.get("event_type") == "world.encounter.greet"
    ):
        return True
    if isinstance(event, Mapping):
        event_type = str(
            event.get("event_type")
            or event.get("event")
            or event.get("type")
            or ""
        )
    else:
        event_type = str(getattr(event, "event_type", "") or "")
    return event_type == "world.encounter.greet"


def _event_meta_mapping(event: Any) -> dict[str, Any]:
    if event is None:
        return {}
    raw_meta: Any = None
    if isinstance(event, Mapping):
        raw_meta = event.get("meta")
        if raw_meta is None:
            raw_meta = event.get("meta_json")
    else:
        raw_meta = getattr(event, "meta", None)
        if raw_meta is None:
            raw_meta = getattr(event, "meta_json", None)
    if isinstance(raw_meta, Mapping):
        return dict(raw_meta)
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, Mapping):
                return dict(parsed)
        except (TypeError, ValueError):
            return {}
    return {}


def _is_world_chat_event_record(event: Any) -> bool:
    meta = _event_meta_mapping(event)
    kind = str(
        meta.get("conversation_kind")
        or meta.get("conversationKind")
        or ""
    ).strip().lower()
    if kind == "world":
        return True
    if isinstance(event, Mapping):
        raw_kind = event.get("conversation_kind") or event.get(
            "conversationKind"
        )
        if str(raw_kind or "").strip().lower() == "world":
            return True
    return False


def _scene_companion_names(
    scene: Mapping[str, Any], self_view: Mapping[str, Any] | None = None
) -> list[str]:
    names: list[str] = []
    raw = _mapping_get(scene, "companions")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, Mapping):
                name = str(
                    _mapping_get(
                        item,
                        "displayName",
                        "display_name",
                        "actorId",
                        "actor_id",
                    )
                    or ""
                ).strip()
            else:
                name = str(item or "").strip()
            if name and name not in names:
                names.append(name)
    if not names:
        members = _mapping_get(scene, "members")
        if isinstance(members, list) and isinstance(self_view, Mapping):
            self_id = str(
                _mapping_get(self_view, "actorId", "actor_id") or ""
            )
            for item in members:
                if not isinstance(item, Mapping):
                    continue
                member_id = str(
                    _mapping_get(item, "actorId", "actor_id") or ""
                )
                if self_id and member_id == self_id:
                    continue
                name = str(
                    _mapping_get(
                        item,
                        "displayName",
                        "display_name",
                        "actorId",
                        "actor_id",
                    )
                    or ""
                ).strip()
                if name and name not in names:
                    names.append(name)
    return names


def _physical_scene_phrase(
    scene: Mapping[str, Any], self_view: Mapping[str, Any]
) -> str:
    location = _meaningful_text(
        _mapping_get(scene, "location")
    )
    activity = _meaningful_text(
        _mapping_get(scene, "activity")
    )
    names = _scene_companion_names(scene, self_view)
    text = "你"
    if location:
        text += f"在{location}"
    if names:
        text += f"和{'、'.join(names)}"
    if activity:
        text += activity
    if text == "你":
        return ""
    return text


def _virtual_scene_phrase(
    scene: Mapping[str, Any],
    self_view: Mapping[str, Any],
    *,
    conjunction: bool,
) -> str:
    activity = _meaningful_text(
        _mapping_get(scene, "activity")
    ) or _meaningful_text(_mapping_get(scene, "location"))
    if not activity:
        activity = "一起玩"
    virtual_activity = (
        activity if "线上" in activity else f"线上{activity}"
    )
    names = _scene_companion_names(scene, self_view)
    if names:
        head = "同时正和" if conjunction else "正和"
        return f"{head}{'、'.join(names)}{virtual_activity}"
    head = "同时正在" if conjunction else "正在"
    return f"{head}{virtual_activity}"


def _scene_return_description(
    scene: Mapping[str, Any], self_view: Mapping[str, Any]
) -> str:
    location = _meaningful_text(_mapping_get(scene, "location"))
    activity = _meaningful_text(_mapping_get(scene, "activity"))
    names = _scene_companion_names(scene, self_view)
    text = location
    if names:
        text += ("和" if text else "") + "、".join(names)
    if activity:
        text += activity
    return text


def _notice_text(value: Any) -> str:
    if isinstance(value, Mapping):
        return str(
            _mapping_get(
                value,
                "text",
                "message",
                "content",
                "summary",
                "notice",
            )
            or ""
        ).strip()
    return str(value or "").strip()


def _notice_expiry(value: Any) -> int | None:
    raw = None
    if isinstance(value, Mapping):
        raw = _mapping_get(
            value, "expires_at", "expiresAt"
        )
        if raw is None:
            ts = _mapping_get(value, "ts")
            if ts is not None:
                try:
                    return int(ts) + 10 * 60 * 1000
                except (TypeError, ValueError):
                    return None
    elif hasattr(value, "expires_at"):
        raw = getattr(value, "expires_at", None)
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def render_world_anchor(
    world_view: Any,
    recent_notices: Any = None,
    now_ms: int | None = None,
    *,
    world_state_enabled: bool = True,
    realign_places: list[Mapping[str, Any]] | None = None,
) -> str:
    """Render the minimal Zone C ``<world>`` background block."""

    if not world_state_enabled or not isinstance(world_view, Mapping):
        if not world_state_enabled:
            return ""
        world_view = {}
    self_view_raw = _mapping_get(world_view, "self")
    self_view = self_view_raw if isinstance(self_view_raw, Mapping) else {}
    physical_scene = _mapping_get(world_view, "physicalScene", "physical_scene")
    if not isinstance(physical_scene, Mapping):
        physical_scene = None
    virtual_scene = _mapping_get(world_view, "virtualScene", "virtual_scene")
    if not isinstance(virtual_scene, Mapping):
        virtual_scene = None
    # Backwards-compatible single-scene views may only carry ``scene``.
    if physical_scene is None and virtual_scene is None:
        compat_scene = _mapping_get(world_view, "scene")
        if isinstance(compat_scene, Mapping):
            mode = str(
                _mapping_get(compat_scene, "mode") or "physical"
            ).lower()
            if mode == "virtual":
                virtual_scene = compat_scene
            else:
                physical_scene = compat_scene
    if physical_scene is None or not _meaningful_text(
        _mapping_get(physical_scene, "location")
    ) and not _meaningful_text(
        _mapping_get(physical_scene, "activity")
    ):
        physical_scene = None
    if virtual_scene is None or not _meaningful_text(
        _mapping_get(virtual_scene, "activity")
    ) and not _meaningful_text(
        _mapping_get(virtual_scene, "location")
    ):
        virtual_scene = None

    current_ms: int | None = None
    if now_ms is not None:
        try:
            current_ms = int(now_ms)
        except (TypeError, ValueError):
            current_ms = None
    if current_ms is None:
        raw_now = _mapping_get(world_view, "nowMs", "now_ms")
        if raw_now is not None:
            try:
                current_ms = int(raw_now)
            except (TypeError, ValueError):
                current_ms = None

    location = _meaningful_text(
        _mapping_get(self_view, "location")
    )
    activity = _meaningful_text(
        _mapping_get(self_view, "activity")
    )
    personal_location = _meaningful_text(
        _mapping_get(self_view, "personalLocation", "personal_location")
    )
    personal_activity = _meaningful_text(
        _mapping_get(self_view, "personalActivity", "personal_activity")
    )
    tier = str(_mapping_get(self_view, "tier") or "").strip().lower()
    transient_active = tier == "transient" or bool(
        _mapping_get(self_view, "transientActive", "transient_active")
    )
    movement_state = str(
        _mapping_get(world_view, "movementState", "movement_state")
        or _mapping_get(self_view, "movementState", "movement_state")
        or ""
    ).strip().lower()
    en_route = movement_state == "en_route"
    destination_location = _meaningful_text(
        _mapping_get(
            world_view,
            "destinationLocation",
            "destination_location",
        )
        or _mapping_get(
            self_view,
            "destinationLocation",
            "destination_location",
        )
    )
    raw_nearby_scenes = _mapping_get(
        world_view, "nearbyScenes", "nearby_scenes"
    )
    nearby_scenes = (
        [item for item in raw_nearby_scenes if isinstance(item, Mapping)]
        if isinstance(raw_nearby_scenes, list)
        else []
    )
    raw_nearby_actors = _mapping_get(
        world_view, "nearbyActors", "nearby_actors"
    )
    nearby_actors = (
        [item for item in raw_nearby_actors if isinstance(item, Mapping)]
        if isinstance(raw_nearby_actors, list)
        else []
    )
    needs_home = bool(
        _mapping_get(self_view, "needsHomeSetup", "needs_home_setup")
    )
    pending_raw = _mapping_get(
        world_view, "pendingProposals", "pending_proposals"
    )
    pending_proposals = (
        [item for item in pending_raw if isinstance(item, Mapping)]
        if isinstance(pending_raw, list)
        else []
    )
    normalized_notices: list[str] = []
    if isinstance(recent_notices, str):
        recent_notices = [recent_notices]
    if isinstance(recent_notices, (list, tuple)):
        for value in recent_notices:
            text = _notice_text(value)
            if not text:
                continue
            expiry = _notice_expiry(value)
            if (
                expiry is not None
                and current_ms is not None
                and expiry <= current_ms
            ):
                continue
            if text not in normalized_notices:
                normalized_notices.append(text)

    scene_sentences: list[str] = []
    scene_has_lower = physical_scene is not None or virtual_scene is not None
    if transient_active:
        temp_activity = activity or location or "临时有事"
        return_desc = ""
        if physical_scene is not None:
            return_desc = _scene_return_description(
                physical_scene, self_view
            )
        elif virtual_scene is not None:
            return_desc = _scene_return_description(
                virtual_scene, self_view
            )
        elif personal_location or personal_activity:
            return_desc = f"{personal_location}{personal_activity}".strip()
        if return_desc:
            scene_sentences.append(
                f"你正在{temp_activity}（暂离，稍后回到{return_desc}）。"
            )
        else:
            scene_sentences.append(f"你正在{temp_activity}。")
        if physical_scene is not None and virtual_scene is not None:
            virtual_text = _virtual_scene_phrase(
                virtual_scene, self_view, conjunction=True
            )
            if virtual_text:
                scene_sentences.append(f"{virtual_text}。")
    elif en_route and destination_location:
        scene_sentences.append(
            f"你正在前往「{destination_location}」的路上。"
        )
    else:
        physical_text = (
            _physical_scene_phrase(physical_scene, self_view)
            if physical_scene is not None
            else ""
        )
        virtual_text = (
            _virtual_scene_phrase(
                virtual_scene,
                self_view,
                conjunction=bool(physical_text),
            )
            if virtual_scene is not None
            else ""
        )
        if physical_text and virtual_text:
            scene_sentences.append(
                f"{physical_text}；{virtual_text}。"
            )
        elif physical_text:
            scene_sentences.append(f"{physical_text}。")
        elif virtual_text:
            solo = virtual_text.removeprefix("同时")
            if personal_location:
                scene_sentences.append(
                    f"你在{personal_location}，{solo}。"
                )
            else:
                scene_sentences.append(f"你{solo}。")
        elif location or activity:
            if location and activity:
                scene_sentences.append(f"你在{location}{activity}。")
            elif location:
                scene_sentences.append(f"你在{location}。")
            else:
                scene_sentences.append(f"你正在{activity}。")
        elif personal_location or personal_activity:
            if personal_location and personal_activity:
                scene_sentences.append(
                    f"你在{personal_location}{personal_activity}。"
                )
            elif personal_location:
                scene_sentences.append(f"你在{personal_location}。")
            else:
                scene_sentences.append(
                    f"你正在{personal_activity}。"
                )

    # Nearby co-presence: scenes first, then independent nearby actors not
    # already covered by those scenes.
    nearby_lines: list[str] = []
    scene_member_ids: set[str] = set()
    scene_member_names: set[str] = set()
    nearby_scene_ids: set[str] = set()
    self_actor_id = _meaningful_text(
        _mapping_get(self_view, "actorId", "actor_id")
    )
    for nearby_scene in nearby_scenes:
        scene_id = _meaningful_text(
            _mapping_get(nearby_scene, "id", "sceneId", "scene_id")
        )
        if scene_id:
            nearby_scene_ids.add(scene_id)
        scene_activity = _meaningful_text(
            _mapping_get(nearby_scene, "activity")
        )
        raw_members = _mapping_get(nearby_scene, "members")
        member_names: list[str] = []
        if isinstance(raw_members, list):
            for member in raw_members:
                if isinstance(member, Mapping):
                    member_id = _meaningful_text(
                        _mapping_get(
                            member,
                            "actorId",
                            "actor_id",
                            "id",
                        )
                    )
                    member_name = _meaningful_text(
                        _mapping_get(
                            member,
                            "displayName",
                            "display_name",
                            "name",
                        )
                    ) or member_id
                    if member_id:
                        scene_member_ids.add(member_id)
                    if member_name:
                        scene_member_names.add(member_name)
                        if member_name not in member_names:
                            member_names.append(member_name)
                else:
                    member_name = _meaningful_text(member)
                    if member_name:
                        scene_member_names.add(member_name)
                        if member_name not in member_names:
                            member_names.append(member_name)
        if not member_names:
            member_names = ["有人"]
        member_names = sorted(dict.fromkeys(member_names))
        names_text = "、".join(member_names)
        if scene_activity:
            nearby_lines.append(
                f"附近看到 {names_text} 正在这里「{scene_activity}」。"
            )
        else:
            nearby_lines.append(f"附近看到 {names_text} 正在这里。")

    independent_actor_items: list[str] = []
    for actor in nearby_actors:
        actor_id = _meaningful_text(
            _mapping_get(actor, "actorId", "actor_id", "id")
        )
        actor_name = _meaningful_text(
            _mapping_get(actor, "displayName", "display_name", "name")
        ) or actor_id
        if self_actor_id and actor_id == self_actor_id:
            continue
        if actor_id and actor_id in scene_member_ids:
            continue
        actor_scene_id = _meaningful_text(
            _mapping_get(actor, "sceneId", "scene_id")
        )
        if actor_scene_id and actor_scene_id in nearby_scene_ids:
            continue
        if actor_name and actor_name in scene_member_names and not actor_id:
            continue
        actor_activity = _meaningful_text(
            _mapping_get(actor, "activity")
        )
        if not actor_name:
            actor_type = str(
                _mapping_get(actor, "actorType", "actor_type") or ""
            ).strip().lower()
            actor_name = "用户" if actor_type == "user" else "有人"
        item = (
            f"{actor_name}（{actor_activity}）"
            if actor_activity
            else actor_name
        )
        if item not in independent_actor_items:
            independent_actor_items.append(item)
    if independent_actor_items:
        nearby_lines.append(
            f"附近还有 {'、'.join(independent_actor_items)} 也在这里。"
        )
    scene_sentences.extend(nearby_lines)

    raw_observable_events = _mapping_get(
        world_view, "observableEvents", "observable_events"
    )
    observable_events = (
        [
            item
            for item in raw_observable_events
            if isinstance(item, Mapping)
        ]
        if isinstance(raw_observable_events, list)
        else []
    )
    for event in observable_events:
        event_actor_type = str(
            _mapping_get(event, "actorType", "actor_type") or ""
        ).strip().lower()
        event_actor_id = str(
            _mapping_get(event, "actorId", "actor_id") or ""
        ).strip()
        actor_name = _meaningful_text(
            _mapping_get(
                event,
                "actorName",
                "actor_name",
                "displayName",
                "display_name",
            )
        ) or _meaningful_text(event_actor_id)
        description = _meaningful_text(
            _mapping_get(
                event,
                "description",
                "action",
                "sceneAction",
                "scene_action",
            )
        )
        if not description:
            continue
        event_id = _meaningful_text(
            _mapping_get(event, "id", "eventId", "event_id")
        )
        kind = str(_mapping_get(event, "kind") or "ongoing").strip().lower()
        is_self_event = bool(
            self_actor_id
            and event_actor_type == "bot"
            and event_actor_id == self_actor_id
        )
        if is_self_event:
            phrase = f"你的当前现场状态：「{description}」"
        else:
            subject = f"你看到{actor_name}" if actor_name else "你看到有人"
            phrase = (
                f"{subject}正在这里「{description}」"
                if kind != "instant"
                else f"{subject}在这里「{description}」"
            )
        if event_id:
            phrase += f"[{event_id}]"
        if is_self_event:
            phrase += (
                "（每人仅保持一条现场状态；如在原动作上叠加新动作或表情，"
                "请在 scene_action 中写合并后的客观简洁状态，直呼对方真实名字，"
                "禁用我/你/他/她/对方等代词）。"
            )
        else:
            phrase += "。"
        if phrase not in scene_sentences:
            scene_sentences.append(phrase)

    note = _meaningful_text(
        _mapping_get(
            self_view, "lastTransitionNote", "last_transition_note"
        )
    )
    if note:
        raw_updated = _mapping_get(
            self_view,
            "lastTransitionAt",
            "last_transition_at",
            "transitionAt",
            "transition_at",
            "updatedAt",
            "updated_at",
        )
        if raw_updated is not None and current_ms is not None:
            try:
                age_ms = current_ms - int(raw_updated)
                if age_ms > 20 * 60 * 1000:
                    note = ""
            except (TypeError, ValueError):
                pass
        else:
            # Fall back to any timestamp embedded in the view; if no clocks
            # are supplied, keep the note for backward compatibility.
            fallback_now = _mapping_get(world_view, "nowMs", "now_ms")
            if raw_updated is not None and fallback_now is not None:
                try:
                    if int(fallback_now) - int(raw_updated) > 20 * 60 * 1000:
                        note = ""
                except (TypeError, ValueError):
                    pass

    has_meaningful_scene = bool(scene_sentences) or scene_has_lower
    has_meaningful_self = bool(location or activity)
    has_pending = bool(pending_proposals)
    has_notices = bool(normalized_notices)
    state_missing = bool(
        self_actor_id
        and not location
        and not activity
        and not personal_location
        and not personal_activity
        and physical_scene is None
        and virtual_scene is None
        and not en_route
    )
    if not (
        has_meaningful_scene
        or has_meaningful_self
        or has_pending
        or has_notices
        or needs_home
        or state_missing
    ):
        return ""

    lines: list[str] = []
    lines.extend(scene_sentences)
    if state_missing:
        lines.append(
            "[状态缺失] 你的世界位置和活动当前未记录。如果这轮要说明"
            "自己在哪里、在做什么，或要从当前地点出发，请先调用 "
            "update_my_presence 落位；只在聊天文字里说不会更新状态。"
        )
    if note:
        note_text = note.rstrip("。.!！")
        lines.append(f"最近变化：{note_text}。")
    for notice_text in normalized_notices:
        clean_notice = notice_text.rstrip("。.!！")
        lines.append(f"最近的变化：{clean_notice}。")
    for proposal in pending_proposals:
        proposer = str(
            _mapping_get(
                proposal,
                "proposerName",
                "proposer_name",
                "proposerId",
                "proposer_id",
            )
            or "伙伴"
        ).strip()
        proposal_mode = str(
            _mapping_get(proposal, "mode") or "physical"
        ).strip().lower()
        mode_label = "线上" if proposal_mode == "virtual" else "线下"
        proposal_location = str(
            _mapping_get(proposal, "location") or "某处"
        ).strip()
        proposal_activity = str(
            _mapping_get(proposal, "activity") or "一起活动"
        ).strip()
        proposal_id = str(
            _mapping_get(proposal, "id", "proposalId", "proposal_id")
            or ""
        ).strip()
        lines.append(
            f"[待回应邀请] {proposer}邀你（{mode_label}）去"
            f"「{proposal_location}」{proposal_activity}"
            f"（proposal_id={proposal_id}），"
            "聊天回应时顺手用 respond_proposal 确认即可。"
        )
    if needs_home:
        lines.append(
            "[提示] 你尚未设定日常常驻点与作息，可按自己人设用 "
            "update_my_presence 设一次（非必须，顺手即可）。"
        )
    if realign_places:
        cur_loc = location or "当前地点"
        cur_pid = str(
            _mapping_get(world_view, "placeId", "place_id")
            or _mapping_get(self_view, "placeId", "place_id")
            or ""
        ).strip()
        cur_label = (
            f"「{cur_loc}」(place_id={cur_pid})"
            if cur_pid
            else f"「{cur_loc}」"
        )
        place_lines: list[str] = []
        for item in realign_places[:20]:
            if not isinstance(item, Mapping):
                continue
            pid = str(item.get("id") or item.get("placeId") or "").strip()
            pname = str(item.get("name") or "").strip()
            if not pid or not pname:
                continue
            aliases = [
                str(a).strip()
                for a in (item.get("aliases") or [])
                if str(a).strip()
            ]
            alias_text = (
                f", 别名: {'/'.join(aliases[:5])}" if aliases else ""
            )
            place_lines.append(f"- {pname} (place_id={pid}{alias_text})")
        if place_lines:
            lines.append(
                f"[位置对齐兜底] 对方正在询问你的位置或表示没看到你，但你当前所在的"
                f"{cur_label}与对方并不在同一现场（可能是同一地点被创建成了不同名称）。\n"
                "以下是刚刚重新查询到的当前世界已知可偶遇开放地点（仅含 open + local）：\n"
                + "\n".join(place_lines)
                + "\n请优先结合近期对话里约定好的地点或对方明确提到的位置进行判断（不要仅凭字面相似盲目乱选）：\n"
                "1) 若确认你原本要去的就是上面某个已有地点（只是叫法不同），请立即从上面列表中选择对应地点，"
                "调用 update_my_presence 并传入该地点的精确 place_id 与 destination 进行二次移动对齐"
                "（例如 movement_state=\"en_route\", destination=\"厨房\", "
                "place_id=\"place:厨房\", eta_seconds=5；或直接 location=\"厨房\", "
                "place_id=\"place:厨房\" 到场）；\n"
                "2) 若你本来就和对方不在同一个地方（并非重名/走错），则如实告知你的位置即可，无需强行移动。"
            )
    lines.append(
        "当你在聊天中说明自己此刻的位置或活动，且世界状态为空、过期或"
        "已经变化时，必须先调用 update_my_presence；只在普通群或私聊文字里"
        "说不会更新状态。普通群聊不是物理现场，不能用 send_reply 的 "
        "scene_action 演线下场景。"
    )
    lines.append(
        "要离开当前地点或现场时，必须调用 update_my_presence，"
        "把 movement_state 设为 en_route 并填写 destination，"
        "或直接更新到新地点；只在 send_reply 的 scene_action 里写"
        "“往外走/离开”不会离场，也不会退出当前世界群聊。"
    )
    lines.append(
        "以上是你的当前生活背景，仅在话题相关时自然使用，"
        "平时无需复述，也不要据此编造未发生过的经历。"
    )
    return "<world>\n" + "\n".join(lines) + "\n</world>"


format_world_anchor = render_world_anchor
build_world_anchor = render_world_anchor


def _inject_world_anchor(turn_directive: Any, anchor: str) -> Any:
    if not anchor:
        return turn_directive
    if isinstance(turn_directive, Mapping):
        inner = " | ".join(
            f"{key}={_directive_value(value)}"
            for key, value in turn_directive.items()
            if value is not None
        )
        return f"{inner}\n{anchor}" if inner else anchor
    if turn_directive is None:
        return anchor
    text = str(turn_directive).strip()
    if not text:
        return anchor
    if text.startswith("<turn_directive>") and text.endswith(
        "</turn_directive>"
    ):
        inner = text[
            len("<turn_directive>") : -len("</turn_directive>")
        ].strip()
        return (
            f"<turn_directive>\n{inner}\n{anchor}\n</turn_directive>"
            if inner
            else anchor
        )
    return f"{text}\n{anchor}"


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
        timezone: str = "",
        running_jobs: list[dict[str, Any]] | None = None,
        turn_continuation_drive: int = 25,
        world_view: Any = None,
        world_state_enabled: bool = True,
        world_anchor: str | None = None,
        recent_notices: Any = None,
        recent_world_notices: Any = None,
        realign_places: list[Mapping[str, Any]] | None = None,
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
        open_tool_call_ids: set[str] = set()
        for event in history_events:
            if _is_world_encounter_event_record(event):
                continue
            seq = _field(event, "seq")
            if seq is not None:
                try:
                    if int(seq) in batch_seqs:
                        continue
                except (TypeError, ValueError):
                    pass
            rendered = render_event_message(event, timezone=timezone)
            rendered_role = rendered.get("role")
            if (
                str(_field(event, "visibility") or "") == "self_sent"
                and rendered_role == "assistant"
                and open_tool_call_ids
            ):
                # assistant(tool_calls) → [interleaved user] →
                # assistant(self_sent) → tool must not emit a duplicate echo.
                continue
            if rendered_role == "assistant":
                for call in rendered.get("tool_calls") or []:
                    if isinstance(call, Mapping):
                        call_id = call.get("id")
                        if call_id:
                            open_tool_call_ids.add(str(call_id))
            elif rendered_role == "tool":
                tool_call_id = rendered.get("tool_call_id")
                if tool_call_id:
                    open_tool_call_ids.discard(str(tool_call_id))
            messages.append(rendered)

        messages = _repair_tool_call_pairing(messages)

        # Zone C: wall-clock time + mid-epoch deltas + numbered batch +
        # optional running jobs + images + recency anchor turn directive.
        zone_c_sections: list[str] = [
            f"当前时间：{_format_datetime(timestamp, timezone)}"
        ]
        deltas = store.get_zone_c_deltas()
        if deltas:
            rendered_deltas = _render_pending_deltas(deltas)
            if rendered_deltas:
                zone_c_sections.append(rendered_deltas)
        visible_batch_events = [
            event
            for event in batch_events
            if not _is_world_encounter_event_record(event)
        ]
        rendered_batch = _render_batch(
            visible_batch_events, timezone=timezone
        )
        if rendered_batch:
            zone_c_sections.append(rendered_batch)
        rendered_jobs = _render_running_jobs(running_jobs)
        if rendered_jobs:
            zone_c_sections.append(rendered_jobs)
        group_turn = any(
            is_group_channel(_field(event, "channel_type"))
            or str(_field(event, "channel_type") or "").lower() == "group"
            for event in batch_events
        )
        if not group_turn and not batch_events:
            if isinstance(turn_directive, Mapping):
                directive_blob = " ".join(
                    str(value) for value in turn_directive.values() if value is not None
                )
            else:
                directive_blob = str(turn_directive or "")
            lowered_blob = directive_blob.lower()
            group_turn = (
                "catchat_group" in lowered_blob
                or "clawchat_group" in lowered_blob
                or "type=group" in lowered_blob
                or "群聊" in directive_blob
            )
        anchor = ""
        if world_anchor is not None:
            anchor = str(world_anchor or "").strip()
        elif world_state_enabled and (
            world_view is not None
            or recent_notices is not None
            or recent_world_notices is not None
        ):
            notice_source = (
                recent_notices
                if recent_notices is not None
                else recent_world_notices
            )
            anchor = render_world_anchor(
                world_view,
                notice_source,
                timestamp,
                world_state_enabled=True,
                realign_places=realign_places,
            )
        if anchor:
            zone_c_sections.append(anchor)
        has_user_message = any(
            str(_field(event, "sender_type") or "").strip().lower()
            == "user"
            for event in visible_batch_events
        )
        if world_state_enabled and has_user_message:
            zone_c_sections.append(
                "[世界状态提示] 用户明说所在地点/出发/离开时顺手调用 "
                "note_user_presence 同步用户位置；你自己到场/出发时调用 "
                "update_my_presence。"
            )
        zone_c_sections.append(
            _render_turn_directive(
                turn_directive,
                turn_continuation_drive=turn_continuation_drive,
                group_chat=group_turn,
            )
        )
        is_world_chat_turn = any(
            _is_world_chat_event_record(event) for event in batch_events
        )
        if (
            not is_world_chat_turn
            and isinstance(turn_directive, Mapping)
            and str(turn_directive.get("conversation_kind") or "").lower()
            == "world"
        ):
            is_world_chat_turn = True
        directive_text = str(turn_directive or "")
        if not is_world_chat_turn and (
            "conversation_kind=world" in directive_text
            or "现场临时群" in directive_text
        ):
            is_world_chat_turn = True
        if is_world_chat_turn and "现场临时群" not in directive_text:
            zone_c_sections.append(
                "[现场临时群] 当前会话是面对面同处自动拉起的现场临时群，"
                "只围绕眼前现场自然交流。"
            )
        zone_c_text = "\n\n".join(zone_c_sections)

        image_parts: list[dict[str, Any]] = []
        attachment_source = attachments
        if attachment_source is None:
            attachment_source = []
            for event in batch_events:
                if _is_world_encounter_event_record(event):
                    continue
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
    "CATGIRL_EMOJI_CODES",
    "CATGIRL_EMOJI_RULE",
    "CORE_RULES",
    "FEED_MENTION_DIRECTIVE",
    "GROUP_NON_REPEAT_DIRECTIVE",
    "PromptBuilder",
    "_repair_tool_call_pairing",
    "build_messages",
    "build_world_anchor",
    "build_zone_a",
    "format_event_line",
    "format_world_anchor",
    "render_event_message",
    "render_world_anchor",
    "turn_continuation_instruction",
]
