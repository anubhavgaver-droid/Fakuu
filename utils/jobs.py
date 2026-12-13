"""A small work queue: every story search in every group becomes a job, a few workers take jobs one after another.
Nothing is skipped when many people search at the same time - the extra ones simply wait their turn (line by line)."""
import asyncio
import logging
import os

log = logging.getLogger("jobs")

WORKERS = max(1, int(os.environ.get("SEARCH_WORKERS", "4")))
QUEUE_LIMIT = 300

_q: asyncio.Queue | None = None
_tasks: list[asyncio.Task] = []
ACTIVE = 0


def start() -> list[asyncio.Task]:
    global _q
    _q = asyncio.Queue(maxsize=QUEUE_LIMIT)
    _tasks[:] = [asyncio.create_task(_worker(i)) for i in range(WORKERS)]
    return _tasks


async def _worker(n: int):
    global ACTIVE
    while True:
        fn, args, timeout = await _q.get()
        ACTIVE += 1
        try:
            await asyncio.wait_for(fn(*args), timeout)
        except asyncio.TimeoutError:
            log.warning("job %s timed out after %ss", getattr(fn, "__name__", fn), timeout)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("job failed")
        finally:
            ACTIVE -= 1
            _q.task_done()


def submit(fn, *args, timeout: int = 75) -> bool:
    """Queue a job. False only if the queue is completely full."""
    try:
        _q.put_nowait((fn, args, timeout))
        return True
    except (asyncio.QueueFull, AttributeError):
        return False


def waiting() -> int:
    return _q.qsize() if _q else 0


def idle() -> bool:
    return ACTIVE == 0 and waiting() == 0
