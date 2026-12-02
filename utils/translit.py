"""
Rough, built-in Roman transliteration for Urdu / Arabic / Hindi (Devanagari) text.

It exists only so a name typed (or a title copied) in native script never becomes an empty or broken
filename. Urdu/Arabic script normally leaves out short vowels, so this can NOT be exact - for an accurate
name, type it in Roman letters (e.g. "Bhardo Jholi Meri Ya Muhammad"). Everything it changes is logged.
"""

from __future__ import annotations

import unicodedata

_URDU = {
    "ا": "a", "آ": "aa", "ب": "b", "پ": "p", "ت": "t", "ٹ": "t", "ث": "s", "ج": "j", "چ": "ch", "ح": "h",
    "خ": "kh", "د": "d", "ڈ": "d", "ذ": "z", "ر": "r", "ڑ": "r", "ز": "z", "ژ": "zh", "س": "s", "ش": "sh",
    "ص": "s", "ض": "z", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh", "ف": "f", "ق": "q", "ک": "k", "ك": "k",
    "گ": "g", "ل": "l", "م": "m", "ن": "n", "ں": "n", "و": "o", "ہ": "h", "ە": "h", "ھ": "h", "ة": "h",
    "ء": "", "ی": "i", "ي": "i", "ى": "i", "ے": "e", "ئ": "y", "ؤ": "o", "أ": "a", "إ": "i",
    "ۃ": "h", "ؑ": "", "ؐ": "", "،": ",", "؟": "?", "۔": ".", "٫": ".",
}
_DEVA = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "ऋ": "ri", "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh",
    "ञ": "n", "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh",
    "न": "n", "प": "p", "फ": "f", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h", "क्ष": "ksh", "ज्ञ": "gy", "ड़": "r", "ढ़": "rh", "फ़": "f", "ज़": "z",
    "ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "े": "e", "ै": "ai", "ो": "o", "ौ": "au", "ं": "n",
    "ँ": "n", "ः": "h", "ृ": "ri", "्": "", "़": "", "।": ".", "ॐ": "om",
}
_DIGITS = {c: str(i) for i, c in enumerate("٠١٢٣٤٥٦٧٨٩")}
_DIGITS.update({c: str(i) for i, c in enumerate("۰۱۲۳۴۵۶۷۸۹")})
_DIGITS.update({c: str(i) for i, c in enumerate("०१२३४५६७८९")})
_SKIP = {"\u064b", "\u064c", "\u064d", "\u064e", "\u064f", "\u0650", "\u0651", "\u0652", "\u0670", "\u200c", "\u200d", "\u200e", "\u200f"}


def has_non_latin(text: str) -> bool:
    return any(ord(c) > 127 and (c in _URDU or c in _DEVA or c in _DIGITS) for c in text or "")


def to_roman(text: str) -> str:
    """Native Urdu/Arabic/Hindi script -> Roman letters (rough). Latin text passes through unchanged."""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text)
    out: list[str] = []
    i = 0
    while i < len(text):
        two = text[i:i + 2]
        ch = text[i]
        if two in _DEVA:
            out.append(_DEVA[two]); i += 2; continue
        if ch in _SKIP:
            i += 1; continue
        if ch in _DIGITS:
            out.append(_DIGITS[ch])
        elif ch in _URDU:
            out.append(_URDU[ch])
        elif ch in _DEVA:
            out.append(_DEVA[ch])
        else:
            out.append(ch)
        i += 1
    return "".join(out)
