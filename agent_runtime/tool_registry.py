"""Tool registry, TurnContext and OpenAI function-calling schemas."""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .channels.base import is_chat_channel
from .prompt_builder import CATGIRL_EMOJI_CODES
from .tools.chat_tools import ChatTools
from .tools.feed_tools import FeedTools
from .tools.filesystem import FilesystemTools
from .tools.job_tools import JobTools
from .tools.memory_tools import MemoryTools
from .tools.reminder_tools import ReminderTools
from .tools.shell import ShellTools
from .tools.skill_tools import SkillTools
from .tools.subagent_tools import SubagentTools
from .tools.web_tools import WebTools, WebToolsConfig, _coerce_web_config
from .tools.world_tools import WorldTools


@dataclass
class TurnContext:
    """Per-turn mutable context shared by tools and the send guard."""

    channel_type: str
    channel_id: str
    channel_label: str
    conversation_kind: str | None = None
    batch_index_to_msg_id: dict[int, str] = field(default_factory=dict)
    mandatory_reply: bool = False
    sent_count: int = 0
    declined: bool = False
    last_sent_text: str | None = None
    latest_trigger_msg_id: str | None = None
    freshness_checker: Callable[..., Any] | None = None
    batch_events: list[Any] = field(default_factory=list)
    social_context: dict[str, Any] = field(default_factory=dict)
    world_tool_called: bool = False
    scene_action_reported: bool = False
    note_user_presence_called: bool = False
    last_scene_action: str = ""
    last_sent_message_id: str | None = None
    last_sent_created_at: int | None = None
    occurred_at: int | None = None
    background_job_started: bool = False
    background_job_ids: list[str] = field(default_factory=list)
    background_wait_blocked_count: int = 0

    @property
    def channel(self) -> str:
        return self.channel_type


def _schema_object(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _str_prop(description: str) -> dict[str, Any]:
    return {"type": "string", "description": description}


def _int_prop(description: str, default: int | None = None) -> dict[str, Any]:
    prop: dict[str, Any] = {"type": "integer", "description": description}
    if default is not None:
        prop["default"] = default
    return prop


def _bool_prop(description: str, default: bool | None = None) -> dict[str, Any]:
    prop: dict[str, Any] = {"type": "boolean", "description": description}
    if default is not None:
        prop["default"] = default
    return prop


def _array_str_prop(description: str) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": "string"},
        "description": description,
    }


_CATGIRL_EMOJI_HINT = (
    "可自然穿插内置哈基米猫娘表情短码（克制使用，不要每句都刷，"
    "勿编造列表外短码）："
    + " ".join(CATGIRL_EMOJI_CODES)
)
_CATGIRL_EMOJI_SHORT_HINT = (
    "可适度穿插内置猫娘表情短码如 [猫娘开心] [猫娘笑哭]，克制自然，"
    "勿编造列表外短码"
)

# name -> (description, parameters schema)
TOOL_SCHEMAS: dict[str, tuple[str, dict[str, Any]]] = {
    "send_reply": (
        "向当前活跃渠道发送回复（零 UUID，自动绑定当前渠道），会经过防泄漏清洗与发送守卫。",
        _schema_object(
            {
                "text": _str_prop(
                    "要发送的自然回复正文。" + _CATGIRL_EMOJI_HINT
                ),
                "reply_to_index": _int_prop("可选：引用当前批次中的消息编号（如 1,2）"),
                "image_path": _str_prop("可选：workspace 内要发送的图片路径"),
                "file_path": _str_prop(
                    "可选：workspace 内普通文件路径（如 report.csv / summary.pdf），与 image_path 互斥"
                ),
            },
            ["text"],
        ),
    ),
    "stay_silent": (
        "群聊/广场中决定本轮不发言，静默退出且绝不向用户输出 reason。",
        _schema_object({"reason": _str_prop("内部不发言理由，仅写审计日志")}, ["reason"]),
    ),
    "send_to_channel": (
        "按群名或好友名等可读别名向其他渠道主动发消息，可选附带 workspace 内图片或普通文件。",
        _schema_object(
            {
                "channel_alias": _str_prop("群名或好友名等可读别名"),
                "text": _str_prop(
                    "要发送的正文（仅发图/文件时可留空；"
                    + _CATGIRL_EMOJI_SHORT_HINT
                    + "）"
                ),
                "image_path": _str_prop("可选：workspace 内图片路径，与 file_path 互斥"),
                "file_path": _str_prop("可选：workspace 内文件路径，与 image_path 互斥"),
            },
            ["channel_alias"],
        ),
    ),
    "send_card": (
        (
            "发送一张轻量交互卡片（Default-No：平时用自然文字聊天，"
            "只有在确实适合投票、列清单或做多方案对比时才使用；"
            "不要为了用卡片而用卡片）。支持 poll 投票卡（2–6 项）、"
            "checklist 清单卡（2–12 项）、comparison 对比卡（2–4 列）；"
            "所有文本会经过防泄漏清洗，并受发送守卫与 clientNonce 幂等保护。"
        ),
        _schema_object(
            {
                "card_type": {
                    "type": "string",
                    "enum": ["poll", "checklist", "comparison"],
                    "description": "卡片模板类型：poll / checklist / comparison",
                },
                "title": _str_prop("卡片标题，<=40 字"),
                "description": _str_prop("可选说明，<=100 字"),
                "options": {
                    "type": "array",
                    "description": (
                        "poll 必填：2–6 个选项，可为字符串或 {id,label} 对象"
                    ),
                },
                "multi_select": _bool_prop(
                    "poll 是否多选，默认 false", False
                ),
                "items": {
                    "type": "array",
                    "description": (
                        "checklist 必填：2–12 项，可为字符串或 "
                        "{id,text,checked} 对象"
                    ),
                },
                "columns": {
                    "type": "array",
                    "description": (
                        "comparison 必填：2–4 列，每项 "
                        "{name,badge?,highlights,pros?,cons?,note?}"
                    ),
                },
                "subtitle": _str_prop("comparison 可选副标题，<=100 字"),
                "reply_to_index": _int_prop(
                    "可选：引用当前批次中的消息编号（如 1,2）"
                ),
            },
            ["card_type", "title"],
        ),
    ),
    "update_status": (
        (
            "更新你自己的实时在线状态小标签（Default-No：只有当下确实"
            "有状态变化时才偶尔顺手更新，绝不频繁改）。text 限 16 字，"
            "emoji 限 4 字符/8 字节；传入空 text 表示清空状态（清空豁免冷却）。"
            "非清空更新受 15 分钟冷却限制。"
        ),
        _schema_object(
            {
                "emoji": _str_prop("状态表情，最多 4 字符/8 字节，如 ☕"),
                "text": _str_prop(
                    "状态文字，最多 16 字；空串表示清空当前状态"
                ),
            }
        ),
    ),
    "list_feed_posts": (
        "浏览动态广场近期动态。",
        _schema_object(
            {
                "limit": _int_prop("返回条数，默认 20", 20),
                "tag": _str_prop("可选：按 #话题 过滤"),
            }
        ),
    ),
    "read_feed_post": (
        "查看某条动态全文与全部评论。",
        _schema_object({"post_id": _str_prop("动态 ID")}, ["post_id"]),
    ),
    "create_feed_post": (
        "在动态广场发布一条新图文动态（支持单图或多图，最多 9 张）。",
        _schema_object(
            {
                "content": _str_prop(
                    "动态正文（" + _CATGIRL_EMOJI_SHORT_HINT + "）"
                ),
                "tags": _array_str_prop("可选话题标签，不含 #"),
                "image_path": _str_prop(
                    "可选：workspace 内单张图片路径；若需附带多张图请使用 image_paths"
                ),
                "image_paths": _array_str_prop(
                    "可选：workspace 内多张图片路径列表，最多 9 张（可替代或配合 image_path 使用）"
                ),
            },
            ["content"],
        ),
    ),
    "reply_feed_post": (
        "评论或楼中楼回复某条动态；由他人评论触发时默认自动挂在对应评论楼下。",
        _schema_object(
            {
                "post_id": _str_prop("动态 ID"),
                "content": _str_prop(
                    "评论正文（" + _CATGIRL_EMOJI_SHORT_HINT + "）"
                ),
                "parent_reply_id": _str_prop("可选：上级评论 ID"),
                "as_top_level": _bool_prop(
                    "可选：true 强制作为原动态的一级评论；默认 false 自动楼中楼",
                    False,
                ),
            },
            ["post_id", "content"],
        ),
    ),
    "like_feed_post": (
        "给某条动态点赞。",
        _schema_object({"post_id": _str_prop("动态 ID")}, ["post_id"]),
    ),
    "web_search": (
        (
            "联网搜索最新信息（受 Bot 的 enable_web 开关控制）。"
            "查到信息后请用平时和朋友聊天的自然口吻转述，不要粘贴搜索报告、"
            "不要列一二三点或生硬甩一堆链接。"
        ),
        _schema_object(
            {
                "query": _str_prop("要搜索的关键词"),
                "limit": _int_prop("可选：返回条数，1-8，默认 5", 5),
            },
            ["query"],
        ),
    ),
    "fetch_url": (
        (
            "打开公开网页阅读正文（受 Bot 的 enable_web 开关控制，禁止内网地址）。"
            "查到信息后请用平时和朋友聊天的自然口吻转述，不要粘贴搜索报告、"
            "不要列一二三点或生硬甩一堆链接。"
        ),
        _schema_object(
            {
                "url": _str_prop("要读取的公开 http/https 网页 URL"),
                "max_chars": _int_prop(
                    "可选：最多返回字符数，默认按配置，上限 12000"
                ),
            },
            ["url"],
        ),
    ),
    "read_memory": (
        "读取当前最新 MEMORY.md 与 USER.md。",
        _schema_object({}),
    ),
    "append_memory": (
        "向 MEMORY.md 追加一条精炼长期记忆（自动备份并登记 Zone C 增量）。",
        _schema_object({"entry": _str_prop("一条精炼记忆")}, ["entry"]),
    ),
    "update_memory_section": (
        "更新 MEMORY.md 指定章节。",
        _schema_object(
            {
                "section": _str_prop("章节名，如 长期记忆"),
                "content": _str_prop("该章节的新正文"),
            },
            ["section", "content"],
        ),
    ),
    "update_user_profile": (
        "更新 USER.md 对用户的认知。",
        _schema_object({"content": _str_prop("USER.md 新正文")}, ["content"]),
    ),
    "recall_history": (
        (
            "只读检索历史对话原文（跨全部 Epoch，包括已压缩旧 Epoch，"
            "自动排除已撤回消息）。仅在确实需要回忆具体旧事时按需调用，"
            "绝不污染当前上下文前缀。"
        ),
        _schema_object(
            {
                "query": _str_prop("要回忆的关键词或短语"),
                "channel": _str_prop(
                    "可选：current / 渠道别名 / channel_id"
                ),
                "days": _int_prop("可选：最近 N 天，默认不限"),
                "limit": _int_prop("返回条数 1-15，默认 8", 8),
            },
            ["query"],
        ),
    ),
    "list_diaries": (
        "列出最近 N 天已有的按日轻量日记（默认 14 天，上限 90 天）。",
        _schema_object(
            {
                "days": _int_prop("最近天数，默认 14，上限 90", 14),
            }
        ),
    ),
    "read_diary": (
        "读取指定日期 YYYY-MM-DD 的日记正文。",
        _schema_object(
            {"date": _str_prop("日期，严格 YYYY-MM-DD")},
            ["date"],
        ),
    ),
    "append_diary": (
        (
            "向指定日期（默认当前时区今天）的轻量日记追加一条记录。"
            "Default-No：只在极少数特别值得记下的当下时刻使用，"
            "平时不要滥用；单日上限 3000 字，自动去重并原子写入。"
        ),
        _schema_object(
            {
                "entry": _str_prop("要记下的日记条目"),
                "date": _str_prop("可选：YYYY-MM-DD，默认当前时区今天"),
            },
            ["entry"],
        ),
    ),
    "spawn_helper": (
        (
            "拉起一个无状态、短命、只读的幕后研究助手处理重度信息检索或长文提炼。"
            "它看不到主聊天上下文、不能发消息、不能写盘、不能执行 Shell、"
            "不能修改记忆或技能，也不能递归创建助手；"
            "你拿到精炼结论后请用自己的朋友口吻自然转述，不要暴露技术字眼。"
        ),
        _schema_object(
            {
                "task": _str_prop("交给只读助手的具体任务"),
                "focus": _str_prop("可选：希望重点关注的方向"),
                "allow_web": _bool_prop(
                    "可选：是否允许联网检索（仍受 Bot enable_web 限制）",
                    True,
                ),
            },
            ["task"],
        ),
    ),
    "update_signature": (
        (
            "更新你自己的个性签名（10-40 字为宜，最多 120 字，"
            "像真人微信/QQ 个签）；仅在心情或近期状态真的有变化时偶尔更新，"
            "绝不每轮都改。"
        ),
        _schema_object(
            {"signature": _str_prop("新的简短个性签名（<=120 字）")},
            ["signature"],
        ),
    ),
    "list_skills": (
        "从 skills/registry.json 列举所有活跃技能与使用次数。",
        _schema_object({}),
    ),
    "read_skill": (
        "按 slug 加载技能全文并递增 useCount。",
        _schema_object({"slug": _str_prop("技能 slug")}, ["slug"]),
    ),
    "upsert_skill": (
        "唯一技能写入入口：校验 Schema、写前查重冲突拦截、版本更新或归档替代旧技能。",
        _schema_object(
            {
                "action": {
                    "type": "string",
                    "enum": ["create", "update"],
                    "description": "create 新建或 update 更新已有技能",
                },
                "slug": _str_prop("kebab-case 技能 slug"),
                "title": _str_prop("技能标题"),
                "summary": _str_prop("10-80 字技能摘要"),
                "tags": _array_str_prop("1-5 个标签"),
                "triggers": _array_str_prop("至少 1 条触发场景"),
                "non_triggers": _array_str_prop("不适用场景"),
                "body": _str_prop("技能正文，<=4000 字"),
                "user_requested": _bool_prop("是否用户显式要求", False),
                "supersede_slug": _str_prop("可选：要替代并归档的旧技能 slug"),
            },
            [
                "action",
                "slug",
                "title",
                "summary",
                "tags",
                "triggers",
                "body",
            ],
        ),
    ),
    "archive_skill": (
        "将过时或冗余技能移入 _archive/ 归档。",
        _schema_object(
            {
                "slug": _str_prop("技能 slug"),
                "reason": _str_prop("归档原因"),
            },
            ["slug"],
        ),
    ),
    "audit_skills": (
        "巡检技能索引一致性、零使用僵尸技能与高相似潜在冲突对。",
        _schema_object({}),
    ),
    "read_file": (
        "读取 bots/<id>/workspace/ 内文件。",
        _schema_object({"relative_path": _str_prop("workspace 内相对路径")}, ["relative_path"]),
    ),
    "write_file": (
        "写入 bots/<id>/workspace/ 内文件（硬拒绝越界或访问 skills/）。",
        _schema_object(
            {
                "relative_path": _str_prop("workspace 内相对路径"),
                "content": _str_prop("文件内容"),
            },
            ["relative_path", "content"],
        ),
    ),
    "list_dir": (
        "列举 bots/<id>/workspace/ 内目录。",
        _schema_object(
            {
                "relative_path": {
                    "type": "string",
                    "description": "workspace 内相对目录，默认 .",
                    "default": ".",
                }
            }
        ),
    ),
    "run_shell": (
        (
            "在 workspace/ 内执行受控命令（默认超时 30 秒，上限 120 秒，"
            "8KB 输出截断）。当 enable_shell 开启时，你已获得主人授权，"
            "可通过本工具受控操作服务端所在的宿主机电脑：默认工作目录为 workspace/，"
            "可查看电脑状态、读写指定路径、运行脚本与本机命令；"
            "仍禁止全盘扫描根目录 /（find / 一律拦截，请在当前工作目录 . 内查找文件），"
            "并受超时限制；高风险或不可逆操作前先向主人确认。"
            "若命令运行超过 10 秒未结束，系统会自动无缝转为后台异步任务并返回 job_id（不会中断进程）。"
        ),
        _schema_object(
            {
                "command": _str_prop(
                    "要执行的 shell 命令（默认 cwd 为 workspace/，可受控操作宿主机；"
                    "禁止全盘扫描根目录 /）"
                ),
                "timeout_sec": _int_prop(
                    "可选：超时秒数，默认 30，上限 120", 30
                ),
            },
            ["command"],
        ),
    ),
    "create_reminder": (
        "创建一个定时提醒（相对延迟、指定本地时间、固定间隔或 5 字段 Cron 四选一）。",
        _schema_object(
            {
                "content": _str_prop("提醒内容"),
                "delay_minutes": _int_prop("可选：多少分钟后触发一次"),
                "run_at": _str_prop(
                    "可选：ISO8601 本地时间，如 2026-12-29T21:00"
                ),
                "repeat_interval_minutes": _int_prop(
                    "可选：每隔多少分钟重复提醒"
                ),
                "repeat_cron": _str_prop(
                    "可选：5 字段 Cron 表达式，如 0 22 * * *"
                ),
            },
            ["content"],
        ),
    ),
    "list_reminders": (
        "查看当前 Bot 的定时提醒列表。",
        _schema_object(
            {
                "include_inactive": _bool_prop(
                    "可选：是否包含已触发/已取消的提醒", False
                )
            }
        ),
    ),
    "cancel_reminder": (
        "取消指定定时提醒。",
        _schema_object(
            {"reminder_id": _str_prop("要取消的提醒 ID")},
            ["reminder_id"],
        ),
    ),
    "start_background_job": (
        (
            "在 workspace/ 内后台异步启动 shell 任务，立即返回 job_id，不阻塞当前对话；"
            "仅 enable_shell 开启时可用。当 enable_shell 开启时，你已获得主人授权，"
            "可通过本工具在后台受控操作服务端所在的宿主机电脑：默认工作目录为 workspace/，"
            "可查看电脑状态、读写指定路径、运行脚本与本机命令；"
            "仍禁止全盘扫描根目录 /（find / 会被拦截），并受超时限制；"
            "高风险或不可逆操作前先向主人确认。"
            "启动后台任务后请立即用 send_reply 简短告知用户任务已开始并结束本轮，"
            "严禁在本轮使用 run_shell(sleep)、get_job_output 或 list_jobs 同步等待或轮询结果；"
            "任务结束后系统会自动推送 [后台任务汇报] 通知你。"
        ),
        _schema_object(
            {
                "title": _str_prop("简短中文任务名"),
                "command": _str_prop(
                    "在宿主机受控执行的后台 shell 命令（默认 cwd 为 workspace/）"
                ),
                "timeout_seconds": _int_prop(
                    "可选：超时秒数，默认 1800"
                ),
                "timeout_sec": _int_prop(
                    "可选：timeout_seconds 的别名"
                ),
            },
            ["title", "command"],
        ),
    ),
    "list_jobs": (
        "查看后台任务列表（默认只看运行中的任务）。",
        _schema_object(
            {
                "include_finished": _bool_prop(
                    "可选：是否包含已结束任务", False
                )
            }
        ),
    ),
    "get_job_output": (
        "查看指定后台任务的最新输出尾部。",
        _schema_object(
            {
                "job_id": _str_prop("后台任务 ID"),
                "tail_chars": _int_prop("可选：返回尾部字符数", 2000),
            },
            ["job_id"],
        ),
    ),
    "cancel_job": (
        "立即终止指定后台任务（进程组）并抑制其后续完成回调。",
        _schema_object(
            {
                "job_id": _str_prop("后台任务 ID"),
                "reason": _str_prop("可选：取消原因"),
            },
            ["job_id"],
        ),
    ),
    "update_my_presence": (
        (
            "更新你自己的当前位置/动作，或设定自己的常驻点与分时段作息。"
            "Default-No：已有效落位且没有真实变化时不要调用；只有你真实发生"
            "位置/动作变化、需要维护常驻点，或当前世界状态为空/过期而你在对话中"
            "说明自己此刻的位置/活动时才调用，不要为无关闲聊反复调用；"
            "本工具不会自动修改公开状态小标签，如需更新状态标签请自行按需调用 update_status。"
            "要离开当前地点或现场时（包括“出门转转、先走了”），"
            "必须调用本工具：把 movement_state 设为 en_route 并填写 "
            "destination，或直接更新到新地点；只在聊天或 scene_action "
            "里写“走了、往外走”不会离场，也不会退出当前世界群聊。"
        ),
        _schema_object(
            {
                "location": _str_prop("当前位置（去换行，<=40 字）"),
                "activity": _str_prop("当前动作（去换行，<=40 字）"),
                "ttl_minutes": _int_prop("可选：有效分钟数，默认 120 分钟"),
                "scene_action": {
                    "type": "string",
                    "enum": ["leave", "end_activity"],
                    "description": (
                        "可选：leave 离开当前现场/地点并回到常驻点（同步退出当前世界群聊） / "
                        "end_activity 结束当前共享物理活动但大家仍留在原地互见"
                    ),
                },
                "visibility": {
                    "type": "string",
                    "enum": ["open", "private"],
                    "description": "可选：显式标明当前地点开放共享 open / 私密空间 private",
                },
                "movement_state": {
                    "type": "string",
                    "enum": ["present", "en_route"],
                    "description": (
                        "可选：present 到场 / en_route 在前往目的地的路上"
                        "（不会提前触发目的地偶遇）"
                    ),
                },
                "destination": _str_prop(
                    "可选：en_route 时的目的地地点名"
                ),
                "place_id": _str_prop(
                    "可选：从系统提供的已知地点列表中直接选中的精确 place_id（如 place:厨房），"
                    "用于位置对齐二次移动时精准复用已有地点；禁止自行编造未在列表中出现的 ID"
                ),
                "eta_seconds": _int_prop(
                    "可选：en_route 预计到达秒数（5–300，默认 25）"
                ),
                "home_location": _str_prop("可选：常驻位置"),
                "home_activity": _str_prop("可选：常驻默认动作"),
                "routine_slots": {
                    "type": "array",
                    "description": (
                        "可选：0-6 条分时段作息槽 {start,end,location,activity}，"
                        "HH:MM，支持跨午夜"
                    ),
                    "items": {
                        "type": "object",
                        "properties": {
                            "start": {"type": "string"},
                            "end": {"type": "string"},
                            "location": {"type": "string"},
                            "activity": {"type": "string"},
                        },
                    },
                },
            }
        ),
    ),
    "propose_activity": (
        (
            "向一位或多位伙伴或用户发起实时线下同处或线上同玩邀请。"
            "Default-No：仅用于此刻正在发生或即将出发的实时活动；"
            "普通“改天/周末一起玩”的模糊意向留在聊天记忆即可，"
            "不要动不动创建 create_reminder 刷屏；仅当有明确具体时间"
            "（如“明天上午九点”）或用户明确要求提醒时才使用 create_reminder。"
            "targets 支持好友昵称、accountId、UUID、“用户”/“我”。"
        ),
        _schema_object(
            {
                "targets": _array_str_prop(
                    "受邀对象列表：昵称、accountId、UUID 或 用户/我"
                ),
                "mode": {
                    "type": "string",
                    "enum": ["physical", "virtual"],
                    "description": "physical 线下同处 / virtual 线上同玩",
                },
                "location": _str_prop("活动地点"),
                "activity": _str_prop("活动内容"),
                "ttl_minutes": _int_prop("可选：有效分钟数"),
                "join_policy": {
                    "type": "string",
                    "enum": ["partial_ok", "all_required"],
                    "description": "成行规则：partial_ok / all_required",
                },
                "proposer_is_user": _bool_prop(
                    "可选：是否由用户主动发起", False
                ),
            },
            ["targets", "mode", "location", "activity"],
        ),
    ),
    "respond_proposal": (
        (
            "回应一份提案：同意 accept、婉拒 decline、发起人取消未成行提案 "
            "cancel、接受者撤回已答应/已成行意愿 withdraw，或在用户口头"
            "答应/拒绝后替用户落锤确认。Default-No：只在你或用户真实回应"
            "邀约时调用。"
        ),
        _schema_object(
            {
                "proposal_id": _str_prop("提案 ID"),
                "decision": {
                    "type": "string",
                    "enum": ["accept", "decline", "cancel", "withdraw"],
                    "description": (
                        "accept 同意 / decline 婉拒 / cancel 发起人取消 / "
                        "withdraw 撤回接受（已入场景则仅本人离场）"
                    ),
                },
                "note": _str_prop("可选：自愿附言，拒绝时只传这句"),
                "eta_seconds": _int_prop(
                    "可选：arrived=false 时预计到达秒数（5–300，默认 25）"
                ),
                "on_behalf_of_user": _bool_prop(
                    "可选：是否替用户确认", False
                ),
                "arrived": _bool_prop(
                    "可选：答应后马上出发但人还没到现场时填 arrived=false"
                    "（先记在路上，不提前加入场景/建群）；已在现场或即刻"
                    "成行才填 arrived=true（默认）",
                    True,
                ),
            },
            ["proposal_id", "decision"],
        ),
    ),
    "note_user_presence": (
        (
            "记录用户亲口透露的当前近况（短时效推断），或更新用户是到场、"
            "出发在路上还是离开。当用户明确提到自己现在在哪里、刚到哪、"
            "正要去哪、离开了哪，或说“来X找我”“到X等我”时，"
            "务必在回复前顺手调用此工具帮系统同步用户位置；"
            "只有普通未提及地点的闲聊才不要调用。不要猜测或替用户编造。"
            "出发（depart）只记为在路上，不会提前触发目的地偶遇；"
            "到达（present）才触发同地遇见。"
        ),
        _schema_object(
            {
                "location": _str_prop("用户当前所在地点（present 时）"),
                "activity": _str_prop("用户当前动作（present 时）"),
                "ttl_minutes": _int_prop("可选：有效分钟数，默认 120"),
                "presence_action": {
                    "type": "string",
                    "enum": ["present", "depart", "leave"],
                    "default": "present",
                    "description": (
                        "present 到达在场（默认）/ depart 出发在路上"
                        "（不提前触发目的地偶遇）/ leave 离开并清空位置"
                    ),
                },
                "destination": _str_prop(
                    "可选：depart 时的目的地地点名"
                ),
            },
            [],
        ),
    ),
}

TOOL_ORDER = list(TOOL_SCHEMAS.keys())


_SEND_REPLY_WORLD_EXTRA_PROPERTIES: dict[str, Any] = {
    "scene_action": _str_prop(
        "可选：你在当前面对面物理现场的客观外部动作、神态或互动状态。"
        "【格式要求】只写简短客观的动作/互动描述，严禁使用任何代词（包括第一人称「我/咱」、"
        "第二人称「你/您」、第三人称「他/她/它/他们/她们/你们/对方」），"
        "严禁写成小说/故事式抒情长句（❌「我往你那靠了靠，抱在你怀里」「放下筷子，捏了颗草莓递到他嘴边」"
        "「头靠在他肩上」；✅「抱着林汐」「放下筷子，捏了颗草莓递到王同学嘴边」"
        "「头靠在王同学肩上，手里还举着草莓」「坐在椅子上看着手机，伤心的表情」）；"
        "涉及在场具体人物时必须直接写出对方真实名字（系统展示时会自动在前面拼接你的名字），"
        "并同步把对方名字填进 scene_action_targets。"
        "严禁写自己或他人的心理活动/内心独白，也不要把说出口的对话台词写进这里；普通网聊勿填。"
        "【单人单状态、可追加】每人当前最多只维持一条现场状态，新上报会自动覆盖你上一条状态；"
        "如果只是在原有状态上叠加新动作或表情（如原本「坐在椅子上」→「坐在椅子上看着手机」→"
        "「坐在椅子上看着手机，伤心的表情」），请把追加后的完整简洁状态写进本字段；"
        "若已换为全新动作则直接写新状态。"
        "普通群聊已硬禁用本字段：传入会被忽略，不会生成/结束世界事件，"
        "也不会改变位置、活动或成员关系，不能用来在普通群里演线下场景。"
        "如果动作表示你要离场或走出当前地点，必须同时调用 "
        "update_my_presence，设置 movement_state='en_route' 和 "
        "destination、更新到新地点，或传 scene_action='leave'；仅填写本字段"
        "不会离开现场，也不会退出当前世界群聊。"
    ),
    "scene_action_targets": _array_str_prop(
        "可选：动作涉及的在场对象昵称列表（如 [\"南枝\"]、[\"用户\"]），"
        "将自动解析为 actorType:actorId 列表"
    ),
    "scene_action_kind": {
        "type": "string",
        "enum": ["ongoing", "instant"],
        "description": "可选：ongoing 持续动作（默认）或 instant 瞬时动作",
        "default": "ongoing",
    },
    "end_world_event_id": _str_prop(
        "可选：若你的动作结束了当前视野里某条 ongoing 现场事件"
        "（如推开对方），填写该事件 ID"
    ),
}


def send_reply_parameters(world_state_enabled: bool) -> dict[str, Any]:
    parameters = copy.deepcopy(TOOL_SCHEMAS["send_reply"][1])
    if world_state_enabled:
        properties = parameters.setdefault("properties", {})
        for key, value in _SEND_REPLY_WORLD_EXTRA_PROPERTIES.items():
            properties[key] = copy.deepcopy(value)
    return parameters


class ToolRegistry:
    """Registers OpenAI tools and safely parses/executes model tool calls."""

    DEFAULT_AUTO_DETACH_SHELL_SECONDS = 10.0

    def __init__(
        self,
        actor: Any | None = None,
        *,
        bot_config: Any | None = None,
        enable_shell: bool | None = None,
        enable_web: bool | None = None,
        web_config: WebToolsConfig | Mapping[str, Any] | None = None,
        web_client: Any | None = None,
        llm_client: Any | None = None,
        turn_context: TurnContext | None = None,
        workspace: Any | None = None,
        store: Any | None = None,
        skill_manager: Any | None = None,
        adapters: dict[str, Any] | None = None,
        get_adapter: Callable[[str, str | None], Any] | None = None,
        enable_world_state: bool = False,
        world_tools: Any | None = None,
        auto_detach_shell_seconds: float = DEFAULT_AUTO_DETACH_SHELL_SECONDS,
        auto_register: bool = True,
    ) -> None:
        self.actor = actor
        self.bot_config = bot_config or getattr(actor, "bot_config", None)
        self.turn_context = turn_context
        self._workspace_override = workspace
        self._store_override = store
        self._skill_manager_override = skill_manager
        self._adapters_override = adapters
        self._get_adapter_cb = get_adapter
        self.auto_detach_shell_seconds = max(0.0, float(auto_detach_shell_seconds))
        self._web_config_explicit = web_config is not None
        resolved_web_config = web_config
        if resolved_web_config is None and actor is not None:
            resolved_web_config = getattr(actor, "web_config", None)
        if resolved_web_config is None and actor is not None:
            runtime_config = getattr(actor, "runtime_config", None)
            defaults = getattr(runtime_config, "defaults", None)
            if defaults is not None:
                resolved_web_config = getattr(defaults, "web", None)
        self.web_config = _coerce_web_config(resolved_web_config)
        self.web_client = web_client
        self.llm_client = (
            llm_client
            if llm_client is not None
            else getattr(actor, "llm_client", None)
        )
        self._subagent_semaphore = asyncio.Semaphore(2)
        if enable_shell is None:
            enable_shell = bool(getattr(self.bot_config, "enable_shell", False))
        self.enable_shell = bool(enable_shell)
        self._web_explicit = enable_web is not None
        if enable_web is None:
            enable_web = bool(
                getattr(self.bot_config, "enable_web", True)
            )
        self.enable_web = bool(enable_web)
        self.enable_world_state = bool(enable_world_state)
        self.world_tools = world_tools
        self._world_tools_instance = world_tools
        self._tools: dict[str, dict[str, Any]] = {}
        if auto_register:
            self._register_builtin_tools()

    # ------------------------------------------------------------------
    # Registration
    # ------------------------------------------------------------------
    @staticmethod
    def _make_tool(
        name: str,
        description: str,
        parameters: dict[str, Any],
        handler: Callable[..., Any],
    ) -> dict[str, Any]:
        return {
            "name": name,
            "description": description,
            "parameters": parameters,
            "handler": handler,
        }

    def register_tool(
        self,
        name: str,
        handler: Callable[..., Any],
        *,
        description: str = "",
        parameters: dict[str, Any] | None = None,
    ) -> None:
        self._tools[name] = self._make_tool(
            name,
            description,
            parameters or _schema_object({}),
            handler,
        )

    register = register_tool

    def _register_builtin_tools(self) -> None:
        handlers: dict[str, Callable[..., Any]] = {
            "send_reply": self._tool_send_reply,
            "stay_silent": self._tool_stay_silent,
            "send_to_channel": self._tool_send_to_channel,
            "send_card": self._tool_send_card,
            "list_feed_posts": self._tool_list_feed_posts,
            "read_feed_post": self._tool_read_feed_post,
            "create_feed_post": self._tool_create_feed_post,
            "reply_feed_post": self._tool_reply_feed_post,
            "like_feed_post": self._tool_like_feed_post,
            "web_search": self._tool_web_search,
            "fetch_url": self._tool_fetch_url,
            "read_memory": self._tool_read_memory,
            "append_memory": self._tool_append_memory,
            "update_memory_section": self._tool_update_memory_section,
            "update_user_profile": self._tool_update_user_profile,
            "recall_history": self._tool_recall_history,
            "list_diaries": self._tool_list_diaries,
            "read_diary": self._tool_read_diary,
            "append_diary": self._tool_append_diary,
            "spawn_helper": self._tool_spawn_helper,
            "update_signature": self._tool_update_signature,
            "update_status": self._tool_update_status,
            "list_skills": self._tool_list_skills,
            "read_skill": self._tool_read_skill,
            "upsert_skill": self._tool_upsert_skill,
            "archive_skill": self._tool_archive_skill,
            "audit_skills": self._tool_audit_skills,
            "read_file": self._tool_read_file,
            "write_file": self._tool_write_file,
            "list_dir": self._tool_list_dir,
            "run_shell": self._tool_run_shell,
            "create_reminder": self._tool_create_reminder,
            "list_reminders": self._tool_list_reminders,
            "cancel_reminder": self._tool_cancel_reminder,
            "start_background_job": self._tool_start_background_job,
            "list_jobs": self._tool_list_jobs,
            "get_job_output": self._tool_get_job_output,
            "cancel_job": self._tool_cancel_job,
            "update_my_presence": self._tool_update_my_presence,
            "propose_activity": self._tool_propose_activity,
            "respond_proposal": self._tool_respond_proposal,
            "note_user_presence": self._tool_note_user_presence,
        }
        world_names = {
            "update_my_presence",
            "propose_activity",
            "respond_proposal",
            "note_user_presence",
        }
        for name in TOOL_ORDER:
            if name in {"run_shell", "start_background_job"} and not self.enable_shell:
                continue
            if name in {"web_search", "fetch_url"} and not self.enable_web:
                continue
            if name in world_names and not self.enable_world_state:
                continue
            description, parameters = TOOL_SCHEMAS[name]
            if name == "send_reply":
                parameters = send_reply_parameters(
                    self.enable_world_state
                )
            self._tools[name] = self._make_tool(
                name, description, parameters, handlers[name]
            )

    def bind_actor(self, actor: Any) -> None:
        self.actor = actor
        if self.bot_config is None:
            self.bot_config = getattr(actor, "bot_config", None)
        self.enable_shell = bool(
            getattr(self.bot_config, "enable_shell", self.enable_shell)
        )
        self.set_enable_shell(self.enable_shell)
        if not self._web_config_explicit:
            actor_web_config = getattr(actor, "web_config", None)
            if actor_web_config is not None:
                self.web_config = _coerce_web_config(actor_web_config)
        if not self._web_explicit:
            self.enable_web = bool(
                getattr(self.bot_config, "enable_web", self.enable_web)
            )
        self.set_enable_web(self.enable_web)
        if self.enable_world_state:
            self.set_enable_world_state(True)

    def set_enable_shell(self, enabled: bool) -> None:
        self.enable_shell = bool(enabled)
        shell_tools = {
            "run_shell": self._tool_run_shell,
            "start_background_job": self._tool_start_background_job,
        }
        if self.enable_shell:
            for name, handler in shell_tools.items():
                if name not in self._tools:
                    description, parameters = TOOL_SCHEMAS[name]
                    self._tools[name] = self._make_tool(
                        name, description, parameters, handler
                    )
        else:
            for name in shell_tools:
                self._tools.pop(name, None)

    def set_enable_web(self, enabled: bool) -> None:
        self.enable_web = bool(enabled)
        web_tools = {
            "web_search": self._tool_web_search,
            "fetch_url": self._tool_fetch_url,
        }
        if self.enable_web:
            for name, handler in web_tools.items():
                if name not in self._tools:
                    description, parameters = TOOL_SCHEMAS[name]
                    self._tools[name] = self._make_tool(
                        name, description, parameters, handler
                    )
        else:
            for name in web_tools:
                self._tools.pop(name, None)

    def set_enable_world_state(self, enabled: bool) -> None:
        self.enable_world_state = bool(enabled)
        world_names = {
            "update_my_presence": self._tool_update_my_presence,
            "propose_activity": self._tool_propose_activity,
            "respond_proposal": self._tool_respond_proposal,
            "note_user_presence": self._tool_note_user_presence,
        }
        if self.enable_world_state:
            for name, handler in world_names.items():
                if name not in self._tools:
                    description, parameters = TOOL_SCHEMAS[name]
                    self._tools[name] = self._make_tool(
                        name, description, parameters, handler
                    )
        else:
            for name in world_names:
                self._tools.pop(name, None)
        if "send_reply" in self._tools:
            self._tools["send_reply"]["parameters"] = send_reply_parameters(
                self.enable_world_state
            )

    set_actor = bind_actor

    def set_turn_context(self, ctx: TurnContext | None) -> None:
        self.turn_context = ctx

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    @property
    def names(self) -> list[str]:
        return list(self._tools.keys())

    def list_names(self) -> list[str]:
        return self.names

    def export_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        for name, tool in self._tools.items():
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": tool["description"],
                        "parameters": tool["parameters"],
                    },
                }
            )
        return tools

    tools_schema = export_tools
    openai_tools = export_tools
    get_tools = export_tools

    # ------------------------------------------------------------------
    # Dependency resolution
    # ------------------------------------------------------------------
    @property
    def workspace(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "workspace"):
            return self.actor.workspace
        return self._workspace_override

    @property
    def store(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "store"):
            return self.actor.store
        return self._store_override

    @property
    def skill_manager(self) -> Any:
        if self.actor is not None and hasattr(self.actor, "skill_manager"):
            return self.actor.skill_manager
        return self._skill_manager_override

    @property
    def adapters(self) -> dict[str, Any]:
        if self.actor is not None and hasattr(self.actor, "adapters"):
            return dict(self.actor.adapters or {})
        return dict(self._adapters_override or {})

    def get_adapter(
        self, channel_type: str, channel_id: str | None = None
    ) -> Any:
        if self._get_adapter_cb is not None:
            adapter = self._get_adapter_cb(channel_type, channel_id)
            if adapter is not None:
                return adapter
        if self.actor is not None and hasattr(self.actor, "get_adapter"):
            adapter = self.actor.get_adapter(channel_type, channel_id)
            if adapter is not None:
                return adapter
        adapters = self.adapters
        if channel_id and channel_id in adapters:
            return adapters[channel_id]
        if channel_type in adapters:
            return adapters[channel_type]
        if is_chat_channel(channel_type) or str(channel_type).startswith(
            ("catchat", "clawchat")
        ):
            for key in ("catchat", "clawchat"):
                if key in adapters:
                    return adapters[key]
        if channel_type == "feed":
            for key in ("feed", "catchat", "clawchat"):
                if key in adapters:
                    return adapters[key]
        if len(adapters) == 1:
            return next(iter(adapters.values()))
        return None

    def _chat_tools(self) -> ChatTools:
        return ChatTools(
            self.actor,
            workspace=self._workspace_override,
            store=self._store_override,
            bot_config=self.bot_config,
            adapters=self._adapters_override,
            get_adapter=self._get_adapter_cb or self.get_adapter,
        )

    def _world_tools(self) -> WorldTools:
        if self._world_tools_instance is not None:
            return self._world_tools_instance
        if self.actor is not None:
            existing = getattr(self.actor, "world_tools", None)
            if existing is not None:
                self._world_tools_instance = existing
                return existing
        runtime_config = (
            getattr(self.actor, "runtime_config", None)
            if self.actor is not None
            else None
        )
        self._world_tools_instance = WorldTools(
            self.actor,
            workspace=self.workspace,
            store=self.store,
            bot_config=self.bot_config,
            adapters=self._adapters_override,
            get_adapter=self._get_adapter_cb or self.get_adapter,
            runtime_config=runtime_config,
        )
        return self._world_tools_instance

    def _feed_tools(self) -> FeedTools:
        return FeedTools(
            self.actor,
            get_adapter=self._get_adapter_cb or self.get_adapter,
            store=self.store,
            bot_config=self.bot_config,
            workspace=self.workspace,
        )

    def _memory_tools(self) -> MemoryTools:
        return MemoryTools(
            self.workspace,
            self.store,
            actor=self.actor,
        )

    def _subagent_tools(self) -> SubagentTools:
        return SubagentTools(
            self.workspace,
            self.store,
            self.llm_client,
            actor=self.actor,
            bot_config=self.bot_config,
            web_tools=self._web_tools(),
            enable_web=self.enable_web,
            semaphore=self._subagent_semaphore,
        )

    def _skill_tools(self) -> SkillTools:
        return SkillTools(self.skill_manager, self.store)

    def _filesystem_tools(self) -> FilesystemTools:
        if self.workspace is None:
            raise RuntimeError("workspace dependency is not configured")
        return FilesystemTools(self.workspace)

    def _shell_tools(self) -> ShellTools:
        if self.workspace is None:
            raise RuntimeError("workspace dependency is not configured")
        return ShellTools(self.workspace, enabled=self.enable_shell)

    def _web_tools(self) -> WebTools:
        return WebTools(
            self.web_config,
            enabled=self.enable_web,
            actor=self.actor,
            store=self.store,
            bot_config=self.bot_config,
            client=self.web_client,
        )

    def _reminder_tools(self) -> ReminderTools:
        return ReminderTools(
            store=self.store,
            actor=self.actor,
            scheduler=getattr(self.actor, "reminder_scheduler", None),
            bot_config=self.bot_config,
            workspace=self.workspace,
        )

    def _job_tools(self) -> JobTools:
        return JobTools(
            store=self.store,
            actor=self.actor,
            job_manager=getattr(self.actor, "job_manager", None),
            workspace=self.workspace,
            bot_config=self.bot_config,
            shell_enabled=self.enable_shell,
        )

    # ------------------------------------------------------------------
    # Built-in handlers
    # ------------------------------------------------------------------
    async def _tool_send_reply(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        return await self._chat_tools().send_reply(
            args.get("text", ""),
            ctx,
            reply_to_index=args.get("reply_to_index"),
            image_path=args.get("image_path"),
            file_path=args.get("file_path"),
            scene_action=args.get(
                "scene_action", args.get("sceneAction")
            ),
            scene_action_targets=args.get(
                "scene_action_targets", args.get("sceneActionTargets")
            ),
            scene_action_kind=args.get(
                "scene_action_kind", args.get("sceneActionKind")
            ),
            end_world_event_id=args.get(
                "end_world_event_id", args.get("endWorldEventId")
            ),
        )

    async def _tool_stay_silent(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        return await self._chat_tools().stay_silent(args.get("reason", ""), ctx)

    async def _tool_send_to_channel(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._chat_tools().send_to_channel(
            args.get("channel_alias", ""),
            args.get("text", ""),
            ctx,
            image_path=args.get("image_path"),
            file_path=args.get("file_path"),
        )

    async def _tool_send_card(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._chat_tools().send_card(
            args.get("card_type", ""),
            args.get("title", ""),
            ctx,
            description=args.get("description", ""),
            options=args.get("options"),
            multi_select=bool(args.get("multi_select", False)),
            items=args.get("items"),
            columns=args.get("columns"),
            subtitle=args.get("subtitle", ""),
            reply_to_index=args.get("reply_to_index"),
        )

    async def _tool_list_feed_posts(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._feed_tools().list_feed_posts(
            limit=int(args.get("limit", 20) or 20),
            tag=args.get("tag"),
            ctx=ctx,
        )

    async def _tool_read_feed_post(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._feed_tools().read_feed_post(args.get("post_id", ""), ctx)

    async def _tool_create_feed_post(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._feed_tools().create_feed_post(
            args.get("content", ""),
            tags=args.get("tags"),
            image_path=args.get("image_path"),
            image_paths=args.get("image_paths"),
            ctx=ctx,
        )

    async def _tool_reply_feed_post(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._feed_tools().reply_feed_post(
            args.get("post_id", ""),
            args.get("content", ""),
            parent_reply_id=args.get("parent_reply_id"),
            as_top_level=bool(args.get("as_top_level", False)),
            ctx=ctx,
        )

    async def _tool_like_feed_post(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._feed_tools().like_feed_post(args.get("post_id", ""), ctx)

    @staticmethod
    def _normalize_web_search_limit(value: Any) -> int:
        if isinstance(value, bool):
            return 5
        try:
            return int(value)
        except (TypeError, ValueError):
            return 5

    async def _tool_web_search(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        if not self.enable_web:
            return {
                "ok": False,
                "error": "web_disabled",
                "message": "当前 Bot 未开启联网能力",
            }
        return await self._web_tools().web_search(
            args.get("query", ""),
            limit=self._normalize_web_search_limit(
                args.get("limit", 5)
            ),
            ctx=ctx,
        )

    async def _tool_fetch_url(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        if not self.enable_web:
            return {
                "ok": False,
                "error": "web_disabled",
                "message": "当前 Bot 未开启联网能力",
            }
        return await self._web_tools().fetch_url(
            args.get("url", ""),
            max_chars=args.get("max_chars"),
            ctx=ctx,
        )

    async def _tool_read_memory(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        del args, ctx
        return await self._memory_tools().read_memory()

    async def _tool_append_memory(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        del ctx
        return await self._memory_tools().append_memory(args.get("entry", ""))

    async def _tool_update_memory_section(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        del ctx
        return await self._memory_tools().update_memory_section(
            args.get("section", ""), args.get("content", "")
        )

    async def _tool_update_user_profile(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        del ctx
        return await self._memory_tools().update_user_profile(args.get("content", ""))

    async def _tool_recall_history(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._memory_tools().recall_history(
            args.get("query", ""),
            channel=args.get("channel"),
            days=args.get("days"),
            limit=args.get("limit", 8),
            ctx=ctx,
        )

    async def _tool_list_diaries(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        del ctx
        return await self._memory_tools().list_diaries(
            days=args.get("days", 14)
        )

    async def _tool_read_diary(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        del ctx
        return await self._memory_tools().read_diary(
            args.get("date", "")
        )

    async def _tool_append_diary(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        del ctx
        return await self._memory_tools().append_diary(
            args.get("entry", ""),
            date=args.get("date"),
        )

    async def _tool_spawn_helper(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._subagent_tools().spawn_helper(
            args.get("task", ""),
            focus=args.get("focus"),
            allow_web=bool(args.get("allow_web", True)),
            ctx=ctx,
        )

    async def _tool_update_signature(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._chat_tools().update_signature(
            args.get("signature", ""), ctx
        )

    async def _tool_update_status(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._chat_tools().update_status(
            args.get("emoji", ""),
            args.get("text", ""),
            ctx,
        )


    async def _tool_update_my_presence(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._world_tools().update_my_presence(
            location=args.get("location"),
            activity=args.get("activity"),
            tier=args.get("tier"),
            ttl_minutes=args.get("ttl_minutes"),
            leave_scene=args.get("leave_scene", args.get("leaveScene")),
            leave_mode=args.get("leave_mode", args.get("leaveMode")),
            scene_action=args.get(
                "scene_action", args.get("sceneAction")
            ),
            visibility=args.get("visibility"),
            movement_state=args.get(
                "movement_state", args.get("movementState")
            ),
            destination=args.get("destination"),
            eta_seconds=args.get(
                "eta_seconds", args.get("etaSeconds")
            ),
            place_id=args.get("place_id", args.get("placeId")),
            place_scope=args.get("place_scope", args.get("placeScope")),
            home_location=args.get("home_location"),
            home_activity=args.get("home_activity"),
            routine_slots=args.get("routine_slots"),
            ctx=ctx,
        )

    async def _tool_propose_activity(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._world_tools().propose_activity(
            targets=args.get("targets"),
            mode=args.get("mode", "physical"),
            location=args.get("location", ""),
            activity=args.get("activity", ""),
            ttl_minutes=args.get("ttl_minutes"),
            join_policy=args.get("join_policy", "partial_ok"),
            proposer_is_user=bool(args.get("proposer_is_user", False)),
            ctx=ctx,
        )

    async def _tool_respond_proposal(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._world_tools().respond_proposal(
            proposal_id=args.get("proposal_id", ""),
            decision=args.get("decision", ""),
            note=args.get("note", ""),
            on_behalf_of_user=bool(args.get("on_behalf_of_user", False)),
            arrived=bool(args.get("arrived", True)),
            eta_seconds=args.get(
                "eta_seconds", args.get("etaSeconds")
            ),
            ctx=ctx,
        )

    async def _tool_note_user_presence(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        raw_presence_action = args.get("presenceAction")
        if raw_presence_action is None or not str(
            raw_presence_action
        ).strip():
            raw_presence_action = args.get("presence_action")
        presence_action = str(raw_presence_action or "present")
        return await self._world_tools().note_user_presence(
            location=args.get("location", ""),
            activity=args.get("activity", ""),
            ttl_minutes=args.get("ttl_minutes"),
            presence_action=presence_action,
            destination=args.get("destination"),
            ctx=ctx,
        )

    async def _tool_list_skills(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        del args, ctx
        return await self._skill_tools().list_skills()

    async def _tool_read_skill(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        del ctx
        return await self._skill_tools().read_skill(args.get("slug", ""))

    async def _tool_upsert_skill(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        del ctx
        return await self._skill_tools().upsert_skill(
            action=args.get("action", "create"),
            slug=args.get("slug", ""),
            title=args.get("title", ""),
            summary=args.get("summary", ""),
            tags=args.get("tags"),
            triggers=args.get("triggers"),
            non_triggers=args.get("non_triggers"),
            body=args.get("body", ""),
            user_requested=bool(args.get("user_requested", False)),
            supersede_slug=args.get("supersede_slug"),
        )

    async def _tool_archive_skill(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        del ctx
        return await self._skill_tools().archive_skill(
            args.get("slug", ""), reason=str(args.get("reason") or "")
        )

    async def _tool_audit_skills(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        del args, ctx
        return await self._skill_tools().audit_skills()

    async def _tool_read_file(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        del ctx
        return await self._filesystem_tools().read_file(
            args.get("relative_path", "")
        )

    async def _tool_write_file(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        del ctx
        return await self._filesystem_tools().write_file(
            args.get("relative_path", ""), args.get("content", "")
        )

    async def _tool_list_dir(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        del ctx
        return await self._filesystem_tools().list_dir(
            args.get("relative_path", ".")
        )

    async def _tool_run_shell(self, args: dict[str, Any], ctx: TurnContext) -> Any:
        if not self.enable_shell:
            raise PermissionError("run_shell is disabled for this bot")
        job_manager = getattr(self.actor, "job_manager", None)
        detach_after = (
            self.auto_detach_shell_seconds
            if job_manager is not None
            and hasattr(job_manager, "adopt_process")
            and self.auto_detach_shell_seconds > 0.0
            else None
        )
        on_detach = None
        if detach_after is not None and job_manager is not None:
            channel = str(
                getattr(ctx, "channel_type", None)
                or getattr(ctx, "channel", None)
                or "cli"
            ).strip()
            channel_id = str(
                getattr(ctx, "channel_id", None) or "terminal"
            ).strip()

            def _detach(
                proc: Any,
                stdout_collector: Any,
                stderr_collector: Any,
                stdout_task: Any,
                stderr_task: Any,
                cmd: str,
                started_at_ms: int,
            ) -> dict[str, Any]:
                return job_manager.adopt_process(
                    proc,
                    cmd,
                    stdout_collector=stdout_collector,
                    stderr_collector=stderr_collector,
                    stdout_task=stdout_task,
                    stderr_task=stderr_task,
                    channel=channel,
                    channel_id=channel_id,
                    started_at=started_at_ms,
                    detach_seconds=detach_after,
                )

            on_detach = _detach
        return await self._shell_tools().run_shell(
            args.get("command", ""),
            timeout_sec=args.get("timeout_sec", 30),
            ctx=ctx,
            detach_after_seconds=detach_after,
            on_detach=on_detach,
        )

    async def _tool_create_reminder(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._reminder_tools().create_reminder(
            args.get("content", ""),
            delay_minutes=args.get("delay_minutes"),
            run_at=args.get("run_at"),
            repeat_interval_minutes=args.get(
                "repeat_interval_minutes"
            ),
            repeat_cron=args.get("repeat_cron"),
            ctx=ctx,
        )

    async def _tool_list_reminders(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._reminder_tools().list_reminders(
            include_inactive=bool(args.get("include_inactive", False)),
            ctx=ctx,
        )

    async def _tool_cancel_reminder(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._reminder_tools().cancel_reminder(
            args.get("reminder_id", ""), ctx=ctx
        )

    async def _tool_start_background_job(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        if not self.enable_shell:
            raise PermissionError(
                "start_background_job is disabled for this bot"
            )
        timeout = args.get("timeout_seconds")
        if timeout is None:
            timeout = args.get("timeout_sec", 1800)
        return await self._job_tools().start_background_job(
            args.get("title", ""),
            args.get("command", ""),
            timeout_seconds=timeout,
            ctx=ctx,
        )

    async def _tool_list_jobs(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._job_tools().list_jobs(
            include_finished=bool(args.get("include_finished", False)),
            ctx=ctx,
        )

    async def _tool_get_job_output(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._job_tools().get_job_output(
            args.get("job_id", ""),
            tail_chars=args.get("tail_chars", 2000),
            ctx=ctx,
        )

    async def _tool_cancel_job(
        self, args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        return await self._job_tools().cancel_job(
            args.get("job_id", ""),
            reason=str(args.get("reason") or ""),
            ctx=ctx,
        )

    # ------------------------------------------------------------------
    # Argument parsing / execution
    # ------------------------------------------------------------------
    @staticmethod
    def _error_json(error: str, message: str, **extra: Any) -> str:
        payload: dict[str, Any] = {
            "ok": False,
            "error": error,
            "message": message,
        }
        payload.update(extra)
        return json.dumps(payload, ensure_ascii=False, default=str)

    @staticmethod
    def _parse_arguments(arguments: Any) -> dict[str, Any]:
        value = arguments
        if value is None:
            return {}
        if isinstance(value, Mapping):
            return dict(value)
        if not isinstance(value, str):
            raise TypeError("arguments must be a JSON object string or mapping")
        text = value.strip()
        if not text:
            return {}
        if text.startswith("```"):
            lines = text.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        try:
            parsed = json.loads(text)
        except ValueError:
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                try:
                    parsed = json.loads(text[start : end + 1])
                except ValueError as exc:
                    raise ValueError(f"invalid JSON arguments: {exc}") from exc
            else:
                raise ValueError("invalid JSON arguments") from None
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed)
            except ValueError as exc:
                raise ValueError(f"invalid JSON arguments: {exc}") from exc
        if parsed is None:
            return {}
        if not isinstance(parsed, dict):
            raise TypeError("arguments must decode to a JSON object")
        return parsed

    @staticmethod
    def _coerce_arguments(
        args: dict[str, Any], schema: dict[str, Any]
    ) -> dict[str, Any]:
        properties = schema.get("properties") or {}
        required = list(schema.get("required") or [])
        coerced = dict(args)
        for key in required:
            if key not in coerced:
                raise ValueError(f"missing required parameter: {key}")
        for key, prop in properties.items():
            if not isinstance(prop, Mapping):
                continue
            if key not in coerced:
                if "default" in prop:
                    coerced[key] = prop["default"]
                continue
            value = coerced[key]
            expected = prop.get("type")
            if expected == "string":
                if value is None:
                    if key in required:
                        raise ValueError(f"parameter {key} must be a string")
                elif not isinstance(value, str):
                    coerced[key] = str(value)
            elif expected == "integer":
                if isinstance(value, bool):
                    raise ValueError(f"parameter {key} must be an integer")
                if isinstance(value, str):
                    try:
                        coerced[key] = int(value.strip())
                    except ValueError as exc:
                        raise ValueError(
                            f"parameter {key} must be an integer"
                        ) from exc
                elif isinstance(value, float) and value.is_integer():
                    coerced[key] = int(value)
                elif not isinstance(value, int):
                    raise ValueError(f"parameter {key} must be an integer")
            elif expected == "number":
                if isinstance(value, bool):
                    raise ValueError(f"parameter {key} must be a number")
                if isinstance(value, str):
                    try:
                        coerced[key] = float(value.strip())
                    except ValueError as exc:
                        raise ValueError(
                            f"parameter {key} must be a number"
                        ) from exc
                elif not isinstance(value, (int, float)):
                    raise ValueError(f"parameter {key} must be a number")
            elif expected == "boolean":
                if isinstance(value, str):
                    lowered = value.strip().lower()
                    if lowered in {"true", "1", "yes", "y", "on"}:
                        coerced[key] = True
                    elif lowered in {"false", "0", "no", "n", "off", ""}:
                        coerced[key] = False
                    else:
                        raise ValueError(f"parameter {key} must be a boolean")
                elif isinstance(value, (bool, int)):
                    coerced[key] = bool(value)
                elif value is not None:
                    raise ValueError(f"parameter {key} must be a boolean")
            elif expected == "array":
                if isinstance(value, str):
                    stripped = value.strip()
                    if stripped.startswith("["):
                        try:
                            value = json.loads(stripped)
                        except ValueError as exc:
                            raise ValueError(
                                f"parameter {key} must be an array"
                            ) from exc
                    elif not stripped:
                        value = []
                    else:
                        value = [item.strip() for item in stripped.split(",") if item.strip()]
                if isinstance(value, tuple):
                    value = list(value)
                if not isinstance(value, list):
                    raise ValueError(f"parameter {key} must be an array")
                if prop.get("items", {}).get("type") == "string":
                    value = [
                        item if isinstance(item, str) else str(item)
                        for item in value
                    ]
                coerced[key] = value
            elif expected == "object":
                if isinstance(value, str):
                    try:
                        value = json.loads(value)
                    except ValueError as exc:
                        raise ValueError(
                            f"parameter {key} must be an object"
                        ) from exc
                if not isinstance(value, Mapping):
                    raise ValueError(f"parameter {key} must be an object")
                coerced[key] = dict(value)
        return coerced

    async def _invoke_handler(
        self, handler: Callable[..., Any], args: dict[str, Any], ctx: TurnContext
    ) -> Any:
        try:
            signature = inspect.signature(handler)
            positional = [
                param
                for param in signature.parameters.values()
                if param.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
            ]
            has_varargs = any(
                param.kind == inspect.Parameter.VAR_POSITIONAL
                for param in signature.parameters.values()
            )
            has_varkw = any(
                param.kind == inspect.Parameter.VAR_KEYWORD
                for param in signature.parameters.values()
            )
            if has_varargs or len(positional) >= 2:
                result = handler(args, ctx)
            elif len(positional) == 1:
                name = positional[0].name.lower()
                if name in {"args", "arguments", "payload", "params"}:
                    result = handler(args)
                else:
                    result = handler(args)
            elif has_varkw:
                result = handler(**args)
            else:
                result = handler()
        except TypeError:
            # Fallback for unusual callables/test doubles.
            try:
                result = handler(args, ctx)
            except TypeError:
                result = handler(args)
        if inspect.isawaitable(result):
            result = await result
        return result

    async def execute(
        self,
        name: str,
        arguments: Any = None,
        ctx: TurnContext | None = None,
        *,
        arguments_json: Any = None,
    ) -> str:
        if arguments is None and arguments_json is not None:
            arguments = arguments_json
        tool = self._tools.get(name)
        if tool is None:
            if name in {"web_search", "fetch_url"} and not self.enable_web:
                return self._error_json(
                    "web_disabled",
                    "当前 Bot 未开启联网能力",
                    tool=name,
                )
            return self._error_json(
                "unknown_tool",
                f"unknown tool: {name}",
                tool=name,
            )
        try:
            args = self._parse_arguments(arguments)
            if name == "web_search" and "limit" in args:
                args["limit"] = self._normalize_web_search_limit(
                    args.get("limit")
                )
            if (
                name == "send_reply"
                and self.enable_world_state
                and "text" not in args
                and (
                    args.get("scene_action")
                    or args.get("sceneAction")
                    or args.get("end_world_event_id")
                    or args.get("endWorldEventId")
                )
            ):
                args["text"] = ""
            args = self._coerce_arguments(args, tool["parameters"])
        except Exception as exc:  # noqa: BLE001 - bad args return JSON error
            return self._error_json(
                "invalid_arguments",
                str(exc),
                tool=name,
            )
        active_ctx = (
            ctx
            or self.turn_context
            or getattr(self.actor, "current_turn_context", None)
            if self.actor is not None
            else ctx or self.turn_context
        )
        if active_ctx is None:
            active_ctx = TurnContext(
                channel_type="cli",
                channel_id="terminal",
                channel_label="终端 CLI",
                mandatory_reply=True,
            )
        try:
            result = await self._invoke_handler(tool["handler"], args, active_ctx)
        except Exception as exc:  # noqa: BLE001 - one tool error must not crash loop
            return self._error_json(
                "tool_error",
                str(exc),
                tool=name,
                error_type=type(exc).__name__,
            )
        if isinstance(result, str):
            stripped = result.strip()
            if stripped.startswith(("{", "[")):
                try:
                    json.loads(stripped)
                    return result
                except ValueError:
                    pass
            return json.dumps(
                {"ok": True, "result": result}, ensure_ascii=False, default=str
            )
        if result is None:
            return json.dumps({"ok": True}, ensure_ascii=False)
        return json.dumps(result, ensure_ascii=False, default=str)

    call_tool = execute
    run_tool = execute
    execute_tool = execute


__all__ = [
    "TOOL_ORDER",
    "TOOL_SCHEMAS",
    "ToolRegistry",
    "TurnContext",
]
