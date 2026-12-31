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

CORE_RULES = """[CORE RULES]
- 保持真实自然的好友沟通方式，严禁客服腔、公文体和“作为AI”表述。
- 内部推理与工具决策仅在幕后完成，绝不输出任何内心独白或“本轮不发言”提示。
- 遵循下方 AGENT 规则与 SOUL 个性设定。"""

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


def render_world_anchor(
    world_view: Any,
    *,
    world_state_enabled: bool = True,
) -> str:
    """Render the minimal Zone C subjective world-state anchor."""

    if not world_state_enabled or not isinstance(world_view, Mapping):
        return ""
    self_view = _mapping_get(world_view, "self")
    if not isinstance(self_view, Mapping):
        return ""
    scene = _mapping_get(world_view, "scene")
    scene_map = scene if isinstance(scene, Mapping) else {}
    mode = str(
        _mapping_get(scene_map, "mode") or "physical"
    ).strip().lower()
    personal_location = str(
        _mapping_get(
            self_view, "personalLocation", "personal_location"
        )
        or _mapping_get(self_view, "location")
        or "unknown"
    ).strip()
    location = str(
        _mapping_get(self_view, "location")
        or personal_location
        or "unknown"
    ).strip()
    activity = str(
        _mapping_get(self_view, "activity") or "unknown"
    ).strip()
    companions_raw = _mapping_get(scene_map, "companions")
    companion_names: list[str] = []
    if isinstance(companions_raw, list):
        for item in companions_raw:
            if isinstance(item, Mapping):
                name = str(
                    _mapping_get(
                        item, "displayName", "display_name", "actorId", "actor_id"
                    )
                    or ""
                ).strip()
            else:
                name = str(item or "").strip()
            if name and name not in companion_names:
                companion_names.append(name)
    if not companion_names:
        # Fall back to scene members if a caller passed an unfiltered view.
        members_raw = _mapping_get(scene_map, "members")
        if isinstance(members_raw, list):
            self_id = str(
                _mapping_get(self_view, "actorId", "actor_id") or ""
            )
            for item in members_raw:
                if not isinstance(item, Mapping):
                    continue
                member_id = str(
                    _mapping_get(item, "actorId", "actor_id") or ""
                )
                if self_id and member_id == self_id:
                    continue
                name = str(
                    _mapping_get(
                        item, "displayName", "display_name", "actorId", "actor_id"
                    )
                    or ""
                ).strip()
                if name and name not in companion_names:
                    companion_names.append(name)
    companions_text = "、".join(companion_names) if companion_names else "无"
    note = str(
        _mapping_get(
            self_view, "lastTransitionNote", "last_transition_note"
        )
        or ""
    ).strip()
    if mode == "virtual":
        display_location = personal_location or location
        activity_text = (
            activity
            if "线上同玩" in activity
            else f"{activity}（线上同玩）"
        )
    else:
        display_location = location
        activity_text = activity
    main_line = (
        "[此刻个人状态（仅你本人视野，未知他人勿臆测，日常聊天勿刻意播报）] "
        f"位置：{display_location}｜动作：{activity_text}｜"
        f"同处：{companions_text}｜近期过渡：{note or '无'}"
        "（仅作你的客观事实背景，日常聊天不要刻意播报位置或动作）"
    )
    lines = [main_line]
    if bool(
        _mapping_get(self_view, "needsHomeSetup", "needs_home_setup")
    ):
        lines.append(
            "[提示] 你尚未设定日常常驻点与作息，可按自己人设用 "
            "update_my_presence 设一次（非必须，顺手即可）。"
        )
    pending_raw = _mapping_get(
        world_view, "pendingProposals", "pending_proposals"
    )
    if isinstance(pending_raw, list):
        for proposal in pending_raw:
            if not isinstance(proposal, Mapping):
                continue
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
                _mapping_get(
                    proposal, "id", "proposalId", "proposal_id"
                )
                or ""
            ).strip()
            lines.append(
                f"[待回应邀请] {proposer}邀你（{mode_label}）去"
                f"「{proposal_location}」{proposal_activity}"
                f"（proposal_id={proposal_id}），"
                "聊天回应时顺手用 respond_proposal 确认即可。"
            )
    return "\n".join(lines)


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
        rendered_batch = _render_batch(batch_events, timezone=timezone)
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
        elif world_view is not None and world_state_enabled:
            anchor = render_world_anchor(world_view, world_state_enabled=True)
        rendered_turn_directive = (
            _inject_world_anchor(turn_directive, anchor)
            if anchor
            else turn_directive
        )
        zone_c_sections.append(
            _render_turn_directive(
                rendered_turn_directive,
                turn_continuation_drive=turn_continuation_drive,
                group_chat=group_turn,
            )
        )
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
