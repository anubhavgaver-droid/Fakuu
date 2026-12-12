import asyncio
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


async def _get(session, url: str, label: str = "", timeout: int = 10, headers: dict | None = None) -> str | None:
    label = label or url[:50]
    try:
        async with session.get(url, allow_redirects=True, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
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
    if API_LOOKUP is not None:
        try:
            urls = await API_LOOKUP(q)
            LAST_DIAG.append(f"pocketfm api: {len(urls)} candidates")
            if urls:
                yield "pocketfm-api", urls
        except Exception as e:
            LAST_DIAG.append(f"pocketfm api: failed ({type(e).__name__})")
    if INDEX_LOOKUP is not None:
        try:
            urls = await INDEX_LOOKUP(q)
            LAST_DIAG.append(f"local index: {len(urls)} candidates")
            if urls:
                yield "index", urls
        except Exception as e:
            LAST_DIAG.append(f"local index: failed ({type(e).__name__})")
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
        ("pocketfm-via-jina", f"{JINA}https://pocketfm.com/search?q={quote(q)}", 45, JINA_WAIT),
        ("bing", f"https://www.bing.com/search?q={bq}", 10, None),
        ("mojeek", f"https://www.mojeek.com/search?q={quote(q + ' pocketfm audio series')}", 10, None),
        ("bing-via-jina", f"{JINA}https://www.bing.com/search?q={bq}", 35, None),
        ("ddg-via-jina", f"{JINA}https://html.duckduckgo.com/html/?q={sq}", 35, None),
        ("brave", f"https://search.brave.com/search?q={sq}", 10, None),
        ("yahoo", f"https://search.yahoo.com/search?p={sq}", 10, None),
        ("pocketfm-direct", f"https://pocketfm.com/search?q={quote(q)}", 10, None),
    ]
    for name, eng_url, tmo, hdrs in engines:
        page = await _get(session, eng_url, label=name, timeout=tmo, headers=hdrs)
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
    # 1) "Total Episodes 50" in the show's own Quick Facts (most specific to this show)
    m = re.search(r"Total\s+Episodes\W{0,6}(\d[\d,]*)", text, flags=re.I)
    if m:
        return _to_int(m.group(1))
    # 2) JSON / JSON-LD keys, e.g. {"name":"Insta Millionaire","numberOfEpisodes":1384}
    m = re.search(
        r'"(?:numberOfEpisodes|total_?episodes|episode_?count|episodes_?count|nepisodes|total_?stories)"\s*:\s*"?(\d+)',
        raw,
        flags=re.I,
    )
    if m:
        return int(m.group(1))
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



def _rating_from(text: str) -> str:
    """'Audience Rating ... 4.8(143)' -> '4.8 (143 reviews)'"""
    m = re.search(r"Audience Rating\s*(?:Star icon\s*)*([0-5](?:\.\d)?)\s*\(\s*([\d.,]+\s*[KkMm]?)\s*\)", text)
    if m:
        return f"{m.group(1)} ({m.group(2).replace(' ', '')} reviews)"
    m = re.search(r"Audience Rating\s*(?:Star icon\s*)*([0-5](?:\.\d)?)\s*/\s*5", text) \
        or re.search(r"Audience Rating\s*(?:Star icon\s*)*([0-5](?:\.\d)?)\b", text)
    return m.group(1) if m else ""


def _author_from(text: str) -> str:
    m = re.search(r"Original Author\s*(.+?)(?=\s+Loading|\s+Episodes|\s+Reviews|\s+Add to|\s+Show|\n|$)", text)
    a = m.group(1).strip(" -:|") if m else ""
    return a[:40]


def _genre_from(text: str) -> str:
    m = re.search(
        r"\bGenre\s+([A-Za-z][A-Za-z &'/-]{1,30}?)(?=\s+(?:Plays|Audience|Episodes|Status|Average|Age|Original|Total)\b|\n|$)",
        text,
    )
    return m.group(1).strip() if m else ""


def _native_title(raw_title: str) -> str:
    """'Yakshini | यक्षिणी | Author - X'  ->  'यक्षिणी'"""
    for part in html.unescape(raw_title or "").split("|"):
        part = part.strip()
        if INDIC_RE.search(part) and not re.match(r"(?i)author", part):
            return part[:60]
    return ""



_CUT = re.compile(r"Recommended Shows|More in [A-Z]|Popular on Pocket FM|You may also like|Reviews\s+\d+ reviews?", re.I)


def _main_text(text: str) -> str:
    """Only the show's own part of the page (cut before 'Recommended Shows' etc.), so facts of other shows never leak in."""
    m = _CUT.search(text)
    return text[: m.start()] if m else text


def _full_synopsis(lines_text: str, og_desc: str) -> str:
    """og:description is cut with '...'. If the page body holds the same text in full, use that."""
    og = re.sub(r"\s+", " ", og_desc or "").strip()
    if not og or not (og.endswith("...") or og.endswith("…")):
        return og
    head = og.rstrip(".… ")[:40]
    best = ""
    for line in _main_text(lines_text).splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) > len(best) and len(line) > len(og) - 5 and head and line.startswith(head):
            best = line
    return best or og


def _duration_from(text: str) -> str:
    m = re.search(r"Average Duration\s*(?:Approx\.?\s*)?([\w. ]{3,40}?)(?=\s+(?:Genre|Status|Audience|Total|Plays|Age)\b|\n|$)", text)
    return m.group(1).strip() if m else ""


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
    _note_links_html(soup)      # every page also lists related shows -> grow the local index for free
    raw_title = html.unescape(og_title.get("content", ""))
    desc = (html.unescape(og_desc["content"].strip()) if og_desc and og_desc.get("content")
            else "Pocket FM Audio Story")
    text = _main_text(soup.get_text(" "))
    desc = _full_synopsis(soup.get_text("\n"), desc)
    ep_a = soup.find("a", href=re.compile(r"/episode/"))
    ep_url = ""
    if ep_a:
        ep_url = ep_a["href"] if ep_a["href"].startswith("http") else "https://pocketfm.com" + ep_a["href"]
    return {
        "first_episode_url": ep_url,
        "match_title": raw_title,
        "match_text": f"{raw_title} {desc}",
        "native_title": _native_title(raw_title),
        "rating": _rating_from(text),
        "author": _author_from(text),
        "genre": _genre_from(text),
        "duration": _duration_from(text),
        "title": _english_title(_clean_title(raw_title, q), story_url),
        "photo": og_image["content"].strip() if og_image and og_image.get("content") else None,
        "description": desc[:1800],
        "total_episodes": _episodes_from(page, text),
        "language": _detect_language(page, text, raw_title, desc),
        "status": _status_from(text),
        "plays": _plays_from(text)[0],
        "plays_n": _plays_from(text)[1],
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
    _note_links_md(md)
    text = _main_text(md)
    ep_m = re.search(r"\((https?://pocketfm\.com/episode/[^)\s\"]+)", md)
    desc = _full_synopsis(md, "")
    if not desc:  # longest paragraph in the show's own part = the synopsis
        paras = [re.sub(r"\s+", " ", x).strip() for x in text.split("\n") if len(x.strip()) > 120]
        desc = max(paras, key=len) if paras else "Pocket FM Audio Story"
    return {
        "first_episode_url": ep_m.group(1) if ep_m else "",
        "match_title": html.unescape(raw_title),
        "match_text": html.unescape(raw_title) + " " + desc,
        "native_title": _native_title(raw_title),
        "rating": _rating_from(text),
        "author": _author_from(text),
        "genre": _genre_from(text),
        "duration": _duration_from(text),
        "title": _english_title(_clean_title(raw_title, q), story_url),
        "photo": photo,
        "description": desc[:1800],
        "total_episodes": _episodes_from(md, text),
        "language": _detect_language(md, text, raw_title, desc),
        "status": _status_from(text),
        "plays": _plays_from(text)[0],
        "plays_n": _plays_from(text)[1],
        "extra_episodes": 0,
        "url": story_url,
    }


# ---------------------------------------------------------------- matching
MATCH_THRESHOLD = 0.6


def _words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9\u0900-\u097f]+", t.lower())


def _cov(qw: list[str], tw: list[str]) -> float:
    if not qw or not tw:
        return 0.0
    hit = sum(any(SequenceMatcher(None, w, x).ratio() >= 0.8 for x in tw) for w in qw)
    return hit / len(qw)


def match_score(query: str, title: str, extra: str = "") -> float:
    """0..1 — how well a Pocket FM page matches what the user typed (typo tolerant).
    `extra` is the synopsis/subtitle text: 'Yakshini ek dayan' matches the show 'Yakshini'
    because 'Ek Dayan' is part of its description."""
    qw, tw = _words(query), _words(title)
    if not qw or not tw:
        return 0.0
    cov = _cov(qw, tw)
    seq = SequenceMatcher(None, " ".join(qw), " ".join(tw)).ratio()
    score = 0.6 * cov + 0.4 * seq
    if extra and cov > 0:
        cov_all = _cov(qw, tw + _words(extra))
        if cov_all >= 0.99:                       # every typed word is found in title + synopsis
            score = max(score, 0.6 + 0.35 * cov)
    return score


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
                for k in ("match_title", "match_text"):
                    story.pop(k, None)
            return story

        threshold = min_score if min_score is not None else MATCH_THRESHOLD
        checked: set[str] = set()
        best = (0.0, 0.0, None)  # (score, plays, story)

        words = _words(q)
        sub_queries = [q]
        if len(words) >= 3:
            sub_queries.append(" ".join(words[:2]))
        if len(words) >= 2 and len(words[0]) >= 4:
            sub_queries.append(words[0])

        def slug_score(u: str) -> float:
            parts = u.split("/show/")[-1].split("/")
            return SequenceMatcher(None, _slugify(q), parts[0]).ratio() if len(parts) > 1 else 0.0

        done = False
        for sub in dict.fromkeys(sub_queries):          # full query first, then broader ones
            async for name, urls in _engine_results(session, sub):
                for u in sorted(urls, key=slug_score, reverse=True)[:6]:
                    if u in checked or len(checked) >= 14:
                        continue
                    checked.add(u)
                    story = await _fetch_show(session, u, q)
                    if not story:
                        continue
                    slug_words = u.split("/show/")[-1].split("/")[0].replace("-", " ")
                    extra = story.get("match_text", "")
                    sc = max(
                        match_score(v, t, extra)
                        for v in variants
                        for t in (story.get("match_title") or story["title"], story["title"], slug_words)
                    )
                    log.info("candidate %s title=%r score=%.2f", u, story["title"], sc)
                    LAST_DIAG.append(f"candidate '{story['title']}' score {sc:.2f}")
                    plays = story.get("plays_n", 0.0)
                    # better score wins; for (almost) equal scores the more popular version wins
                    if sc > best[0] + 0.03 or (abs(sc - best[0]) <= 0.03 and plays > best[1]):
                        best = (max(sc, best[0]) if abs(sc - best[0]) <= 0.03 else sc, plays, story)
                # look at every candidate of this engine first (several shows share a name), then decide
                if best[0] >= 0.9 or (best[0] >= threshold and len(checked) >= 4):
                    done = True
                    break
            if done:
                break

        best_score, _, best_story = best
        if best_story and best_score >= threshold:
            for k in ("match_title", "match_text"):
                best_story.pop(k, None)
            return best_story

        if best_story:
            LAST_DIAG.append(f"best: '{best_story['title']}' {best_score:.2f} (needs {threshold:.2f})")
        log.warning("No good match for %r (best %.2f) | %s", q, best_score, LAST_DIAG)
        return None


async def search_candidates(query: str, min_score: float = 0.5, limit: int = 10) -> list[dict]:
    """Every show that plausibly matches the typed name (other language versions, similar names), best first.
    Pages are read in parallel, so a list of 10 takes about as long as one lookup.
    Each returned story has the extra key 'score'."""
    LAST_DIAG.clear()
    q_orig = query.strip()
    if not q_orig:
        return []
    q = to_english(q_orig)
    variants = [q] if q == q_orig else [q, q_orig]

    async with aiohttp.ClientSession(headers=HEADERS) as session:
        direct = _first_show_url([q_orig])
        if direct:                                    # a pasted link is exact: no guessing
            story = await _fetch_show(session, direct, q)
            if not story:
                return []
            for k in ("match_title", "match_text"):
                story.pop(k, None)
            story["score"] = 1.0
            return [story]

        words = _words(q)
        sub_queries = [q]
        if len(words) >= 3:
            sub_queries.append(" ".join(words[:2]))
        if len(words) >= 2 and len(words[0]) >= 4:
            sub_queries.append(words[0])

        def slug_score(u: str) -> float:
            parts = u.split("/show/")[-1].split("/")
            return SequenceMatcher(None, _slugify(q), parts[0]).ratio() if len(parts) > 1 else 0.0

        sem = asyncio.Semaphore(5)
        checked: set[str] = set()
        found: dict[str, tuple[float, dict]] = {}

        async def verify(u: str):
            async with sem:
                story = await _fetch_show(session, u, q)
            if not story:
                return u, None, 0.0
            slug_words = u.split("/show/")[-1].split("/")[0].replace("-", " ")
            extra = story.get("match_text", "")
            sc = max(
                match_score(v, t, extra)
                for v in variants
                for t in (story.get("match_title") or story["title"], story["title"], slug_words)
            )
            return u, story, sc

        done = False
        for sub in dict.fromkeys(sub_queries):
            async for name, urls in _engine_results(session, sub):
                batch = [u for u in sorted(urls, key=slug_score, reverse=True)[:10]
                         if u not in checked][: max(0, 16 - len(checked))]
                checked.update(batch)
                for u, story, sc in await asyncio.gather(*(verify(u) for u in batch)):
                    if story and sc >= min_score:
                        for k in ("match_title", "match_text"):
                            story.pop(k, None)
                        story["score"] = round(sc, 3)
                        found[u] = (sc, story)
                good = [1 for sc, _ in found.values() if sc >= 0.6]
                LAST_DIAG.append(f"{name}: {len(batch)} pages read, {len(good)} good matches so far")
                if len(good) >= 6 or len(checked) >= 16 or (len(good) >= 1 and any(sc >= 0.9 for sc, _ in found.values())
                                                           and len(checked) >= 6):
                    done = True
                    break
            if done:
                break

        ranked = sorted(found.values(), key=lambda t: (round(t[0] * 20) / 20, t[1].get("plays_n", 0.0)), reverse=True)
        if not ranked:
            LAST_DIAG.append(f"no candidate reached {min_score:.2f} ({len(checked)} pages checked)")
        return [st for _, st in ranked[:limit]]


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
        for k in ("match_title", "match_text"):
            new.pop(k, None)
    return new



# ---------------------------------------------------------------- local show index (filled by every page we read)
PENDING_LINKS: list[dict] = []      # {"id","slug","url","title"} - flushed to MongoDB by utils/showindex.py
INDEX_LOOKUP = None                  # async callable(q) -> [show urls]; set by utils/showindex.py
API_LOOKUP = None                    # async callable(q) -> [show urls]; set by utils/apiprobe.py (Pocket FM's own search API)

# Pocket FM's search page fills its results with JavaScript. Jina's browser can wait until the show links appear.
JINA_WAIT = {"X-Wait-For-Selector": 'a[href*="/show/"]', "X-Timeout": "25", "X-With-Links-Summary": "true"}


def _note_links_html(page_or_soup) -> None:
    try:
        soup = page_or_soup if hasattr(page_or_soup, "find_all") else BeautifulSoup(page_or_soup, "html.parser")
        for a in soup.find_all("a", href=True)[:400]:
            m = SHOW_RE.search(_normalize(a["href"]))
            if m and m.group(1):                       # only links that carry a name slug are searchable
                PENDING_LINKS.append({"id": m.group(2).lower(), "slug": m.group(1).lower(),
                                      "url": f"https://pocketfm.com/show/{m.group(1)}/{m.group(2).lower()}",
                                      "title": (a.get("title") or "").strip()[:80]})
    except Exception:
        pass


def _note_links_md(md: str) -> None:
    for m in _MD_LINK.finditer(md):
        sm = SHOW_RE.search(m.group(2))
        if sm and sm.group(1):
            PENDING_LINKS.append({"id": sm.group(2).lower(), "slug": sm.group(1).lower(),
                                  "url": f"https://pocketfm.com/show/{sm.group(1)}/{sm.group(2).lower()}",
                                  "title": (m.group(3) or "").strip()[:80]})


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
            _note_links_html(page)
        if not feed.get("trending"):  # blocked or empty -> render through Jina
            md = await _get(session, JINA + "https://pocketfm.com/show", label="feed-via-jina", timeout=40)
            if md:
                feed = _feed_from_markdown(md) or feed
                _note_links_md(md)
    return {k: v[:limit_per_section] for k, v in feed.items() if k in ("hero", "trending", "new", "completed", "popular")}


async def fetch_story_from_url(url: str, title_hint: str = "") -> dict | None:
    async with aiohttp.ClientSession(headers=HEADERS) as session:
        story = await _fetch_show(session, url, title_hint)
    if story:
        for k in ("match_title", "match_text"):
            story.pop(k, None)
    return story
