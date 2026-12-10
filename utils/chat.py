from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

from database.mongo import set_chat_session, get_story_by_key

END_KB = InlineKeyboardMarkup([[InlineKeyboardButton("End Chat", callback_data="end_chat")]])


async def start_chat(message, user_id: int, key: str):
    """Start admin chat session (private chat only). `message` = any message in the user's private chat."""
    story = await get_story_by_key(key)
    story_title = story["title"] if story else "Pocket FM"
    await set_chat_session(user_id, story_title)
    await message.reply_text(
        f"**{story_title}** के लिए चैट शुरू हो गई है। अब आप अपना मैसेज यहीं लिखें, सीधा एडमिन तक पहुँच जाएगा।\n\n"
        "दूसरी स्टोरी खोजने के लिए **End Chat** दबाएँ या /end भेजें।",
        reply_markup=END_KB,
    )
