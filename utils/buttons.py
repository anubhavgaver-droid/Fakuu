"""Inline-keyboard buttons with the coloured styles Telegram supports (primary = blue, success = green, danger = red).
If the installed Kurigram does not know `style`, the button is created without a colour instead of crashing."""
from pyrogram.types import InlineKeyboardButton, WebAppInfo

try:
    from pyrogram.enums import ButtonStyle
except Exception:          # older library
    ButtonStyle = None

STYLES = ("primary", "success", "danger")


def btn(text: str, *, callback_data: str | None = None, url: str | None = None,
        web_app_url: str | None = None, style: str | None = None) -> InlineKeyboardButton:
    kw = {}
    if callback_data is not None:
        kw["callback_data"] = callback_data
    if url:
        kw["url"] = url
    if web_app_url:
        kw["web_app"] = WebAppInfo(url=web_app_url)
    if style in STYLES and ButtonStyle is not None:
        member = getattr(ButtonStyle, style.upper(), None)
        if member is not None:
            try:
                return InlineKeyboardButton(text, style=member, **kw)
            except TypeError:
                pass
    return InlineKeyboardButton(text, **kw)


def from_spec(b: dict) -> InlineKeyboardButton:
    """Library-neutral dict -> button (same dicts are sent as JSON inside rich messages)."""
    return btn(b["text"], callback_data=b.get("callback_data"), url=b.get("url"),
               web_app_url=(b.get("web_app") or {}).get("url"), style=b.get("style"))
