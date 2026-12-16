import asyncio
import logging
import time

from pyrogram import Client, filters
from pyrogram.types import InlineKeyboardMarkup, CallbackQuery, Message

from info import OWNER
from database.mongo import (
    get_group_settings, set_group_setting, set_bot_setting, register_group,
)
from utils.buttons import btn
from utils.perms import can_manage
from utils.cards import rich_enabled, invalidate_rich_flag, profile_name
from utils import showindex, apiprobe, apify, pratilipi, shortlinks
from utils.platforms import NAMES

log = logging.getLogger("settings")

DELAYS = [(0, "Off"), (60, "1 min"), (120, "2 min"), (300, "5 min"), (600, "10 min"), (3600, "1 hour")]
COLORS = ["default", "success", "primary", "danger"]
COLOR_NAMES = {"default": "Default", "success": "🟢 Green", "primary": "🔵 Blue", "danger": "🔴 Red"}


def _is_owner(user_id: int | None) -> bool:
    return user_id == OWNER          # the bot owner: global commands (/richcards, /index, /probe, /addstory)


def _label(secs: int) -> str:
    return dict(DELAYS).get(secs, f"{secs}s")


def _onoff(v: bool) -> str:
    return "ON" if v else "OFF"


async def _panel(chat_id: int):
    st = await get_group_settings(chat_id)
    btn_ = st.get("button")
    text = (
        "⚙️ **Group Settings**\n\n"
        f"🗑 Auto-delete found stories: **{_label(st['delete_after'])}**\n"
        f"🔍 Story search: **{_onoff(st['enabled'])}**\n"
        f"📻 Platforms: Pocket FM {'✅' if st['pf_pocketfm'] else '❌'}  ·  Pratilipi FM {'✅' if st['pf_pratilipi'] else '❌'}\n"
        f"📱 Mini App button: **{_onoff(st['btn_miniapp'])}**\n"
        f"▶️ Listen Episode 1 button: **{_onoff(st['btn_listen'])}**\n"
        f"😀 Random reaction on found stories: **{_onoff(st['reactions'])}**\n"
        f"🎨 Story button colour: **{COLOR_NAMES.get(st['btn_style'], 'Default')}**\n"
        f"👤 Story button: **{btn_['text'] if btn_ else 'default (Contact)'}**\n\n"
        "Change the person on the button with /setbutton @username"
    )

    def delay_btn(s, n):
        return btn(n, callback_data=f"gs:d:{s}", style="success" if st["delete_after"] == s else None)

    def toggle(label, on, cb):
        return btn(f"{label}: {_onoff(on)}", callback_data=cb, style="success" if on else "danger")

    rows = [
        [delay_btn(s, n) for s, n in DELAYS[:3]],
        [delay_btn(s, n) for s, n in DELAYS[3:]],
        [toggle("Story search", st["enabled"], "gs:t")],
        [toggle("Pocket FM", st["pf_pocketfm"], "gs:a"), toggle("Pratilipi FM", st["pf_pratilipi"], "gs:b")],
        [toggle("Mini App button", st["btn_miniapp"], "gs:m"), toggle("Listen button", st["btn_listen"], "gs:l")],
        [toggle("Reactions", st["reactions"], "gs:r"),
         btn(f"Colour: {COLOR_NAMES.get(st['btn_style'], 'Default')}", callback_data="gs:c",
             style=st["btn_style"] if st["btn_style"] in ("success", "primary", "danger") else None)],
    ]
    return text, InlineKeyboardMarkup(rows)


@Client.on_message(filters.command("settings"))
async def settings_cmd(client: Client, message: Message):
    uid = message.from_user.id if message.from_user else None
    if message.chat.id > 0:
        if uid:
            await message.reply_text("Use /settings inside a group where I am a member.")
        return
    if not await can_manage(client, message.chat.id, uid):
        return                                   # silent for everyone else
    await register_group(message.chat.id, message.chat.title)
    text, markup = await _panel(message.chat.id)
    await message.reply_text(text, reply_markup=markup)


@Client.on_callback_query(filters.regex(r"^gs:"))
async def settings_cb(client: Client, query: CallbackQuery):
    chat_id = query.message.chat.id
    if not await can_manage(client, chat_id, query.from_user.id):
        await query.answer("Only the group owner or the person who added me can change this.", show_alert=True)
        return
    parts = query.data.split(":")
    st = await get_group_settings(chat_id)
    kind = parts[1]
    if kind == "d":
        await set_group_setting(chat_id, "delete_after", int(parts[2]))
    elif kind in ("a", "b"):
        field = "pf_pocketfm" if kind == "a" else "pf_pratilipi"
        other = "pf_pratilipi" if kind == "a" else "pf_pocketfm"
        if st[field] and not st[other]:          # turning off the only platform -> nothing could be searched
            await query.answer("Keep at least one platform ON (or switch Story search OFF).", show_alert=True)
            return
        await set_group_setting(chat_id, field, not st[field])
    elif kind in ("t", "m", "l", "r"):
        field = {"t": "enabled", "m": "btn_miniapp", "l": "btn_listen", "r": "reactions"}[kind]
        await set_group_setting(chat_id, field, not st[field])
    elif kind == "c":
        nxt = COLORS[(COLORS.index(st["btn_style"]) + 1) % len(COLORS)] if st["btn_style"] in COLORS else "success"
        await set_group_setting(chat_id, "btn_style", nxt)
    text, markup = await _panel(chat_id)
    try:
        await query.message.edit_text(text, reply_markup=markup)
    except Exception:
        pass
    await query.answer("Saved")


# ---------------------------------------------------------------- per-group story button
HELP_SETBUTTON = (
    "**Set this group's story button**\n\n"
    "/setbutton @username\n"
    "/setbutton 123456789  (Telegram ID)\n"
    "or reply to a person's message with /setbutton\n"
    "/setbutton off - back to the default Contact button\n\n"
    "The button shows that person's profile name and opens their profile."
)


@Client.on_message(filters.command("setbutton"))
async def setbutton_cmd(client: Client, message: Message):
    if not message.from_user:
        return
    if message.chat.id > 0:
        if _is_owner(message.from_user.id):
            await message.reply_text("Run /setbutton inside the group you want to set it for.")
        return
    if not await can_manage(client, message.chat.id, message.from_user.id):
        return
    chat_id = message.chat.id
    await register_group(chat_id, message.chat.title)
    args = message.command[1:]

    if args and args[0].lower() in ("off", "remove", "reset", "default"):
        await set_group_setting(chat_id, "button", None)
        await message.reply_text("✅ Story button reset to the default **Contact** button.")
        return

    user = None
    custom_name = " ".join(args[1:]).strip()[:40]   # optional: /setbutton 123456 Display Name
    replied = message.reply_to_message
    if not args and replied and replied.from_user:
        user = replied.from_user
    elif args:
        target = args[0].lstrip("@")
        try:
            user = await client.get_users(int(target) if target.lstrip("-").isdigit() else target)
        except Exception as e:
            log.info("get_users(%s) failed: %r", target, e)
    else:
        await message.reply_text(HELP_SETBUTTON)
        return

    if user is None:
        # a numeric ID the bot has never seen can still work if the owner supplies the name
        if args and args[0].lstrip("-").isdigit() and custom_name:
            btn = {"text": custom_name, "url": f"tg://user?id={args[0]}", "user_id": int(args[0]),
                   "username": None, "custom_name": True, "updated": time.time()}
        else:
            await message.reply_text(
                "❌ I can't find that user.\n\n"
                "Use their @username, or reply to their message with /setbutton.\n"
                "For a Telegram ID I haven't seen yet, add a name: /setbutton 123456789 Name"
            )
            return
    else:
        name = custom_name or profile_name(user)
        url = f"https://t.me/{user.username}" if getattr(user, "username", None) else f"tg://user?id={user.id}"
        btn = {"text": name, "url": url, "user_id": user.id, "username": getattr(user, "username", None),
               "custom_name": bool(custom_name), "updated": time.time()}

    await set_group_setting(chat_id, "button", btn)
    await message.reply_text(
        f"✅ Story button for this group is now **{btn['text']}**.\n"
        "It will appear under every story card here. Change it anytime with /setbutton."
    )


# ---------------------------------------------------------------- rich cards switch
@Client.on_message(filters.command("richcards"))
async def richcards_cmd(client: Client, message: Message):
    """Owner: switch the Rich Message card on/off without redeploying."""
    if not message.from_user or not _is_owner(message.from_user.id):
        return
    arg = message.command[1].lower() if len(message.command) > 1 else ""
    if arg in ("on", "off"):
        await set_bot_setting("rich_cards", arg == "on")
        invalidate_rich_flag()
    state = "ON ✅" if await rich_enabled() else "OFF ❌"
    await message.reply_text(
        f"Rich Message cards: **{state}**\n\n"
        "/richcards on - bordered table card (Telegram rich message)\n"
        "/richcards off - classic card"
    )


@Client.on_message(filters.command("index"))
async def index_cmd(client: Client, message: Message):
    """Owner: how many shows the bot knows by name. `/index refresh` re-reads Pocket FM's sitemap now."""
    if not message.from_user or not _is_owner(message.from_user.id):
        return
    if len(message.command) > 1 and message.command[1].lower() == "refresh":
        asyncio.create_task(showindex.run_sitemap_once())
        await message.reply_text("🔄 Reading the sitemap in the background. Check /index again in a few minutes.")
        return
    await message.reply_text("📚 **Show index**\n\n" + await showindex.stats() + "\n\n/index refresh - read the sitemap now")


@Client.on_message(filters.command("probe"))
async def probe_cmd(client: Client, message: Message):
    """Owner: look for the search API behind Pocket FM's website using a real story name, and start using it."""
    if not message.from_user or not _is_owner(message.from_user.id):
        return
    arg = " ".join(message.command[1:]).strip()
    if arg.lower() == "off":
        await set_bot_setting("search_api", "")
        await message.reply_text("✅ Pocket FM search API switched off.")
        return
    if not arg:
        await message.reply_text("Usage: /probe story name\nExample: /probe Khamosh Baazigar\n/probe off - stop using it")
        return
    wait = await message.reply_text("🔎 Checking Pocket FM's website search... this can take a minute.")
    report = await apiprobe.discover_and_save(arg)
    if len(report) > 3800:
        report = report[:3800] + "\n..."
    await wait.edit_text(report, disable_web_page_preview=True)


@Client.on_message(filters.command("apify"))
async def apify_cmd(client: Client, message: Message):
    """Owner: shows whether the paid last-resort search is on, and tests it with a name (/apify Story Name)."""
    if not message.from_user or not _is_owner(message.from_user.id):
        return
    name = " ".join(message.command[1:]).strip()
    if not apify.enabled():
        await message.reply_text(
            "💤 Last-resort search is **off**.\n\n"
            "Create a free account on apify.com, copy your API token, and add it on Render as the variable "
            "`APIFY_TOKEN`. It is used only when no other source finds a story."
        )
        return
    if not name:
        await message.reply_text(f"✅ Last-resort search is **on**.\n{apify.usage_text()}\n\nTest: /apify Story Name")
        return
    wait = await message.reply_text("🔎 Asking the service...")
    try:
        items = await apify.search_items(name, 6)
    except Exception as e:
        await wait.edit_text(f"❌ {e}")
        return
    lines = [f"• {it.get('title', '?')} | {it.get('plays', '-')} plays | {str(it.get('show_id') or it.get('entity_id'))[:12]}"
             for it in items[:6]]
    await wait.edit_text(f"Results for **{name}** ({len(items)}):\n" + ("\n".join(lines) or "nothing") + f"\n\n{apify.usage_text()}")


@Client.on_message(filters.command("platform"))
async def platform_cmd(client: Client, message: Message):
    """Owner: which platform(s) the owner's private searches use.  /platform pocketfm | pratilipi | both"""
    if not message.from_user or not _is_owner(message.from_user.id):
        return
    arg = message.command[1].lower() if len(message.command) > 1 else ""
    choices = {"pocketfm": ["pocketfm"], "pocket": ["pocketfm"], "pratilipi": ["pratilipi"], "both": ["pocketfm", "pratilipi"]}
    if arg in choices:
        await set_bot_setting("pm_platforms", choices[arg])
    from database.mongo import get_bot_setting
    cur = await get_bot_setting("pm_platforms", None) or ["pocketfm", "pratilipi"]
    await message.reply_text(
        "📻 **Platforms for your private searches:** " + ", ".join(NAMES[p] for p in cur) +
        "\n\n/platform pocketfm\n/platform pratilipi\n/platform both\n\n"
        "Groups choose their own platforms in /settings."
    )


@Client.on_message(filters.command("pratilipi"))
async def pratilipi_cmd(client: Client, message: Message):
    """Owner: test Pratilipi FM. /pratilipi <story link>  shows what could be read from the page;  /pratilipi <name>  searches."""
    if not message.from_user or not _is_owner(message.from_user.id):
        return
    arg = " ".join(message.command[1:]).strip()
    if not arg:
        await message.reply_text(
            "Usage:\n/pratilipi <story link> - shows what I can read from that page\n/pratilipi <story name> - searches by name\n\n"
            f"Known Pratilipi FM hosts: {', '.join(pratilipi.HOSTS)}\n(change with the PRATILIPI_HOSTS variable on Render)"
        )
        return
    wait = await message.reply_text("🔎 Looking...")
    from utils import pocketfm as P
    P.LAST_DIAG.clear()
    links = pratilipi.urls_in(arg)
    if links:
        story = await pratilipi.fetch_story(P.shared_session(), links[0], "")
        if not story:
            await wait.edit_text("❌ Couldn't read that page.\n" + "\n".join(P.LAST_DIAG[-8:]))
            return
        keys = ["title", "language", "total_episodes", "status", "plays", "rating", "author", "genre", "photo"]
        await wait.edit_text("✅ Read from the page:\n" + "\n".join(f"• {k}: {story.get(k) or '—'}" for k in keys), disable_web_page_preview=True)
        return
    cands = await pratilipi.search_candidates(arg, min_score=0.4, limit=6)
    lines = [f"• {c['title']} ({c.get('language') or '?'}) score {c['score']:.2f}" for c in cands]
    await wait.edit_text(f"Results for **{arg}**:\n" + ("\n".join(lines) or "nothing") + "\n\n" + "\n".join(P.LAST_DIAG[-8:]))


@Client.on_message(filters.command("link"))
async def link_cmd(client: Client, message: Message):
    """Owner: shows what happens to a pasted link - where it leads and what the bot could read from it."""
    if not message.from_user or not _is_owner(message.from_user.id):
        return
    arg = " ".join(message.command[1:]).strip()
    if not arg:
        await message.reply_text("Usage: /link <a link copied from the app>")
        return
    from utils import pocketfm as P
    P.LAST_DIAG.clear()
    wait = await message.reply_text("🔎 Following the link...")
    session = P.shared_session()
    lines = []
    for short in shortlinks.short_links_in(arg) or [arg.split()[0]]:
        info = await shortlinks.inspect(session, short)
        for final, status, body in info["pages"]:
            title = P._og(body[:200000], "og:title") or "—"
            lines.append(f"• HTTP {status} -> {final[:80]}\n   title: {title[:70]}")
        pocket = P._first_show_url(shortlinks.all_text(info))
        prat = [u for t in shortlinks.all_text(info) for u in pratilipi.urls_in(t)][:3]
        lines.append(f"Pocket FM story found: {pocket or 'no'}")
        lines.append(f"Pratilipi FM addresses found: {', '.join(prat) or 'no'}")
    await wait.edit_text("\n".join(lines)[:3800], disable_web_page_preview=True)
