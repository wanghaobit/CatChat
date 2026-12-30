"""Pure-Python FTS5 tokenization helpers for Chinese/English mixed text."""

from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]+")
_CJK_RE = re.compile(r"^[\u3400-\u4dbf\u4e00-\u9fff]+$")
_MAX_QUERY_TOKENS = 64


def tokenize_for_fts(text: str) -> str:
    """Tokenize mixed Chinese/English text into space-separated FTS terms.

    English/digit runs are lower-cased whole words.  Contiguous Chinese runs
    produce overlapping 2-grams, with single-character fallback for a run of
    length one.  The output is safe for the FTS5 ``unicode61`` tokenizer.
    """

    if text is None:
        return ""
    tokens: list[str] = []
    for match in _TOKEN_RE.finditer(str(text)):
        chunk = match.group(0)
        if _CJK_RE.fullmatch(chunk):
            if len(chunk) == 1:
                tokens.append(chunk)
            else:
                tokens.extend(
                    chunk[index : index + 2]
                    for index in range(len(chunk) - 1)
                )
        else:
            tokens.append(chunk.lower())
    return " ".join(tokens)


def build_fts_query(query: str) -> str:
    """Build a safe FTS5 MATCH expression from arbitrary user query text.

    Every token is quoted so punctuation and FTS5 operators/keywords such as
    ``AND`` / ``OR`` / ``NOT`` / ``NEAR`` can never break query syntax.
    """

    raw_tokens = tokenize_for_fts(query).split()
    if not raw_tokens:
        return ""
    unique: list[str] = []
    seen: set[str] = set()
    for token in raw_tokens:
        if token in seen:
            continue
        seen.add(token)
        unique.append(token)
        if len(unique) >= _MAX_QUERY_TOKENS:
            break
    return " OR ".join(
        '"' + token.replace('"', '""') + '"' for token in unique
    )


__all__ = ["build_fts_query", "tokenize_for_fts"]
