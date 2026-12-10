from motor.motor_asyncio import AsyncIOMotorClient
from info import MONGO_URL, DB_NAME

client = AsyncIOMotorClient(MONGO_URL)
db = client[DB_NAME]

stories_col = db["pocketfm_stories"]
chats_col = db["active_chats"]


async def get_cached_story(query: str):
    q = query.strip()
    return await stories_col.find_one(
        {"title": {"$regex": f"^{q}$", "$options": "i"}}
    ) or await stories_col.find_one(
        {"title": {"$regex": q, "$options": "i"}}
    )


async def save_story(story: dict):
    await stories_col.update_one(
        {"title": story["title"]},
        {"$set": story},
        upsert=True,
    )


async def update_extra_episodes(title: str, extra: int):
    await stories_col.update_one(
        {"title": title},
        {"$set": {"extra_episodes": extra}},
    )


async def set_chat_session(user_id: int, story_title: str):
    await chats_col.update_one(
        {"user_id": user_id},
        {"$set": {"user_id": user_id, "story_title": story_title, "active": True}},
        upsert=True,
    )


async def get_chat_session(user_id: int):
    return await chats_col.find_one({"user_id": user_id, "active": True})
