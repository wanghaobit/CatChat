# ruff: noqa: TRY004
"""Lightweight interactive card validation, summaries and state aggregation."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

CARD_TYPES = frozenset({"poll", "checklist", "comparison"})
_SUMMARY_PREFIX = {
    "poll": "[投票]",
    "checklist": "[清单]",
    "comparison": "[对比]",
}


def _card_value(data: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def _require_text(
    value: Any,
    field: str,
    *,
    max_len: int | None = None,
    required: bool = False,
) -> str:
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = value.strip()
    else:
        raise ValueError(f"{field}必须为字符串")
    if required and not text:
        raise ValueError(f"{field}不能为空")
    if max_len is not None and len(text) > max_len:
        raise ValueError(f"{field}不能超过{max_len}个字符")
    return text


def _optional_string(value: Any, field: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{field}必须为字符串")
    return value.strip()


def _normalize_entries(
    raw_items: Any,
    *,
    field: str,
    min_count: int,
    max_count: int,
    id_prefix: str,
    text_keys: tuple[str, ...],
    include_checked: bool = False,
) -> list[dict[str, Any]]:
    if not isinstance(raw_items, (list, tuple)):
        raise ValueError(f"{field}必须为数组")
    if not min_count <= len(raw_items) <= max_count:
        raise ValueError(
            f"{field}数量必须在 {min_count}–{max_count} 项之间"
        )
    parsed: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    for index, item in enumerate(raw_items):
        raw_id: Any = None
        checked: bool | None = None
        if isinstance(item, str):
            text_value: Any = item
        elif isinstance(item, Mapping):
            raw_id = item.get("id")
            if raw_id is not None:
                if not isinstance(raw_id, (str, int)):
                    raise ValueError(f"{field}[{index}].id 必须为字符串")
                raw_id = str(raw_id).strip()
            text_value = next(
                (
                    item.get(key)
                    for key in text_keys
                    if item.get(key) is not None
                ),
                None,
            )
            if include_checked and "checked" in item:
                raw_checked = item.get("checked")
                if not isinstance(raw_checked, bool):
                    raise ValueError(
                        f"{field}[{index}].checked 必须为布尔值"
                    )
                checked = raw_checked
        else:
            raise ValueError(f"{field}[{index}] 格式无效")
        if not isinstance(text_value, str):
            raise ValueError(f"{field}[{index}] 文本必须为字符串")
        text = text_value.strip()
        if not text:
            raise ValueError(f"{field}[{index}] 文本不能为空")
        item_id = str(raw_id).strip() if raw_id is not None else ""
        if item_id:
            if item_id in used_ids:
                raise ValueError(f"{field} 的 id 不能重复：{item_id}")
            used_ids.add(item_id)
        entry: dict[str, Any] = {"id": item_id, "text": text}
        if include_checked:
            entry["checked"] = bool(checked) if checked is not None else False
        parsed.append(entry)
    for index, entry in enumerate(parsed):
        if entry["id"]:
            continue
        suffix = index + 1
        candidate = f"{id_prefix}_{suffix}"
        while candidate in used_ids:
            suffix += 1
            candidate = f"{id_prefix}_{suffix}"
        entry["id"] = candidate
        used_ids.add(candidate)
    return parsed


def _normalize_columns(raw_columns: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_columns, (list, tuple)):
        raise ValueError("columns 必须为数组")
    if not 2 <= len(raw_columns) <= 4:
        raise ValueError("columns 数量必须在 2–4 项之间")
    result: list[dict[str, Any]] = []
    for index, column in enumerate(raw_columns):
        if not isinstance(column, Mapping):
            raise ValueError(f"columns[{index}] 格式无效")
        name = _require_text(
            column.get("name"),
            f"columns[{index}].name",
            max_len=80,
            required=True,
        )
        badge = _optional_string(
            column.get("badge"), f"columns[{index}].badge"
        )
        raw_highlights = column.get("highlights")
        if raw_highlights is None:
            raw_highlights = []
        if not isinstance(raw_highlights, (list, tuple)):
            raise ValueError(f"columns[{index}].highlights 必须为数组")
        if len(raw_highlights) > 12:
            raise ValueError(f"columns[{index}].highlights 最多 12 项")
        highlights: list[str] = []
        for h_index, highlight in enumerate(raw_highlights):
            if not isinstance(highlight, str):
                raise ValueError(
                    f"columns[{index}].highlights[{h_index}] 必须为字符串"
                )
            text = highlight.strip()
            if text:
                highlights.append(text)
        result.append(
            {
                "name": name,
                "badge": badge,
                "highlights": highlights,
                "pros": _optional_string(
                    column.get("pros"), f"columns[{index}].pros"
                ),
                "cons": _optional_string(
                    column.get("cons"), f"columns[{index}].cons"
                ),
                "note": _optional_string(
                    column.get("note"), f"columns[{index}].note"
                ),
            }
        )
    return result


def validate_card(card_data: Any) -> dict[str, Any]:
    """Validate and normalize one of the three whitelisted card templates."""

    if not isinstance(card_data, Mapping):
        raise ValueError("卡片数据必须为对象")
    raw_type = _card_value(card_data, "cardType", "card_type")
    if not isinstance(raw_type, str):
        raise ValueError("卡片类型不能为空")
    card_type = raw_type.strip().lower()
    if card_type not in CARD_TYPES:
        raise ValueError("不支持的卡片类型")

    allowed_common = {"cardType", "card_type", "state"}
    if card_type == "poll":
        allowed = allowed_common | {
            "title",
            "description",
            "multiSelect",
            "multi_select",
            "options",
        }
    elif card_type == "checklist":
        allowed = allowed_common | {
            "title",
            "description",
            "items",
        }
    else:
        allowed = allowed_common | {
            "title",
            "subtitle",
            "description",
            "columns",
        }
    unknown = sorted(str(key) for key in card_data if key not in allowed)
    if unknown:
        raise ValueError(f"卡片包含不支持的字段：{unknown[0]}")

    title = _require_text(
        _card_value(card_data, "title"),
        "title",
        max_len=40,
        required=True,
    )
    if card_type == "comparison":
        subtitle = _require_text(
            _card_value(card_data, "subtitle", "description"),
            "subtitle",
            max_len=100,
        )
        columns = _normalize_columns(card_data.get("columns"))
        return {
            "cardType": "comparison",
            "title": title,
            "subtitle": subtitle,
            "columns": columns,
        }

    description = _require_text(
        _card_value(card_data, "description"),
        "description",
        max_len=100,
    )
    if card_type == "poll":
        raw_multi = _card_value(
            card_data, "multiSelect", "multi_select"
        )
        if raw_multi is None:
            multi_select = False
        elif isinstance(raw_multi, bool):
            multi_select = raw_multi
        else:
            raise ValueError("multiSelect 必须为布尔值")
        raw_options = card_data.get("options")
        if not isinstance(raw_options, (list, tuple)):
            raise ValueError("options 必须为数组")
        if not 2 <= len(raw_options) <= 6:
            raise ValueError("options 数量必须在 2–6 项之间")
        parsed_options: list[dict[str, str]] = []
        used_ids: set[str] = set()
        for index, option in enumerate(raw_options):
            raw_id: Any = None
            if isinstance(option, str):
                label_value: Any = option
            elif isinstance(option, Mapping):
                raw_id = option.get("id")
                if raw_id is not None:
                    if not isinstance(raw_id, (str, int)):
                        raise ValueError(
                            f"options[{index}].id 必须为字符串"
                        )
                    raw_id = str(raw_id).strip()
                label_value = option.get("label")
                if label_value is None:
                    label_value = option.get("text")
            else:
                raise ValueError(f"options[{index}] 格式无效")
            if not isinstance(label_value, str):
                raise ValueError(f"options[{index}].label 必须为字符串")
            label = label_value.strip()
            if not label:
                raise ValueError(f"options[{index}].label 不能为空")
            option_id = str(raw_id).strip() if raw_id is not None else ""
            if option_id:
                if option_id in used_ids:
                    raise ValueError(
                        f"options 的 id 不能重复：{option_id}"
                    )
                used_ids.add(option_id)
            parsed_options.append({"id": option_id, "label": label})
        for index, option in enumerate(parsed_options):
            if option["id"]:
                continue
            suffix = index + 1
            candidate = f"opt_{suffix}"
            while candidate in used_ids:
                suffix += 1
                candidate = f"opt_{suffix}"
            option["id"] = candidate
            used_ids.add(candidate)
        return {
            "cardType": "poll",
            "title": title,
            "description": description,
            "multiSelect": multi_select,
            "options": parsed_options,
        }

    items = _normalize_entries(
        card_data.get("items"),
        field="items",
        min_count=2,
        max_count=12,
        id_prefix="item",
        text_keys=("text", "label"),
        include_checked=True,
    )
    return {
        "cardType": "checklist",
        "title": title,
        "description": description,
        "items": items,
    }


normalize_card = validate_card


def card_summary(card_data: Any) -> str:
    card = validate_card(card_data)
    prefix = _SUMMARY_PREFIX[card["cardType"]]
    return f"{prefix} {card['title']}"


def _action_is_active(row: Mapping[str, Any]) -> bool:
    raw = row.get("value", "1")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return False


def build_card_view(
    card_data: Mapping[str, Any] | str,
    actions: Iterable[Mapping[str, Any]] | None = None,
    viewer_type: str | None = None,
    viewer_id: str | None = None,
) -> dict[str, Any]:
    """Attach realtime aggregated ``state`` to a validated card template."""

    if isinstance(card_data, str):
        try:
            parsed = json.loads(card_data)
        except ValueError as exc:
            raise ValueError("卡片 JSON 无效") from exc
    else:
        parsed = card_data
    if not isinstance(parsed, Mapping):
        raise ValueError("卡片数据必须为对象")
    card = validate_card(parsed)

    active: set[tuple[str, str, str]] = set()
    action_rows = list(actions or [])
    for row in action_rows:
        if not isinstance(row, Mapping) or not _action_is_active(row):
            continue
        action_key = _card_value(row, "action_key", "actionKey")
        actor_type = _card_value(row, "actor_type", "actorType")
        actor_id = _card_value(row, "actor_id", "actorId")
        if action_key is None or actor_type is None or actor_id is None:
            continue
        active.add(
            (
                str(actor_type),
                str(actor_id),
                str(action_key),
            )
        )

    viewer_key = None
    if viewer_type and viewer_id:
        viewer_key = (str(viewer_type), str(viewer_id))

    if card["cardType"] == "poll":
        option_ids = [option["id"] for option in card["options"]]
        voters_by_option: dict[str, set[tuple[str, str]]] = {
            option_id: set() for option_id in option_ids
        }
        all_voters: set[tuple[str, str]] = set()
        my_selections: set[str] = set()
        for actor_type, actor_id, action_key in active:
            if action_key not in voters_by_option:
                continue
            actor = (actor_type, actor_id)
            voters_by_option[action_key].add(actor)
            all_voters.add(actor)
            if viewer_key is not None and actor == viewer_key:
                my_selections.add(action_key)
        card["state"] = {
            "totalVoters": len(all_voters),
            "counts": {
                option_id: len(voters_by_option[option_id])
                for option_id in option_ids
            },
            "mySelections": [
                option_id
                for option_id in option_ids
                if option_id in my_selections
            ],
        }
        return card

    if card["cardType"] == "checklist":
        item_ids = [item["id"] for item in card["items"]]
        shared_values: dict[str, bool] = {}
        legacy_active_keys: set[str] = set()
        for row in action_rows:
            if not isinstance(row, Mapping):
                continue
            action_key = _card_value(row, "action_key", "actionKey")
            actor_type = _card_value(row, "actor_type", "actorType")
            if action_key is None or actor_type is None:
                continue
            key = str(action_key)
            if key not in item_ids:
                continue
            if str(actor_type) == "shared":
                shared_values[key] = _action_is_active(row)
            elif _action_is_active(row):
                legacy_active_keys.add(key)
        items: list[dict[str, Any]] = []
        checked_ids: list[str] = []
        for item in card["items"]:
            item_id = item["id"]
            if item_id in shared_values:
                checked = shared_values[item_id]
            elif item_id in legacy_active_keys:
                checked = True
            else:
                checked = bool(item.get("checked", False))
            item_copy = dict(item)
            item_copy["checked"] = checked
            items.append(item_copy)
            if checked:
                checked_ids.append(item_id)
        card["items"] = items
        card["state"] = {"checkedIds": checked_ids}
        return card

    card["state"] = {}
    return card


__all__ = [
    "CARD_TYPES",
    "build_card_view",
    "card_summary",
    "normalize_card",
    "validate_card",
]
