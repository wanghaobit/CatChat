from __future__ import annotations

from agent_runtime.tools.chat_tools import _match_conversation

BOT_ID = "bot-self"
USER = {
    "type": "user",
    "profile": {"id": "user-owner", "type": "user", "displayName": "阿明"},
}
BOT = {
    "type": "bot",
    "profile": {"id": BOT_ID, "type": "bot", "displayName": "小刚"},
}
OTHER = {
    "type": "bot",
    "profile": {"id": "bot-other", "type": "bot", "displayName": "小丽"},
}
GROUP_1 = {
    "id": "group-1",
    "type": "group",
    "title": "阿明和朋友们",
    "members": [USER, BOT, OTHER],
}
GROUP_2 = {
    "id": "group-2",
    "type": "group",
    "title": "测试群",
    "members": [USER, BOT, OTHER],
}
DIRECT = {
    "id": "direct-1",
    "type": "direct",
    "title": None,
    "members": [USER, BOT],
}


def _conversations():
    # Groups are listed first, as the API often returns recently active
    # groups ahead of the (older) DM conversation.
    return [GROUP_1, GROUP_2, DIRECT]


def test_owner_display_name_resolves_to_direct_not_group():
    matched = _match_conversation(_conversations(), "阿明", BOT_ID)
    assert matched is not None
    assert matched["id"] == DIRECT["id"]


def test_explicit_private_alias_resolves_to_direct_not_group():
    matched = _match_conversation(_conversations(), "私聊「阿明」", BOT_ID)
    assert matched is not None
    assert matched["id"] == DIRECT["id"]


def test_group_title_alias_still_resolves_group():
    matched = _match_conversation(_conversations(), "测试群", BOT_ID)
    assert matched is not None
    assert matched["id"] == GROUP_2["id"]


def test_group_member_name_without_direct_chat_does_not_route_to_group():
    # 小丽 is visible in both groups but has no direct chat with this bot.
    # Addressing her must fail rather than exposing the message in a group.
    assert _match_conversation(_conversations(), "小丽", BOT_ID) is None


def test_explicit_group_alias_does_not_fall_back_to_direct():
    # A group label must never resolve to a DM just because the title
    # contains the other participant's name.
    assert (
        _match_conversation(
            [DIRECT], "群聊「阿明和朋友们」", BOT_ID
        )
        is None
    )


def test_long_group_title_does_not_partially_match_direct_peer_name():
    assert (
        _match_conversation([DIRECT], "阿明和朋友们", BOT_ID)
        is None
    )
