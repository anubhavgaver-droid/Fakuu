"""Which story platforms the bot can search. Each group enables the ones it wants (less load, no mixed-up results)."""
import re

NAMES = {"pocketfm": "Pocket FM", "pratilipi": "Pratilipi FM"}
TAGS = {"pocketfm": "Pocket", "pratilipi": "Pratilipi"}
_POCKET_LINK = re.compile(r"pocketfm\.com/show/", re.I)


def story_platform(story: dict) -> str:
    return story.get("platform") or "pocketfm"          # records saved before Pratilipi existed are Pocket FM


_POCKET_OTHER = re.compile(r"pocketfm\.com/episode/|pocketfm[a-z0-9.-]*\.(?:app\.link|onelink\.me)/|pfm\.link/", re.I)
_ANY_SHORT = re.compile(r"(?:app\.link|onelink\.me|bnc\.lt|page\.link)/\S", re.I)


def link_platform(text: str) -> str | None:
    """Which platform does a pasted link belong to?  'pocketfm' | 'pratilipi' | 'short' (an app short link whose
    platform is only known after opening it) | None (no link in the text)."""
    if _POCKET_LINK.search(text or "") or _POCKET_OTHER.search(text or ""):
        return "pocketfm"
    from utils import pratilipi          # imported here: pratilipi needs pocketfm, not the other way round
    if pratilipi.urls_in(text):
        return "pratilipi"
    return "short" if _ANY_SHORT.search(text or "") else None


def enabled_platforms(settings: dict) -> list[str]:
    out = []
    if settings.get("pf_pocketfm", True):
        out.append("pocketfm")
    if settings.get("pf_pratilipi", False):
        out.append("pratilipi")
    return out


_HINT = re.compile(r"\b(pratilipi\s*fm|pratilipifm|pratilipi|pocket\s*fm|pocketfm)\b", re.I)
_FILLER = {"story", "stories", "audio", "series", "on", "from", "in", "ki", "ka", "ke", "par", "pe", "me", "mein",
           "fm", "novel", "search", "ka", "ki", "wali", "wala", "se"}


def extract_hint(text: str) -> tuple[str | None, str]:
    """'My possessive saiyaan pratilipi fm story' -> ('pratilipi', 'My possessive saiyaan').
    A platform named in the text decides the platform and is removed from the story name."""
    m = _HINT.search(text or "")
    if not m:
        return None, (text or "").strip()
    platform = "pratilipi" if m.group(1).lower().startswith("pratilipi") else "pocketfm"
    words = (text[: m.start()] + " " + text[m.end():]).split()
    while words and words[0].lower().strip(".,:;-") in _FILLER:
        words.pop(0)
    while words and words[-1].lower().strip(".,:;-") in _FILLER:
        words.pop()
    return platform, " ".join(words).strip()
