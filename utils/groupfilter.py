"""Decides whether a group message even *looks like* a story-name search.
Normal chit-chat must never trigger a search, a 'Searching...' message or a 'not found' reply."""
import re
import time
from difflib import SequenceMatcher

from database.mongo import all_titles
from utils.pocketfm import match_score, to_english

# very common chat words (English + Hinglish). Used only for UNKNOWN titles; known titles always pass.
CHAT_WORDS = set("""
hi hello hey hii hlo ok okay k kk kya kyaa hai hain hn nahi nahin nhi haan han ha ji jee bhai bro sir madam bhaiya didi
kaise kaisa kaisi kab kaun kyun kyu kahan kaha kidhar kitna kitne kitni mujhe mujhko mera meri mere tum tu aap hum hame main mai
me se ko ka ki ke ne par pe aur ya bhi to toh tha thi the hoon hu ho hona raha rahi rahe karo kar karna kr kro de do dena le lo
lena aa aao jao ja chalo chal abhi kal aaj subah raat good morning night evening afternoon thanks thank thx please plz pls sorry
welcome lol haha hehe story stories episode episodes part link bhejo bhej dedo dedena chahiye chahie dalo daalo send upload karo lmao yes no yeah yep nope nice great wow super mast badhiya sahi galat accha acha theek thik kuch koi sab sabhi
ye yeh wo woh is us iss uss ab phir fir kyunki isliye lekin magar agar jab tab how what why when where who which are was were am be
been does did have has had will would can could should but if so this that it you your i me my
we our they them he she him her his bye gn gm done wait ruko ruk bata batao bol bolo suno dekho dekh mil milega mila nahi
""".split())

# words that appear inside real titles ("The Return of Tiger") -> neutral, ignored in the chit-chat ratio
NEUTRAL = {"the", "a", "an", "of", "in", "on", "at", "for", "with", "and", "or", "to"}

_URL = re.compile(r"https?://|www\.|t\.me/", re.I)
_EMOJI_OR_SYMBOL_ONLY = re.compile(r"^[\W\d_]+$", re.UNICODE)


def looks_like_story_query(text: str, is_reply_to_other: bool = False) -> bool:
    """Cheap pre-check for unknown names (before any web search)."""
    t = text.strip()
    if is_reply_to_other:                      # replying to another member = a conversation
        return False
    if not (3 <= len(t) <= 45) or "\n" in t:
        return False
    if _URL.search(t) and "pocketfm.com/show/" not in t:
        return False
    if "@" in t or _EMOJI_OR_SYMBOL_ONLY.match(t):
        return False
    if t.endswith("?") or t.count("!") > 1:    # questions / shouting are chat, not titles
        return False
    words = re.findall(r"[^\W_]+", t, re.UNICODE)
    if not words or len(words) > 6:
        return False
    content = [w for w in words if w.lower() not in NEUTRAL]
    if not content:
        return False
    chatty = sum(1 for w in content if w.lower() in CHAT_WORDS)
    if chatty / len(content) >= 0.5:           # mostly everyday words
        return False
    return True


# ---- instant match against titles we already know
_cache = {"at": 0.0, "titles": []}


async def _titles():
    if time.time() - _cache["at"] > 120:
        try:
            _cache["titles"] = await all_titles()
            _cache["at"] = time.time()
        except Exception:
            pass
    return _cache["titles"]


def invalidate_titles():
    _cache["at"] = 0.0


async def scored_titles(text: str, threshold: float = 0.6, limit: int = 12,
                        platforms: list[str] | None = None) -> list[tuple[str, float]]:
    """Known stories (titles + names people typed before) that match the text -> [(key, score)], best first."""
    q = to_english(text.strip())
    if len(q) < 2:
        return []
    qw = set(re.findall(r"[a-z0-9]+", q.lower()))
    best: dict[str, float] = {}
    for key, name, plat in await _titles():
        if platforms and plat not in platforms:
            continue
        tw = set(re.findall(r"[a-z0-9]+", name.lower()))
        # quick reject: no word in common (typos are allowed through a loose first-letters check)
        if qw and tw and not (qw & tw) and not any(a[:3] == b[:3] for a in qw for b in tw):
            continue
        sc = match_score(q, name)
        if sc >= threshold and sc > best.get(key, 0.0):
            best[key] = sc
    return sorted(best.items(), key=lambda kv: kv[1], reverse=True)[:limit]


async def known_story_key(text: str, threshold: float = 0.8, platforms: list[str] | None = None) -> str | None:
    """Key of an already-known story whose title (or typed name) matches the text (typo tolerant)."""
    top = await scored_titles(text, threshold, 1, platforms)
    return top[0][0] if top else None


# ---- per-group throttle for web searches
_search_log: dict[int, list[float]] = {}


def group_search_allowed(chat_id: int, per_minute: int = 30) -> bool:
    now = time.time()
    hits = [t for t in _search_log.get(chat_id, []) if now - t < 60]
    if len(hits) >= per_minute:
        _search_log[chat_id] = hits
        return False
    hits.append(now)
    _search_log[chat_id] = hits
    return True
