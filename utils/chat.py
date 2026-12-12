from pyrogram.types import InlineKeyboardMarkup

from utils.buttons import btn

from database.mongo import set_chat_session, get_story_by_key

END_KB = InlineKeyboardMarkup([[btn("End Chat", callback_data="end_chat", style="danger")]])


async def start_chat(message, user_id: int, key: str):
    """Start an owner chat session (private chat only). `message` = any message in the user's private chat."""
    story = await get_story_by_key(key)
    story_title = story["title"] if story else "your inquiry"
    await set_chat_session(user_id, story_title)
    await message.reply_text(
        f"💬 **{story_title}**\n\n"
        "You can now chat. Type your message here and it will reach the owner directly.\n\n"
        "Tap **End Chat** or send /end to go back to searching.",
        reply_markup=END_KB,
    )
