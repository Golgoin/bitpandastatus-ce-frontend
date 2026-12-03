from telegram_bot import TelegramBot


def test_format_message_grouped_settings_includes_blockquote():
    message = TelegramBot._format_message(
        "Multiple Assets",
        {"maintenance": True},
        {"affected_assets": ["Alpha (AAA)", "Beta (BBB)"]},
    )

    assert "Settings changed for multiple assets" in message
    assert "<blockquote expandable>" in message
    assert "Affected Assets (2)" in message


def test_split_message_preserves_blockquotes():
    assets = [f"Asset {i:03d} (AAA)" for i in range(300)]
    message = (
        "⚙️ <b>Settings changed for multiple assets</b>\n\n"
        f"<b>Affected Assets ({len(assets)}):</b>\n"
        "<blockquote expandable>"
        + "\n".join(assets)
        + "</blockquote>"
    )

    assert len(message) > 4000

    parts = TelegramBot._split_message(message)
    assert len(parts) > 1

    for part in parts:
        assert len(part) <= 4000
        assert part.count("<blockquote expandable>") == part.count("</blockquote>")


def test_format_message_margin_labels_are_human_readable():
    message = TelegramBot._format_message(
        "ai16z (AI16Z)",
        {"margin_enabled": False, "margin": 0},
        {},
    )

    assert "<b>Margin enabled:</b> ❌" in message
    assert "<b>Margin:</b> x0" in message
