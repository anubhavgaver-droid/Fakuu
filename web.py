import asyncio
import hashlib
import hmac
import logging
import time
from pathlib import Path
from urllib.parse import parse_qsl

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse

from info import BOT_TOKEN
from database.mongo import count_stories, list_stories
from utils import state

log = logging.getLogger("web")
router = APIRouter()

INDEX_HTML = Path(__file__).parent / "webapp" / "index.html"


def verify_init_data(init_data: str, bot_token: str, max_age: int = 86400) -> bool:
    """Validate Telegram Mini App initData (HMAC) so only real Telegram users can read the API."""
    try:
        data = dict(parse_qsl(init_data, keep_blank_values=True))
        recv_hash = data.pop("hash", None)
        if not recv_hash:
            return False
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, recv_hash):
            return False
        return time.time() - int(data.get("auth_date", "0")) <= max_age
    except Exception:
        return False


@router.get("/app", response_class=HTMLResponse)
async def mini_app():
    html = INDEX_HTML.read_text(encoding="utf-8")
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


def _ser(it: dict) -> dict:
    regular = int(it.get("total_episodes") or 0)
    extra = int(it.get("extra_episodes") or 0)
    return {
        "key": it["key"],
        "title": it["title"],
        "native_title": it.get("native_title") or "",
        "photo": it.get("photo"),
        "description": it.get("description", ""),
        "total_episodes": regular + extra,       # "Total Episodes" = Pocket FM count + extra episodes
        "regular_episodes": regular,
        "extra_episodes": extra,
        "language": it.get("language") or "",
        "status": it.get("status") or "",
        "plays": it.get("plays") or "",
        "rating": it.get("rating") or "",
        "author": it.get("author") or "",
        "genre": it.get("genre") or "",
    }


def _auth(x_init_data: str):
    if not verify_init_data(x_init_data, BOT_TOKEN):
        raise HTTPException(status_code=401, detail="Open this app from Telegram.")


@router.get("/api/home")
async def api_home(x_init_data: str = Header(default="")):
    """Everything the home screen needs in one call: banner + sections + total count."""
    _auth(x_init_data)
    banner, trending, new, completed, ongoing, total = await asyncio.gather(
        list_stories(0, 6, section="banner"),
        list_stories(0, 10, section="trending"),
        list_stories(0, 12, section="new"),
        list_stories(0, 12, section="completed"),
        list_stories(0, 12, section="ongoing"),
        count_stories(),
    )
    if not banner:  # feed not loaded yet -> use the top trending ones
        banner = trending[:6]
    return {
        "bot": state.bot_username,
        "total": total,
        "banner": [_ser(x) for x in banner],
        "trending": [_ser(x) for x in trending],
        "new": [_ser(x) for x in new],
        "completed": [_ser(x) for x in completed],
        "ongoing": [_ser(x) for x in ongoing],
    }


@router.get("/api/stories")
async def api_stories(skip: int = 0, limit: int = 24, q: str = "", section: str = "all",
                      x_init_data: str = Header(default="")):
    _auth(x_init_data)
    skip = max(skip, 0)
    limit = min(max(limit, 1), 120)
    q = q.strip()[:80]
    total, items = await asyncio.gather(count_stories(q, section), list_stories(skip, limit, q, section))
    return {"total": total, "bot": state.bot_username, "stories": [_ser(it) for it in items]}
