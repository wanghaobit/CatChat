"""Outbound thinking-trace stripping and leak-sentinel guard.

This is the last defence before any bot text leaves the runtime.  It removes
reasoning tags (including unclosed tails) and suppresses pure meta/refusal
messages such as ``NO_REPLY`` or ``【本轮我不该发言】``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_TAG_NAMES = ("think", "thought", "reasoning")
_CLOSED_THINK_PATTERNS = [
    re.compile(
        rf"<{tag}\b[^>]*>.*?</{tag}\s*>", re.IGNORECASE | re.DOTALL
    )
    for tag in _TAG_NAMES
]
_SELF_CLOSING_THINK_PATTERNS = [
    re.compile(rf"<{tag}\b[^>]*/\s*>", re.IGNORECASE)
    for tag in _TAG_NAMES
]
_UNCLOSED_THINK_PATTERNS = [
    re.compile(rf"<{tag}\b[^>]*>.*$", re.IGNORECASE | re.DOTALL)
    for tag in _TAG_NAMES
]
_CLOSED_MONOLOGUE_RE = re.compile(
    r"【\s*内心独白\s*】.*?【\s*/\s*内心独白\s*】", re.DOTALL
)
_UNCLOSED_MONOLOGUE_RE = re.compile(r"【\s*内心独白\s*】.*$", re.DOTALL)
_REASONING_PREFIX_RE = re.compile(
    r"^[ \t]*(?:reasoning_content|reasoning)\s*[:：][ \t]*[^\n]*(?:\n|$)",
    re.IGNORECASE,
)

_EXACT_SENTINELS = {
    "NO_REPLY",
    "NO REPLY",
    "NOREPLY",
    "SILENT",
    "SKIP",
    "PASS",
    "STAY_SILENT",
    "不发言",
    "保持沉默",
    "跳过",
}

_SENTINEL_PATTERNS = [
    re.compile(
        r"^(?:NO_REPLY|NO\s+REPLY|SILENT|SKIP|PASS|STAY_SILENT)\b[\s.。!！]*$",
        re.IGNORECASE,
    ),
    re.compile(r"^\[?\s*不发言\s*\]?$"),
    re.compile(r"^\[?\s*保持沉默\s*\]?$"),
    re.compile(r"^\[?\s*跳过\s*\]?$"),
    re.compile(
        r"^【[^】]*(?:不该发言|无需发言|不发言|保持沉默|本轮跳过|无需回复|"
        r"不用回复|不想发言|不适合发言)[^】]*】$"
    ),
    re.compile(
        r"^\[[^\]]*(?:不该发言|无需发言|不发言|保持沉默|本轮跳过|无需回复|"
        r"不用回复|不想发言|不适合发言)[^\]]*\]$"
    ),
    re.compile(
        r"^(?:本轮|这次)?\s*我?\s*(?:不该|无需|不用|不必|不打算|决定不|选择不|"
        r"不想)\s*(?:发言|回复|插话).{0,40}$"
    ),
    re.compile(r"^(?:本轮|这次)?\s*我?\s*(?:决定)?\s*保持沉默[。.!！]*$"),
    re.compile(
        r"^作为\s*(?:一个|一名)?\s*AI.{0,60}?(?:不适合|不应该|不该|不能|不便|"
        r"不建议).{0,20}?(?:发言|插话|回复).{0,40}$",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"^(?:as\s+an?\s+ai|as\s+a\s+language\s+model).{0,80}?"
        r"(?:should\s*not|shouldn't|can't|cannot|not\s+appropriate|won't)"
        r".{0,60}$",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"^\s*(?:stay_silent|send_reply)\s*\(.*\)\s*$",
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(r"^\s*(?:tool_call|function_call)\s*[:：].*$", re.IGNORECASE | re.DOTALL),
    re.compile(
        r"^(?:我)?(?:心里)?\s*(?:想了想|想了半天|琢磨了一下|考虑了一下|"
        r"犹豫了一下).{0,80}?(?:还是|最后|干脆)?\s*(?:不说了|不回了|"
        r"不发言|不插话|算了|下次再说|先不说了|先潜水|继续潜水|保持沉默)"
        r"[。.!！…~\s]*$",
        re.DOTALL,
    ),
    re.compile(
        r"^(?:我)?(?:还是|先)?\s*(?:不插话|不发言|不回了|不说了|"
        r"继续潜水|先潜水|默默潜水|安静潜水)(?:了|吧|算了)?"
        r"[。.!！…~\s]*$"
    ),
    re.compile(
        r"^(?:我)?(?:还是|先)?\s*(?:继续|先)?潜水(?:去了|吧|了)?"
        r"[。.!！…~\s]*$"
    ),
]


@dataclass
class ScrubResult:
    clean_text: str | None = None
    suppressed_reason: str | None = None
    stripped_think: bool = False


def _normalize_for_sentinel(text: str) -> str:
    normalized = text.strip()
    wrapper_chars = "*`\"'“”‘’_~"
    normalized = normalized.strip(wrapper_chars).strip()
    # Strip common markdown punctuation around the sentinel.
    normalized = re.sub(r"^[>\-•\s]+", "", normalized)
    normalized = re.sub(r"[.。!！?？:：;；\s]+$", "", normalized)
    normalized = normalized.strip(wrapper_chars).strip()
    return normalized


def _matches_sentinel(text: str) -> bool:
    normalized = _normalize_for_sentinel(text)
    if not normalized:
        return False
    if normalized.upper() in _EXACT_SENTINELS:
        return True
    # Also compare a version with surrounding square/Chinese brackets removed.
    bare = normalized
    if (
        (bare.startswith("[") and bare.endswith("]"))
        or (bare.startswith("【") and bare.endswith("】"))
        or (bare.startswith("(") and bare.endswith(")"))
        or (bare.startswith("（") and bare.endswith("）"))
    ):
        inner = bare[1:-1].strip()
        if inner.upper() in _EXACT_SENTINELS:
            return True
    return any(pattern.match(normalized) for pattern in _SENTINEL_PATTERNS)


def _strip_think_blocks(raw: str) -> tuple[str, bool]:
    text = raw
    stripped = False
    # Leading reasoning_content:/reasoning: field lines occasionally leak when
    # a provider puts reasoning into the content field by mistake.
    field_match = _REASONING_PREFIX_RE.match(text.lstrip())
    if field_match:
        leading_ws_len = len(text) - len(text.lstrip())
        text = text[:leading_ws_len] + text.lstrip()[field_match.end() :]
        stripped = True
    for pattern in _CLOSED_THINK_PATTERNS:
        new_text, count = pattern.subn("", text)
        if count:
            stripped = True
            text = new_text
    for pattern in _SELF_CLOSING_THINK_PATTERNS:
        new_text, count = pattern.subn("", text)
        if count:
            stripped = True
            text = new_text
    for pattern in _UNCLOSED_THINK_PATTERNS:
        new_text, count = pattern.subn("", text)
        if count:
            stripped = True
            text = new_text
    new_text, count = _CLOSED_MONOLOGUE_RE.subn("", text)
    if count:
        stripped = True
        text = new_text
    new_text, count = _UNCLOSED_MONOLOGUE_RE.subn("", text)
    if count:
        stripped = True
        text = new_text
    # Stray closing tags left behind by partially malformed output.
    for tag in _TAG_NAMES:
        text, count = re.subn(rf"</{tag}\s*>", "", text, flags=re.IGNORECASE)
        if count:
            stripped = True
    text, count = re.subn(r"【\s*/\s*内心独白\s*】", "", text)
    if count:
        stripped = True
    return text, stripped


def scrub_outbound_text(raw: str | None) -> ScrubResult:
    """Strip private reasoning and suppress leaked meta-refusal sentinels."""

    if raw is None:
        return ScrubResult(None, "empty_text", False)
    if not isinstance(raw, str):
        raw = str(raw)
    text, stripped = _strip_think_blocks(raw)
    cleaned = text.strip()
    if not cleaned:
        return ScrubResult(None, "empty_text", stripped)
    if _matches_sentinel(cleaned):
        return ScrubResult(None, "leak_sentinel_matched", stripped)
    return ScrubResult(cleaned, None, stripped)


__all__ = ["ScrubResult", "scrub_outbound_text"]
