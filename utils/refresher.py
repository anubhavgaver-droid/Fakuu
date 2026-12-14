import asyncio
import logging

from database.mongo import get_due_stories, apply_refresh
from utils.pocketfm import refresh_story as refresh_pocket
from utils.pratilipi import refresh_story as refresh_pratilipi

log = logging.getLogger("refresher")


async def refresh_loop():
    """Background job: every story is re-read from Pocket FM once every 36-48 hours
    (each story has its own random due time, so requests are spread out and survive restarts)."""
    await asyncio.sleep(60)  # let the bot start first
    while True:
        due = []
        try:
            due = await get_due_stories(5)
            for st in due:
                try:
                    new = await (refresh_pratilipi(st) if st.get("platform") == "pratilipi" else refresh_pocket(st))
                    fields = await apply_refresh(st, new)
                    if fields and fields.get("total_episodes") and fields["total_episodes"] != st.get("total_episodes"):
                        log.info("Updated %s: %s -> %s episodes", st.get("title"), st.get("total_episodes"), fields["total_episodes"])
                    elif not new:
                        log.warning("Refresh failed for %s (will retry in ~3h)", st.get("title"))
                except Exception:
                    log.exception("refresh failed for %s", st.get("title"))
                await asyncio.sleep(5)  # be gentle with Pocket FM
        except Exception:
            log.exception("refresh loop error")
        await asyncio.sleep(20 if due else 900)  # nothing due -> check again in 15 min
