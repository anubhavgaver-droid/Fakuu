import re
from pyrogram import Client, filters
from pyrogram.types import CallbackQuery, Message
from info import ADMIN
from database.mongo import set_chat_session, get_chat_session


@Client.on_callback_query(filters.regex(r"^contact_story:"))
async def contact_btn_cb(client: Client, query: CallbackQuery):
    user_id = query.from_user.id
    story_title = query.data.split(":", 1)[1]
    await set_chat_session(user_id, story_title)
    await query.message.reply_text(
        f"**{story_title}** के लिए चैट शुरू हो गई है। अब आप अपना मैसेज यहीं लिखें, सीधा एडमिन तक पहुँच जाएगा।"
    )
    await query.answer()


@Client.on_message(filters.private & ~filters.command(["start"]))
async def relay_messages(client: Client, message: Message):
    sender_id = message.from_user.id

    if sender_id == ADMIN:
        replied = message.reply_to_message
        if replied and replied.text:
            match = re.search(r"User ID:\s*`?(\d+)`?", replied.text)
            if match:
                target_user_id = int(match.group(1))
                await message.copy(chat_id=target_user_id)
                await message.reply_text("जवाब यूज़र को भेज दिया गया है।")
        return

    session = await get_chat_session(sender_id)
    if not session:
        return

    story_title = session.get("story_title", "Pocket FM")
    user_name = message.from_user.first_name or "User"
    header = (
        f"**New Chat Message**\n"
        f"Story: **{story_title}**\n"
        f"From: {user_name}\n"
        f"User ID: `{sender_id}`"
    )
    await client.send_message(chat_id=ADMIN, text=header)
    await message.copy(chat_id=ADMIN)
    await message.reply_text("आपका मैसेज एडमिन को भेज दिया गया है।")
