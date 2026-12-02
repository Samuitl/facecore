"""LLM-Fallback über Ollama: strukturiert Bildunterschriften, die die Regeln nicht schaffen."""
import json

from ..config import settings
from .schema import ParsedCaption, ParsedRow

PROMPT_VERSION = "v1"

SYSTEM_PROMPT = """Du extrahierst aus Bildunterschriften historischer Fotos, welche Personen abgebildet sind.
Regeln:
- Übernimm Namen exakt so, wie sie im Text stehen (inkl. Titel). Erfinde nichts.
- Gib Reihen und Reihenfolge NUR an, wenn der Text sie ausdrücklich nennt
  (z. B. "von links", "v.l.n.r.", "vordere Reihe", "sitzend", "stehend").
  Sonst setze order auf "none" und verwende eine einzige Reihe mit row "single".
- Unbekannte Personen an einer Position ("unbekannt", "N.N.") als null eintragen.
- Personen, die genannt, aber nicht abgebildet sind (Fotograf, Atelier, Erwähnte), kommen in "unplaced".
- Orte, Daten, Vereine und Ereignisse sind keine Personen.
Antworte nur mit JSON nach dem vorgegebenen Schema."""

SCHEMA = {
    "type": "object",
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "row": {"type": "string", "enum": ["front", "middle", "back", "single"]},
                    "order": {"type": "string", "enum": ["left_to_right", "right_to_left", "none"]},
                    "names": {"type": "array", "items": {"type": ["string", "null"]}},
                },
                "required": ["row", "order", "names"],
            },
        },
        "unplaced": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["rows", "unplaced"],
}

_RANK = {"front": 0, "single": 1, "middle": 1, "back": 2}


class LLMUnavailable(Exception):
    pass


def to_parsed(data: dict) -> ParsedCaption:
    """Wandelt die LLM-Antwort in ParsedCaption um (ohne Validierung)."""
    rows = [r for r in data.get("rows", []) if r.get("names")]
    unplaced = [u for u in data.get("unplaced", []) if isinstance(u, str) and u.strip()]
    if not rows:
        return ParsedCaption(layout="none", unplaced=unplaced)
    ordered = any(r.get("order") in ("left_to_right", "right_to_left") for r in rows)
    if not ordered:
        names = [n for r in rows for n in r["names"] if isinstance(n, str) and n.strip()]
        if len(names) == 1:
            return ParsedCaption(layout="single", unordered=names, unplaced=unplaced)
        return ParsedCaption(layout="unordered" if names else "none", unordered=names, unplaced=unplaced)
    out = []
    for r in sorted(rows, key=lambda r: _RANK.get(r.get("row"), 1)):
        names = [n if isinstance(n, str) and n.strip() else None for n in r["names"]]
        if r.get("order") == "right_to_left":
            names.reverse()
        out.append(ParsedRow(names=names))
    return ParsedCaption(layout="rows", rows=out, unplaced=unplaced)


def parse_with_llm(text: str, model: str | None = None, timeout: float = 180.0) -> tuple[ParsedCaption, dict]:
    import httpx

    model = model or settings.ollama_model
    payload = {
        "model": model,
        "stream": False,
        "format": SCHEMA,
        "options": {"temperature": 0},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Bildunterschrift:\n{text}"},
        ],
    }
    try:
        r = httpx.post(f"{settings.ollama_url}/api/chat", json=payload, timeout=timeout)
        r.raise_for_status()
        content = r.json()["message"]["content"]
        data = json.loads(content)
    except (httpx.HTTPError, KeyError, json.JSONDecodeError) as e:
        raise LLMUnavailable(str(e)) from e
    return to_parsed(data), data
