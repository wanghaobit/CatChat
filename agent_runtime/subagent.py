"""Stateless, read-only isolated subagent runner (``spawn_helper``)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from typing import Any

from .config import WebToolsConfig
from .tools.filesystem import FilesystemTools
from .tools.memory_tools import MemoryTools
from .tools.web_tools import WebTools, _coerce_web_config

SUBAGENT_MAX_ITERATIONS = 8
SUBAGENT_TIMEOUT_SECONDS = 60.0
SUBAGENT_MAX_RESULT_CHARS = 3_000
SUBAGENT_MAX_CONCURRENCY = 2

ALLOWED_TOOLS = frozenset(
    {
        "web_search",
        "fetch_url",
        "read_file",
        "list_files",
        "recall_history",
        "list_diaries",
        "read_diary",
    }
)
_WEB_TOOLS = frozenset({"web_search", "fetch_url"})


def _schema(
    properties: dict[str, Any],
    required: list[str] | None = None,
) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


SUBAGENT_TOOL_SCHEMAS: dict[str, tuple[str, dict[str, Any]]] = {
    "web_search": (
        "只读联网搜索公开信息（受 Bot enable_web 开关控制）。",
        _schema(
            {
                "query": {
                    "type": "string",
                    "description": "搜索关键词",
                },
                "limit": {
                    "type": "integer",
                    "description": "返回条数，1-8，默认 5",
                    "default": 5,
                },
            },
            ["query"],
        ),
    ),
    "fetch_url": (
        "只读打开公开网页并提取正文（受 Bot enable_web 开关与 SSRF 防护约束）。",
        _schema(
            {
                "url": {
                    "type": "string",
                    "description": "公开 http/https URL",
                },
                "max_chars": {
                    "type": "integer",
                    "description": "可选最多返回字符数",
                },
            },
            ["url"],
        ),
    ),
    "read_file": (
        "只读读取 Bot workspace/ 内的文件（严格禁止越界与 skills/）。",
        _schema(
            {
                "relative_path": {
                    "type": "string",
                    "description": "workspace 内相对文件路径",
                }
            },
            ["relative_path"],
        ),
    ),
    "list_files": (
        "只读列举 Bot workspace/ 内目录（严格禁止越界与 skills/）。",
        _schema(
            {
                "relative_path": {
                    "type": "string",
                    "description": "workspace 内相对目录，默认 .",
                    "default": ".",
                }
            }
        ),
    ),
    "recall_history": (
        "只读检索历史对话原文（跨全部 Epoch，自动排除已撤回消息）。",
        _schema(
            {
                "query": {
                    "type": "string",
                    "description": "要回忆的关键词或短语",
                },
                "channel": {
                    "type": "string",
                    "description": "可选渠道别名或 channel_id",
                },
                "days": {
                    "type": "integer",
                    "description": "可选最近 N 天",
                },
                "limit": {
                    "type": "integer",
                    "description": "返回条数 1-15，默认 8",
                    "default": 8,
                },
            },
            ["query"],
        ),
    ),
    "list_diaries": (
        "只读列出最近 N 天已有的日记及摘要（最多 90 天）。",
        _schema(
            {
                "days": {
                    "type": "integer",
                    "description": "最近天数，默认 14，上限 90",
                    "default": 14,
                }
            }
        ),
    ),
    "read_diary": (
        "只读读取指定日期 YYYY-MM-DD 的日记正文。",
        _schema(
            {
                "date": {
                    "type": "string",
                    "description": "YYYY-MM-DD",
                }
            },
            ["date"],
        ),
    ),
}


class SubagentRunner:
    """Run one short-lived read-only research loop with hard resource caps."""

    def __init__(
        self,
        workspace: Any = None,
        store: Any = None,
        llm_client: Any = None,
        *,
        actor: Any = None,
        llm: Any = None,
        bot_config: Any = None,
        web_tools: WebTools | None = None,
        web_config: Any = None,
        enable_web: bool | None = None,
        memory_tools: MemoryTools | None = None,
        max_iterations: int = SUBAGENT_MAX_ITERATIONS,
        timeout_seconds: float = SUBAGENT_TIMEOUT_SECONDS,
        max_result_chars: int = SUBAGENT_MAX_RESULT_CHARS,
        concurrency: int = SUBAGENT_MAX_CONCURRENCY,
        semaphore: asyncio.Semaphore | None = None,
    ) -> None:
        if (
            actor is None
            and store is None
            and llm_client is None
            and llm is None
            and workspace is not None
            and hasattr(workspace, "workspace")
            and hasattr(workspace, "store")
        ):
            actor = workspace
            workspace = None
        self.actor = actor
        self.workspace = (
            workspace
            if workspace is not None
            else getattr(actor, "workspace", None)
        )
        self.store = (
            store
            if store is not None
            else getattr(actor, "store", None)
        )
        self.llm_client = (
            llm_client
            if llm_client is not None
            else (llm or getattr(actor, "llm_client", None))
        )
        self.bot_config = (
            bot_config
            if bot_config is not None
            else getattr(actor, "bot_config", None)
        )
        try:
            max_iterations_value = int(max_iterations)
        except (TypeError, ValueError):
            max_iterations_value = SUBAGENT_MAX_ITERATIONS
        self.max_iterations = max(
            1, min(SUBAGENT_MAX_ITERATIONS, max_iterations_value)
        )
        try:
            timeout_value = float(timeout_seconds)
        except (TypeError, ValueError):
            timeout_value = SUBAGENT_TIMEOUT_SECONDS
        self.timeout_seconds = min(
            SUBAGENT_TIMEOUT_SECONDS, max(0.01, timeout_value)
        )
        try:
            result_chars = int(max_result_chars)
        except (TypeError, ValueError):
            result_chars = SUBAGENT_MAX_RESULT_CHARS
        self.max_result_chars = max(
            1, min(SUBAGENT_MAX_RESULT_CHARS, result_chars)
        )
        try:
            concurrency_value = max(
                1, min(SUBAGENT_MAX_CONCURRENCY, int(concurrency))
            )
        except (TypeError, ValueError):
            concurrency_value = SUBAGENT_MAX_CONCURRENCY
        self.semaphore = semaphore or asyncio.Semaphore(
            concurrency_value
        )
        if enable_web is None:
            enable_web = getattr(
                self.bot_config,
                "enable_web",
                getattr(actor, "enable_web", True),
            )
        self.enable_web = bool(enable_web)
        resolved_web_config = web_config
        if resolved_web_config is None and web_tools is not None:
            resolved_web_config = getattr(web_tools, "config", None)
        if resolved_web_config is None and actor is not None:
            resolved_web_config = getattr(actor, "web_config", None)
        if resolved_web_config is None and self.bot_config is not None:
            resolved_web_config = getattr(self.bot_config, "web", None)
        if resolved_web_config is None:
            resolved_web_config = WebToolsConfig()
        self.web_config = (
            resolved_web_config
            if isinstance(resolved_web_config, WebToolsConfig)
            else _coerce_web_config(resolved_web_config)
        )
        self.web_tools = web_tools
        if self.web_tools is None:
            self.web_tools = WebTools(
                self.web_config,
                enabled=self.enable_web,
                actor=actor,
                store=self.store,
                bot_config=self.bot_config,
            )
        self.filesystem = (
            FilesystemTools(self.workspace)
            if self.workspace is not None
            else None
        )
        timezone_name = str(
            getattr(self.bot_config, "timezone", "") or ""
        ).strip()
        self.memory_tools = memory_tools
        if self.memory_tools is None:
            self.memory_tools = MemoryTools(
                self.workspace,
                self.store,
                actor=actor,
                timezone=timezone_name or None,
            )

    def available_tools(self, *, allow_web: bool = True) -> list[dict[str, Any]]:
        names: list[str] = []
        if allow_web and self.enable_web:
            names.extend(["web_search", "fetch_url"])
        names.extend(
            [
                "read_file",
                "list_files",
                "recall_history",
                "list_diaries",
                "read_diary",
            ]
        )
        tools: list[dict[str, Any]] = []
        for name in names:
            if name not in SUBAGENT_TOOL_SCHEMAS:
                continue
            description, parameters = SUBAGENT_TOOL_SCHEMAS[name]
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": description,
                        "parameters": parameters,
                    },
                }
            )
        return tools

    @staticmethod
    def _call_fields(call: Any) -> tuple[str, str, str, dict[str, Any]]:
        if isinstance(call, Mapping):
            function = call.get("function")
            if isinstance(function, Mapping):
                name = str(function.get("name") or "")
                raw_args = function.get("arguments", "{}")
            else:
                name = str(call.get("name") or "")
                raw_args = call.get("arguments", "{}")
            call_id = str(call.get("id") or "")
        else:
            call_id = str(getattr(call, "id", "") or "")
            name = str(getattr(call, "name", "") or "")
            raw_args = getattr(call, "arguments_json", "{}")
        if isinstance(raw_args, Mapping):
            args = dict(raw_args)
            arguments_json = json.dumps(args, ensure_ascii=False)
        elif isinstance(raw_args, str):
            arguments_json = raw_args
            try:
                parsed = json.loads(raw_args)
            except (TypeError, ValueError):
                parsed = {}
            args = parsed if isinstance(parsed, dict) else {}
        else:
            args = {}
            arguments_json = "{}"
        return call_id, name, arguments_json, args

    def _collect_source(self, sources: list[str], value: Any) -> None:
        text = str(value or "").strip()
        if not text:
            return
        if text not in sources:
            sources.append(text)
        if len(sources) > 20:
            del sources[20:]

    async def _execute_tool(
        self,
        name: str,
        args: Mapping[str, Any],
        *,
        allow_web: bool,
        sources: list[str],
    ) -> dict[str, Any]:
        if name not in ALLOWED_TOOLS:
            return {
                "ok": False,
                "error": "tool_forbidden",
                "message": f"只读子代理禁止调用工具：{name}",
            }
        if name in _WEB_TOOLS:
            if not allow_web or not self.enable_web:
                return {
                    "ok": False,
                    "error": "web_disabled",
                    "message": "子代理当前未开启联网能力",
                }
            if self.web_tools is None:
                return {
                    "ok": False,
                    "error": "web_unavailable",
                    "message": "联网工具不可用",
                }
        try:
            if name == "web_search":
                query = str(args.get("query") or "")
                try:
                    limit = int(args.get("limit", 5) or 5)
                except (TypeError, ValueError):
                    limit = 5
                result = await self.web_tools.web_search(
                    query, limit=max(1, min(8, limit)), ctx=None
                )
                if isinstance(result, Mapping):
                    for item in result.get("results") or []:
                        if isinstance(item, Mapping):
                            self._collect_source(
                                sources, item.get("url")
                            )
                return (
                    dict(result)
                    if isinstance(result, Mapping)
                    else {"ok": True, "result": result}
                )
            if name == "fetch_url":
                url = str(args.get("url") or "")
                result = await self.web_tools.fetch_url(
                    url, max_chars=args.get("max_chars"), ctx=None
                )
                if isinstance(result, Mapping) and result.get("url"):
                    self._collect_source(sources, result.get("url"))
                elif url:
                    self._collect_source(sources, url)
                return (
                    dict(result)
                    if isinstance(result, Mapping)
                    else {"ok": True, "result": result}
                )
            if name == "read_file":
                if self.filesystem is None:
                    raise RuntimeError("workspace is not configured")
                path = args.get("relative_path", args.get("path", ""))
                return await self.filesystem.read_file(str(path or ""))
            if name == "list_files":
                if self.filesystem is None:
                    raise RuntimeError("workspace is not configured")
                path = args.get("relative_path", args.get("path", "."))
                return await self.filesystem.list_dir(
                    str(path or ".")
                )
            if name == "recall_history":
                if self.memory_tools is None:
                    raise RuntimeError("memory tools are not configured")
                return await self.memory_tools.recall_history(
                    str(args.get("query") or ""),
                    channel=args.get("channel"),
                    days=args.get("days"),
                    limit=args.get("limit", 8),
                    ctx=None,
                )
            if name == "list_diaries":
                if self.memory_tools is None:
                    raise RuntimeError("memory tools are not configured")
                return await self.memory_tools.list_diaries(
                    days=args.get("days", 14)
                )
            if name == "read_diary":
                if self.memory_tools is None:
                    raise RuntimeError("memory tools are not configured")
                return await self.memory_tools.read_diary(
                    str(args.get("date") or "")
                )
        except Exception as exc:  # noqa: BLE001 - tool error returned to LLM
            return {
                "ok": False,
                "error": "tool_error",
                "message": str(exc),
                "error_type": type(exc).__name__,
            }
        return {"ok": False, "error": "tool_forbidden"}

    @staticmethod
    def _parse_final_text(
        text: str,
    ) -> tuple[str, list[str], list[str]]:
        cleaned = str(text or "").strip()
        if not cleaned:
            return "", [], []
        if cleaned.startswith("```"):
            lines = cleaned.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            cleaned = "\n".join(lines).strip()
        if cleaned.startswith("{"):
            try:
                parsed = json.loads(cleaned)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, Mapping):
                summary = parsed.get("summary")
                if summary is None:
                    summary = parsed.get("conclusion")
                if summary is None:
                    summary = cleaned
                key_facts_raw = parsed.get("keyFacts")
                if key_facts_raw is None:
                    key_facts_raw = parsed.get("key_facts")
                key_facts = (
                    [str(item) for item in key_facts_raw if str(item).strip()]
                    if isinstance(key_facts_raw, list)
                    else []
                )
                sources_raw = parsed.get("sources")
                sources = (
                    [str(item) for item in sources_raw if str(item).strip()]
                    if isinstance(sources_raw, list)
                    else []
                )
                return str(summary or "").strip(), key_facts, sources
        return cleaned, [], []

    async def _run_session(
        self,
        task: str,
        focus: str | None,
        allow_web: bool,
        state: dict[str, Any],
    ) -> str:
        system_prompt = (
            "你是一个无状态、只读的幕后研究助手。"
            "只根据提供的任务和只读工具查证事实，不扮演聊天人格，"
            "不编造未查到的信息，不调用任何写入/外发/系统命令工具。"
            "先整理事实，最后用简洁自然的中文给出结论；"
            "可直接输出 JSON：{\"summary\":\"...\",\"keyFacts\":[...],\"sources\":[...]}。"
        )
        user_content = task
        if focus and str(focus).strip():
            user_content = f"任务：{task}\n侧重：{str(focus).strip()}"
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]
        tool_schemas = self.available_tools(allow_web=allow_web)
        final_text = ""
        for iteration in range(self.max_iterations):
            state["iterations"] = iteration + 1
            if self.llm_client is None:
                raise RuntimeError("llm client is not configured")
            response = await self.llm_client.complete(
                list(messages),
                tools=tool_schemas,
                json_mode=False,
            )
            usage = getattr(response, "usage", None)
            if usage is not None:
                state["prompt_tokens"] += int(
                    getattr(usage, "prompt_tokens", 0) or 0
                )
                state["completion_tokens"] += int(
                    getattr(usage, "completion_tokens", 0) or 0
                )
            content = str(getattr(response, "content", None) or "")
            tool_calls = list(
                getattr(response, "tool_calls", None) or []
            )
            if not tool_calls:
                final_text = content
                return final_text
            normalized_calls: list[dict[str, Any]] = []
            parsed_calls: list[
                tuple[str, str, dict[str, Any]]
            ] = []
            for call_index, call in enumerate(tool_calls):
                call_id, name, arguments_json, args = self._call_fields(
                    call
                )
                if not call_id:
                    call_id = f"subagent_call_{iteration}_{call_index}"
                normalized_calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": arguments_json,
                        },
                    }
                )
                parsed_calls.append((call_id, name, args))
            messages.append(
                {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": normalized_calls,
                }
            )
            for call_id, name, args in parsed_calls:
                state["tool_calls_count"] += 1
                result = await self._execute_tool(
                    name,
                    args,
                    allow_web=allow_web,
                    sources=state["sources"],
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": name,
                        "content": json.dumps(
                            result, ensure_ascii=False, default=str
                        ),
                    }
                )
            if iteration + 1 >= self.max_iterations:
                state["error"] = "max_iterations_reached"
                state["truncated"] = True
                final_text = ""
                break
        return final_text

    def _record_audit(
        self, task: str, focus: str | None, state: dict[str, Any]
    ) -> None:
        store = self.store
        if store is None:
            return
        started = state.get("started_at")
        duration_ms = (
            int((time.monotonic() - float(started)) * 1000)
            if started is not None
            else 0
        )
        detail = {
            "task_preview": str(task)[:200],
            "focus": str(focus or "")[:120],
            "iterations": int(state.get("iterations", 0)),
            "tool_calls_count": int(state.get("tool_calls_count", 0)),
            "prompt_tokens": int(state.get("prompt_tokens", 0)),
            "completion_tokens": int(
                state.get("completion_tokens", 0)
            ),
            "duration_ms": duration_ms,
            "ok": bool(state.get("ok", False)),
            "truncated": bool(state.get("truncated", False)),
        }
        if state.get("error"):
            detail["error"] = str(state["error"])
        try:
            store.record_audit(
                "subagent_call",
                prompt_tokens=int(state.get("prompt_tokens", 0)),
                completion_tokens=int(
                    state.get("completion_tokens", 0)
                ),
                detail=detail,
            )
        except Exception:  # noqa: BLE001, S110 - audit must not mask result
            pass

    async def run(
        self,
        task: str,
        focus: str | None = None,
        allow_web: bool = True,
    ) -> dict[str, Any]:
        clean_task = str(task or "").strip()
        state: dict[str, Any] = {
            "started_at": time.monotonic(),
            "iterations": 0,
            "tool_calls_count": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "truncated": False,
            "sources": [],
            "ok": False,
            "error": None,
        }
        if not clean_task:
            state["error"] = "invalid_task"
            self._record_audit(clean_task, focus, state)
            return {
                "ok": False,
                "error": "invalid_task",
                "message": "task 不能为空",
                "summary": "",
                "keyFacts": [],
                "sources": [],
                "iterations": 0,
                "truncated": False,
            }
        final_text = ""
        try:
            async with self.semaphore:
                final_text = await asyncio.wait_for(
                    self._run_session(
                        clean_task,
                        focus,
                        bool(allow_web),
                        state,
                    ),
                    timeout=self.timeout_seconds,
                )
        except TimeoutError:
            state["error"] = "subagent_timeout"
            state["truncated"] = True
        except asyncio.CancelledError:
            state["error"] = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 - structured error result
            state["error"] = "subagent_failed"
            state["error_message"] = str(exc)
        summary, key_facts, parsed_sources = self._parse_final_text(
            final_text
        )
        sources = list(state.get("sources") or [])
        for source in parsed_sources:
            if source and source not in sources:
                sources.append(source)
        truncated = bool(state.get("truncated", False))
        if len(summary) > self.max_result_chars:
            summary = summary[: self.max_result_chars - 1] + "…"
            truncated = True
        error = state.get("error")
        ok = error is None
        state["ok"] = ok
        state["truncated"] = truncated
        self._record_audit(clean_task, focus, state)
        result: dict[str, Any] = {
            "ok": ok,
            "summary": summary,
            "keyFacts": key_facts,
            "sources": sources[:20],
            "iterations": int(state.get("iterations", 0)),
            "truncated": truncated,
        }
        if error:
            result["error"] = str(error)
        if state.get("error_message"):
            result["message"] = str(state["error_message"])
        return result

    execute = run


__all__ = [
    "ALLOWED_TOOLS",
    "SUBAGENT_MAX_CONCURRENCY",
    "SUBAGENT_MAX_ITERATIONS",
    "SUBAGENT_MAX_RESULT_CHARS",
    "SUBAGENT_TIMEOUT_SECONDS",
    "SUBAGENT_TOOL_SCHEMAS",
    "SubagentRunner",
]
