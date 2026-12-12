import logging

from pyrogram import Client, filters
from pyrogram.enums import ChatMembersFilter, ChatMemberStatus
from pyrogram.types import Message

from database.mongo import register_group, set_group_setting

log = logging.getLogger("groups")


@Client.on_message(filters.new_chat_members)
async def bot_added(client: Client, message: Message):
    """When the bot is added to a group, remember WHO added it (they can manage the group's settings)."""
    me = await client.get_me()
    if not any(u.id == me.id for u in (message.new_chat_members or [])):
        return
    chat_id = message.chat.id
    await register_group(chat_id, message.chat.title)
    if message.from_user and message.from_user.id != me.id:
        await set_group_setting(chat_id, "added_by", message.from_user.id)
    try:   # the group creator can manage it too
        async for m in client.get_chat_members(chat_id, filter=ChatMembersFilter.ADMINISTRATORS):
            if m.status == ChatMemberStatus.OWNER and m.user:
                await set_group_setting(chat_id, "creator_id", m.user.id)
                break
    except Exception as e:
        log.info("could not read the group creator: %r", e)
    log.info("added to group %s by %s", chat_id, message.from_user.id if message.from_user else None)
