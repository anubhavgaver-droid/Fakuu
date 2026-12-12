import asyncio
import html as _html
import logging
import os
import re
import time
from types import SimpleNamespace

import aiohttp

from pyrogram import Client
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo, Message

from info import MINI_APP_URL, BOT_TOKEN
from database.mongo import story_key, get_bot_setting, get_group_settings, set_group_setting
from utils import state

log = logging.getLogger("cards")

# every command the bot understands (used to keep commands away from the search / relay handlers)
ALL_COMMANDS = ["start", "end", "raw", "allstories", "stories", "viewall", "miniapp", "settings", "richcards", "setbutton"]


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


def keyboard_spec(story: dict, is_admin: bool = False, group: bool = False,
                  bot_username: str | None = None, group_btn: dict | None = None) -> list[list[dict]]:
    """Library-neutral button rows -> used for both normal and rich messages."""
    key = story.get("key") or story_key(story["title"])
    rows: list[list[dict]] = []
    listen = story.get("first_episode_url") or story.get("url")   # opens episode 1 at the source
    if group:
        if group_btn:   # this group's own button: shows the owner-chosen person's profile name
            rows.append([{"text": group_btn["text"], "url": group_btn["url"]}])
        else:
            rows.append([{"text": "Contact", "url": f"https://t.me/{bot_username}?start=contact_{key}"}])
        if MINI_APP_URL:
            rows.append([{"text": "Open Mini App", "url": f"https://t.me/{bot_username}?start=miniapp"}])
        if listen:
            rows.append([{"text": "▶ Listen Episode 1", "url": listen}])
    else:
        rows.append([{"text": "Contact", "callback_data": f"contact_story:{key}"}])
        if MINI_APP_URL:
            rows.append([{"text": "Open Mini App", "web_app": {"url": MINI_APP_URL}}])   # right under Contact
        if listen:
            rows.append([{"text": "▶ Listen Episode 1", "url": listen}])
        if is_admin:
            rows.append([{"text": "Set Extra Episodes", "callback_data": f"set_extra:{key}"}])
    return rows


def build_story_keyboard(story: dict, is_admin: bool = False, group: bool = False,
                         bot_username: str | None = None, group_btn: dict | None = None) -> InlineKeyboardMarkup:
    out = []
    for row in keyboard_spec(story, is_admin, group, bot_username, group_btn):
        btns = []
        for b in row:
            if "url" in b:
                btns.append(InlineKeyboardButton(b["text"], url=b["url"]))
            elif "web_app" in b:
                btns.append(InlineKeyboardButton(b["text"], web_app=WebAppInfo(url=b["web_app"]["url"])))
            else:
                btns.append(InlineKeyboardButton(b["text"], callback_data=b["callback_data"]))
        out.append(btns)
    return InlineKeyboardMarkup(out)


# ---------------------------------------------------------------- RICH MESSAGE card (Bot API 10.1+ sendRichMessage)
RICH_DEFAULT = os.environ.get("RICH_CARDS", "1").strip() not in ("0", "false", "off", "no")
_rich_cache = {"at": 0.0, "on": RICH_DEFAULT}


async def rich_enabled() -> bool:
    """The owner can flip this live with /richcards (stored in MongoDB); RICH_CARDS env sets the default."""
    if time.time() - _rich_cache["at"] > 30:
        try:
            _rich_cache["on"] = bool(await get_bot_setting("rich_cards", RICH_DEFAULT))
        except Exception:
            pass
        _rich_cache["at"] = time.time()
    return _rich_cache["on"]


def invalidate_rich_flag():
    _rich_cache["at"] = 0.0


def build_rich_html(story: dict) -> str:
    """Cover photo, heading, bordered table, and the synopsis in monospace inside a collapsible block."""
    e = _html.escape
    title = e(story["title"])
    native = story.get("native_title")
    regular = _num(story.get("total_episodes"))
    extra = _num(story.get("extra_episodes"))
    rows = [
        ("🗣 Language", story.get("language") or "N/A"),
        ("📊 Regular Episodes", regular or "N/A"),
        ("💡 Extra Episodes", extra),
        ("📊 Total Episodes", (regular + extra) or "N/A"),
        ("⏱ Avg. Duration", story.get("duration") or "N/A"),
        ("🏆 Plays", story.get("plays") or "N/A"),
        ("⭐ Rating", story.get("rating") or "N/A"),
        ("✍️ Author", story.get("author") or "N/A"),
        ("🎭 Genre", story.get("genre") or "N/A"),
        ("📌 Status", story.get("status") or "N/A"),
    ]
    table = "".join(f"<tr><td>{label}</td><td><b>{e(str(val))}</b></td></tr>" for label, val in rows)

    parts = []
    if story.get("photo"):
        parts.append(f'<img src="{e(story["photo"], quote=True)}"/>')
    parts.append(f"<h2>📖 {title}{' | ' + e(native) if native else ''}</h2>")
    parts.append(f"<table bordered striped>{table}</table>")
    desc = (story.get("description") or "").strip()
    if desc and desc != "Pocket FM Audio Story":
        desc = re.sub(r"[ \t]+", " ", desc)[:1800]
        parts.append(f"<details><summary>📖 Story summary</summary><pre>{e(desc)}</pre></details>")
    return "".join(parts)


class RichUnknownOutcome(Exception):
    """Timeout / 5xx: the message may or may not have been delivered -> never resend blindly."""


async def _send_rich(chat_id: int, story: dict, rows: list[list[dict]], reply_to_id: int | None):
    payload = {
        "chat_id": chat_id,
        "rich_message": {"html": build_rich_html(story)},
        "reply_markup": {"inline_keyboard": rows},
    }
    if reply_to_id:
        payload["reply_parameters"] = {"message_id": reply_to_id, "allow_sending_without_reply": True}
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendRichMessage"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=20)) as r:
                body = await r.json(content_type=None)
                status = r.status
    except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as ex:
        raise RichUnknownOutcome(repr(ex))
    if status >= 500:
        raise RichUnknownOutcome(f"HTTP {status}")
    if status == 429:
        wait = (body.get("parameters") or {}).get("retry_after", 3)
        await asyncio.sleep(min(int(wait), 10))
        raise RuntimeError("rate limited")
    if not body.get("ok"):
        raise RuntimeError(body.get("description", f"HTTP {status}"))   # definite failure -> safe to fall back
    return SimpleNamespace(id=body["result"]["message_id"])


async def group_button(client: Client, chat_id: int) -> dict | None:
    """The owner's per-group button {'text','url'}; the profile name is refreshed automatically every few hours."""
    st = await get_group_settings(chat_id)
    btn = st.get("button")
    if not btn:
        return None
    if time.time() - btn.get("updated", 0) > 6 * 3600 and not btn.get("custom_name"):
        ref = btn.get("username") or btn.get("user_id")
        try:
            u = await client.get_users(ref)
            name = profile_name(u)
            if name and name != btn["text"]:
                btn = {**btn, "text": name}
            btn = {**btn, "updated": time.time()}
            await set_group_setting(chat_id, "button", btn)
        except Exception:
            pass  # keep the old name
    return btn


def profile_name(u) -> str:
    name = " ".join(x for x in (getattr(u, "first_name", "") or "", getattr(u, "last_name", "") or "") if x).strip()
    return (name or getattr(u, "username", "") or "Contact")[:40]


async def send_story_card(client: Client, chat_id: int, story: dict, is_admin: bool = False,
                          reply_to: Message | None = None):
    group = chat_id < 0  # Telegram group / channel ids are negative
    bot_username = await get_bot_username(client) if group else None
    gbtn = await group_button(client, chat_id) if group else None

    if await rich_enabled():
        try:
            rows = keyboard_spec(story, is_admin, group, bot_username, gbtn)
            return await _send_rich(chat_id, story, rows, reply_to.id if reply_to is not None else None)
        except RichUnknownOutcome as ex:
            log.warning("rich card: delivery unknown (%s) - not resending", ex)
            return None
        except Exception as ex:
            log.warning("rich card failed (%s) - using the normal card", ex)

    keyboard = build_story_keyboard(story, is_admin=is_admin, group=group, bot_username=bot_username, group_btn=gbtn)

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
