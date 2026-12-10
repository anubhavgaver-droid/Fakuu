import logging

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, Message, InlineKeyboardMarkup, InlineKeyboardButton

from info import ADMIN
from database.mongo import (
    set_chat_session,
    get_chat_session,
    end_chat_session,
    get_story_by_key,
    map_admin_message,
    get_relay_target,
)

log = logging.getLogger("relay")


async def _relay_check(_, __, message: Message):
    """True only when this message belongs to an active chat relay:
    - a normal user who pressed Contact (active session), or
    - the admin replying to a relayed message."""
    if not message.from_user:
        return False
    uid = message.from_user.id
    if uid == ADMIN:
        r = message.reply_to_message
        return bool(r and await get_relay_target(r.id))
    return bool(await get_chat_session(uid))


relay_filter = filters.create(_relay_check)

END_KB = InlineKeyboardMarkup([[InlineKeyboardButton("End Chat", callback_data="end_chat")]])


@Client.on_callback_query(filters.regex(r"^contact_story:"))
async def contact_btn_cb(client: Client, query: CallbackQuery):
    user_id = query.from_user.id
    key = query.data.split(":", 1)[1]
    story = await get_story_by_key(key)
    story_title = story["title"] if story else "Pocket FM"
    await set_chat_session(user_id, story_title)
    await query.message.reply_text(
        f"**{story_title}** के लिए चैट शुरू हो गई है। अब आप अपना मैसेज यहीं लिखें, सीधा एडमिन तक पहुँच जाएगा।\n\n"
        "दूसरी स्टोरी खोजने के लिए **End Chat** दबाएँ या /end भेजें।",
        reply_markup=END_KB,
    )
    await query.answer()


async def _end_chat(client: Client, user_id: int, chat_id: int):
    await end_chat_session(user_id)
    await client.send_message(chat_id, "चैट बंद हो गई। अब आप नई स्टोरी का नाम लिखकर खोज सकते हैं।")


@Client.on_callback_query(filters.regex(r"^end_chat$"))
async def end_chat_cb(client: Client, query: CallbackQuery):
    await _end_chat(client, query.from_user.id, query.message.chat.id)
    await query.answer()


@Client.on_message(filters.private & filters.command("end"))
async def end_chat_cmd(client: Client, message: Message):
    await _end_chat(client, message.from_user.id, message.chat.id)


# group=-1 runs BEFORE the search handler; stop_propagation keeps search from also firing.
@Client.on_message(filters.private & ~filters.command(["start", "end", "raw"]) & relay_filter, group=-1)
async def relay_messages(client: Client, message: Message):
    sender_id = message.from_user.id

    try:
        if sender_id == ADMIN:
            target_user_id = await get_relay_target(message.reply_to_message.id)
            await message.copy(chat_id=target_user_id)
            await message.reply_text("जवाब यूज़र को भेज दिया गया है।")
        else:
            session = await get_chat_session(sender_id)
            story_title = session.get("story_title", "Pocket FM")
            user_name = message.from_user.first_name or "User"
            header = (
                f"**New Chat Message**\n"
                f"Story: **{story_title}**\n"
                f"From: {user_name}\n"
                f"User ID: `{sender_id}`\n\n"
                f"इस मैसेज (या नीचे वाले) पर Reply करके जवाब दें।"
            )
            header_msg = await client.send_message(chat_id=ADMIN, text=header)
            copied = await message.copy(chat_id=ADMIN)
            await map_admin_message(header_msg.id, sender_id)
            await map_admin_message(copied.id, sender_id)
            await message.reply_text("आपका मैसेज एडमिन को भेज दिया गया है।", reply_markup=END_KB)
    except Exception:
        log.exception("relay failed")
    finally:
        message.stop_propagation()
