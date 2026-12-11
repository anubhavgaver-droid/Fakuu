import logging

from pyrogram import Client
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo, Message

from info import MINI_APP_URL
from database.mongo import story_key
from utils import state

log = logging.getLogger("cards")

# every command the bot understands (used to keep commands away from the search / relay handlers)
ALL_COMMANDS = ["start", "end", "raw", "allstories", "stories", "viewall", "miniapp"]


def build_story_caption(story: dict) -> str:
    total = story.get("total_episodes") or "N/A"
    extra = story.get("extra_episodes", 0)
    desc = story.get("description", "")
    lang = story.get("language") or "N/A"
    return (
        f"**{story['title']}**\n\n"
        f"{desc}\n\n"
        f"**Total Episodes:** {total}\n"
        f"**Language:** {lang}\n"
        f"**Extra Episodes:** {extra}"
    )


async def get_bot_username(client: Client) -> str:
    if not state.bot_username:
        state.bot_username = (await client.get_me()).username
    return state.bot_username


def miniapp_button(group: bool = False, bot_username: str | None = None):
    """'Open Mini App' button. Groups can't open web apps directly, so they get a link to the bot's chat."""
    if not MINI_APP_URL:
        return None
    if group:
        return InlineKeyboardButton("Open Mini App", url=f"https://t.me/{bot_username}?start=miniapp")
    return InlineKeyboardButton("Open Mini App", web_app=WebAppInfo(url=MINI_APP_URL))


def build_story_keyboard(story: dict, is_admin: bool = False, group: bool = False,
                         bot_username: str | None = None) -> InlineKeyboardMarkup:
    key = story.get("key") or story_key(story["title"])
    rows = []
    if group:
        rows.append([InlineKeyboardButton("Contact", url=f"https://t.me/{bot_username}?start=contact_{key}")])
    else:
        rows.append([InlineKeyboardButton("Contact", callback_data=f"contact_story:{key}")])
    app_btn = miniapp_button(group, bot_username)
    if app_btn:
        rows.append([app_btn])  # sits right under the Contact button
    if is_admin and not group:
        rows.append([InlineKeyboardButton("Set Extra Episodes", callback_data=f"set_extra:{key}")])
    return InlineKeyboardMarkup(rows)


async def send_story_card(client: Client, chat_id: int, story: dict, is_admin: bool = False,
                          reply_to: Message | None = None):
    group = chat_id < 0  # Telegram group / channel ids are negative
    bot_username = await get_bot_username(client) if group else None
    caption = build_story_caption(story)
    keyboard = build_story_keyboard(story, is_admin=is_admin, group=group, bot_username=bot_username)

    if story.get("photo"):
        try:
            if reply_to is not None:
                await reply_to.reply_photo(photo=story["photo"], caption=caption, reply_markup=keyboard)
            else:
                await client.send_photo(chat_id=chat_id, photo=story["photo"], caption=caption, reply_markup=keyboard)
            return
        except Exception:
            log.exception("send_photo failed, falling back to text")

    if reply_to is not None:
        await reply_to.reply_text(caption, reply_markup=keyboard)
    else:
        await client.send_message(chat_id=chat_id, text=caption, reply_markup=keyboard)
