import logging

from pyrogram import Client, filters
from pyrogram.enums import ChatMemberStatus
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, Message

from info import ADMIN
from database.mongo import get_group_settings, set_group_setting, get_bot_setting, set_bot_setting
from utils.cards import rich_enabled, invalidate_rich_flag

log = logging.getLogger("settings")

DELAYS = [(0, "Off"), (60, "1 min"), (120, "2 min"), (300, "5 min"), (600, "10 min"), (3600, "1 hour")]


async def _can_manage(client: Client, chat_id: int, user_id: int) -> bool:
    if user_id == ADMIN:
        return True
    try:
        m = await client.get_chat_member(chat_id, user_id)
        return m.status in (ChatMemberStatus.OWNER, ChatMemberStatus.ADMINISTRATOR)
    except Exception:
        return False


def _label(secs: int) -> str:
    return dict(DELAYS).get(secs, f"{secs}s")


async def _panel(chat_id: int):
    st = await get_group_settings(chat_id)
    text = (
        "⚙️ **Group Settings**\n\n"
        f"🗑 Auto-delete found stories: **{_label(st['delete_after'])}**\n"
        f"🔍 Story search: **{'ON' if st['enabled'] else 'OFF'}**\n\n"
        "Choose how long a story card stays in the group before it is deleted."
    )
    row1 = [InlineKeyboardButton(("✅ " if st["delete_after"] == s else "") + n, callback_data=f"gs:d:{s}")
            for s, n in DELAYS[:3]]
    row2 = [InlineKeyboardButton(("✅ " if st["delete_after"] == s else "") + n, callback_data=f"gs:d:{s}")
            for s, n in DELAYS[3:]]
    row3 = [InlineKeyboardButton(f"Story search: {'ON ✅' if st['enabled'] else 'OFF ❌'}", callback_data="gs:t")]
    return text, InlineKeyboardMarkup([row1, row2, row3])


@Client.on_message(filters.command("settings"))
async def settings_cmd(client: Client, message: Message):
    if message.chat.id > 0:
        await message.reply_text("Use /settings inside a group where I am a member.")
        return
    if not message.from_user or not await _can_manage(client, message.chat.id, message.from_user.id):
        await message.reply_text("Only group admins can change these settings.")
        return
    text, markup = await _panel(message.chat.id)
    await message.reply_text(text, reply_markup=markup)


@Client.on_callback_query(filters.regex(r"^gs:"))
async def settings_cb(client: Client, query: CallbackQuery):
    chat_id = query.message.chat.id
    if not await _can_manage(client, chat_id, query.from_user.id):
        await query.answer("Only group admins can change this.", show_alert=True)
        return
    parts = query.data.split(":")
    if parts[1] == "d":
        await set_group_setting(chat_id, "delete_after", int(parts[2]))
    elif parts[1] == "t":
        st = await get_group_settings(chat_id)
        await set_group_setting(chat_id, "enabled", not st["enabled"])
    text, markup = await _panel(chat_id)
    try:
        await query.message.edit_text(text, reply_markup=markup)
    except Exception:
        pass
    await query.answer("Saved")


@Client.on_message(filters.command("richcards"))
async def richcards_cmd(client: Client, message: Message):
    """Admin: switch the Rich Message card on/off without redeploying."""
    if not message.from_user or message.from_user.id != ADMIN:
        return
    arg = message.command[1].lower() if len(message.command) > 1 else ""
    if arg in ("on", "off"):
        await set_bot_setting("rich_cards", arg == "on")
        invalidate_rich_flag()
    state = "ON ✅" if await rich_enabled() else "OFF ❌"
    await message.reply_text(
        f"Rich Message cards: **{state}**\n\n"
        "/richcards on - bordered table card (Telegram rich message)\n"
        "/richcards off - classic card"
    )
