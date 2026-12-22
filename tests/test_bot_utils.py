from bot_utils import command_payload, split_message


def test_command_payload_handles_bot_mention() -> None:
    assert command_payload("/t@VaeloriBot Я люблю тебя", "t") == "Я люблю тебя"
    assert command_payload("/lookup maren", "lookup") == "maren"
    assert command_payload("ordinary text", "t") == ""


def test_split_message_stays_under_telegram_utf16_limit_and_preserves_text() -> None:
    source = ("Привет 👽 мир!\n" * 800) + ("😀" * 5000)
    pieces = split_message(source)
    assert len(pieces) > 1
    assert "".join(pieces) == source
    assert all(len(piece.encode("utf-16-le")) // 2 <= 3800 for piece in pieces)


def test_split_message_keeps_long_unbroken_tokens() -> None:
    source = "x" * 10000
    pieces = split_message(source, limit=3800)
    assert "".join(pieces) == source
    assert all(len(piece) <= 3800 for piece in pieces)
