"""Simple English spell-checker backed by pyspellchecker.

Used by the /api/spellcheck endpoint that prose blocks call to underline
misspelled words and offer corrections. Import-safe: if pyspellchecker is
not installed, every word reports ``correct: True`` and the UI simply shows
no underline.
"""
from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=1)
def _checker():
    try:
        from spellchecker import SpellChecker
    except ImportError:
        return None
    return SpellChecker()


def available() -> bool:
    """True when pyspellchecker is installed (so ``check_words`` can actually flag words)."""
    return _checker() is not None


def check_words(words: list[str]) -> dict[str, dict]:
    """Return ``{word: {"correct": bool, "suggestions": [str]}}``.

    Words shorter than 3 characters, containing digits, or with no letters
    are silently treated as correct so we don't flag ``a``, ``kg``, ``2nd``.
    """
    sp = _checker()
    if not words:
        return {}
    if sp is None:
        return {w: {"correct": True, "suggestions": [], "disabled": True} for w in words}

    to_check: list[str] = []
    for w in words:
        wl = w.lower()
        if len(wl) <= 2:
            continue
        if not any(c.isalpha() for c in wl):
            continue
        if any(c.isdigit() for c in wl):
            continue
        to_check.append(wl)

    unknown = sp.unknown(to_check) if to_check else set()
    unknown_lower = {u.lower() for u in unknown}

    out: dict[str, dict] = {}
    for w in words:
        wl = w.lower()
        if wl in unknown_lower:
            cands = sp.candidates(wl) or set()
            best = sp.correction(wl)
            suggestions = sorted(cands, key=lambda x: (x != best, x))[:5]
            out[w] = {"correct": False, "suggestions": suggestions}
        else:
            out[w] = {"correct": True, "suggestions": []}
    return out