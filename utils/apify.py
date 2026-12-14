"""Optional last-resort search through a third-party service (Apify actor 'pocket-fm-show-search').
It is only asked when everything else found nothing, because every result costs a little money.
Set APIFY_TOKEN on Render to switch it on. Only titles / show ids are used - no audio."""
import logging
import os
import re
import time

import aiohttp

from utils import pocketfm as P

log = logging.getLogger("apify")

TOKEN = os.environ.get("APIFY_TOKEN", "").strip()
ACTOR = os.environ.get("APIFY_ACTOR", "spider_studio~pocket-fm-show-search").strip()
DAILY_LIMIT = int(os.environ.get("APIFY_DAILY_LIMIT", "40"))      # paid searches per day (safety brake)
HEX40 = re.compile(r"[a-f0-9]{40}")

_usage = {"day": "", "n": 0}
_cache: dict[str, tuple[float, list[str]]] = {}


def enabled() -> bool:
    return bool(TOKEN)


def _take_budget() -> bool:
    today = time.strftime("%Y-%m-%d", time.gmtime())
    if _usage["day"] != today:
        _usage.update(day=today, n=0)
    if _usage["n"] >= DAILY_LIMIT:
        return False
    _usage["n"] += 1
    return True


def usage_text() -> str:
    return f"{_usage['n']}/{DAILY_LIMIT} paid searches used today" if enabled() else "APIFY_TOKEN is not set"


async def search_items(q: str, limit: int = 8) -> list[dict]:
    url = f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items"
    async with P.shared_session().post(
        url, params={"timeout": "60"}, json={"keywords": [q], "max_results": limit},
        headers={"Authorization": f"Bearer {TOKEN}"}, timeout=aiohttp.ClientTimeout(total=75),
    ) as r:
        if r.status not in (200, 201):
            raise RuntimeError(f"Apify HTTP {r.status}: {(await r.text())[:200]}")
        data = await r.json(content_type=None)
    return data if isinstance(data, list) else []


def urls_from_items(items: list[dict]) -> list[str]:
    urls = []
    for it in items:
        if it.get("success") is False or it.get("entity_type") not in (None, "show"):
            continue
        for k in ("show_id", "entity_id"):
            sid = str(it.get(k) or "").lower()
            if HEX40.fullmatch(sid):
                u = f"https://pocketfm.com/show/{sid}"
                if u not in urls:
                    urls.append(u)
                break
    return urls


async def lookup(q: str) -> list[str]:
    if not enabled():
        return []
    key = " ".join(q.lower().split())
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 24 * 3600:
        return hit[1]
    if not _take_budget():
        P.LAST_DIAG.append("apify: daily limit reached")
        return []
    try:
        urls = urls_from_items(await search_items(q))
    except Exception as e:
        log.warning("apify failed: %r", e)
        P.LAST_DIAG.append(f"apify: failed ({type(e).__name__})")
        return []
    P.LAST_DIAG.append(f"apify: {len(urls)} shows")
    _cache[key] = (time.time(), urls)
    return urls


if enabled():
    P.EXTRA_LOOKUP = lookup
