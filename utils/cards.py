import html as _html
import logging
import re

from pyrogram import Client
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo, Message

from info import MINI_APP_URL
from database.mongo import story_key
from utils import state

log = logging.getLogger("cards")

# every command the bot understands (used to keep commands away from the search / relay handlers)
ALL_COMMANDS = ["start", "end", "raw", "allstories", "stories", "viewall", "miniapp", "settings"]


CAPTION_LIMIT = 1000   # Telegram allows 1024 characters under a photo


def _num(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def build_story_caption(story: dict, expandable: bool = True) -> str:
    """Card in the 'story details' style: title | native title, one emoji row per fact,
    and the synopsis inside a collapsible quote."""
    e = _html.escape
    title = e(story["title"])
    native = story.get("native_title")
    head = f"📖 <b>{title}{' | ' + e(native) if native else ''}</b>"

    regular = _num(story.get("total_episodes"))
    extra = _num(story.get("extra_episodes"))
    rows = [
        ("🗣", "Language", story.get("language") or "N/A"),
        ("📊", "Regular Episodes", regular or "N/A"),
        ("💡", "Extra Episodes", extra),
        ("📊", "Total Episodes", (regular + extra) or "N/A"),
        ("🏆", "Plays", story.get("plays") or "N/A"),
        ("⭐", "Rating", story.get("rating") or "N/A"),
        ("✍️", "Author", story.get("author") or "N/A"),
        ("🎭", "Genre", story.get("genre") or "N/A"),
        ("📌", "Status", story.get("status") or "N/A"),
    ]
    body = "\n".join(f"{ico} {label}: <b>{e(str(val))}</b>" for ico, label, val in rows)

    text = f"{head}\n\n{body}"
    desc = re.sub(r"\s+", " ", story.get("description") or "").strip()
    if desc and desc != "Pocket FM Audio Story":
        open_tag = "blockquote expandable" if expandable else "blockquote"

        def with_quote(d: str) -> str:
            return f"{text}\n\n<{open_tag}><b>📖 Story summary</b>\n{e(d)}</blockquote>"

        # shrink the summary until the visible text fits under the photo (Telegram limit: 1024 characters)
        d = desc
        while d and len(_plain(with_quote(d))) > CAPTION_LIMIT:
            d = d[: max(len(d) - 40, 0)].rsplit(" ", 1)[0] if len(d) > 40 else ""
            if d:
                d = d.rstrip(" ,.;:") + "…"
        if len(d) >= 10:
            text = with_quote(d)
    return text


def _plain(html_text: str) -> str:
    return _html.unescape(re.sub(r"</?(?:b|i|u|code|blockquote)[^>]*>", "", html_text))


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
    keyboard = build_story_keyboard(story, is_admin=is_admin, group=group, bot_username=bot_username)

    # best look first; if this Telegram/library version rejects the formatting, fall back step by step
    attempts = [
        (build_story_caption(story, expandable=True), ParseMode.HTML),
        (build_story_caption(story, expandable=False), ParseMode.HTML),
        (_plain(build_story_caption(story, expandable=False)), None),
    ]
    last_error = None
    for caption, mode in attempts:
        kw = {"parse_mode": mode} if mode else {"parse_mode": ParseMode.DISABLED}
        if story.get("photo"):
            try:
                if reply_to is not None:
                    return await reply_to.reply_photo(photo=story["photo"], caption=caption, reply_markup=keyboard, **kw)
                return await client.send_photo(chat_id=chat_id, photo=story["photo"], caption=caption,
                                               reply_markup=keyboard, **kw)
            except Exception as e:
                last_error = e
                log.warning("send_photo failed (%r) - trying text", e)
        try:
            if reply_to is not None:
                return await reply_to.reply_text(caption, reply_markup=keyboard, **kw)
            return await client.send_message(chat_id=chat_id, text=caption, reply_markup=keyboard, **kw)
        except Exception as e:
            last_error = e
            log.warning("send text failed (%r) - trying simpler format", e)
    raise last_error
