"""Hint-Resolver mit IO: Cache, LLM, OCR-Ergebnisse, Verknüpfung mit Personen, Speicherung."""
import hashlib

from ..config import settings
from ..db import Jsonb
from ..persons import link_name
from .combine import combine, ocr_name_labels
from .llm import PROMPT_VERSION, LLMUnavailable, parse_with_llm
from .normalize import normalize_text
from .rules import parse_caption
from .schema import ParsedCaption, ResolvedHints
from .validate import validate_parsed


def caption_text(media: dict) -> str:
    return next((t for t in (media.get("caption"), media.get("alt_text"), media.get("title")) if t and t.strip()), "")


def parse_text(conn, text: str) -> tuple[ParsedCaption | None, str | None, list[str]]:
    """Regeln zuerst, dann (gecachtes) LLM. Gibt (parsed, quelle, probleme) zurück."""
    if not text.strip():
        return None, None, []
    parsed = parse_caption(text)
    if parsed is not None:
        return parsed, "caption_rule", []

    norm = normalize_text(text)
    model = settings.ollama_model
    key = hashlib.sha256(f"{model}|{PROMPT_VERSION}|{norm}".encode()).hexdigest()
    row = conn.execute("SELECT result FROM hint_cache WHERE text_hash = %s", (key,)).fetchone()
    if row:
        return ParsedCaption.model_validate(row["result"]["parsed"]), "caption_llm", row["result"]["problems"]
    try:
        llm_parsed, raw = parse_with_llm(norm)
    except LLMUnavailable:
        return None, None, ["llm_unavailable"]
    parsed, problems = validate_parsed(llm_parsed, norm)
    conn.execute(
        "INSERT INTO hint_cache (text_hash, result, model, prompt_version) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (text_hash) DO NOTHING",
        (key, Jsonb({"parsed": parsed.model_dump(), "problems": problems, "raw": raw}), model, PROMPT_VERSION))
    return parsed, "caption_llm", problems


def resolve_media(conn, media: dict, ocr_boxes: list[dict] | None) -> ResolvedHints:
    structured = conn.execute(
        "SELECT raw_name AS name, external_id, row_idx AS row, position FROM media_hints "
        "WHERE media_id = %s AND source = 'structured' ORDER BY id", (media["id"],)).fetchall()
    text = caption_text(media)
    parsed, source, problems = parse_text(conn, text)
    labels = ocr_name_labels(ocr_boxes) if ocr_boxes else []
    res = combine(structured, parsed, source, text, labels, problems)

    for p in res.persons:
        pid, similar = link_name(conn, p.raw_name, p.external_id, consent_id=media.get("consent_id"))
        p.person_id = pid
        if similar:
            res.problems.append(f"name_similar:{p.raw_name}")
            conn.execute(
                "INSERT INTO review_items (kind, media_id, payload) VALUES ('name_ambiguous', %s, %s)",
                (media["id"], Jsonb({"name": p.raw_name, "person_id": pid, "similar_person_ids": similar})))

    conn.execute(
        """INSERT INTO hint_results (media_id, layout, method, unplaced, problems, needs_review, model, prompt_version, raw)
           VALUES (%(m)s, %(layout)s, %(method)s, %(unplaced)s, %(problems)s, %(nr)s, %(model)s, %(pv)s, %(raw)s)
           ON CONFLICT (media_id) DO UPDATE SET layout = EXCLUDED.layout, method = EXCLUDED.method,
             unplaced = EXCLUDED.unplaced, problems = EXCLUDED.problems, needs_review = EXCLUDED.needs_review,
             model = EXCLUDED.model, prompt_version = EXCLUDED.prompt_version, raw = EXCLUDED.raw, created_at = now()""",
        {"m": media["id"], "layout": res.layout, "method": res.method, "unplaced": res.unplaced,
         "problems": res.problems, "nr": res.needs_review,
         "model": settings.ollama_model if source == "caption_llm" else None,
         "pv": PROMPT_VERSION if source == "caption_llm" else None,
         "raw": Jsonb({"resolved": res.model_dump(), "caption": text})})
    return res
