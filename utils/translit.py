"""Turn a story name typed in Hindi (Devanagari) into English letters, e.g.
'खामोश बाज़ीगर' -> 'Khaamosh Baazigar'.  Latin / Hinglish text is returned unchanged."""
import logging
from urllib.parse import quote

import aiohttp

log = logging.getLogger("translit")

_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n",
    "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n",
    "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m",
    "य": "y", "र": "r", "ल": "l", "व": "v", "श": "sh", "ष": "sh", "स": "s", "ह": "h",
}
_NUKTA = {"ज": "z", "फ": "f", "क": "q", "ख": "kh", "ग": "g", "ड": "r", "ढ": "rh"}
_VOWELS = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ऋ": "ri",
    "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au", "ऑ": "o",
}
_MATRAS = {
    "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "ृ": "ri",
    "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ॉ": "o",
}
_SIGNS = {"ं": "n", "ँ": "n", "ः": "h"}
_HALANT, _NUKTA_CH = "्", "़"


def has_devanagari(text: str) -> bool:
    return any("\u0900" <= c <= "\u097f" for c in text)


def has_indic(text: str) -> bool:
    return any("\u0900" <= c <= "\u0dff" for c in text)


def devanagari_to_latin(text: str) -> str:
    """Offline Hindi transliteration (no network). Good enough for fuzzy title matching."""
    out, i, n = [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch in _CONS:
            base = _CONS[ch]
            i += 1
            if i < n and text[i] == _NUKTA_CH:
                base = _NUKTA.get(ch, base)
                i += 1
            out.append(base)
            if i < n and text[i] in _MATRAS:
                out.append(_MATRAS[text[i]])
                i += 1
            elif i < n and text[i] == _HALANT:
                i += 1
            else:
                nxt = text[i] if i < n else " "
                word_end = not ("\u0900" <= nxt <= "\u097f") or nxt in _SIGNS and False
                if not word_end:  # inherent 'a' inside a word, dropped at the end of a word
                    out.append("a")
        elif ch in _VOWELS:
            out.append(_VOWELS[ch]); i += 1
        elif ch in _MATRAS:
            out.append(_MATRAS[ch]); i += 1
        elif ch in _SIGNS:
            out.append(_SIGNS[ch]); i += 1
        elif ch in (_HALANT, _NUKTA_CH):
            i += 1
        else:
            out.append(ch); i += 1
    return " ".join(w.capitalize() for w in "".join(out).split())


async def to_english(text: str) -> str:
    """Hindi/Indic text -> English letters (sound-alike). Latin text is returned as is."""
    text = (text or "").strip()
    if not text or not has_indic(text):
        return text
    # 1) Google's free transliteration (best quality), 2) offline fallback
    try:
        url = (
            "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=en"
            f"&dt=t&dt=rm&q={quote(text)}"
        )
        async with aiohttp.ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=6)) as r:
                data = await r.json(content_type=None)
        translit = data[0][-1][3]
        if isinstance(translit, str) and translit.strip():
            return " ".join(w.capitalize() for w in translit.split())
    except Exception as e:
        log.info("online transliteration failed (%r), using offline", e)
    if has_devanagari(text):
        return devanagari_to_latin(text)
    return text
