import logging

from pyrogram import Client, filters
from pyrogram.types import CallbackQuery

from info import OWNER
from database.mongo import get_group_settings
from utils.autodelete import schedule_delete
from utils.cards import send_story_card
from utils.reactions import random_reaction
from utils.suggest import resolve_pick

log = logging.getLogger("pick")


@Client.on_callback_query(filters.regex(r"^pk:"))
async def pick_cb(client: Client, query: CallbackQuery):
    key = query.data.split(":", 1)[1]
    story = await resolve_pick(key)
    if not story:
        await query.answer("This list has expired. Please type the name again.", show_alert=True)
        return
    msg = query.message
    chat_id = msg.chat.id
    origin = msg.reply_to_message                      # the message that asked for the story (may be gone)
    await query.answer()
    card = await send_story_card(client, chat_id, story, is_admin=(query.from_user.id == OWNER), reply_to=origin)
    try:
        await msg.delete()                             # the list has done its job
    except Exception:
        pass
    if chat_id < 0:
        st = await get_group_settings(chat_id)
        if origin is not None and st["reactions"]:
            try:
                await origin.react(random_reaction())
            except Exception as e:
                log.debug("reaction failed: %r", e)
        if card and st["delete_after"]:
            await schedule_delete(chat_id, [card.id], st["delete_after"])
