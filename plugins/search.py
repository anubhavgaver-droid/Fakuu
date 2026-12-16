import asyncio
import io
import logging
import re
import time

from pyrogram import Client, filters
from pyrogram.enums import ChatAction
from pyrogram.types import InlineKeyboardMarkup, CallbackQuery, Message

from info import ADMIN, OWNER, MINI_APP_URL
from database.mongo import (
    get_cached_story,
    get_story_by_key,
    save_story,
    update_extra_episodes,
    mark_user_fetched,
    get_group_settings,
    register_group,
    get_bot_setting,
)
from utils.pocketfm import debug_search, to_english, LAST_DIAG
from utils.chat import start_chat
from utils.cards import ALL_COMMANDS, send_story_card, miniapp_button, get_bot_username
from utils.autodelete import schedule_delete
from utils.reactions import random_reaction
from utils.suggest import suggest, present
from utils import jobs
from utils.platforms import link_platform, enabled_platforms, extract_hint, NAMES
from utils.groupfilter import looks_like_story_query, known_story_key, group_search_allowed, invalidate_titles

log = logging.getLogger("search")

WAITING_EXTRA_ADMIN = {}


async def find_cached(text: str):
    story = await get_cached_story(text)
    if not story:
        en = to_english(text)
        if en != text:
            story = await get_cached_story(en)
    if story and story.get("feed_only"):
        await mark_user_fetched(story["key"])  # now it belongs in "All stories"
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

    if message.from_user.id != OWNER:
        await message.reply_text(
            "👋 **Hi!**\n\n"
            "Story search works only inside groups. Add me to a group and type a story name there.\n\n"
            "/allstories - browse every story\n"
            "/miniapp - open the Mini App",
            reply_markup=markup,
        )
        return
    await message.reply_text(
        "👋 **Welcome!**\n\n"
        "Type any story name and I'll send its cover, details, total episodes and language.\n\n"
        "/allstories - browse every story\n"
        "/miniapp - open the Mini App\n"
        "/setbutton - set a group's story button (run inside the group)",
        reply_markup=markup,
    )


# ---------------------------------------------------------------- owner debug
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


# ---------------------------------------------------------------- owner: add a story by hand
@Client.on_message(filters.private & filters.user(ADMIN) & filters.command("addstory"))
async def addstory_cmd(client: Client, message: Message):
    """/addstory Name | regular episodes | language | status   (episodes, language, status are optional)"""
    raw = message.text.split(None, 1)[1] if len(message.command) > 1 else ""
    parts = [p.strip() for p in raw.split("|")]
    if not parts or not parts[0]:
        await message.reply_text(
            "**Add a story by hand**\n\n"
            "/addstory Name | episodes | language | status\n"
            "Example: /addstory Kai | 4 | Hindi | Completed\n\n"
            "Only the name is required. Then tap **Set Extra Episodes** on the card."
        )
        return
    eps = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
    status = parts[3].title() if len(parts) > 3 and parts[3].title() in ("Completed", "Ongoing") else ""
    story = {
        "title": parts[0][:80], "total_episodes": eps, "language": parts[2] if len(parts) > 2 else "",
        "status": status, "description": "", "photo": None, "extra_episodes": 0,
    }
    await save_story(story, alias=parts[0])
    invalidate_titles()
    saved = await find_cached(parts[0])
    await message.reply_text("✅ Saved. It now works in groups and in the Mini App.")
    await send_story_card(client, message.chat.id, saved or story, is_admin=True)


# ---------------------------------------------------------------- private search
@Client.on_message(filters.private & filters.text & ~filters.command(ALL_COMMANDS))
async def handle_text(client: Client, message: Message):
    user_id = message.from_user.id
    text = message.text.strip()

    if user_id != OWNER:   # private search is for the owner only
        await message.reply_text("ℹ️ This only works from groups. Add me to a group and type the story name there.")
        return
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

        lp = link_platform(text)                       # a pasted link decides the platform by itself
        hint, clean = extract_hint(text)               # ...and so does a platform named in the text ("... pratilipi fm story")
        if hint and not lp:
            if not clean:
                await status.edit_text("Type the story name too, for example: My Story Name pratilipi fm")
                return
            text = clean
        # the owner's private chat searches BOTH platforms unless /platform says otherwise
        if lp in NAMES:
            platforms = [lp]
        elif lp == "short":                            # an app short link: both platforms try to open it
            platforms = ["pocketfm", "pratilipi"]
        else:
            platforms = [hint] if hint else (await get_bot_setting("pm_platforms", None) or ["pocketfm", "pratilipi"])
        cands = await suggest(text, min_score=0.5, platforms=platforms)
        if not cands:
            msg = (
                f"❌ No story found for **{shown}**.\n"
                "Please type the full, correct name or send the story link.\n"
                "Or add it by hand: /addstory Name | episodes | language"
            )
            from utils.platforms import NAMES
            msg += "\n\nSearched on: " + ", ".join(NAMES[p] for p in platforms)
            if LAST_DIAG:
                msg += "\n\n[owner debug]\n" + "\n".join(LAST_DIAG[-14:])
            await status.edit_text(msg)
            return

        await status.delete()
        await present(client, message, text, cands, is_owner_pm=True, show_platform=len(platforms) > 1)

    except Exception:
        log.exception("handle_text failed for query %r", text)
        await message.reply_text("⚠️ Something went wrong. Please try again in a moment.")


# ---------------------------------------------------------------- group search (story names only)
_SEEN_GROUPS: set[int] = set()
_RECENT: dict[tuple[int, str], float] = {}     # same name in the same group within a few seconds = one search
_PENDING: dict[int, int] = {}                  # searches of one person that are waiting / running
DUPLICATE_WINDOW = 15
MAX_PENDING_PER_USER = 4


async def _delete_later(msg: Message, seconds: int):
    await asyncio.sleep(seconds)
    try:
        await msg.delete()
    except Exception:
        pass


async def _typing(client: Client, chat_id: int, stop: asyncio.Event):
    """Shows 'typing...' while we look silently, so normal chat never gets a 'Searching' message."""
    while not stop.is_set():
        try:
            await client.send_chat_action(chat_id, ChatAction.TYPING)
        except Exception:
            return
        try:
            await asyncio.wait_for(stop.wait(), 4)
        except asyncio.TimeoutError:
            pass


@Client.on_message(filters.group & filters.text & ~filters.command(ALL_COMMANDS) & ~filters.bot)
async def handle_group_text(client: Client, message: Message):
    """Decides in a blink whether this is a story search and hands it to the job queue.
    It never waits for the search itself, so every message gets looked at - in every group, at the same time."""
    if not message.from_user:
        return
    text = (message.text or "").strip()
    chat_id = message.chat.id
    user_id = message.from_user.id
    link_plat = link_platform(text)
    is_link = link_plat is not None
    hint = None
    if not is_link:
        hint, clean = extract_hint(text)          # "My possessive saiyaan pratilipi fm story" -> Pratilipi FM, "My possessive saiyaan"
        if hint:
            if not clean:
                return
            text = clean

    # --- cheap checks first (no database, no web) ---
    if not is_link and (len(text) < 3 or len(text) > 60 or "\n" in text):
        return
    replied = message.reply_to_message
    replied_to_other = bool(replied and replied.from_user and not replied.from_user.is_bot)

    if chat_id not in _SEEN_GROUPS:       # lets the Mini App settings list this group
        _SEEN_GROUPS.add(chat_id)
        try:
            await register_group(chat_id, message.chat.title)
        except Exception:
            pass
    settings = await get_group_settings(chat_id)
    if not settings["enabled"]:
        return
    platforms = enabled_platforms(settings)               # this group's platforms only -> less load
    wanted = link_plat if link_plat in NAMES else hint      # a "short" link may belong to any enabled platform
    if not platforms or (wanted and wanted not in platforms):
        return                                    # that platform is switched off in this group
    if wanted:
        platforms = [wanted]

    # --- decide: is this really a story search? ---
    known_key = None if is_link else await known_story_key(text, platforms=platforms)   # instant: a title we already know
    if known_key:
        mode = "known"
    elif is_link:
        mode = "link"
    elif (hint or looks_like_story_query(text, replied_to_other)) and group_search_allowed(chat_id):   # naming a platform = clear intent
        mode = "unknown"       # looks like a title we haven't seen: verify silently on the web
    else:
        return                 # normal chat -> the bot stays completely quiet

    now = time.time()
    dupe = (chat_id, text.lower())
    if now - _RECENT.get(dupe, 0) < DUPLICATE_WINDOW:      # the very same name just asked in this group
        return
    _RECENT[dupe] = now
    if len(_RECENT) > 2000:
        for k in [k for k, t in _RECENT.items() if now - t > 120]:
            _RECENT.pop(k, None)

    if _PENDING.get(user_id, 0) >= MAX_PENDING_PER_USER:   # one person cannot flood the queue
        return
    _PENDING[user_id] = _PENDING.get(user_id, 0) + 1

    if not jobs.submit(_group_job, client, message, text, mode, settings, user_id, platforms, timeout=75):
        _PENDING[user_id] -= 1                             # queue completely full (very rare)


async def _group_job(client: Client, message: Message, text: str, mode: str, settings: dict, user_id: int,
                     platforms: list[str]):
    chat_id = message.chat.id
    log.info("Group search (%s) in %s from %s: %r", mode, chat_id, user_id, text)
    shown = text if len(text) <= 60 else text[:57] + "..."
    status = None
    stop = asyncio.Event()
    typing_task = None
    try:
        if mode in ("known", "link"):
            # a real story search -> now it is fine to show "Searching..."
            status = await message.reply_text(f"🔍 Searching **{shown}** ...")
        else:
            typing_task = asyncio.create_task(_typing(client, chat_id, stop))

        # unknown names must match strongly, so normal words never produce a list
        cands = await suggest(text, min_score=0.8 if mode == "unknown" else 0.6, platforms=platforms)

        if not cands:
            if status:  # only a real search (known name / link) is allowed to answer "not found"
                await status.edit_text("❌ Story not found. Please type the full, correct name.")
                asyncio.create_task(_delete_later(status, 10))
            return

        kind, sent, _ = await present(client, message, text, cands, show_platform=len(platforms) > 1)
        if status:
            await status.delete()
            status = None
        if kind == "card" and settings["reactions"]:   # random emoji reaction on the message that found the story
            try:
                await message.react(random_reaction())
            except Exception as e:                     # the group may not allow that emoji / reactions
                log.debug("reaction failed: %r", e)
        if sent and settings["delete_after"]:
            await schedule_delete(chat_id, [sent.id], settings["delete_after"])
    except asyncio.CancelledError:                     # took too long
        if status:
            try:
                await status.edit_text("⌛ This is taking too long. Please try again.")
                asyncio.create_task(_delete_later(status, 10))
            except Exception:
                pass
        raise
    except Exception:
        log.exception("group search failed for %r", text)
        if status:
            try:
                await status.edit_text("⚠️ Something went wrong. Please try again.")
                asyncio.create_task(_delete_later(status, 10))
            except Exception:
                pass
    finally:
        stop.set()
        if typing_task:
            typing_task.cancel()
        _PENDING[user_id] = max(0, _PENDING.get(user_id, 1) - 1)


# ---------------------------------------------------------------- owner: extra episodes
@Client.on_callback_query(filters.regex(r"^set_extra:"))
async def set_extra_cb(client: Client, query: CallbackQuery):
    if query.from_user.id != ADMIN:
        await query.answer("Only the owner can change this.", show_alert=True)
        return
    key = query.data.split(":", 1)[1]
    story = await get_story_by_key(key)
    if not story:
        await query.answer("Story not found.", show_alert=True)
        return
    WAITING_EXTRA_ADMIN[ADMIN] = key
    await query.message.reply_text(f"Send the number of Extra Episodes for **{story['title']}**:")
    await query.answer()
