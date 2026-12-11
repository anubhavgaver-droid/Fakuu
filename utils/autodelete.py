import asyncio
import logging

from database.mongo import pop_due_delete_jobs, add_delete_job

log = logging.getLogger("autodelete")


async def schedule_delete(chat_id: int, message_ids: list[int], delay: int):
    """Persisted in MongoDB, so deletes still happen after a restart."""
    if delay and delay > 0 and message_ids:
        await add_delete_job(chat_id, message_ids, delay)


async def autodelete_loop(client):
    while True:
        try:
            for job in await pop_due_delete_jobs():
                try:
                    await client.delete_messages(job["chat_id"], job["ids"])
                except Exception as e:
                    log.warning("could not delete %s in %s: %r", job["ids"], job["chat_id"], e)
        except Exception:
            log.exception("autodelete loop error")
        await asyncio.sleep(10)
