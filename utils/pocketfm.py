import base64
import html
import json
import logging
import re
from urllib.parse import quote, unquote, urlparse, parse_qs

import aiohttp
from bs4 import BeautifulSoup

log = logging.getLogger("pocketfm")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,hi;q=0.8",
}

# Pocket FM show pages look like https://pocketfm.com/show/<40-char-hex-id>
# Real format: https://pocketfm.com/show/<slug>/<40-char-hex-id>  (slug optional in some links)
SHOW_RE = re.compile(
    r"(?:https?://(?:www\.)?pocketfm\.com)?/show/(?:([A-Za-z0-9_-]+)/)?([a-f0-9]{40})",
    re.I,
)


def _clean_ddg_href(href: str) -> str:
    # DuckDuckGo wraps results: //duckduckgo.com/l/?uddg=<urlencoded real url>
    if "uddg=" in href:
        qs = parse_qs(urlparse(href).query)
        if qs.get("uddg"):
            return unquote(qs["uddg"][0])
    return href


def _clean_bing_href(href: str) -> str:
    # Bing wraps results: bing.com/ck/a?...&u=a1<base64url of real url>
    if "bing.com/ck/a" in href:
        qs = parse_qs(urlparse(href).query)
        u = qs.get("u", [""])[0]
        if u.startswith("a1"):
            b = u[2:]
            b += "=" * (-len(b) % 4)
            try:
                return base64.urlsafe_b64decode(b).decode("utf-8", "ignore")
            except Exception:
                return href
    return href


def _normalize(text: str) -> str:
    # JSON embedded in HTML often escapes slashes: \/show\/ or \u002Fshow\u002F
    return text.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/")


def _all_show_urls(texts) -> list[str]:
    seen, out = set(), []
    for t in texts:
        for m in SHOW_RE.finditer(_normalize(t)):
            slug, sid = m.group(1), m.group(2).lower()
            if sid in seen:
                continue
            seen.add(sid)
            out.append(
                f"https://pocketfm.com/show/{slug}/{sid}" if slug else f"https://pocketfm.com/show/{sid}"
            )
    return out


def _first_show_url(texts) -> str | None:
    urls = _all_show_urls(texts)
    return urls[0] if urls else None


async def _get(session: aiohttp.ClientSession, url: str) -> str | None:
    try:
        async with session.get(url, allow_redirects=True) as resp:
            body = await resp.text() if resp.status == 200 else None
            log.info("GET %s -> %s (%s bytes)", url[:120], resp.status, len(body or ""))
            return body
    except Exception as e:
        log.warning("GET %s failed: %s", url[:120], e)
    return None


async def _find_show_url(session: aiohttp.ClientSession, q: str) -> str | None:
    # 1) Pocket FM's own search page (links to /show/<id> may be in HTML or embedded JSON)
    page = await _get(session, f"https://pocketfm.com/search?q={quote(q)}")
    if page:
        url = _first_show_url([page])
        log.info(
            "pocketfm search page: next_data=%s show_mentions=%s found=%s",
            "__NEXT_DATA__" in page, page.count("/show/"), url,
        )
        if url:
            return url

    # 2) DuckDuckGo
    page = await _get(session, f"https://html.duckduckgo.com/html/?q={quote(f'site:pocketfm.com/show {q}')}")
    if page:
        soup = BeautifulSoup(page, "html.parser")
        hrefs = [_clean_ddg_href(a.get("href", "")) for a in soup.find_all("a", href=True)]
        url = _first_show_url(hrefs)
        if url:
            return url

    # 3) Bing
    page = await _get(session, f"https://www.bing.com/search?q={quote(f'site:pocketfm.com/show {q}')}")
    if page:
        soup = BeautifulSoup(page, "html.parser")
        hrefs = [_clean_bing_href(a.get("href", "")) for a in soup.find_all("a", href=True)]
        url = _first_show_url(hrefs)
        if url:
            return url

    return None


async def search_pocketfm(query: str) -> dict | None:
    q = query.strip()
    if not q:
        return None

    timeout = aiohttp.ClientTimeout(total=10)
    async with aiohttp.ClientSession(headers=HEADERS, timeout=timeout) as session:
        # user may paste a Pocket FM link directly
        story_url = _first_show_url([q]) or await _find_show_url(session, q)
        if not story_url:
            log.warning("No Pocket FM show URL found for %r", q)
            return None

        page_html = await _get(session, story_url)
        if not page_html:
            return None

        soup = BeautifulSoup(page_html, "html.parser")

        og_title = soup.find("meta", property="og:title")
        og_image = soup.find("meta", property="og:image")
        og_desc = soup.find("meta", property="og:description")

        title = html.unescape(og_title["content"].strip()) if og_title and og_title.get("content") else q
        title = re.sub(r"\s*[-|]\s*Pocket FM.*$", "", title, flags=re.I).strip() or q

        photo = og_image["content"].strip() if og_image and og_image.get("content") else None
        description = (
            html.unescape(og_desc["content"].strip())
            if og_desc and og_desc.get("content")
            else "Pocket FM Audio Story"
        )

        total_episodes = 0
        ep_matches = re.findall(
            r'"(?:total_?episodes|episode_?count|episodes_?count|number_?of_?episodes|nepisodes|total_?stories)"\s*:\s*(\d+)',
            page_html,
            flags=re.I,
        )
        if ep_matches:
            total_episodes = max(int(x) for x in ep_matches)
        else:
            text_matches = re.findall(r"(\d+)\s*\+?\s*(?:Episodes?|एपिसोड)", soup.get_text(" "), flags=re.I)
            if text_matches:
                total_episodes = max(int(x) for x in text_matches)

        return {
            "title": title,
            "photo": photo,
            "description": description[:400],
            "total_episodes": total_episodes,
            "extra_episodes": 0,
            "url": story_url,
        }


async def debug_search(query: str) -> tuple[str, list[str]]:
    """Admin helper: returns (raw pocketfm search page, candidate show urls)."""
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(headers=HEADERS, timeout=timeout) as session:
        page = await _get(session, f"https://pocketfm.com/search?q={quote(query)}") or ""
    return page, _all_show_urls([page])
