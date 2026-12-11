import logging
import math

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, Message

from info import ADMIN, MINI_APP_URL
from database.mongo import count_stories, list_stories, get_story_by_key, get_group_settings
from utils.autodelete import schedule_delete
from utils.cards import send_story_card, miniapp_button, get_bot_username

log = logging.getLogger("browse")

PAGE_SIZE = 10


async def _build_page(page: int, group: bool, bot_username: str | None):
    total = await count_stories()
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    stories = await list_stories(skip=page * PAGE_SIZE, limit=PAGE_SIZE)

    rows = [[InlineKeyboardButton(s["title"][:60], callback_data=f"story:{s['key']}")] for s in stories]

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ Back", callback_data=f"list:{page - 1}"))
    nav.append(InlineKeyboardButton(f"{page + 1}/{pages}", callback_data="noop"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton("Next ➡️", callback_data=f"list:{page + 1}"))
    rows.append(nav)

    app_btn = miniapp_button(group, bot_username)
    if app_btn:
        rows.append([app_btn])

    if total == 0:
        text = "📚 **All Stories**\n\nNothing here yet. Type a story name and it will be added automatically."
    else:
        text = (
            f"📚 **All Stories** ({total})\n"
            f"Page {page + 1} of {pages}\n\n"
            "Tap a story name to see its details."
        )
    return text, InlineKeyboardMarkup(rows)


@Client.on_message(filters.command(["allstories", "stories", "viewall"]))
async def all_stories_cmd(client: Client, message: Message):
    group = message.chat.id < 0
    bot_username = await get_bot_username(client) if group else None
    text, markup = await _build_page(0, group, bot_username)
    await message.reply_text(text, reply_markup=markup)


@Client.on_message(filters.command("miniapp"))
async def miniapp_cmd(client: Client, message: Message):
    group = message.chat.id < 0
    bot_username = await get_bot_username(client) if group else None
    btn = miniapp_button(group, bot_username)
    if not btn:
        await message.reply_text("The Mini App is not available right now.")
        return
    await message.reply_text("📚 Tap the button below to browse all stories.", reply_markup=InlineKeyboardMarkup([[btn]]))


@Client.on_callback_query(filters.regex(r"^list:\d+$"))
async def list_page_cb(client: Client, query: CallbackQuery):
    page = int(query.data.split(":", 1)[1])
    group = query.message.chat.id < 0
    bot_username = await get_bot_username(client) if group else None
    text, markup = await _build_page(page, group, bot_username)
    try:
        await query.message.edit_text(text, reply_markup=markup)
    except Exception:
        pass  # message not modified
    await query.answer()


@Client.on_callback_query(filters.regex(r"^story:"))
async def story_cb(client: Client, query: CallbackQuery):
    key = query.data.split(":", 1)[1]
    story = await get_story_by_key(key)
    if not story:
        await query.answer("Story not found.", show_alert=True)
        return
    chat_id = query.message.chat.id
    card = await send_story_card(client, chat_id, story, is_admin=(query.from_user.id == ADMIN))
    if card and chat_id < 0:
        delay = (await get_group_settings(chat_id))["delete_after"]
        if delay:
            await schedule_delete(chat_id, [card.id], delay)
    await query.answer()


@Client.on_callback_query(filters.regex(r"^noop$"))
async def noop_cb(client: Client, query: CallbackQuery):
    await query.answer()
