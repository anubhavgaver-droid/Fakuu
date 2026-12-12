import logging

from pyrogram import Client
from pyrogram.enums import ChatMemberStatus

from info import OWNER
from database.mongo import get_group_settings, set_group_setting

log = logging.getLogger("perms")


async def can_manage(client: Client, chat_id: int, user_id: int | None) -> bool:
    """Who may change a group's bot settings:
    the bot owner, the person who added the bot to the group, and the group's creator. Other admins cannot."""
    if not user_id:
        return False
    if user_id == OWNER:
        return True
    st = await get_group_settings(chat_id)
    if user_id in (st.get("added_by"), st.get("creator_id")):
        return True
    try:                                            # is this person the creator of the group?
        m = await client.get_chat_member(chat_id, user_id)
        if m.status == ChatMemberStatus.OWNER:
            await set_group_setting(chat_id, "creator_id", user_id)   # remember -> the Mini App can list this group
            return True
    except Exception as e:
        log.debug("get_chat_member failed: %r", e)
    return False
