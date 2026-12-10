import re
import html
from urllib.parse import quote
import aiohttp
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
}


async def search_pocketfm(query: str) -> dict | None:
    q = query.strip()
    if not q:
        return None

    async with aiohttp.ClientSession(headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as session:
        search_url = f"https://html.duckduckgo.com/html/?q={quote(f'site:pocketfm.com {q}')}"
        story_url = None

        try:
            async with session.get(search_url) as resp:
                if resp.status == 200:
                    text = await resp.text()
                    soup = BeautifulSoup(text, "html.parser")
                    for a in soup.select("a.result__a"):
                        href = a.get("href", "")
                        if "pocketfm.com" in href and ("/show/" in href or "/story/" in href or "/podcast/" in href):
                            story_url = href
                            break
        except Exception:
            pass

        if not story_url:
            slug = re.sub(r"[^a-z0-9]+", "-", q.lower()).strip("-")
            if slug:
                story_url = f"https://pocketfm.com/show/{slug}"

        if not story_url:
            return None

        try:
            async with session.get(story_url, allow_redirects=True) as resp:
                if resp.status != 200:
                    return None
                page_html = await resp.text()
                final_url = str(resp.url)
        except Exception:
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
        ep_matches = re.findall(r'"(?:totalEpisodes|episodeCount|episodesCount)"\s*:\s*(\d+)', page_html)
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
            "url": final_url,
        }
