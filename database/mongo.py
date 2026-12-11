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


def story_key(title: str) -> str:
    # Short id for callback_data (Telegram limit is 64 bytes; Hindi titles exceed it)
    return hashlib.md5(title.strip().lower().encode("utf-8")).hexdigest()[:12]


async def get_cached_story(query: str):
    q = re.escape(query.strip())
    if not q:
        return None
    return await stories_col.find_one(
        {"title": {"$regex": f"^{q}$", "$options": "i"}}
    ) or await stories_col.find_one(
        {"title": {"$regex": q, "$options": "i"}}
    )


async def get_story_by_key(key: str):
    return await stories_col.find_one({"key": key})


def _next_refresh_ts() -> float:
    """Next auto-refresh: random 36-48 hours from now."""
    return time.time() + random.uniform(36, 48) * 3600


async def save_story(story: dict):
    story = dict(story)
    story["key"] = story_key(story["title"])
    story["next_refresh"] = _next_refresh_ts()
    extra = story.pop("extra_episodes", 0)  # never overwrite an extra-episodes value the admin already set
    await stories_col.update_one(
        {"key": story["key"]},
        {"$set": story, "$setOnInsert": {"extra_episodes": extra}},
        upsert=True,
    )


async def get_due_stories(limit: int = 5):
    now = time.time()
    cur = stories_col.find(
        {
            "url": {"$exists": True},
            "$or": [{"next_refresh": {"$lte": now}}, {"next_refresh": {"$exists": False}}],
        }
    ).limit(limit)
    return await cur.to_list(length=limit)


async def apply_refresh(old: dict, new: dict | None):
    """Store refreshed data (keeps admin's extra_episodes). On failure retry in ~3 hours."""
    if not new:
        await stories_col.update_one({"key": old["key"]}, {"$set": {"next_refresh": time.time() + 3 * 3600}})
        return None
    fields = {"next_refresh": _next_refresh_ts()}
    if new.get("total_episodes"):
        fields["total_episodes"] = new["total_episodes"]
    for k in ("language", "photo", "description"):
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
def _title_filter(q: str | None) -> dict:
    q = (q or "").strip()
    return {"title": {"$regex": re.escape(q), "$options": "i"}} if q else {}


async def count_stories(q: str | None = None) -> int:
    return await stories_col.count_documents(_title_filter(q))


async def list_stories(skip: int = 0, limit: int = 10, q: str | None = None):
    """Newest fetched stories first."""
    cur = stories_col.find(_title_filter(q)).sort("_id", -1).skip(skip).limit(limit)
    items = await cur.to_list(length=limit)
    for it in items:
        it["key"] = it.get("key") or story_key(it["title"])
    return items


async def ensure_keys():
    """Older saved stories may not have a short key yet -> add it once (safe to run on every start)."""
    async for doc in stories_col.find({"key": {"$exists": False}}, {"title": 1}):
        await stories_col.update_one({"_id": doc["_id"]}, {"$set": {"key": story_key(doc["title"])}})
    await stories_col.create_index("key")
