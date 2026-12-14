"""Which story platforms the bot can search. Each group enables the ones it wants (less load, no mixed-up results)."""
import re

NAMES = {"pocketfm": "Pocket FM", "pratilipi": "Pratilipi FM"}
TAGS = {"pocketfm": "Pocket", "pratilipi": "Pratilipi"}
_POCKET_LINK = re.compile(r"pocketfm\.com/show/", re.I)


def story_platform(story: dict) -> str:
    return story.get("platform") or "pocketfm"          # records saved before Pratilipi existed are Pocket FM


def link_platform(text: str) -> str | None:
    """Which platform does a pasted link belong to (None = no story link in the text)."""
    if _POCKET_LINK.search(text or ""):
        return "pocketfm"
    from utils import pratilipi          # imported here: pratilipi needs pocketfm, not the other way round
    return "pratilipi" if pratilipi.urls_in(text) else None


def enabled_platforms(settings: dict) -> list[str]:
    out = []
    if settings.get("pf_pocketfm", True):
        out.append("pocketfm")
    if settings.get("pf_pratilipi", False):
        out.append("pratilipi")
    return out
