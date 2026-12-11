import base64
import html
import logging
import os
import re
from difflib import SequenceMatcher
from urllib.parse import quote, unquote, urlparse, parse_qs

import aiohttp
from bs4 import BeautifulSoup

try:
    from unidecode import unidecode
except Exception:  # optional dependency
    unidecode = None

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


async def _engine_results(session, q: str):
    """Yield (engine_name, [show urls]) one engine at a time (lazy, so we stop early)."""
    if SERPER_API_KEY:
        try:
            async with session.post(
                "https://google.serper.dev/search",
                json={"q": f"{q} site:pocketfm.com"},
                headers={"X-API-KEY": SERPER_API_KEY, "Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as r:
                data = await r.json()
            links = [o.get("link", "") for o in data.get("organic", [])]
            urls = _all_show_urls(links)
            LAST_DIAG.append(f"serper: {len(urls)} show links")
            yield "serper", urls
        except Exception as e:
            LAST_DIAG.append(f"serper: failed ({type(e).__name__})")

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
        if urls:
            yield name, urls



# ---------------------------------------------------------------- english name + language
INDIC_RE = re.compile(r"[\u0900-\u0DFF\u0600-\u06FF]")


def to_english(text: str) -> str:
    """Transliterate Hindi/Indic/Urdu text to English letters (best effort). Latin text is unchanged."""
    if unidecode and INDIC_RE.search(text):
        return re.sub(r"\s+", " ", unidecode(text)).strip()
    return text


def _english_title(title: str, story_url: str) -> str:
    """If the title is not in English letters, use Pocket FM's own English slug (…/show/khamosh-baazigar/<id>)."""
    if not INDIC_RE.search(title):
        return title
    parts = story_url.split("/show/")[-1].split("/")
    if len(parts) > 1 and parts[0]:
        return parts[0].replace("-", " ").title()
    return to_english(title).title()


_LANGS = ["Hindi", "English", "Tamil", "Telugu", "Kannada", "Malayalam", "Bengali", "Marathi",
          "Gujarati", "Punjabi", "Odia", "Bhojpuri", "Urdu", "Haryanvi", "Rajasthani", "Assamese"]
_LANG_ALT = "|".join(_LANGS)
_LANG_CODES = {"hi": "Hindi", "en": "English", "ta": "Tamil", "te": "Telugu", "kn": "Kannada",
               "ml": "Malayalam", "bn": "Bengali", "mr": "Marathi", "gu": "Gujarati", "pa": "Punjabi",
               "or": "Odia", "ur": "Urdu", "bho": "Bhojpuri"}
_SCRIPTS = [
    (r"[\u0B80-\u0BFF]", "Tamil"), (r"[\u0C00-\u0C7F]", "Telugu"), (r"[\u0C80-\u0CFF]", "Kannada"),
    (r"[\u0D00-\u0D7F]", "Malayalam"), (r"[\u0980-\u09FF]", "Bengali"), (r"[\u0A80-\u0AFF]", "Gujarati"),
    (r"[\u0A00-\u0A7F]", "Punjabi"), (r"[\u0B00-\u0B7F]", "Odia"), (r"[\u0600-\u06FF]", "Urdu"),
    (r"[\u0900-\u097F]", "Hindi"),
]


def _detect_language(raw: str, text: str, title: str, desc: str) -> str:
    head = f"{title} {desc}"
    # 1) script of the story's own title / description (most reliable)
    for pat, lang in _SCRIPTS:
        if re.search(pat, head):
            return lang
    # 2) "Hindi audio series" style phrase anywhere on the page
    m = re.search(rf"\b({_LANG_ALT})\s+(?:audio\s*series|audio\s*story|audiobook)", f"{head} {text}", re.I)
    if m:
        return m.group(1).title()
    # 3) language word in title/description
    m = re.search(rf"\b({_LANG_ALT})\b", head, re.I)
    if m:
        return m.group(1).title()
    # 4) schema.org inLanguage
    m = re.search(r'"inLanguage"\s*:\s*"([A-Za-z-]{2,12})"', raw)
    if m:
        code = m.group(1).lower().split("-")[0]
        return _LANG_CODES.get(code, "")
    return ""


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



def _status_from(text: str) -> str:
    m = re.search(r"\bStatus\W{0,6}(Ongoing|Completed)\b", text, re.I)
    if not m:
        m = re.search(r"\b\d[\d,]*\s*(Ongoing|Completed)\b", text, re.I)
    return m.group(1).title() if m else ""


def _plays_from(text: str) -> tuple[str, float]:
    """'Plays 3.5K' -> ('3.5K', 3500.0)"""
    m = re.search(r"\bPlays\W{0,6}([\d][\d.,]*)\s*([KMB]?)\b", text)
    if not m:
        return "", 0.0
    num, unit = m.group(1).replace(",", ""), m.group(2)
    try:
        val = float(num)
    except ValueError:
        return "", 0.0
    mult = {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[unit]
    return f"{m.group(1)}{unit}", val * mult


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
    raw_title = html.unescape(og_title.get("content", ""))
    desc = (html.unescape(og_desc["content"].strip()) if og_desc and og_desc.get("content")
            else "Pocket FM Audio Story")
    return {
        "match_title": raw_title,
        "title": _english_title(_clean_title(raw_title, q), story_url),
        "photo": og_image["content"].strip() if og_image and og_image.get("content") else None,
        "description": desc[:400],
        "total_episodes": _episodes_from(page, soup.get_text(" ")),
        "language": _detect_language(page, soup.get_text(" "), raw_title, desc),
        "status": _status_from(soup.get_text(" ")),
        "plays": _plays_from(soup.get_text(" "))[0],
        "plays_n": _plays_from(soup.get_text(" "))[1],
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
        "match_title": html.unescape(raw_title),
        "title": _english_title(_clean_title(raw_title, q), story_url),
        "photo": photo,
        "description": "Pocket FM Audio Story",
        "total_episodes": _episodes_from(md, md),
        "language": _detect_language(md, md, raw_title, ""),
        "status": _status_from(md),
        "plays": _plays_from(md)[0],
        "plays_n": _plays_from(md)[1],
        "extra_episodes": 0,
        "url": story_url,
    }


# ---------------------------------------------------------------- matching
MATCH_THRESHOLD = 0.6


def _words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9\u0900-\u097f]+", t.lower())


def match_score(query: str, title: str) -> float:
    """0..1 — how well a Pocket FM page title matches what the user typed (typo tolerant)."""
    qw, tw = _words(query), _words(title)
    if not qw or not tw:
        return 0.0

    def hit(w: str) -> bool:
        return any(SequenceMatcher(None, w, x).ratio() >= 0.8 for x in tw)

    cov = sum(hit(w) for w in qw) / len(qw)
    seq = SequenceMatcher(None, " ".join(qw), " ".join(tw)).ratio()
    return 0.6 * cov + 0.4 * seq


async def _fetch_show(session, story_url: str, q: str) -> dict | None:
    page = await _get(session, story_url, label="show-page")
    story = _parse_html(page, story_url, q) if page else None
    if not story:  # blocked / empty -> let Jina fetch & render it
        md = await _get(session, JINA + story_url, label="show-page-via-jina", timeout=35)
        story = _parse_markdown(md, story_url, q) if md else None
    return story


# ---------------------------------------------------------------- public API
async def search_pocketfm(query: str, min_score: float | None = None) -> dict | None:
    LAST_DIAG.clear()
    q_orig = query.strip()
    if not q_orig:
        return None
    q = to_english(q_orig)  # Hindi/Devanagari typed -> English letters for searching
    variants = [q] if q == q_orig else [q, q_orig]

    async with aiohttp.ClientSession(headers=HEADERS) as session:
        # user pasted a Pocket FM link (alone or with other words): trust it, no matching needed
        direct = _first_show_url([q])
        if direct:
            story = await _fetch_show(session, direct, q)
            if story:
                story.pop("match_title", None)
            return story

        threshold = min_score if min_score is not None else MATCH_THRESHOLD
        checked: set[str] = set()
        best_score, best_story = 0.0, None

        async for name, urls in _engine_results(session, q):
            # check the most promising candidates of this engine against the REAL page title
            def slug_score(u: str) -> float:
                parts = u.split("/show/")[-1].split("/")
                return SequenceMatcher(None, _slugify(q), parts[0]).ratio() if len(parts) > 1 else 0.0

            for u in sorted(urls, key=slug_score, reverse=True)[:6]:
                if u in checked or len(checked) >= 10:
                    continue
                checked.add(u)
                story = await _fetch_show(session, u, q)
                if not story:
                    continue
                slug_words = u.split("/show/")[-1].split("/")[0].replace("-", " ")
                sc = max(
                    match_score(v, t)
                    for v in variants
                    for t in (story.get("match_title") or story["title"], story["title"], slug_words)
                )
                log.info("candidate %s title=%r score=%.2f", u, story["title"], sc)
                LAST_DIAG.append(f"candidate '{story['title']}' score {sc:.2f}")
                if sc > best_score:
                    best_score, best_story = sc, story
                if sc >= 0.9:  # near-perfect match, stop early
                    break
            if best_score >= threshold and (best_score >= 0.9 or len(checked) >= 4):
                break

        if best_story and best_score >= threshold:
            best_story.pop("match_title", None)
            return best_story

        log.warning("No good match for %r (best %.2f) | %s", q, best_score, LAST_DIAG)
        return None


async def debug_search(query: str) -> tuple[str, list[str]]:
    """Admin helper: returns (raw pocketfm search page via Jina, candidate show urls)."""
    LAST_DIAG.clear()
    async with aiohttp.ClientSession(headers=HEADERS) as session:
        page = await _get(session, f"{JINA}https://pocketfm.com/search?q={quote(query)}", label="jina", timeout=35) or ""
    return page, _all_show_urls([page])


async def refresh_story(story: dict) -> dict | None:
    """Re-read an already known story page (no searching) to update episodes/language/photo."""
    url = story.get("url")
    if not url:
        return None
    async with aiohttp.ClientSession(headers=HEADERS) as session:
        new = await _fetch_show(session, url, story.get("title", ""))
    if new:
        new.pop("match_title", None)
    return new


# ---------------------------------------------------------------- Pocket FM "feed" (trending / new / completed)
FEED_SECTIONS = {
    "trending this week": "trending",
    "new arrivals": "new",
    "top completed series": "completed",
    "popular on pocket fm": "popular",
}
_MD_LINK = re.compile(r'\[([^\]]*)\]\((https?://pocketfm\.com/show/[^)\s"]+)(?:\s+"([^"]*)")?\)')


def _add(out: dict, section: str, url: str, title: str):
    lst = out.setdefault(section, [])
    if all(url != x["url"] for x in lst):
        lst.append({"url": url, "title": title})


def _feed_from_html(page: str) -> dict[str, list[dict]]:
    soup = BeautifulSoup(page, "html.parser")
    out: dict[str, list[dict]] = {}
    current = "hero"
    for el in soup.find_all(["h1", "h2", "h3", "a"]):
        if el.name != "a":
            current = FEED_SECTIONS.get(el.get_text(" ", strip=True).lower(), "other")
            continue
        m = SHOW_RE.search(_normalize(el.get("href", "")))
        if not m:
            continue
        slug, sid = m.group(1), m.group(2).lower()
        url = f"https://pocketfm.com/show/{slug}/{sid}" if slug else f"https://pocketfm.com/show/{sid}"
        title = (el.get("title") or el.get_text(" ", strip=True) or "").strip()
        _add(out, current, url, title)
    return out


def _feed_from_markdown(md: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    current = "hero"
    for line in md.splitlines():
        h = re.match(r"^#{1,3}\s+(.*)$", line)
        if h:
            current = FEED_SECTIONS.get(h.group(1).strip().lower(), "other")
            continue
        for m in _MD_LINK.finditer(line):
            sm = SHOW_RE.search(m.group(2))
            if not sm:
                continue
            slug, sid = sm.group(1), sm.group(2).lower()
            url = f"https://pocketfm.com/show/{slug}/{sid}" if slug else f"https://pocketfm.com/show/{sid}"
            _add(out, current, url, (m.group(3) or m.group(1) or "").strip())
    return out


async def fetch_feed(limit_per_section: int = 12) -> dict[str, list[dict]]:
    """Reads the public Pocket FM shows page and returns {'trending': [...], 'new': [...], 'completed': [...], ...}."""
    LAST_DIAG.clear()
    feed: dict[str, list[dict]] = {}
    async with aiohttp.ClientSession(headers=HEADERS) as session:
        page = await _get(session, "https://pocketfm.com/show", label="feed", timeout=20)
        if page:
            feed = _feed_from_html(page)
        if not feed.get("trending"):  # blocked or empty -> render through Jina
            md = await _get(session, JINA + "https://pocketfm.com/show", label="feed-via-jina", timeout=40)
            if md:
                feed = _feed_from_markdown(md) or feed
    return {k: v[:limit_per_section] for k, v in feed.items() if k in ("hero", "trending", "new", "completed", "popular")}


async def fetch_story_from_url(url: str, title_hint: str = "") -> dict | None:
    async with aiohttp.ClientSession(headers=HEADERS) as session:
        story = await _fetch_show(session, url, title_hint)
    if story:
        story.pop("match_title", None)
    return story
