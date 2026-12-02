"""Text- und Namensnormalisierung."""
import re
import unicodedata

TITLES = {
    "dr", "prof", "mag", "ing", "dipl", "di", "univ", "med", "phil", "jur", "techn", "rer", "nat",
    "frau", "herr", "fr", "hr", "fräulein", "frl", "sir", "lady", "mr", "mrs", "ms", "hofrat", "kommerzialrat",
    "graf", "gräfin", "fürst", "fürstin", "baron", "baronin", "freiherr", "freifrau", "erzherzog", "erzherzogin",
}
PARTICLES = {"von", "van", "der", "den", "dem", "de", "du", "da", "di", "del", "della", "la", "le", "zu", "zum",
             "zur", "vom", "ten", "ter", "y", "bin", "ibn", "al", "auf"}
ABBREVIATIONS = {"dr", "prof", "mag", "ing", "dipl", "st", "hr", "fr", "frl", "jun", "sen", "sr", "jr", "geb",
                 "verh", "gest", "bzw", "ca", "vgl", "nr", "univ", "med", "phil", "jur", "techn", "di", "u"}

_ORDER_RULES = [
    (r"\bvon\s+links\s+nach\s+rechts\b", "v.l.n.r."),
    (r"\bvon\s+rechts\s+nach\s+links\b", "v.r.n.l."),
    (r"\bv\.\s*l\.\s*n\.\s*r\.?", "v.l.n.r."),
    (r"\bv\.\s*r\.\s*n\.\s*l\.?", "v.r.n.l."),
    (r"\bvon\s+links\b", "v.l.n.r."),
    (r"\bvon\s+rechts\b", "v.r.n.l."),
    (r"\bv\.\s*l\.(?!\s*n)", "v.l.n.r."),
    (r"\bv\.\s*r\.(?!\s*n)", "v.r.n.l."),
    (r"\b(?:from\s+)?left\s+to\s+right\b|\bl\.\s*t\.\s*r\.?|\bl-r\b", "v.l.n.r."),
    (r"\b(?:from\s+)?right\s+to\s+left\b|\br\.\s*t\.\s*l\.?|\br-l\b", "v.r.n.l."),
]


def normalize_text(text: str | None) -> str:
    """Bereinigt Whitespace und vereinheitlicht Positionsangaben."""
    if not text:
        return ""
    t = unicodedata.normalize("NFC", text)
    t = t.replace(" ", " ").replace("–", "-").replace("—", "-")
    t = re.sub(r"[“”„]", '"', t)
    t = re.sub(r"\s+", " ", t).strip()
    for pattern, repl in _ORDER_RULES:
        t = re.sub(pattern, repl, t, flags=re.IGNORECASE)
    # "(v.l.n.r.)" -> "v.l.n.r.:"
    t = re.sub(r"\(\s*(v\.[lr]\.n\.[rl]\.)\s*\)\s*:?", r"\1:", t)
    return t


def fold(s: str) -> str:
    """Kleinbuchstaben ohne diakritische Zeichen (ß -> ss)."""
    s = s.casefold().replace("ß", "ss")
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def _folded(words: set[str]) -> set[str]:
    return {fold(w) for w in words}


def norm_name(name: str) -> str:
    """Normalform für den Namensabgleich: ohne Titel, Klammern, Satzzeichen."""
    n = re.sub(r"\(.*?\)", " ", name)
    n = fold(n)
    n = re.sub(r"[^\w\s-]", " ", n)
    tokens = [t for t in n.replace("-", " ").split() if t not in TITLES_F]
    return " ".join(tokens)


TITLES_F = _folded(TITLES)


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", fold(text))


_PLACEHOLDER = re.compile(
    r"^(unbekannt|unbek\.?|n\.\s?n\.?|nn|\?+|nicht\s+identifiziert|unidentifiziert|unidentified|unknown|"
    r"name\s+unbekannt|-+)$", re.IGNORECASE)


def is_placeholder(s: str) -> bool:
    return bool(_PLACEHOLDER.match(s.strip()))


def clean_name(s: str) -> str:
    s = re.sub(r"\(.*?\)", " ", s)
    s = s.strip().strip("\"'`´").strip()
    s = re.sub(r"\s+", " ", s)
    s = s.rstrip(",;:")
    # abschließenden Punkt entfernen, außer nach Initial oder Abkürzung
    m = re.search(r"(\w+)\.$", s)
    if m and len(m.group(1)) > 1 and fold(m.group(1)) not in ABBREVIATIONS:
        s = s[:-1]
    return s.strip()


def looks_like_name(s: str) -> bool:
    """Konservativ: lieber ablehnen (dann übernimmt das LLM) als falsch akzeptieren."""
    s = s.strip()
    if not s or len(s) > 60 or re.search(r"\d", s):
        return False
    parts = s.split()
    if not 1 <= len(parts) <= 7:
        return False
    has_upper = False
    for p in parts:
        core = p.strip(".,'’-")
        if not core:
            return False
        low = fold(core)
        if core[0].isupper():
            has_upper = True
            continue
        if low in PARTICLES or low in TITLES_F or low in ABBREVIATIONS:
            continue
        return False
    return has_upper
