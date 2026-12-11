import asyncio
import io
import logging
import re
import time

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, CallbackQuery, Message

from info import ADMIN, MINI_APP_URL
from database.mongo import (
    get_cached_story,
    get_story_by_key,
    save_story,
    update_extra_episodes,
)
from utils.pocketfm import search_pocketfm, debug_search, to_english, LAST_DIAG
from utils.chat import start_chat
from utils.cards import ALL_COMMANDS, send_story_card, miniapp_button, get_bot_username

log = logging.getLogger("search")

WAITING_EXTRA_ADMIN = {}


async def find_cached(text: str):
    story = await get_cached_story(text)
    if not story:
        en = to_english(text)
        if en != text:
            story = await get_cached_story(en)
    return story


# ---------------------------------------------------------------- /start
@Client.on_message(filters.private & filters.command("start"))
async def start_cmd(client: Client, message: Message):
    payload = message.command[1] if len(message.command) > 1 else ""

    if payload.startswith("contact_"):
        await start_chat(message, message.from_user.id, payload[len("contact_"):])
        return

    btn = miniapp_button()
    markup = InlineKeyboardMarkup([[btn]]) if btn else None

    if payload == "miniapp":
        if markup:
            await message.reply_text("📚 Tap the button below to browse all stories.", reply_markup=markup)
        else:
            await message.reply_text("The Mini App is not available right now.")
        return

    await message.reply_text(
        "👋 **Welcome!**\n\n"
        "Type any story name and I'll send its cover, details, total episodes and language.\n\n"
        "/allstories - browse every story\n"
        "/miniapp - open the Mini App",
        reply_markup=markup,
    )


# ---------------------------------------------------------------- admin debug
@Client.on_message(filters.private & filters.user(ADMIN) & filters.command("raw"))
async def raw_cmd(client: Client, message: Message):
    q = " ".join(message.command[1:]).strip()
    if not q:
        await message.reply_text("Usage: /raw story name")
        return
    page, urls = await debug_search(q)
    bio = io.BytesIO(page.encode("utf-8", "ignore"))
    bio.name = "search_page.html"
    await message.reply_document(bio, caption=f"bytes: {len(page)}\nshow urls: {urls[:5] or 'none'}")
    scripts = re.findall(r'<script[^>]+src="([^"]+)"', page)[:15]
    apis = sorted(set(re.findall(r'https?://[^"\'\s<>\\]*api[^"\'\s<>\\]*', page)))[:15]
    await message.reply_text(
        "scripts:\n" + "\n".join(scripts or ["none"]) + "\n\napi urls:\n" + "\n".join(apis or ["none"]),
        disable_web_page_preview=True,
    )


# ---------------------------------------------------------------- private search
@Client.on_message(filters.private & filters.text & ~filters.command(ALL_COMMANDS))
async def handle_text(client: Client, message: Message):
    user_id = message.from_user.id
    text = message.text.strip()
    log.info("Search request from %s: %r", user_id, text)

    try:
        if user_id == ADMIN and user_id in WAITING_EXTRA_ADMIN:
            key = WAITING_EXTRA_ADMIN.pop(user_id)
            if not text.isdigit():
                await message.reply_text("Please send a valid number.")
                return
            extra_val = int(text)
            await update_extra_episodes(key, extra_val)
            story = await get_story_by_key(key)
            if story:
                await message.reply_text(f"✅ Extra Episodes for **{story['title']}** set to **{extra_val}**.")
                await send_story_card(client, message.chat.id, story, is_admin=True)
            return

        shown = text if len(text) <= 60 else text[:57] + "..."
        status = await message.reply_text(f"🔍 Searching **{shown}** ...")

        story = await find_cached(text)
        if not story:
            fetched = await search_pocketfm(text)
            if not fetched:
                msg = (
                    f"❌ No story found for **{shown}**.\n"
                    "Please type the full, correct name or send the story link."
                )
                if user_id == ADMIN and LAST_DIAG:
                    msg += "\n\n[admin debug]\n" + "\n".join(LAST_DIAG[-14:])
                await status.edit_text(msg)
                return
            await save_story(fetched)
            story = fetched

        await status.delete()
        await send_story_card(client, message.chat.id, story, is_admin=(user_id == ADMIN))

    except Exception:
        log.exception("handle_text failed for query %r", text)
        await message.reply_text("⚠️ Something went wrong. Please try again in a moment.")


# ---------------------------------------------------------------- group search
GROUP_COOLDOWN = 10  # seconds per user
_LAST_GROUP_SEARCH: dict[int, float] = {}


async def _delete_later(msg: Message, seconds: int):
    await asyncio.sleep(seconds)
    try:
        await msg.delete()
    except Exception:
        pass


@Client.on_message(filters.group & filters.text & ~filters.command(ALL_COMMANDS) & ~filters.bot)
async def handle_group_text(client: Client, message: Message):
    if not message.from_user:
        return
    text = (message.text or "").strip()
    is_link = "pocketfm.com/show/" in text
    # ignore normal chit-chat: too short/long or multi-line
    if not is_link and (len(text) < 3 or len(text) > 60 or "\n" in text):
        return

    user_id = message.from_user.id
    now = time.time()
    if now - _LAST_GROUP_SEARCH.get(user_id, 0) < GROUP_COOLDOWN:
        return
    _LAST_GROUP_SEARCH[user_id] = now

    log.info("Group search in %s from %s: %r", message.chat.id, user_id, text)
    shown = text if len(text) <= 60 else text[:57] + "..."
    status = None
    try:
        status = await message.reply_text(f"🔍 Searching **{shown}** ...")
        story = await find_cached(text)
        if not story:
            story = await search_pocketfm(text)
            if not story:
                await status.edit_text("❌ Story not found. Please type the full, correct name.")
                asyncio.create_task(_delete_later(status, 10))
                return
            await save_story(story)
        await send_story_card(client, message.chat.id, story, reply_to=message)
        await status.delete()
    except Exception:
        log.exception("group search failed for %r", text)
        if status:
            try:
                await status.delete()
            except Exception:
                pass


# ---------------------------------------------------------------- admin: extra episodes
@Client.on_callback_query(filters.regex(r"^set_extra:"))
async def set_extra_cb(client: Client, query: CallbackQuery):
    if query.from_user.id != ADMIN:
        await query.answer("Only the admin can change this.", show_alert=True)
        return
    key = query.data.split(":", 1)[1]
    story = await get_story_by_key(key)
    if not story:
        await query.answer("Story not found.", show_alert=True)
        return
    WAITING_EXTRA_ADMIN[ADMIN] = key
    await query.message.reply_text(f"Send the number of Extra Episodes for **{story['title']}**:")
    await query.answer()
