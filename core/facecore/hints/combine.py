"""Führt strukturierte Hinweise, OCR-Beschriftungen und Bildunterschrift zusammen (ohne IO)."""
from .normalize import clean_name, looks_like_name, norm_name
from .schema import ParsedCaption, PersonHint, ResolvedHints
from .validate import name_in_text


def _from_structured(hints: list[dict]) -> ResolvedHints:
    persons = [PersonHint(raw_name=h["name"], external_id=h.get("external_id"), row=h.get("row"),
                          position=h.get("position"), source="structured") for h in hints]
    positioned = [p for p in persons if p.row is not None or p.position is not None]
    if positioned and len(positioned) == len(persons):
        for p in persons:
            p.row = p.row or 0
        n_rows = max(p.row for p in persons) + 1
        lengths = [0] * n_rows
        for p in persons:
            if p.position is None:
                return _unordered(persons, "structured", ["structured_partial_positions"])
            lengths[p.row] = max(lengths[p.row], p.position + 1)
        return ResolvedHints(layout="rows", persons=persons, row_lengths=lengths, method="structured")
    return _unordered(persons, "structured", [])


def _unordered(persons: list[PersonHint], method: str, problems: list[str]) -> ResolvedHints:
    for p in persons:
        p.row = p.position = None
    layout = "single" if len(persons) == 1 else ("unordered" if persons else "none")
    return ResolvedHints(layout=layout, persons=persons, method=method, problems=problems)


def _from_caption(parsed: ParsedCaption, source: str) -> ResolvedHints:
    conf = 0.9 if source == "caption_rule" else 0.75
    if parsed.layout == "rows":
        persons, lengths = [], []
        for ri, row in enumerate(parsed.rows):
            lengths.append(len(row.names))
            for pi, name in enumerate(row.names):
                if name:
                    persons.append(PersonHint(raw_name=name, row=ri, position=pi, source=source, confidence=conf))
        return ResolvedHints(layout="rows", persons=persons, row_lengths=lengths,
                             unplaced=parsed.unplaced, method=source)
    persons = [PersonHint(raw_name=n, source=source, confidence=conf) for n in parsed.unordered]
    res = _unordered(persons, source, [])
    res.unplaced = parsed.unplaced
    return res


def ocr_name_labels(ocr_boxes: list[dict], min_score: float = 0.6) -> list[PersonHint]:
    out = []
    for b in ocr_boxes:
        text = clean_name(b.get("text", ""))
        if b.get("score", 0) >= min_score and looks_like_name(text) and len(text) >= 3:
            out.append(PersonHint(raw_name=text, ocr_box=b["box"], source="ocr", confidence=0.85))
    return out


def combine(structured: list[dict], parsed: ParsedCaption | None, caption_source: str | None,
            caption_text: str, ocr_labels: list[PersonHint], problems: list[str]) -> ResolvedHints:
    """Rangfolge: strukturiert > OCR-Beschriftung > Regel-Parser > LLM."""
    problems = list(problems)
    caption_res = _from_caption(parsed, caption_source) if parsed and caption_source else None

    if structured:
        res = _from_structured(structured)
        if caption_res and caption_res.persons:
            a = {norm_name(p.raw_name) for p in res.persons}
            b = {norm_name(p.raw_name) for p in caption_res.persons}
            if a != b:
                problems.append("structured_caption_mismatch")
            # Reihenfolge aus der Bildunterschrift übernehmen, wenn der Connector keine hat
            if res.layout != "rows" and caption_res.layout == "rows" and a == b:
                res = caption_res
                res.method = "structured+caption"
    elif ocr_labels:
        # Volle Namen aus der Bildunterschrift bevorzugen ("K. Huber" -> "Karl Huber")
        if caption_res:
            for lab in ocr_labels:
                for p in caption_res.persons:
                    if name_in_text(lab.raw_name, p.raw_name) or name_in_text(p.raw_name, lab.raw_name):
                        lab.raw_name = p.raw_name
                        break
            if len(caption_res.persons) != len(ocr_labels):
                problems.append("ocr_caption_count_mismatch")
        res = ResolvedHints(layout="ocr_labels", persons=ocr_labels, method="ocr")
    elif caption_res:
        res = caption_res
    else:
        res = ResolvedHints(layout="none", method="none")

    if caption_res and not res.unplaced:
        res.unplaced = caption_res.unplaced
    res.problems = problems + res.problems
    serious = [p for p in res.problems if not p.startswith("duplicate_name")]
    res.needs_review = bool(serious)
    return res
