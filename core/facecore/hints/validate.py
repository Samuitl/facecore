"""Validierung von LLM-Ergebnissen gegen den Originaltext (Schutz vor Halluzinationen)."""
import re
from difflib import SequenceMatcher

from .normalize import TITLES_F, fold, norm_name, tokens
from .schema import ParsedCaption, ParsedRow

ORDER_WORDS = re.compile(
    r"links|rechts|v\.\s*[lr]\.|reihe|sitzend|stehend|vorne|hinten|oben|unten|left|right|row|seated|standing",
    re.IGNORECASE)


def _token_match(tok: str, text_tokens: list[str]) -> bool:
    if tok in text_tokens:
        return True
    if len(tok) == 1:                                  # Initiale: passt zu Wort mit gleichem Anfang
        return any(t.startswith(tok) for t in text_tokens)
    return any(SequenceMatcher(None, tok, t).ratio() >= 0.85 for t in text_tokens if abs(len(t) - len(tok)) <= 2)


def name_in_text(name: str, text: str) -> bool:
    name_toks = norm_name(name).split()
    if not name_toks:
        return False
    text_toks = [t for t in tokens(text) if t not in TITLES_F]
    return all(_token_match(t, text_toks) for t in name_toks)


def has_order_words(text: str) -> bool:
    return bool(ORDER_WORDS.search(text))


def validate_parsed(parsed: ParsedCaption, text: str) -> tuple[ParsedCaption, list[str]]:
    problems: list[str] = []

    def keep(n: str | None) -> bool:
        if n is None:
            return True
        if name_in_text(n, text):
            return True
        problems.append(f"name_not_in_text:{n}")
        return False

    seen: set[str] = set()

    def dedupe(n: str | None) -> str | None:
        if n is None:
            return None
        k = fold(n)
        if k in seen:
            problems.append(f"duplicate_name:{n}")
            return None
        seen.add(k)
        return n

    rows = [ParsedRow(names=[dedupe(n) if keep(n) else None for n in r.names]) for r in parsed.rows]
    unordered = [n for n in parsed.unordered if keep(n) and dedupe(n)]
    unplaced = [n for n in parsed.unplaced if name_in_text(n, text)]

    layout = parsed.layout
    if layout == "rows" and not has_order_words(text):
        problems.append("order_without_marker")
        unordered = [n for r in rows for n in r.names if n] + unordered
        rows = []
        layout = "single" if len(unordered) == 1 else ("unordered" if unordered else "none")
    if layout == "rows" and not any(n for r in rows for n in r.names):
        layout, rows = "none", []
    if layout in ("unordered", "single") and not unordered:
        layout = "none"
    if layout == "unordered" and len(unordered) == 1:
        layout = "single"

    return ParsedCaption(layout=layout, rows=rows, unordered=unordered, unplaced=unplaced), problems
