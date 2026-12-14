import asyncio
import hashlib
import random
import re
import time

from motor.motor_asyncio import AsyncIOMotorClient

from info import MONGO_URL, DB_NAME

client = AsyncIOMotorClient(MONGO_URL)
db = client[DB_NAME]

stories_col = db["pocketfm_stories"]
chats_col = db["active_chats"]
relay_col = db["relay_map"]
groups_col = db["group_settings"]
delete_col = db["delete_queue"]
settings_col = db["bot_settings"]
index_col = db["show_index"]


def story_key(title: str) -> str:
    # Short id for callback_data (Telegram limit is 64 bytes; Hindi titles exceed it)
    return hashlib.md5(title.strip().lower().encode("utf-8")).hexdigest()[:12]


_ID_IN_URL = re.compile(r"/show/(?:[^/]+/)?([a-f0-9]{40})", re.I)


def key_for(story: dict) -> str:
    """Key of a story: the first 12 characters of Pocket FM's own show id (unique per show and per language version);
    stories added by hand (no url) fall back to a key made from the title."""
    if story.get("platform") == "pratilipi" and story.get("url"):
        return hashlib.md5(story["url"].split("?")[0].lower().encode("utf-8")).hexdigest()[:12]
    m = _ID_IN_URL.search(story.get("url") or "")
    return m.group(1).lower()[:12] if m else story_key(story["title"])


async def get_cached_story(query: str):
    q = re.escape(query.strip())
    if not q:
        return None
    for flt in (
        {"title": {"$regex": f"^{q}$", "$options": "i"}},      # exact title
        {"aliases": {"$regex": f"^{q}$", "$options": "i"}},    # a name people typed before for this story
        {"title": {"$regex": q, "$options": "i"}},             # part of a title
    ):
        doc = await stories_col.find_one(flt)
        if doc:
            return doc
    return None


async def get_story_by_url(url: str):
    return await stories_col.find_one({"url": url})


async def save_discovered(story: dict):
    """A story found while looking for something else (other language version ...). Hidden from 'All stories'
    (feed_only) until someone actually asks for it, but it makes the next search instant."""
    story = dict(story)
    story["key"] = key_for(story)
    for k in ("sections", "feed_only", "extra_episodes", "light", "_page", "score"):
        story.pop(k, None)
    await stories_col.update_one(
        {"key": story["key"]},
        {"$set": story, "$setOnInsert": {"extra_episodes": 0, "feed_only": True}},
        upsert=True,
    )


async def get_story_by_key(key: str):
    return await stories_col.find_one({"key": key})


def _next_refresh_ts() -> float:
    """Next auto-refresh: random 36-48 hours from now."""
    return time.time() + random.uniform(36, 48) * 3600


async def save_story(story: dict, alias: str | None = None):
    story = dict(story)
    existing = await stories_col.find_one({"url": story["url"]}, {"key": 1}) if story.get("url") else None
    story["key"] = (existing or {}).get("key") or key_for(story)   # keep the key an older record already has
    story["next_refresh"] = _next_refresh_ts()
    story["feed_only"] = False  # fetched for a user -> belongs in "All stories"
    extra = story.pop("extra_episodes", 0)  # never overwrite an extra-episodes value the owner already set
    update = {"$set": story, "$setOnInsert": {"extra_episodes": extra}}
    alias = re.sub(r"\s+", " ", (alias or "").strip().lower())
    if alias and alias != story["title"].strip().lower() and "pocketfm.com" not in alias and len(alias) <= 80:
        update["$addToSet"] = {"aliases": alias}   # e.g. "yakshini ek dayan" -> the show "Yakshini"
    await stories_col.update_one({"key": story["key"]}, update, upsert=True)


async def get_due_stories(limit: int = 5):
    now = time.time()
    cur = stories_col.find(
        {
            "url": {"$exists": True},
            "feed_only": {"$ne": True},
            "$or": [{"next_refresh": {"$lte": now}}, {"next_refresh": {"$exists": False}}],
        }
    ).limit(limit)
    return await cur.to_list(length=limit)


async def apply_refresh(old: dict, new: dict | None):
    """Store refreshed data (keeps the owner's extra_episodes). On failure retry in ~3 hours."""
    if not new:
        await stories_col.update_one({"key": old["key"]}, {"$set": {"next_refresh": time.time() + 3 * 3600}})
        return None
    fields = {"next_refresh": _next_refresh_ts()}
    if new.get("total_episodes"):
        fields["total_episodes"] = new["total_episodes"]
    for k in ("language", "photo", "description", "status", "plays", "plays_n", "rating", "author", "genre", "native_title", "first_episode_url", "duration"):
        if new.get(k):
            fields[k] = new[k]
    await stories_col.update_one({"key": old["key"]}, {"$set": fields})
    return fields


async def update_extra_episodes(key: str, extra: int):
    await stories_col.update_one({"key": key}, {"$set": {"extra_episodes": extra}})


async def set_chat_session(user_id: int, story_title: str):
    await chats_col.update_one(
        {"user_id": user_id},
        {"$set": {"user_id": user_id, "story_title": story_title, "active": True}},
        upsert=True,
    )


async def get_chat_session(user_id: int):
    return await chats_col.find_one({"user_id": user_id, "active": True})


async def end_chat_session(user_id: int):
    await chats_col.update_one({"user_id": user_id}, {"$set": {"active": False}})


async def map_admin_message(admin_msg_id: int, user_id: int):
    await relay_col.update_one(
        {"admin_msg_id": admin_msg_id},
        {"$set": {"admin_msg_id": admin_msg_id, "user_id": user_id}},
        upsert=True,
    )


async def get_relay_target(admin_msg_id: int):
    doc = await relay_col.find_one({"admin_msg_id": admin_msg_id})
    return doc["user_id"] if doc else None


# ---------------- browsing / mini app
SECTIONS = {
    # name: (extra filter, sort)
    "all": ({"feed_only": {"$ne": True}}, [("_id", -1)]),
    "banner": ({"sections.banner": {"$exists": True}}, [("sections.banner", 1)]),
    "trending": ({"sections.trending": {"$exists": True}}, [("sections.trending", 1)]),
    "new": ({"sections.new": {"$exists": True}}, [("sections.new", 1)]),
    "completed": ({"status": "Completed"}, [("plays_n", -1)]),
    "ongoing": ({"status": "Ongoing"}, [("_id", -1)]),
}


def _query(q: str | None, section: str | None):
    flt, sort = SECTIONS.get(section or "all", SECTIONS["all"])
    flt = dict(flt)
    q = (q or "").strip()
    if q:
        flt = {"$and": [flt, {"title": {"$regex": re.escape(q), "$options": "i"}}]}
    return flt, sort


async def count_stories(q: str | None = None, section: str | None = None) -> int:
    flt, _ = _query(q, section)
    return await stories_col.count_documents(flt)


async def list_stories(skip: int = 0, limit: int = 10, q: str | None = None, section: str | None = None):
    flt, sort = _query(q, section)
    cur = stories_col.find(flt).sort(sort).skip(skip).limit(limit)
    items = await cur.to_list(length=limit)
    for it in items:
        it["key"] = it.get("key") or story_key(it["title"])
    return items


async def ensure_keys():
    """Older saved stories may not have a short key yet -> add it once (safe to run on every start)."""
    async for doc in stories_col.find({"key": {"$exists": False}}, {"title": 1}):
        await stories_col.update_one({"_id": doc["_id"]}, {"$set": {"key": story_key(doc["title"])}})
    await stories_col.create_index("key")
    await stories_col.create_index("status")
    await stories_col.create_index("sections.trending")
    await stories_col.create_index("sections.new")
    await index_col.create_index("slug")


async def mark_user_fetched(key: str):
    await stories_col.update_one({"key": key, "feed_only": True}, {"$set": {"feed_only": False}})


async def all_titles(limit: int = 8000):
    """(key, name, platform) for every stored story title AND every alias people typed for it."""
    cur = stories_col.find({}, {"title": 1, "key": 1, "aliases": 1, "platform": 1}).limit(limit)
    out = []
    async for d in cur:
        key = d.get("key") or story_key(d["title"])
        plat = d.get("platform") or "pocketfm"
        out.append((key, d["title"], plat))
        out.extend((key, a, plat) for a in d.get("aliases", []))
    return out


# ---------------- Pocket FM feed (trending / new / completed)
async def save_feed(entries: dict[str, dict]):
    """entries: key -> {"story": {...}, "sections": {"trending": 3, "completed": 7}}"""
    keys = list(entries.keys())
    for key, e in entries.items():
        story = dict(e["story"])
        story["key"] = key
        story["sections"] = e["sections"]
        story["next_refresh"] = _next_refresh_ts()
        story.pop("extra_episodes", None)
        story.pop("feed_only", None)
        await stories_col.update_one(
            {"key": key},
            {"$set": story, "$setOnInsert": {"extra_episodes": 0, "feed_only": True}},
            upsert=True,
        )
    # stories that dropped out of every section: clear membership, delete the ones nobody asked for
    await stories_col.update_many({"key": {"$nin": keys}, "sections": {"$exists": True}}, {"$set": {"sections": {}}})
    await stories_col.delete_many({"feed_only": True, "sections": {}})


# ---------------- group settings + auto delete
DEFAULT_GROUP = {
    "delete_after": 0, "enabled": True, "button": None,
    "btn_miniapp": False,     # "Open Mini App" button under the card (off by default)
    "btn_listen": True,       # "Listen Episode 1" button
    "reactions": True,        # random emoji reaction on a message that found a story
    "btn_style": "success",   # colour of the Contact / group button: default | success | primary | danger
    "pf_pocketfm": True,      # platforms this group searches (fewer platforms = less load)
    "pf_pratilipi": False,
    "title": "", "added_by": None, "creator_id": None,
}


async def get_group_settings(chat_id: int) -> dict:
    doc = await groups_col.find_one({"chat_id": chat_id}) or {}
    return {**DEFAULT_GROUP, **{k: doc[k] for k in DEFAULT_GROUP if k in doc}}


async def set_group_setting(chat_id: int, field: str, value):
    await groups_col.update_one({"chat_id": chat_id}, {"$set": {"chat_id": chat_id, field: value}}, upsert=True)


async def add_delete_job(chat_id: int, message_ids: list[int], delay: int):
    await delete_col.insert_one({"chat_id": chat_id, "ids": message_ids, "due": time.time() + delay})


async def pop_due_delete_jobs(limit: int = 50):
    jobs = await delete_col.find({"due": {"$lte": time.time()}}).limit(limit).to_list(length=limit)
    if jobs:
        await delete_col.delete_many({"_id": {"$in": [j["_id"] for j in jobs]}})
    return jobs


# ---------------- global bot settings (e.g. rich cards on/off)
async def get_bot_setting(name: str, default=None):
    doc = await settings_col.find_one({"_id": "global"}) or {}
    return doc.get(name, default)


async def set_bot_setting(name: str, value):
    await settings_col.update_one({"_id": "global"}, {"$set": {name: value}}, upsert=True)


# ---------------- local index of every Pocket FM show we have ever seen (slug + url)
async def index_upsert(items: list[dict]):
    from pymongo import UpdateOne
    ops = [
        UpdateOne({"_id": it["id"]}, {"$set": {"slug": it["slug"], "url": it["url"], **({"title": it["title"]} if it.get("title") else {})}},
                  upsert=True)
        for it in items
    ]
    for i in range(0, len(ops), 1000):
        await index_col.bulk_write(ops[i:i + 1000], ordered=False)


async def index_count() -> int:
    return await index_col.estimated_document_count()


async def index_find(q: str) -> list[dict]:
    """Candidate shows for a typed name: exact slug, slug prefix, then word-based (typo tolerant) matches."""
    qs = re.sub(r"[^a-z0-9]+", "-", (q or "").lower()).strip("-")
    if not qs:
        return []

    async def run(flt: dict, n: int) -> list[dict]:
        return await index_col.find(flt).limit(n).to_list(length=n)

    words = [w for w in qs.split("-") if len(w) >= 3]
    jobs = [run({"slug": qs}, 50), run({"slug": {"$regex": f"^{re.escape(qs)}"}}, 100)]      # exact / starts with (indexed)
    if words:
        jobs.append(run({"slug": {"$regex": re.escape(max(words, key=len))}}, 200))           # longest word anywhere
        jobs.append(run({"slug": {"$regex": "|".join(re.escape(w[:4]) for w in words)}}, 200))  # typos: first 4 letters
    found: dict[str, dict] = {}
    for part in await asyncio.gather(*jobs):                                                   # all four at the same time
        for d in part:
            found.setdefault(d["_id"], d)
    return list(found.values())


# ---------------- groups the bot is in (for the Mini App settings screen)
async def register_group(chat_id: int, title: str):
    await groups_col.update_one({"chat_id": chat_id}, {"$set": {"chat_id": chat_id, "title": title or ""}}, upsert=True)


async def list_manageable_groups(user_id: int, is_owner: bool) -> list[dict]:
    flt = {"chat_id": {"$lt": 0}} if is_owner else {"chat_id": {"$lt": 0}, "$or": [{"added_by": user_id}, {"creator_id": user_id}]}
    out = []
    async for d in groups_col.find(flt).sort("title", 1).limit(200):
        out.append({"chat_id": d["chat_id"], **{k: d.get(k, v) for k, v in DEFAULT_GROUP.items()}})
    return out


async def user_manages_group(user_id: int, chat_id: int, is_owner: bool) -> bool:
    if is_owner:
        return True
    d = await groups_col.find_one({"chat_id": chat_id}) or {}
    return user_id in (d.get("added_by"), d.get("creator_id"))
