"""Regel-Parser für Bildunterschriften.

Erkennt die häufigen, eindeutigen Muster ("v.l.n.r.: A, B, C", Reihenangaben).
Ist er sich nicht sicher, gibt er None zurück; dann übernimmt das LLM.
"""
import re

from .normalize import ABBREVIATIONS, clean_name, fold, is_placeholder, looks_like_name, normalize_text
from .schema import ParsedCaption, ParsedRow

ORDER_RE = re.compile(r"v\.([lr])\.n\.[rl]\.\s*:?\s*", re.IGNORECASE)

# (Muster, Rang) – kleiner Rang = weiter vorne. Ränge werden später verdichtet.
_ROW_PATTERNS = [
    (r"(?:vordere|vorderste|erste|1\.)\s+reihe|\bfront\s+row\b|\bfirst\s+row\b", 0),
    (r"\bsitzend\b|\bseated\b|\bunten\b|\bvorne\b", 0),
    (r"(?:zweite|2\.|mittlere)\s+reihe|\bmiddle\s+row\b|\bsecond\s+row\b", 1),
    (r"(?:dritte|3\.)\s+reihe|\bthird\s+row\b", 2),
    (r"(?:vierte|4\.)\s+reihe", 3),
    (r"(?:hintere|hinterste|letzte|obere|oberste)\s+reihe|\bback\s+row\b|\btop\s+row\b", 50),
    (r"\bstehend\b|\bstanding\b|\boben\b|\bhinten\b", 50),
]
ROW_RE = re.compile("|".join(f"(?P<r{i}>{p})" for i, (p, _) in enumerate(_ROW_PATTERNS)), re.IGNORECASE)

CREDIT_PERSON_RE = re.compile(
    r"\b(?:foto(?:graf(?:in)?)?|photo(?:graph(?:er)?)?|aufnahme|atelier)\s*:\s*([^.;()]+)", re.IGNORECASE)
CREDIT_DROP_RE = re.compile(
    r"\b(?:quelle|source|copyright|sammlung|archiv|inv\.?\s*-?\s*nr|signatur|lizenz|license)\s*:\s*[^;]*",
    re.IGNORECASE)
COPYRIGHT_RE = re.compile(r"©[^;]*")
SPLIT_RE = re.compile(r"\s*(?:,|;|\bund\b|\bsowie\b|\bu\.\s|&|\band\b)\s*", re.IGNORECASE)


def _cut_sentence(seg: str) -> str:
    """Schneidet am ersten echten Satzende ab (nicht nach Initialen oder Abkürzungen)."""
    for m in re.finditer(r"\.(?=\s|$)", seg):
        before = re.search(r"(\w+)$", seg[:m.start()])
        word = before.group(1) if before else ""
        if len(word) == 1 or fold(word) in ABBREVIATIONS:
            continue
        return seg[:m.start()]
    return seg


def _split_names(seg: str) -> list[str | None] | None:
    seg = _cut_sentence(seg).strip(" :,-")
    if not seg:
        return None
    out: list[str | None] = []
    for part in SPLIT_RE.split(seg):
        part = part.strip()
        if not part:
            continue
        if is_placeholder(part):
            out.append(None)
            continue
        name = clean_name(part)
        if not looks_like_name(name):
            return None
        out.append(name)
    return out or None


def _extract_credits(text: str) -> tuple[str, list[str]]:
    unplaced = []
    for m in CREDIT_PERSON_RE.finditer(text):
        name = clean_name(m.group(1))
        if looks_like_name(name):
            unplaced.append(name)
    text = CREDIT_PERSON_RE.sub(" ", text)
    text = CREDIT_DROP_RE.sub(" ", text)
    text = COPYRIGHT_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip(), unplaced


def parse_caption(caption: str | None) -> ParsedCaption | None:
    text = normalize_text(caption)
    if not text:
        return ParsedCaption(layout="none")
    text, unplaced = _extract_credits(text)

    row_hits = []
    for m in ROW_RE.finditer(text):
        group = next(k for k, v in m.groupdict().items() if v)
        rank = _ROW_PATTERNS[int(group[1:])][1]
        # "1. Reihe sitzend:" -> direkt aufeinanderfolgende Marker zusammenfassen
        if row_hits and not re.search(r"\w", text[row_hits[-1][1]:m.start()]):
            row_hits[-1] = (row_hits[-1][0], m.end(), row_hits[-1][2])
            continue
        row_hits.append((m.start(), m.end(), rank))

    order_hits = list(ORDER_RE.finditer(text))
    directions = {m.group(1).lower() for m in order_hits}
    if len(directions) > 1:
        return None                                   # widersprüchliche Richtungen
    rtl = directions == {"r"}

    if not row_hits:
        if len(order_hits) != 1:
            return None                               # ohne Positionsangabe entscheiden Regeln nicht
        names = _split_names(text[order_hits[0].end():])
        if not names:
            return None
        if rtl:
            names.reverse()
        return ParsedCaption(layout="rows", rows=[ParsedRow(names=names)], unplaced=unplaced)

    # mehrere Reihen
    rows: list[tuple[int, list[str | None]]] = []
    for i, (_, hit_end, rank) in enumerate(row_hits):
        end = row_hits[i + 1][0] if i + 1 < len(row_hits) else len(text)
        seg = text[hit_end:end]
        seg = re.sub(r"^\W*(?:dahinter|davor|daneben)?\s*\(?", "", seg, flags=re.IGNORECASE)
        seg = ORDER_RE.sub("", seg, count=1).lstrip(" :)")
        names = _split_names(seg)
        if not names:
            return None
        if rtl:
            names.reverse()
        rows.append((rank, names))

    ranks = [r for r, _ in rows]
    if len(set(ranks)) != len(ranks):
        return None                                   # dieselbe Reihe doppelt genannt
    rows.sort(key=lambda x: x[0])
    return ParsedCaption(layout="rows", rows=[ParsedRow(names=n) for _, n in rows], unplaced=unplaced)
