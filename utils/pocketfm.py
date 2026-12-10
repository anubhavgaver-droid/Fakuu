import base64
import html
import logging
import os
import re
from difflib import SequenceMatcher
from urllib.parse import quote, unquote, urlparse, parse_qs

import aiohttp
from bs4 import BeautifulSoup

log = logging.getLogger("pocketfm")

# Last search diagnostics (shown to the admin when a search fails)
LAST_DIAG: list[str] = []

# Optional: free key from https://serper.dev  -> set as env var SERPER_API_KEY on Render
SERPER_API_KEY = os.environ.get("SERPER_API_KEY", "").strip()

# Jina Reader fetches (and renders JavaScript for) a page from *its* servers, so it
# works even when Render's IP is blocked. Free, no key needed (rate limited).
JINA = "https://r.jina.ai/"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,hi;q=0.8",
}

# Real formats: https://pocketfm.com/show/<slug>/<40-hex-id>  or  /show/<40-hex-id>
SHOW_RE = re.compile(
    r"(?:https?://(?:www\.)?pocketfm\.com)?/show/(?:([A-Za-z0-9_-]+)/)?([a-f0-9]{40})",
    re.I,
)


# ---------------------------------------------------------------- helpers
def _clean_ddg_href(href: str) -> str:
    if "uddg=" in href:
        qs = parse_qs(urlparse(href).query)
        if qs.get("uddg"):
            return unquote(qs["uddg"][0])
    return href


def _clean_bing_href(href: str) -> str:
    if "bing.com/ck/a" in href:
        u = parse_qs(urlparse(href).query).get("u", [""])[0]
        if u.startswith("a1"):
            b = u[2:]
            b += "=" * (-len(b) % 4)
            try:
                return base64.urlsafe_b64decode(b).decode("utf-8", "ignore")
            except Exception:
                return href
    return href


def _normalize(text: str) -> str:
    # JSON in HTML escapes slashes (\/ , \u002F) and search engines percent-encode them
    return (
        text.replace("\\u002F", "/").replace("\\u002f", "/").replace("\\/", "/")
        .replace("%2F", "/").replace("%2f", "/")
    )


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


def _slugify(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-")


def _best_url(urls: list[str], q: str) -> str | None:
    if not urls:
        return None
    qs = _slugify(q)

    def score(u: str) -> float:
        parts = u.split("/show/")[-1].split("/")
        slug = parts[0] if len(parts) > 1 else ""
        return SequenceMatcher(None, qs, slug).ratio() if slug else 0.0

    return max(urls, key=score)


async def _get(session, url: str, label: str = "", timeout: int = 10) -> str | None:
    label = label or url[:50]
    try:
        async with session.get(url, allow_redirects=True, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            body = await resp.text() if resp.status == 200 else None
            log.info("GET %s -> %s (%s bytes)", url[:110], resp.status, len(body or ""))
            LAST_DIAG.append(f"{label}: HTTP {resp.status}")
            return body
    except Exception as e:
        log.warning("GET %s failed: %r", url[:110], e)
        LAST_DIAG.append(f"{label}: failed ({type(e).__name__})")
        return None


# ---------------------------------------------------------------- finding the show URL
async def _serper_search(session, q: str) -> str | None:
    try:
        async with session.post(
            "https://google.serper.dev/search",
            json={"q": f"{q} site:pocketfm.com"},
            headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as r:
            data = await r.json()
        links = [o.get("link", "") for o in data.get("organic", [])]
        url = _best_url(_all_show_urls(links), q)
        LAST_DIAG.append(f"serper: {len(links)} results, match={bool(url)}")
        return url
    except Exception as e:
        log.warning("serper failed: %r", e)
        LAST_DIAG.append(f"serper: failed ({type(e).__name__})")
        return None


async def _find_show_url(session, q: str) -> str | None:
    if SERPER_API_KEY:
        url = await _serper_search(session, q)
        if url:
            return url

    bq = quote(f"{q} pocketfm.com show audio series")
    sq = quote(f"{q} site:pocketfm.com")
    engines = [
        ("bing", f"https://www.bing.com/search?q={bq}", 10),
        ("mojeek", f"https://www.mojeek.com/search?q={quote(q + ' pocketfm audio series')}", 10),
        ("pocketfm-via-jina", f"{JINA}https://pocketfm.com/search?q={quote(q)}", 35),
        ("bing-via-jina", f"{JINA}https://www.bing.com/search?q={bq}", 35),
        ("ddg-via-jina", f"{JINA}https://html.duckduckgo.com/html/?q={sq}", 35),
        ("brave", f"https://search.brave.com/search?q={sq}", 10),
        ("yahoo", f"https://search.yahoo.com/search?p={sq}", 10),
        ("pocketfm-direct", f"https://pocketfm.com/search?q={quote(q)}", 10),
    ]
    for name, eng_url, tmo in engines:
        page = await _get(session, eng_url, label=name, timeout=tmo)
        if not page:
            continue
        texts = [page]
        if "<a " in page:
            soup = BeautifulSoup(page, "html.parser")
            texts += [_clean_bing_href(_clean_ddg_href(a["href"])) for a in soup.find_all("a", href=True)]
        urls = _all_show_urls(texts)
        LAST_DIAG.append(f"{name}: {len(urls)} show links")
        url = _best_url(urls, q)
        if url:
            return url
    return None


# ---------------------------------------------------------------- parsing a show page
def _to_int(s: str) -> int:
    return int(s.replace(",", ""))


def _episodes_from(raw: str, text: str) -> int:
    # 1) JSON / JSON-LD keys, e.g. {"name":"Insta Millionaire","numberOfEpisodes":1384}
    m = re.search(
        r'"(?:numberOfEpisodes|total_?episodes|episode_?count|episodes_?count|nepisodes|total_?stories)"\s*:\s*"?(\d+)',
        raw,
        flags=re.I,
    )
    if m:
        return int(m.group(1))
    # 2) "Total Episodes: 1384"
    m = re.search(r"Total\s+Episodes\W{0,6}(\d[\d,]*)", text, flags=re.I)
    if m:
        return _to_int(m.group(1))
    # 3) "1,384 episodes"
    m = re.search(r"(\d[\d,]*)\s*\+?\s*(?:Episodes?|एपिसोड)\b", text, flags=re.I)
    if m:
        return _to_int(m.group(1))
    return 0


def _clean_title(t: str, fallback: str) -> str:
    t = html.unescape(t or "").strip()
    t = t.split("|")[0]                      # "Khamosh Baazigar | Audio Series on Pocket FM"
    t = re.sub(r"\s+-\s+(?:Listen|Pocket FM).*$", "", t, flags=re.I).strip()
    return t or fallback


def _parse_html(page: str, story_url: str, q: str) -> dict | None:
    soup = BeautifulSoup(page, "html.parser")
    og_title = soup.find("meta", property="og:title")
    og_image = soup.find("meta", property="og:image")
    og_desc = soup.find("meta", property="og:description")
    if not og_title:
        return None
    return {
        "title": _clean_title(og_title.get("content", ""), q),
        "photo": og_image["content"].strip() if og_image and og_image.get("content") else None,
        "description": (html.unescape(og_desc["content"].strip()) if og_desc and og_desc.get("content")
                        else "Pocket FM Audio Story")[:400],
        "total_episodes": _episodes_from(page, soup.get_text(" ")),
        "extra_episodes": 0,
        "url": story_url,
    }


def _parse_markdown(md: str, story_url: str, q: str) -> dict | None:
    m = re.search(r"^#\s+(.+)$", md, flags=re.M)
    title_m = re.search(r"^Title:\s*(.+)$", md, flags=re.M)
    raw_title = (m.group(1) if m else (title_m.group(1) if title_m else ""))
    if not raw_title:
        return None
    imgs = re.findall(r"!\[[^\]]*\]\((https?://[^)\s]+)\)", md)
    photo = next((i for i in imgs if re.search(r"\.(?:jpe?g|png|webp)", i, re.I) and "logo" not in i.lower()), None)
    return {
        "title": _clean_title(raw_title, q),
        "photo": photo,
        "description": "Pocket FM Audio Story",
        "total_episodes": _episodes_from(md, md),
        "extra_episodes": 0,
        "url": story_url,
    }


# ---------------------------------------------------------------- public API
async def search_pocketfm(query: str) -> dict | None:
    LAST_DIAG.clear()
    q = query.strip()
    if not q:
        return None

    async with aiohttp.ClientSession(headers=HEADERS) as session:
        # user may paste a Pocket FM link directly (with or without other words)
        story_url = _first_show_url([q]) or await _find_show_url(session, q)
        if not story_url:
            log.warning("No Pocket FM show URL found for %r | %s", q, LAST_DIAG)
            return None

        page = await _get(session, story_url, label="show-page")
        story = _parse_html(page, story_url, q) if page else None
        if not story:  # blocked / empty -> let Jina fetch & render it
            md = await _get(session, JINA + story_url, label="show-page-via-jina", timeout=35)
            story = _parse_markdown(md, story_url, q) if md else None
        if not story:
            log.warning("Could not read show page %s | %s", story_url, LAST_DIAG)
        return story


async def debug_search(query: str) -> tuple[str, list[str]]:
    """Admin helper: returns (raw pocketfm search page via Jina, candidate show urls)."""
    LAST_DIAG.clear()
    async with aiohttp.ClientSession(headers=HEADERS) as session:
        page = await _get(session, f"{JINA}https://pocketfm.com/search?q={quote(query)}", label="jina", timeout=35) or ""
    return page, _all_show_urls([page])
