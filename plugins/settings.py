import logging
import time

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, Message

from info import OWNER
from database.mongo import get_group_settings, set_group_setting, set_bot_setting
from utils.cards import rich_enabled, invalidate_rich_flag, profile_name

log = logging.getLogger("settings")

DELAYS = [(0, "Off"), (60, "1 min"), (120, "2 min"), (300, "5 min"), (600, "10 min"), (3600, "1 hour")]


def _is_owner(user_id: int | None) -> bool:
    return user_id == OWNER          # no group admins: only the bot owner controls anything


def _label(secs: int) -> str:
    return dict(DELAYS).get(secs, f"{secs}s")


async def _panel(chat_id: int):
    st = await get_group_settings(chat_id)
    btn = st.get("button")
    btn_line = f"**{btn['text']}**" if btn else "default (Contact)"
    text = (
        "⚙️ **Group Settings**\n\n"
        f"🗑 Auto-delete found stories: **{_label(st['delete_after'])}**\n"
        f"🔍 Story search: **{'ON' if st['enabled'] else 'OFF'}**\n"
        f"👤 Story button: {btn_line}\n\n"
        "Change the button with /setbutton @username  (or reply to someone's message with /setbutton)."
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
        if _is_owner(message.from_user.id if message.from_user else None):
            await message.reply_text("Use /settings inside a group where I am a member.")
        return
    if not message.from_user or not _is_owner(message.from_user.id):
        return                                   # silent for everyone except the owner
    text, markup = await _panel(message.chat.id)
    await message.reply_text(text, reply_markup=markup)


@Client.on_callback_query(filters.regex(r"^gs:"))
async def settings_cb(client: Client, query: CallbackQuery):
    if not _is_owner(query.from_user.id):
        await query.answer("Only the owner can change this.", show_alert=True)
        return
    chat_id = query.message.chat.id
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


# ---------------------------------------------------------------- per-group story button
HELP_SETBUTTON = (
    "**Set this group's story button**\n\n"
    "/setbutton @username\n"
    "/setbutton 123456789  (Telegram ID)\n"
    "or reply to a person's message with /setbutton\n"
    "/setbutton off - back to the default Contact button\n\n"
    "The button shows that person's profile name and opens their profile."
)


@Client.on_message(filters.command("setbutton"))
async def setbutton_cmd(client: Client, message: Message):
    if not message.from_user or not _is_owner(message.from_user.id):
        return
    if message.chat.id > 0:
        await message.reply_text("Run /setbutton inside the group you want to set it for.")
        return
    chat_id = message.chat.id
    args = message.command[1:]

    if args and args[0].lower() in ("off", "remove", "reset", "default"):
        await set_group_setting(chat_id, "button", None)
        await message.reply_text("✅ Story button reset to the default **Contact** button.")
        return

    user = None
    custom_name = " ".join(args[1:]).strip()[:40]   # optional: /setbutton 123456 Display Name
    replied = message.reply_to_message
    if not args and replied and replied.from_user:
        user = replied.from_user
    elif args:
        target = args[0].lstrip("@")
        try:
            user = await client.get_users(int(target) if target.lstrip("-").isdigit() else target)
        except Exception as e:
            log.info("get_users(%s) failed: %r", target, e)
    else:
        await message.reply_text(HELP_SETBUTTON)
        return

    if user is None:
        # a numeric ID the bot has never seen can still work if the owner supplies the name
        if args and args[0].lstrip("-").isdigit() and custom_name:
            btn = {"text": custom_name, "url": f"tg://user?id={args[0]}", "user_id": int(args[0]),
                   "username": None, "custom_name": True, "updated": time.time()}
        else:
            await message.reply_text(
                "❌ I can't find that user.\n\n"
                "Use their @username, or reply to their message with /setbutton.\n"
                "For a Telegram ID I haven't seen yet, add a name: /setbutton 123456789 Name"
            )
            return
    else:
        name = custom_name or profile_name(user)
        url = f"https://t.me/{user.username}" if getattr(user, "username", None) else f"tg://user?id={user.id}"
        btn = {"text": name, "url": url, "user_id": user.id, "username": getattr(user, "username", None),
               "custom_name": bool(custom_name), "updated": time.time()}

    await set_group_setting(chat_id, "button", btn)
    await message.reply_text(
        f"✅ Story button for this group is now **{btn['text']}**.\n"
        "It will appear under every story card here. Change it anytime with /setbutton."
    )


# ---------------------------------------------------------------- rich cards switch
@Client.on_message(filters.command("richcards"))
async def richcards_cmd(client: Client, message: Message):
    """Owner: switch the Rich Message card on/off without redeploying."""
    if not message.from_user or not _is_owner(message.from_user.id):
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
