"""Search that answers with SUGGESTIONS: every matching story (other language versions, similar names), labelled with its language.
One clear winner -> the card straight away; several -> a button list 'Title (Language)'."""
import asyncio
import logging
import time
from collections import OrderedDict

from pyrogram import Client
from pyrogram.types import InlineKeyboardMarkup, Message

from database.mongo import (
    get_story_by_key, get_story_by_url, save_story, save_discovered, mark_user_fetched, key_for,
)
from utils.buttons import btn
from utils.groupfilter import scored_titles, invalidate_titles
from utils import pocketfm as P
from utils import jobs
from utils.pocketfm import search_candidates, complete_story, INDIC_RE, LAST_DIAG
from utils import pratilipi
from utils.platforms import story_platform, TAGS
from utils.cards import send_story_card

log = logging.getLogger("suggest")

MAX_BUTTONS = 10
# stories shown in a list that are not saved yet (kept for a while so a tap can use them)
PICK_CACHE: "OrderedDict[str, dict]" = OrderedDict()
PICK_TTL = 3 * 3600


def _remember(key: str, story: dict, alias: str):
    light = {k: v for k, v in story.items() if k != "_page"}      # the downloaded page is big - never keep it in the cache
    PICK_CACHE[key] = {"story": light, "alias": alias, "ts": time.time()}
    PICK_CACHE.move_to_end(key)
    while len(PICK_CACHE) > 600:
        PICK_CACHE.popitem(last=False)


def label(story: dict, show_platform: bool = False) -> str:
    title = (story.get("title") or "Story")[:46]
    lang = story.get("language")
    text = f"{title} ({lang})" if lang else title
    return f"{text} · {TAGS.get(story_platform(story), '')}" if show_platform else text


P.CACHE_LOOKUP = get_story_by_url          # shows we already stored need no web request while checking candidates


def _rank(cands: list[dict], wants_hindi: bool) -> list[dict]:
    for c in cands:
        if wants_hindi and c["story"].get("language") == "Hindi":
            c["score"] += 0.03                       # typed in Hindi -> Hindi versions first
        c["title"] = c["story"].get("title", "")
        c["language"] = c["story"].get("language", "")
    cands.sort(key=lambda c: (round(c["score"] * 20) / 20, c["story"].get("plays_n", 0.0)), reverse=True)
    return cands[:MAX_BUTTONS]


async def _web(query: str, platforms: list[str], min_score: float) -> list[dict]:
    jobs_ = []
    if "pocketfm" in platforms:
        jobs_.append(search_candidates(query, min_score=min_score, limit=MAX_BUTTONS + 2))
    if "pratilipi" in platforms:
        jobs_.append(pratilipi.search_candidates(query, min_score=min_score, limit=MAX_BUTTONS + 2))
    out = []
    for res in await asyncio.gather(*jobs_, return_exceptions=True):   # one platform failing never hides the other
        if isinstance(res, Exception):
            log.warning("platform search failed: %r", res)
            LAST_DIAG.append(f"search failed ({type(res).__name__})")
        else:
            out.extend(res)
    return out


async def suggest(query: str, min_score: float = 0.5, web: bool = True,
                  platforms: list[str] | None = None) -> list[dict]:
    """-> [{'key','title','language','score','story'}] best first.

    Only the given platforms are searched (a group enables the ones it wants -> less load).
    1. what we already know is answered at once (no web at all) when it is enough:
       two or more good matches (a list), or one exact match (the card);
    2. otherwise the web is searched (engines in parallel, stops at 2 good matches);
    3. after an instant answer, other language versions are looked up quietly in the background for next time."""
    platforms = platforms or ["pocketfm"]
    wants_hindi = bool(INDIC_RE.search(query))
    scored = await scored_titles(query, min_score, MAX_BUTTONS + 2, platforms)
    docs = await asyncio.gather(*(get_story_by_key(k) for k, _ in scored))
    local = {k: {"key": k, "story": d, "score": sc, "web": False}
             for (k, sc), d in zip(scored, docs) if d and story_platform(d) in platforms}

    good = [c for c in local.values() if c["score"] >= 0.6]
    exact = [c for c in local.values() if c["score"] >= 0.9]
    if len(good) >= 2 or (exact and len(good) == 1):
        if web and "pocketfm" in platforms:
            schedule_discovery(query)
        return _rank(list(local.values()), wants_hindi)

    out = dict(local)
    if web:
        for st in await _web(query, platforms, min_score):
            key = key_for(st)
            if key not in out:
                out[key] = {"key": key, "story": st, "score": st.get("score", 0.5), "web": True}
    return _rank(list(out.values()), wants_hindi)


# ---------------------------------------------------------------- quiet discovery of other versions
_DISCOVERED: dict[str, float] = {}
_DISC_SEM = asyncio.Semaphore(1)


def schedule_discovery(query: str):
    """Look for other language versions / similar stories after the user already has an answer, and keep them,
    so the next search shows a list at once. Runs only when the bot is not busy and at most once per name per 6 h."""
    key = " ".join(query.lower().split())
    if not key or time.time() - _DISCOVERED.get(key, 0) < 6 * 3600:
        return
    _DISCOVERED[key] = time.time()
    asyncio.create_task(_discover(query))


async def _discover(query: str):
    async with _DISC_SEM:
        for _ in range(12):                          # wait (up to ~1 min) for a quiet moment
            if jobs.idle():
                break
            await asyncio.sleep(5)
        else:
            return
        try:
            found = await search_candidates(query, min_score=0.7, limit=6)
            for st in found:
                if await get_story_by_url(st.get("url", "")):
                    continue
                if not jobs.idle():
                    break
                await save_discovered(await complete_story(st))
            invalidate_titles()
        except Exception:
            log.exception("background discovery failed for %r", query)


def is_clear_winner(cands: list[dict]) -> bool:
    if len(cands) == 1:
        return True
    return cands[0]["score"] >= 0.9 and cands[1]["score"] < 0.75


async def materialize(cand: dict, alias: str) -> dict:
    """Make sure the chosen story is saved (so Set Extra Episodes, groups and the Mini App can use it)."""
    story = cand["story"]
    if cand.get("web") or not story.get("_id"):
        story = await complete_story(story)          # list entries are only skimmed: read the full details now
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


def list_markup(cands: list[dict], alias: str, show_platform: bool = False) -> InlineKeyboardMarkup:
    rows = []
    for c in cands:
        _remember(c["key"], c["story"], alias)
        rows.append([btn(label(c["story"], show_platform), callback_data=f"pk:{c['key']}")])
    return InlineKeyboardMarkup(rows)


async def present(client: Client, message: Message, query: str, cands: list[dict], *,
                  is_owner_pm: bool = False, delete_after: int = 0, show_platform: bool = False):
    """Send the card (clear winner) or the suggestion list. Returns (kind, sent_message_or_None, story_or_None)."""
    if is_clear_winner(cands):
        story = await materialize(cands[0], query)
        card = await send_story_card(client, message.chat.id, story, is_admin=is_owner_pm, reply_to=message)
        return "card", card, story
    sent = await message.reply_text(list_message(query), reply_markup=list_markup(cands, query, show_platform))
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
