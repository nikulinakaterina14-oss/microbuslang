"""Small Telegram-independent helpers used by the bot and unit tests."""
from __future__ import annotations

import re

TELEGRAM_SAFE_CHUNK_UNITS = 3800  # Telegram's message limit is 4096 UTF-16 units.


def _utf16_units(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _char_index_for_utf16_limit(value: str, limit: int) -> int:
    units = 0
    for index, character in enumerate(value):
        width = 2 if ord(character) > 0xFFFF else 1
        if units + width > limit:
            return index
        units += width
    return len(value)


def split_message(text: str, limit: int = TELEGRAM_SAFE_CHUNK_UNITS) -> list[str]:
    """Split long text under Telegram's UTF-16 limit without losing characters."""
    if limit < 2:
        raise ValueError("limit must be at least 2 UTF-16 units")
    if not text:
        return [""]
    chunks: list[str] = []
    remaining = text
    while _utf16_units(remaining) > limit:
        char_cut = _char_index_for_utf16_limit(remaining, limit)
        newline = remaining.rfind("\n", 0, char_cut)
        whitespace = remaining.rfind(" ", 0, char_cut)
        # Prefer paragraph boundaries, then word boundaries, but never make a
        # tiny fragment just to avoid a long unbroken token.
        if newline >= limit // 2:
            cut = newline + 1
        elif whitespace >= limit // 2:
            cut = whitespace + 1
        else:
            cut = char_cut
        if cut <= 0:
            cut = char_cut or 1
        chunks.append(remaining[:cut])
        remaining = remaining[cut:]
    if remaining:
        chunks.append(remaining)
    return chunks


def command_payload(message_text: str, command: str) -> str:
    """Remove a Telegram command prefix, including /command@botname."""
    pattern = rf"^/{re.escape(command)}(?:@\w+)?(?:\s+|$)"
    match = re.match(pattern, message_text, flags=re.IGNORECASE)
    return message_text[match.end():].strip() if match else ""
