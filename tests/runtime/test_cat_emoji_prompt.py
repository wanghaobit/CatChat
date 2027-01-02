from __future__ import annotations

from agent_runtime.prompt_builder import (
    CATGIRL_EMOJI_CODES,
    CATGIRL_EMOJI_RULE,
    CORE_RULES,
    build_zone_a,
)
from agent_runtime.think_scrubber import scrub_outbound_text
from agent_runtime.tool_registry import TOOL_SCHEMAS, send_reply_parameters

EXPECTED_CATGIRL_CODES = (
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


def test_catgirl_emoji_codes_are_exactly_twenty_and_unique() -> None:
    assert isinstance(CATGIRL_EMOJI_CODES, tuple)
    assert len(CATGIRL_EMOJI_CODES) == 20
    assert len(set(CATGIRL_EMOJI_CODES)) == 20
    assert CATGIRL_EMOJI_CODES == EXPECTED_CATGIRL_CODES
    for code in CATGIRL_EMOJI_CODES:
        assert code in CATGIRL_EMOJI_RULE
        assert code in CORE_RULES
        assert code in build_zone_a(None)


def test_prompt_contains_no_client_only_cat_pack_codes() -> None:
    prompt = build_zone_a(None)
    for forbidden_prefix in ("[白猫", "[橘猫", "[线猫"):
        assert forbidden_prefix not in CORE_RULES
        assert forbidden_prefix not in prompt


def test_send_reply_schema_includes_catgirl_codes_and_matches_parameters() -> None:
    schema = TOOL_SCHEMAS["send_reply"][1]
    text_description = schema["properties"]["text"]["description"]
    assert isinstance(text_description, str)
    for code in CATGIRL_EMOJI_CODES:
        assert code in text_description
    assert "克制" in text_description
    assert "勿编造列表外" in text_description
    assert send_reply_parameters(False) == schema
    assert send_reply_parameters(False) == TOOL_SCHEMAS["send_reply"][1]


def test_other_compose_tool_descriptions_include_short_emoji_hint() -> None:
    assert "[猫娘开心]" in TOOL_SCHEMAS["send_to_channel"][1]["properties"]["text"]["description"]
    assert "[猫娘开心]" in TOOL_SCHEMAS["create_feed_post"][1]["properties"]["content"]["description"]
    assert "[猫娘开心]" in TOOL_SCHEMAS["reply_feed_post"][1]["properties"]["content"]["description"]


def test_scrub_outbound_text_keeps_all_catgirl_codes() -> None:
    sample = " ".join(CATGIRL_EMOJI_CODES)
    result = scrub_outbound_text(sample)
    assert result.suppressed_reason is None
    assert result.clean_text == sample
    for code in CATGIRL_EMOJI_CODES:
        assert code in (result.clean_text or "")
