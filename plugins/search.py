import logging

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, Message

from info import ADMIN
from database.mongo import (
    get_cached_story,
    get_story_by_key,
    save_story,
    update_extra_episodes,
    story_key,
)
from utils.pocketfm import search_pocketfm, debug_search

log = logging.getLogger("search")

WAITING_EXTRA_ADMIN = {}


def build_story_caption(story: dict) -> str:
    total = story.get("total_episodes", 0)
    extra = story.get("extra_episodes", 0)
    desc = story.get("description", "")
    return (
        f"**{story['title']}**\n\n"
        f"{desc}\n\n"
        f"**Total Episodes:** {total}\n"
        f"**Extra Episodes:** {extra}"
    )


def build_story_keyboard(story: dict, is_admin: bool = False) -> InlineKeyboardMarkup:
    key = story.get("key") or story_key(story["title"])
    rows = [[InlineKeyboardButton("Contact", callback_data=f"contact_story:{key}")]]
    if is_admin:
        rows.append([InlineKeyboardButton("Set Extra Episodes", callback_data=f"set_extra:{key}")])
    return InlineKeyboardMarkup(rows)


@Client.on_message(filters.private & filters.command("start"))
async def start_cmd(client: Client, message: Message):
    await message.reply_text(
        "Pocket FM स्टोरी का **नाम** टाइप करें। बोट स्टोरी डिटेल, फोटो, टोटल व एक्स्ट्रा एपिसोड और नीचे **Contact** बटन भेज देगा।"
    )


@Client.on_message(filters.private & filters.user(ADMIN) & filters.command("raw"))
async def raw_cmd(client: Client, message: Message):
    import io
    q = " ".join(message.command[1:]).strip()
    if not q:
        await message.reply_text("उपयोग: /raw स्टोरी नाम")
        return
    import re
    page, urls = await debug_search(q)
    bio = io.BytesIO(page.encode("utf-8", "ignore"))
    bio.name = "pocketfm_search.html"
    await message.reply_document(
        bio,
        caption=f"bytes: {len(page)}\nshow urls: {urls[:5] or 'none'}",
    )
    scripts = re.findall(r'<script[^>]+src="([^"]+)"', page)[:15]
    apis = sorted(set(re.findall(r'https?://[^"\'\s<>\\]*api[^"\'\s<>\\]*', page)))[:15]
    await message.reply_text(
        "scripts:\n" + "\n".join(scripts or ["none"]) + "\n\napi urls:\n" + "\n".join(apis or ["none"]),
        disable_web_page_preview=True,
    )


@Client.on_message(filters.private & filters.text & ~filters.command(["start", "end", "raw"]))
async def handle_text(client: Client, message: Message):
    user_id = message.from_user.id
    text = message.text.strip()
    log.info("Search request from %s: %r", user_id, text)

    try:
        if user_id == ADMIN and user_id in WAITING_EXTRA_ADMIN:
            key = WAITING_EXTRA_ADMIN.pop(user_id)
            if not text.isdigit():
                await message.reply_text("कृपया केवल सही संख्या (number) लिखें।")
                return
            extra_val = int(text)
            await update_extra_episodes(key, extra_val)
            story = await get_story_by_key(key)
            if story:
                await message.reply_text(f"**{story['title']}** के लिए Extra Episodes **{extra_val}** सेट कर दिए गए हैं।")
                await send_story_card(client, message.chat.id, story, is_admin=True)
            return

        status = await message.reply_text("Pocket FM पर खोजा जा रहा है...")

        story = await get_cached_story(text)
        if not story:
            fetched = await search_pocketfm(text)
            if not fetched:
                await status.edit_text("इस नाम से Pocket FM पर कोई स्टोरी नहीं मिली। सही नाम लिखकर दोबारा कोशिश करें।")
                return
            await save_story(fetched)
            story = fetched

        await status.delete()
        await send_story_card(client, message.chat.id, story, is_admin=(user_id == ADMIN))

    except Exception:
        log.exception("handle_text failed for query %r", text)
        await message.reply_text("कुछ गड़बड़ हो गई। थोड़ी देर बाद दोबारा कोशिश करें।")


async def send_story_card(client: Client, chat_id: int, story: dict, is_admin: bool = False):
    caption = build_story_caption(story)
    keyboard = build_story_keyboard(story, is_admin=is_admin)

    if story.get("photo"):
        try:
            await client.send_photo(
                chat_id=chat_id,
                photo=story["photo"],
                caption=caption,
                reply_markup=keyboard,
            )
            return
        except Exception:
            log.exception("send_photo failed, falling back to text")

    await client.send_message(chat_id=chat_id, text=caption, reply_markup=keyboard)


@Client.on_callback_query(filters.regex(r"^set_extra:"))
async def set_extra_cb(client: Client, query: CallbackQuery):
    if query.from_user.id != ADMIN:
        await query.answer("केवल एडमिन यह सेटिंग बदल सकता है।", show_alert=True)
        return
    key = query.data.split(":", 1)[1]
    story = await get_story_by_key(key)
    if not story:
        await query.answer("स्टोरी नहीं मिली।", show_alert=True)
        return
    WAITING_EXTRA_ADMIN[ADMIN] = key
    await query.message.reply_text(f"**{story['title']}** के लिए Extra Episodes की संख्या भेजें:")
    await query.answer()
