import asyncio
import logging

from database.mongo import save_feed, story_key
from utils.pocketfm import fetch_feed, fetch_story_from_url

log = logging.getLogger("feed")

FEED_EVERY_HOURS = 6
TRENDING_TOP = 10      # "Top 10 Trending"
PER_SECTION = 12       # new / completed rows


async def refresh_feed_once() -> int:
    """Read Pocket FM's public shows page, fetch every listed story's details and store them
    with their section + rank (trending / new / completed)."""
    feed = await fetch_feed(limit_per_section=PER_SECTION)
    plan = {
        "trending": feed.get("trending", [])[:TRENDING_TOP],
        "new": feed.get("new", [])[:PER_SECTION],
        "completed": feed.get("completed", [])[:PER_SECTION],
    }
    # banner = Pocket FM's own hero carousel if present, else the top trending titles
    plan["banner"] = (feed.get("hero") or feed.get("trending", []))[:6]

    entries: dict[str, dict] = {}
    cache: dict[str, dict | None] = {}  # url -> story, so a story listed twice is fetched once

    for section, items in plan.items():
        for rank, item in enumerate(items, start=1):
            url = item["url"]
            if url not in cache:
                cache[url] = await fetch_story_from_url(url, item.get("title", ""))
                await asyncio.sleep(1.0)  # be gentle
            story = cache[url]
            if not story:
                continue
            key = story_key(story["title"])
            e = entries.setdefault(key, {"story": story, "sections": {}})
            e["sections"][section] = rank

    if not entries or not any(e["sections"].get("trending") for e in entries.values()):
        log.warning("Feed refresh found no trending stories - keeping the old data")
        return 0
    await save_feed(entries)
    log.info("Feed refreshed: %s stories", len(entries))
    return len(entries)


async def feed_loop():
    await asyncio.sleep(90)  # let the bot finish starting
    while True:
        try:
            await refresh_feed_once()
        except Exception:
            log.exception("feed refresh failed")
        await asyncio.sleep(FEED_EVERY_HOURS * 3600)
