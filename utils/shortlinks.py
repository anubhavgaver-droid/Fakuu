"""Links copied from the Pocket FM / Pratilipi FM apps are usually SHORT links (xxx.app.link, xxx.onelink.me ...) or
episode links. This turns them into the real story page. Short links are asked twice: once like a link-preview crawler
(these pages carry the title / image of the shared story) and once like a browser (follows the redirect)."""
import logging
import re
import time

import aiohttp

from utils import pocketfm as P

log = logging.getLogger("shortlinks")

CRAWLER_UA = "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)"
SHORT_RE = re.compile(r"https?://(?:[a-z0-9-]+\.)*(?:app\.link|onelink\.me|bnc\.lt|page\.link|pfm\.link)/[^\s\"'<>)\]\\]+", re.I)
POCKET_EPISODE = re.compile(r"https?://(?:www\.)?pocketfm\.com/episode/[A-Za-z0-9_-]+", re.I)

_cache: dict[str, tuple[float, dict]] = {}


def short_links_in(text: str) -> list[str]:
    out = []
    for m in SHORT_RE.finditer(text or ""):
        u = m.group(0).rstrip(".,;:!?'\"")
        if u not in out:
            out.append(u)
    return out


async def inspect(session, url: str) -> dict:
    """{'pages': [(final_url, http_status, html), ...]} - the answers to a crawler request and to a browser request."""
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    pages = []
    for ua in (CRAWLER_UA, P.HEADERS["User-Agent"]):
        try:
            async with session.get(url, headers={"User-Agent": ua, "Accept-Language": "en-US,en;q=0.9,hi;q=0.8"},
                                   allow_redirects=True, timeout=aiohttp.ClientTimeout(total=15)) as r:
                body = await r.text(errors="ignore")
                pages.append((str(r.url), r.status, body[:600000]))
                P.LAST_DIAG.append(f"short link ({'crawler' if ua == CRAWLER_UA else 'browser'}): HTTP {r.status} -> {str(r.url)[:70]}")
        except Exception as e:
            P.LAST_DIAG.append(f"short link: failed ({type(e).__name__})")
    out = {"pages": pages}
    _cache[url] = (time.time(), out)
    if len(_cache) > 200:
        for k in [k for k, (t, _) in _cache.items() if time.time() - t > 600]:
            _cache.pop(k, None)
    return out


def all_text(info: dict) -> list[str]:
    """Every address and page text seen while following the link (escapes like \\/ and %2F are undone later)."""
    return [x for final, _, body in info["pages"] for x in (final, body)]


async def pocket_show_url(session, text: str) -> str | None:
    """Pocket FM: story link / episode link / short link -> the show page address (None = not a Pocket FM link)."""
    direct = P._first_show_url([text])
    if direct:
        return direct
    ep = POCKET_EPISODE.search(text or "")
    if ep:                                              # an episode page names the show it belongs to
        page = await P._get(session, ep.group(0), label="episode-page", timeout=15)
        if not page:
            page = await P._get(session, P.JINA + ep.group(0), label="episode-via-jina", timeout=35)
        return P._first_show_url([page]) if page else None
    for short in short_links_in(text):
        info = await inspect(session, short)
        url = P._first_show_url(all_text(info))
        if url:
            return url
        for _, _, body in info["pages"]:               # the shared page may link the show via its episode
            e = POCKET_EPISODE.search(body or "")
            if e:
                page = await P._get(session, e.group(0), label="episode-page", timeout=15)
                url = P._first_show_url([page]) if page else None
                if url:
                    return url
    return None
