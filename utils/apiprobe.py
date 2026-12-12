"""Finds (and then uses) the search API that Pocket FM's own website calls.

The website's search page is filled in by JavaScript, so plain page downloads show no results.
`discover()` reads the page + its script files, looks for API addresses, tries them with a search word
and remembers the first one that returns shows. `lookup()` then uses it for every search.
"""
import asyncio
import json
import logging
import re
from urllib.parse import quote, urljoin

import aiohttp

from database.mongo import get_bot_setting, set_bot_setting
from utils import pocketfm as P

log = logging.getLogger("apiprobe")

HEX40 = re.compile(r"^[a-f0-9]{40}$")
TITLE_KEYS = ("title", "show_title", "showTitle", "name")
ASSET = re.compile(r"\.(?:js|mjs|css|png|jpe?g|webp|svg|gif|ico|woff2?|ttf|map|json\.gz)(?:\?|$)", re.I)
ABS_RE = re.compile(r"https?://[a-z0-9.-]*pocketfm[a-z0-9.-]*(?:/[A-Za-z0-9_./%{}$-]*)?", re.I)
REL_RE = re.compile(r"[\"'`](/(?:api|v\d)[A-Za-z0-9_./-]*|/[A-Za-z0-9_./-]*search[A-Za-z0-9_./-]*)[\"'`]")
PARAMS = ("q", "query", "keyword", "search")


# ---------------------------------------------------------------- reading answers
def extract_shows(obj) -> list[dict]:
    """Walk any JSON and collect shows: a dict that holds a 40-hex id (+ title / slug if present)."""
    out, seen = [], set()

    def walk(o):
        if isinstance(o, dict):
            ids = [v for v in o.values() if isinstance(v, str) and HEX40.match(v)]
            if ids and ids[0] not in seen:
                seen.add(ids[0])
                title = next((o[k] for k in TITLE_KEYS if isinstance(o.get(k), str) and o[k]), "")
                slug = o.get("slug") if isinstance(o.get("slug"), str) and not HEX40.match(o["slug"]) else ""
                out.append({"id": ids[0], "title": title, "slug": slug})
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(obj)
    return out


def show_url(sh: dict) -> str:
    return f"https://pocketfm.com/show/{sh['slug']}/{sh['id']}" if sh.get("slug") else f"https://pocketfm.com/show/{sh['id']}"


# ---------------------------------------------------------------- using the API
async def _fetch(session, url: str, timeout: int = 10):
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            ctype = r.headers.get("Content-Type", "")
            text = await r.text(errors="ignore") if r.status == 200 else ""
            return r.status, ctype, text[:2_000_000]
    except Exception as e:
        return 0, type(e).__name__, ""


async def lookup(q: str) -> list[str]:
    template = await get_bot_setting("search_api", "")
    if not template:
        return []
    url = template.replace("{q}", quote(q))
    async with aiohttp.ClientSession(headers=P.HEADERS) as session:
        status, _, text = await _fetch(session, url, 12)
    if status != 200:
        return []
    try:
        shows = extract_shows(json.loads(text))
    except ValueError:
        return []
    scored = sorted(
        ((P.match_score(q, sh["title"] or sh["slug"].replace("-", " ")), sh) for sh in shows),
        key=lambda x: x[0], reverse=True,
    )
    return [show_url(sh) for sc, sh in scored[:6] if sc >= 0.4]


P.API_LOOKUP = lookup


# ---------------------------------------------------------------- finding the API
def candidate_endpoints(texts: list[str]) -> list[str]:
    found: dict[str, int] = {}
    for t in texts:
        for m in ABS_RE.findall(t):
            u = m.rstrip("/.,;")
            if "/" in u.split("//", 1)[1] and not ASSET.search(u):     # needs a path, not just a host name
                found[u] = found.get(u, 0) + 1
        for m in REL_RE.findall(t):
            found["https://pocketfm.com" + m] = found.get("https://pocketfm.com" + m, 0) + 1
    good = [u for u in found if not ASSET.search(u) and ("search" in u.lower() or "/api" in u.lower() or "/v2" in u.lower())]
    # search-looking addresses first
    good.sort(key=lambda u: (("search" not in u.lower()), -found[u]))
    return good[:30]


def _with_param(ep: str, param: str, q: str) -> str:
    ep = re.sub(r"\{[^}]*\}", "x", ep)        # template holes like ${id} -> harmless text
    return f"{ep}{'&' if '?' in ep else '?'}{param}={quote(q)}"


async def discover(q: str) -> tuple[str, str]:
    """-> (report, working url template or '')"""
    lines: list[str] = []
    async with aiohttp.ClientSession(headers=P.HEADERS) as session:
        status, _, page = await _fetch(session, f"https://pocketfm.com/search?q={quote(q)}", 15)
        lines.append(f"search page: HTTP {status}, {len(page)} bytes")
        scripts = [urljoin("https://pocketfm.com/", u) for u in re.findall(r'<script[^>]+src="([^"]+)"', page)]
        scripts = [u for u in scripts if "pocketfm" in u or u.startswith("/")][:25]
        lines.append(f"script files: {len(scripts)}")

        sem = asyncio.Semaphore(6)

        async def js(u):
            async with sem:
                return (await _fetch(session, u, 20))[2]

        texts = [page] + list(await asyncio.gather(*(js(u) for u in scripts)))
        eps = candidate_endpoints(texts)
        lines.append(f"possible API addresses: {len(eps)}")
        lines += [f"  - {e[:110]}" for e in eps[:12]]

        working, tried = "", 0
        for ep in eps:
            for param in (PARAMS if "search" in ep.lower() else PARAMS[:1]):
                if tried >= 60:
                    break
                tried += 1
                url = _with_param(ep, param, q)
                st, ctype, text = await _fetch(session, url, 8)
                shows = []
                if st == 200 and ("json" in ctype.lower() or text[:1] in ("{", "[")):
                    try:
                        shows = extract_shows(json.loads(text))
                    except ValueError:
                        pass
                words = [w for w in re.findall(r"[a-z]{3,}", q.lower())]
                hit = any(w in (text.lower()) for w in words) if words else False
                lines.append(f"  test {st} {ctype[:16]:16} shows={len(shows):2} match={'yes' if hit else 'no '} {url[:80]}")
                if st == 200 and shows and hit:
                    working = url.replace(quote(q), "{q}")
                    break
            if working:
                break
    lines.append(f"RESULT: {'FOUND ' + working if working else 'no working search API found'}")
    return "\n".join(lines), working


async def discover_and_save(q: str) -> str:
    report, working = await discover(q)
    if working:
        await set_bot_setting("search_api", working)
    return report
