import logging

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, Message

from info import ADMIN
from database.mongo import (
    get_chat_session,
    end_chat_session,
    map_admin_message,
    get_relay_target,
)
from utils.chat import END_KB, start_chat
from utils.cards import ALL_COMMANDS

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


@Client.on_callback_query(filters.regex(r"^contact_story:"))
async def contact_btn_cb(client: Client, query: CallbackQuery):
    key = query.data.split(":", 1)[1]
    await start_chat(query.message, query.from_user.id, key)
    await query.answer()


async def _end_chat(client: Client, user_id: int, chat_id: int):
    await end_chat_session(user_id)
    await client.send_message(chat_id, "✅ Chat closed. Type a story name to search again.")


@Client.on_callback_query(filters.regex(r"^end_chat$"))
async def end_chat_cb(client: Client, query: CallbackQuery):
    await _end_chat(client, query.from_user.id, query.message.chat.id)
    await query.answer()


@Client.on_message(filters.private & filters.command("end"))
async def end_chat_cmd(client: Client, message: Message):
    await _end_chat(client, message.from_user.id, message.chat.id)


# group=-1 runs BEFORE the search handler; stop_propagation keeps search from also firing.
@Client.on_message(filters.private & ~filters.command(ALL_COMMANDS) & relay_filter, group=-1)
async def relay_messages(client: Client, message: Message):
    sender_id = message.from_user.id

    try:
        if sender_id == ADMIN:
            target_user_id = await get_relay_target(message.reply_to_message.id)
            await message.copy(chat_id=target_user_id)
            await message.reply_text("✅ Your reply was sent to the user.")
        else:
            session = await get_chat_session(sender_id)
            story_title = session.get("story_title", "Inquiry")
            user_name = message.from_user.first_name or "User"
            header = (
                f"📩 **New Inquiry**\n"
                f"Story: **{story_title}**\n"
                f"From: {user_name}\n"
                f"User ID: `{sender_id}`\n\n"
                f"Reply to this message (or the one below it) to respond."
            )
            header_msg = await client.send_message(chat_id=ADMIN, text=header)
            copied = await message.copy(chat_id=ADMIN)
            await map_admin_message(header_msg.id, sender_id)
            await map_admin_message(copied.id, sender_id)
            await message.reply_text("✅ Your message was sent to the admin.", reply_markup=END_KB)
    except Exception:
        log.exception("relay failed")
    finally:
        message.stop_propagation()
