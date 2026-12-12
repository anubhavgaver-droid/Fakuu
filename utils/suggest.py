"""Search that answers with SUGGESTIONS: every matching story (other language versions, similar names), labelled with its language.
One clear winner -> the card straight away; several -> a button list 'Title (Language)'."""
import logging
import time
from collections import OrderedDict

from pyrogram import Client
from pyrogram.types import InlineKeyboardMarkup, Message

from database.mongo import get_story_by_key, save_story, mark_user_fetched, key_for
from utils.buttons import btn
from utils.groupfilter import scored_titles, invalidate_titles
from utils.pocketfm import search_candidates, INDIC_RE, LAST_DIAG
from utils.cards import send_story_card

log = logging.getLogger("suggest")

MAX_BUTTONS = 10
# stories shown in a list that are not saved yet (kept for a while so a tap can use them)
PICK_CACHE: "OrderedDict[str, dict]" = OrderedDict()
PICK_TTL = 3 * 3600


def _remember(key: str, story: dict, alias: str):
    PICK_CACHE[key] = {"story": story, "alias": alias, "ts": time.time()}
    PICK_CACHE.move_to_end(key)
    while len(PICK_CACHE) > 600:
        PICK_CACHE.popitem(last=False)


def label(story: dict) -> str:
    title = (story.get("title") or "Story")[:52]
    lang = story.get("language")
    return f"{title} ({lang})" if lang else title


async def suggest(query: str, min_score: float = 0.5, web: bool = True) -> list[dict]:
    """-> [{'key','title','language','score','story'}] best first.
    Known stories come first and instantly; the web is searched too unless we already know several good matches."""
    wants_hindi = bool(INDIC_RE.search(query))
    out: dict[str, dict] = {}

    for key, sc in await scored_titles(query, min_score, MAX_BUTTONS + 2):
        doc = await get_story_by_key(key)
        if doc:
            out[key] = {"key": key, "story": doc, "score": sc, "web": False}

    good_local = sum(1 for c in out.values() if c["score"] >= 0.6)
    if web and good_local < 4:
        for st in await search_candidates(query, min_score=min_score, limit=MAX_BUTTONS + 2):
            key = key_for(st)
            if key not in out:
                out[key] = {"key": key, "story": st, "score": st.get("score", 0.5), "web": True}

    cands = list(out.values())
    for c in cands:
        if wants_hindi and c["story"].get("language") == "Hindi":
            c["score"] += 0.03                       # typed in Hindi -> Hindi versions first
        c["title"] = c["story"].get("title", "")
        c["language"] = c["story"].get("language", "")
    cands.sort(key=lambda c: (round(c["score"] * 20) / 20, c["story"].get("plays_n", 0.0)), reverse=True)
    return cands[:MAX_BUTTONS]


def is_clear_winner(cands: list[dict]) -> bool:
    if len(cands) == 1:
        return True
    return cands[0]["score"] >= 0.9 and cands[1]["score"] < 0.75


async def materialize(cand: dict, alias: str) -> dict:
    """Make sure the chosen story is saved (so Set Extra Episodes, groups and the Mini App can use it)."""
    story = cand["story"]
    if cand.get("web") or not story.get("_id"):
        await save_story(story, alias=alias)
        invalidate_titles()
        saved = await get_story_by_key(key_for(story)) or await get_story_by_key(story.get("key", ""))
        return saved or story
    if story.get("feed_only"):
        await mark_user_fetched(story["key"])
    return story


def list_message(query: str) -> str:
    shown = query if len(query) <= 60 else query[:57] + "..."
    return f"🔎 **{shown}**\n\n📚 Choose your story to get started 👇"


def list_markup(cands: list[dict], alias: str) -> InlineKeyboardMarkup:
    rows = []
    for c in cands:
        _remember(c["key"], c["story"], alias)
        rows.append([btn(label(c["story"]), callback_data=f"pk:{c['key']}")])
    return InlineKeyboardMarkup(rows)


async def present(client: Client, message: Message, query: str, cands: list[dict], *,
                  is_owner_pm: bool = False, delete_after: int = 0):
    """Send the card (clear winner) or the suggestion list. Returns (kind, sent_message_or_None, story_or_None)."""
    if is_clear_winner(cands):
        story = await materialize(cands[0], query)
        card = await send_story_card(client, message.chat.id, story, is_admin=is_owner_pm, reply_to=message)
        return "card", card, story
    sent = await message.reply_text(list_message(query), reply_markup=list_markup(cands, query))
    return "list", sent, None


async def resolve_pick(key: str):
    """The tapped suggestion -> (story doc, was_unsaved)."""
    doc = await get_story_by_key(key)
    if doc:
        if doc.get("feed_only"):
            await mark_user_fetched(key)
        return doc
    entry = PICK_CACHE.get(key)
    if entry and time.time() - entry["ts"] < PICK_TTL:
        return await materialize({"story": entry["story"], "web": True}, entry["alias"])
    return None
