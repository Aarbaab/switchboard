"""Which language is the caller speaking? A small, explainable detector.

Used for reporting (language mix, conversion by language) and for the live
panel. The agent itself follows the caller's language on its own; this just
measures it. Returns "en", "fr", "es", "other" (a non-Latin script, e.g.
Punjabi, Mandarin, Hindi, Arabic) or None when there's too little to tell.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter

LANGUAGE_NAMES = {"en": "English", "fr": "French", "es": "Spanish", "other": "Other language"}

_NON_LATIN = re.compile(
    "[Ѐ-ӿ֐-׿؀-ۿऀ-ॿ਀-੿઀-૿஀-௿"
    "฀-๿ᄀ-ᇿ぀-ヿ㐀-䶿一-鿿가-힯]")

# Words that are common in each language and rare in the others.
_WORDS = {
    "en": set("""the i you my is and to need it of have what with this that want my our we your yes please
              hello hi house home roof car insurance looking help can get just about thanks thank""".split()),
    "fr": set("""je j vous est le les des une bonjour merci oui pour avec mon ma mes besoin maison c pas
              qui dans sur et au du toit voiture assurance aide voudrais veux suis avez fuit chauffage
              salut allo quoi comment""".split()),
    "es": set("""hola gracias necesito casa quiero para con mi mis el los las una esta está por favor seguro
              tengo puede ayuda techo coche carro buenos buenas dias días soy usted""".split()),
}
_ACCENT_HINTS = {"fr": set("éèêàçùâîôûœ"), "es": set("ñ¿¡áíóú")}


def detect_language(text: str | None) -> str | None:
    if not text or not text.strip():
        return None
    if _NON_LATIN.search(text):
        return "other"
    lowered = text.lower()
    tokens = re.findall(r"[a-zà-ÿñ]+", lowered)
    if not tokens:
        return None
    plain = [unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode() for t in tokens]
    scores = Counter()
    for lang, words in _WORDS.items():
        scores[lang] = sum(1 for t in plain if t in words)
    for lang, chars in _ACCENT_HINTS.items():
        scores[lang] += 2 * sum(1 for ch in lowered if ch in chars)
    (best, top), *rest = scores.most_common()
    runner_up = rest[0][1] if rest else 0
    if top >= 2 and top > runner_up:
        return best
    if top >= 1 and len(tokens) <= 3 and top > runner_up:     # short replies: "oui", "merci", "gracias"
        return best
    return None


class LanguageTracker:
    """Keeps a running tally of the caller's language over a call."""

    def __init__(self):
        self.counts = Counter()

    def add(self, text: str | None) -> str | None:
        lang = detect_language(text)
        if lang:
            self.counts[lang] += 1
        return lang

    @property
    def language(self) -> str | None:
        """The call's language: the most-used non-English language if it's at least a third of the
        caller's turns (a French caller who says "okay" twice is still a French caller), else English."""
        if not self.counts:
            return None
        total = sum(self.counts.values())
        others = [(n, lang) for lang, n in self.counts.items() if lang != "en" and n * 3 >= total]
        if others:
            return max(others)[1]
        return self.counts.most_common(1)[0][0]
