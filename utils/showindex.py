"""Local index of Pocket FM shows (slug + url) so that a typed name can be found even when search engines don't know it.

Sources:
  1. every show page the bot reads lists related shows -> harvested for free (flush_loop)
  2. Pocket FM's public sitemap, if it has one (sitemap_loop, tried weekly)
"""
import asyncio
import gzip
import logging
import re
import time

import aiohttp

from database.mongo import index_upsert, index_count, index_find
from utils import pocketfm as P

log = logging.getLogger("showindex")

STATE = {"last_run": 0.0, "last_result": "not run yet", "running": False}

ROOTS = [
    "https://pocketfm.com/robots.txt",
    "https://pocketfm.com/sitemap.xml",
    "https://pocketfm.com/sitemap_index.xml",
]
MAX_FILES = 80
MAX_SHOWS = 400_000
_CHILD = re.compile(r"https?://[^\s<>\"']+?(?:\.xml(?:\.gz)?|/sitemap[^\s<>\"']*)(?=[\s<\"']|$)", re.I)


# ---------------------------------------------------------------- lookup used by the search
async def lookup(q: str) -> list[str]:
    try:
        docs = await asyncio.wait_for(index_find(q), 3)     # a slow database must not slow the answer down
    except asyncio.TimeoutError:
        return []
    if not docs:
        return []
    scored = sorted(
        ((P.match_score(q, d["slug"].replace("-", " ")), d["url"]) for d in docs),
        key=lambda x: x[0], reverse=True,
    )
    return [u for sc, u in scored[:8] if sc >= 0.5]


P.INDEX_LOOKUP = lookup


# ---------------------------------------------------------------- 1) harvested links -> MongoDB
async def flush_pending():
    if not P.PENDING_LINKS:
        return 0
    batch, P.PENDING_LINKS[:] = P.PENDING_LINKS[:5000], P.PENDING_LINKS[5000:]
    uniq = {it["id"]: it for it in batch}
    await index_upsert(list(uniq.values()))
    return len(uniq)


async def flush_loop():
    while True:
        await asyncio.sleep(30)
        try:
            await flush_pending()
        except Exception:
            log.exception("index flush failed")


# ---------------------------------------------------------------- 2) sitemap
def parse_sitemap_text(text: str) -> tuple[list[dict], list[str]]:
    """-> (shows [{id,slug,url}], child sitemap urls). Works on XML and on plain text dumps."""
    text = P._normalize(text)
    shows, seen = [], set()
    for m in P.SHOW_RE.finditer(text):
        slug, sid = m.group(1), m.group(2).lower()
        if slug and sid not in seen:
            seen.add(sid)
            shows.append({"id": sid, "slug": slug.lower(), "url": f"https://pocketfm.com/show/{slug}/{sid}"})
    children = [u for u in dict.fromkeys(_CHILD.findall(text)) if "/show/" not in u]
    return shows, children


async def _fetch_text(session, url: str, via_jina: bool = False) -> str | None:
    target = (P.JINA + url) if via_jina else url
    try:
        async with session.get(target, timeout=aiohttp.ClientTimeout(total=90)) as r:
            if r.status != 200:
                return None
            raw = await r.read()
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw.decode("utf-8", "ignore")
    except Exception as e:
        log.info("sitemap fetch %s failed: %r", url, e)
        return None


async def run_sitemap_once() -> str:
    if STATE["running"]:
        return "already running"
    STATE["running"] = True
    files = shows_total = 0
    try:
        async with aiohttp.ClientSession(headers=P.HEADERS) as session:
            queue, visited = list(ROOTS), set()
            while queue and files < MAX_FILES and shows_total < MAX_SHOWS:
                url = queue.pop(0)
                if url in visited:
                    continue
                visited.add(url)
                text = await _fetch_text(session, url) or await _fetch_text(session, url, via_jina=True)
                if not text:
                    continue
                files += 1
                shows, children = parse_sitemap_text(text)
                if shows:
                    await index_upsert(shows)
                    shows_total += len(shows)
                queue.extend(c for c in children if c not in visited)
                await asyncio.sleep(1.0)
        result = f"{files} sitemap files read, {shows_total} shows indexed" if files else "no sitemap found"
    except Exception as e:
        log.exception("sitemap run failed")
        result = f"error: {e!r}"
    finally:
        STATE["running"] = False
    STATE.update(last_run=time.time(), last_result=result)
    log.info("Sitemap: %s", result)
    return result


async def sitemap_loop():
    await asyncio.sleep(120)
    while True:
        try:
            if await index_count() < 5000:      # nothing (or little) indexed yet -> try right away
                await run_sitemap_once()
        except Exception:
            log.exception("sitemap loop error")
        await asyncio.sleep(7 * 24 * 3600)      # then once a week


async def stats() -> str:
    n = await index_count()
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(STATE["last_run"])) if STATE["last_run"] else "never"
    return f"Indexed shows: {n}\nLast sitemap run: {when}\nResult: {STATE['last_result']}"
