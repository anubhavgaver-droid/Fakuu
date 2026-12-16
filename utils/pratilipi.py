"""Pratilipi FM adapter: story link / name -> the same story card as Pocket FM.

Written WITHOUT being able to see Pratilipi FM's site, so it relies on things almost every site has:
OpenGraph tags, schema.org JSON-LD and plain page text. Use /pratilipi (owner) to see exactly what it could read from a link.
If the real web address of Pratilipi FM differs, set PRATILIPI_HOSTS on Render (comma separated host names)."""
import asyncio
import html
import json
import logging
import os
import re
from contextlib import aclosing
from difflib import SequenceMatcher
from urllib.parse import urlparse, quote

from bs4 import BeautifulSoup

from utils import pocketfm as P

log = logging.getLogger("pratilipi")

HOSTS = [h.strip().lower() for h in
         os.environ.get("PRATILIPI_HOSTS", "pratilipifm.com,www.pratilipifm.com,fm.pratilipi.com,pratilipi.com").split(",") if h.strip()]
URL_RE = re.compile(
    r"https?://(?:[a-z0-9-]+\.)*(?:pratilipi(?:fm)?\.(?:com|app\.link)|pratilipi[a-z0-9-]*\.onelink\.me)/[^\s\"'<>)\]\\]+", re.I)
JUNK = re.compile(r"/(?:terms|privacy|about|login|signup|search|contact|help|download|blog|careers|sitemap|robots|policy)(?:[/?]|$)", re.I)


# ---------------------------------------------------------------- links
def is_story_url(u: str) -> bool:
    """Any address on a Pratilipi host (the app's short links included). Whether it really is the wanted story is checked later
    by comparing the page title with what was typed."""
    p = urlparse(u)
    host = p.netloc.lower()
    if "pratilipi" not in host:
        return False
    if re.match(r"(?:cdn|static|img|image|images|assets|media|files|api)\d*\.", host):     # picture / file servers
        return False
    if re.search(r"\.(?:jpe?g|png|webp|gif|svg|ico|css|js|mjs|woff2?|ttf|map|mp3|mp4|json|xml|txt)$", p.path, re.I):
        return False
    parts = [x for x in p.path.split("/") if x]
    return len(parts) >= 1 and not JUNK.search(p.path + "/")


def urls_in(text: str) -> list[str]:
    out = []
    for m in URL_RE.finditer(P._normalize(text or "")):
        u = m.group(0).rstrip(".,;:!?'\"").split("#")[0]
        if is_story_url(u) and u not in out:
            out.append(u)
    return out


# ---------------------------------------------------------------- reading a page
def _json_ld(page: str) -> dict:
    """Merge the useful schema.org facts of a page into one dict."""
    best: dict = {}
    for raw in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            data = json.loads(html.unescape(raw.strip()))
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, list):
                stack.extend(d)
            elif isinstance(d, dict):
                stack.extend(v for v in d.values() if isinstance(v, (dict, list)))
                if d.get("name") and any(k in d for k in ("numberOfEpisodes", "episode", "author", "genre", "aggregateRating", "inLanguage")):
                    for k, v in d.items():
                        best.setdefault(k, v)
    return best


def _name(v) -> str:
    if isinstance(v, dict):
        return str(v.get("name", "")).strip()
    if isinstance(v, list):
        return ", ".join(x for x in (_name(i) for i in v) if x)[:60]
    return str(v or "").strip()


def _lang_from_ld(v) -> str:
    s = _name(v).lower()
    if not s:
        return ""
    return P._LANG_CODES.get(s.split("-")[0][:3], P._LANG_CODES.get(s.split("-")[0], "")) or s.title()


def parse_page(page: str, url: str, q: str = "") -> dict | None:
    head = page[:200000]
    raw_title = P._og(head, "og:title") or html.unescape((re.search(r"<title[^>]*>(.*?)</title>", head, re.S | re.I) or [None, ""])[1]).strip()
    if not raw_title:
        return None
    desc = P._og(head, "og:description") or P._meta_name(head, "description")
    ld = _json_ld(page)
    try:
        text = BeautifulSoup(page[:400000], "lxml").get_text(" ")
    except Exception:
        text = re.sub(r"<[^>]+>", " ", page[:400000])
    text = re.sub(r"\s+", " ", text)

    title = re.sub(r"\s*[|\-–—]\s*(?:Pratilipi(?:\s*FM)?|Listen.*|Audio.*)$", "", raw_title, flags=re.I).strip() or raw_title
    eps = ld.get("numberOfEpisodes")
    if not eps and isinstance(ld.get("episode"), list):
        eps = len(ld["episode"])
    total = int(eps) if str(eps or "").isdigit() else P._episodes_from(page, text)
    plays_s, plays_n = P._plays_from(text)
    if not plays_s:
        m = re.search(r"([\d][\d.,]*)\s*([KMB]?)\s*(?:Plays|Listens|Views)\b", text, re.I)
        if m:
            plays_s = f"{m.group(1)}{m.group(2).upper()}"
            plays_n = float(m.group(1).replace(",", "")) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()]
    rating = ""
    ar = ld.get("aggregateRating")
    if isinstance(ar, dict) and ar.get("ratingValue"):
        cnt = ar.get("ratingCount") or ar.get("reviewCount")
        rating = f"{ar['ratingValue']} ({cnt} reviews)" if cnt else str(ar["ratingValue"])
    return {
        "platform": "pratilipi",
        "match_title": raw_title,
        "match_text": f"{raw_title} {desc}",
        "native_title": P._native_title(raw_title),
        "title": P._english_title(P._clean_title(title, q), url),
        "photo": P._og(head, "og:image") or (ld.get("image") if isinstance(ld.get("image"), str) else None),
        "description": desc[:1800] or "Audio Story",
        "total_episodes": total,
        "language": _lang_from_ld(ld.get("inLanguage")) or P._detect_language(page, text[:20000], raw_title, desc),
        "status": P._status_from(text[:20000]) or ((re.search(r"\b(Completed|Ongoing)\b", text[:20000]) or [None, ""])[1]),
        "plays": plays_s, "plays_n": plays_n,
        "rating": rating,
        "author": _name(ld.get("author"))[:40],
        "genre": _name(ld.get("genre"))[:40],
        "duration": "",
        "first_episode_url": url,
        "extra_episodes": 0,
        "url": url,
    }


async def resolve_link(session, url: str):
    """Short link (xxx.app.link) -> (real story address, None), or (short link, preview page) when the real address is not
    inside it. Normal links are returned unchanged."""
    host = urlparse(url).netloc.lower()
    if not (host.endswith("app.link") or host.endswith("onelink.me")):
        return url, None
    from utils import shortlinks
    info = await shortlinks.inspect(session, url)
    for text in shortlinks.all_text(info):
        for u in urls_in(text):
            h = urlparse(u).netloc.lower()
            if u != url and not (h.endswith("app.link") or h.endswith("onelink.me")):
                return u, None
    for _final, status, body in info["pages"]:        # the preview page carries the shared story's title / image
        if status == 200 and "og:title" in body[:200000]:
            return url, body
    return url, None


async def fetch_story(session, url: str, q: str = "") -> dict | None:
    story_url, page = await resolve_link(session, url)
    if page is None:
        page = await P._get(session, story_url, label="pratilipi-page", timeout=15)
    story = await asyncio.to_thread(parse_page, page, story_url, q) if page else None
    if not story:                                       # blocked or JavaScript-only page -> let Jina render it
        md = await P._get(session, P.JINA + story_url, label="pratilipi-via-jina", timeout=40)
        if md:
            story = await asyncio.to_thread(P._parse_markdown, md, story_url, q)
            if story:
                story["platform"], story["first_episode_url"] = "pratilipi", story_url
    return story


async def refresh_story(story: dict) -> dict | None:
    new = await fetch_story(P.shared_session(), story["url"], story.get("title", ""))
    if new:
        for k in ("match_title", "match_text"):
            new.pop(k, None)
    return new


# ---------------------------------------------------------------- finding stories by name
async def _page_urls(session, name: str, url: str, timeout: int, headers=None, jina=False) -> list[str]:
    if jina:
        async with P.JINA_SEM:
            page = await P._get(session, url, label=name, timeout=timeout, headers=headers)
    else:
        page = await P._get(session, url, label=name, timeout=timeout, headers=headers)
    if not page:
        return []
    texts = [page]
    if "<a " in page:
        soup = await asyncio.to_thread(P._soup, page)
        texts += [P._clean_bing_href(P._clean_ddg_href(a["href"])) for a in soup.find_all("a", href=True)]
    urls = []
    for t in texts:
        for u in urls_in(t):
            if u not in urls:
                urls.append(u)
    P.LAST_DIAG.append(f"{name}: {len(urls)} Pratilipi links")
    if not urls:                                         # tell which websites DID show up (helps to find the real Pratilipi address)
        counts: dict[str, int] = {}
        for t in texts[1:60]:
            m = re.match(r"https?://([a-z0-9.-]+)/", P._normalize(t))
            if m and not re.search(r"bing|microsoft|duckduckgo|brave|mojeek|yahoo|jina|google|w3\.org", m.group(1)):
                counts[m.group(1)] = counts.get(m.group(1), 0) + 1
        if counts:
            top = sorted(counts.items(), key=lambda kv: -kv[1])[:6]
            P.LAST_DIAG.append("  sites seen: " + ", ".join(f"{h}×{n}" for h, n in top))
    return urls


def _specs(session, q: str):
    host = HOSTS[0]
    bq = quote(f'{q} Pratilipi FM audio series')
    sq = quote(f"site:{host} {q}")
    return [
        ("p-bing", 0.0, lambda: _page_urls(session, "p-bing", f"https://www.bing.com/search?q={bq}", 8)),
        ("p-bing-site", 0.2, lambda: _page_urls(session, "p-bing-site", f"https://www.bing.com/search?q={sq}", 8)),
        ("p-mojeek", 0.6, lambda: _page_urls(session, "p-mojeek", f"https://www.mojeek.com/search?q={bq}", 8)),
        ("p-brave", 1.2, lambda: _page_urls(session, "p-brave", f"https://search.brave.com/search?q={sq}", 8)),
        ("p-ddg-via-jina", 2.2, lambda: _page_urls(session, "p-ddg-via-jina", f"{P.JINA}https://html.duckduckgo.com/html/?q={sq}", 30, None, True)),
        ("p-site-search-via-jina", 3.0, lambda: _page_urls(session, "p-site-search-via-jina", f"{P.JINA}https://{host}/search?q={quote(q)}", 40, P.JINA_WAIT, True)),
    ]


async def _engine_results(session, q: str):
    tasks = [asyncio.create_task(P._run_engine(*s)) for s in _specs(session, q)]
    try:
        for fut in asyncio.as_completed(tasks):
            name, urls = await fut
            if urls:
                yield name, urls
    finally:
        for t in tasks:
            t.cancel()


async def search_candidates(query: str, min_score: float = 0.5, limit: int = 10) -> list[dict]:
    q_orig = query.strip()
    if not q_orig:
        return []
    q = P.to_english(q_orig)
    variants = [q] if q == q_orig else [q, q_orig]
    session = P.shared_session()

    direct = urls_in(q_orig)
    if direct:                                           # a pasted link is exact
        story = await fetch_story(session, direct[0], q)
        if not story:
            return []
        for k in ("match_title", "match_text"):
            story.pop(k, None)
        story["score"] = 1.0
        return [story]
    if re.match(r"https?://", q_orig):                   # some other link: not ours, and never a story name
        P.LAST_DIAG.append("this link is not a Pratilipi FM story")
        return []

    sem = asyncio.Semaphore(5)
    checked: set[str] = set()
    found: dict[str, tuple[float, dict]] = {}

    def slug_of(u: str) -> str:
        parts = [x for x in urlparse(u).path.split("/") if x]
        return re.sub(r"[-_]?[0-9a-f]{6,}$", "", parts[-1]) if parts else ""

    async def verify(u: str):
        story, extra = None, ""
        if P.CACHE_LOOKUP is not None:
            try:
                story = await P.CACHE_LOOKUP(u)
            except Exception:
                story = None
        if story:
            story = dict(story)
            story["match_title"] = story.get("title", "")
            extra = f"{story.get('native_title', '')} {story.get('description', '')}"
        else:
            async with sem:
                story = await fetch_story(session, u, q)
            if not story:
                return u, None, 0.0
            extra = story.get("match_text", "")
        slug_words = slug_of(u).replace("-", " ").replace("_", " ")
        sc = max(P.match_score(v, t, extra) for v in variants
                 for t in (story.get("match_title") or story["title"], story["title"], slug_words))
        return u, story, sc

    async with aclosing(_engine_results(session, q)) as results:
        async for name, urls in results:
            batch = [u for u in urls if u not in checked][: max(0, 12 - len(checked))]
            checked.update(batch)
            for u, story, sc in await asyncio.gather(*(verify(u) for u in batch)):
                if story and sc >= min_score:
                    for k in ("match_title", "match_text"):
                        story.pop(k, None)
                    story["score"] = round(sc, 3)
                    found[u] = (sc, story)
            good = sum(1 for sc, _ in found.values() if sc >= 0.6)
            P.LAST_DIAG.append(f"{name}: {len(batch)} checked, {good} good so far")
            if good >= 2 or (any(sc >= 0.9 for sc, _ in found.values()) and len(checked) >= 2) or len(checked) >= 12:
                break

    ranked = sorted(found.values(), key=lambda t: (round(t[0] * 20) / 20, t[1].get("plays_n", 0.0)), reverse=True)
    if not ranked:
        P.LAST_DIAG.append(f"no Pratilipi match reached {min_score:.2f} ({len(checked)} pages checked)")
    return [st for _, st in ranked[:limit]]
