"""Verarbeitungspipeline für ein Medium (läuft im Worker).

Gesichter erkennen -> Hinweise auflösen -> zuordnen -> unbekannte Gesichter wiedererkennen.
"""
import logging

import httpx
import numpy as np

from .assign.matcher import FaceIn, MatchConfig, assign
from .config import settings, thresholds_for
from .db import Jsonb, audit, tx
from .hints.resolver import resolve_media
from .recognition import candidates, person_similarity
from .storage import storage

log = logging.getLogger(__name__)
RECOGNIZE_MARGIN = 0.08


def call_face_service(path: str, data: bytes, filename: str) -> dict:
    r = httpx.post(f"{settings.face_service_url}{path}", files={"file": (filename, data)}, timeout=600)
    r.raise_for_status()
    return r.json()


def face_quality(f: dict) -> tuple[float, bool]:
    usable = (f["det_score"] >= settings.min_det_score and f["face_px"] >= settings.min_face_px
              and f["blur"] >= settings.min_blur and f["frontal"] >= settings.min_frontal)
    q = (0.3 * min(f["det_score"], 1.0) + 0.3 * min(f["face_px"] / 112, 1.0)
         + 0.2 * min(f["blur"] / 150, 1.0) + 0.2 * f["frontal"])
    return round(q, 3), usable


def process_media(media_id: int) -> dict:
    with tx() as conn:
        media = conn.execute("SELECT * FROM media WHERE id = %s", (media_id,)).fetchone()
        if not media:
            return {"skipped": "not found"}
        conn.execute("UPDATE media SET status = 'processing', error = NULL WHERE id = %s", (media_id,))
    try:
        data = storage.get(media["storage_key"])
        name = media["storage_key"].rsplit("/", 1)[-1]
        analysis = call_face_service("/analyze", data, name)
        ocr = call_face_service("/ocr", data, name)["boxes"] if media["options"].get("ocr") else None
        with tx() as conn:
            summary = _store_and_assign(conn, media, analysis, ocr)
        return summary
    except Exception as e:
        log.exception("Verarbeitung von Medium %s fehlgeschlagen", media_id)
        with tx() as conn:
            conn.execute("UPDATE media SET status = 'error', error = %s WHERE id = %s", (str(e)[:2000], media_id))
        raise


def _store_and_assign(conn, media: dict, analysis: dict, ocr_boxes: list[dict] | None) -> dict:
    mid = media["id"]
    # Neuverarbeitung: alte Gesichter, Zuordnungen und offene Reviews entfernen
    old = conn.execute("SELECT id FROM faces WHERE media_id = %s", (mid,)).fetchall()
    for r in old:
        storage.drop_crop(r["id"])
    conn.execute("DELETE FROM faces WHERE media_id = %s", (mid,))
    conn.execute("DELETE FROM review_items WHERE media_id = %s AND status = 'open'", (mid,))
    conn.execute("UPDATE media SET width = %s, height = %s, grayscale = %s WHERE id = %s",
                 (analysis["width"], analysis["height"], analysis["grayscale"], mid))

    faces = []
    for f in analysis["faces"]:
        quality, usable = face_quality(f)
        fid = conn.execute(
            """INSERT INTO faces (media_id, bbox, det_score, blur, frontal, face_px, quality, usable, embedding)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (mid, f["bbox"], f["det_score"], f["blur"], f["frontal"], f["face_px"], quality, usable,
             np.asarray(f["embedding"], dtype=np.float32))).fetchone()["id"]
        faces.append({"id": fid, "bbox": f["bbox"], "usable": usable, "embedding": f["embedding"]})

    hints = resolve_media(conn, media, ocr_boxes)
    thr = thresholds_for(media["taken_year"], analysis["grayscale"])

    # Ähnlichkeit jedes Gesichts zu den Referenzen der genannten Personen
    sims: dict[tuple[int, int], float] = {}
    for hi, p in enumerate(hints.persons):
        if p.person_id is None:
            continue
        for fi, f in enumerate(faces):
            s = person_similarity(conn, f["embedding"], p.person_id, exclude_media=mid)
            if s is None:
                break                                   # Person hat keine Referenzen
            sims[(fi, hi)] = s

    face_in = [FaceIn(i, tuple(f["bbox"]), f["usable"]) for i, f in enumerate(faces)]
    cfg = MatchConfig(anchor=thr.anchor, outlier=thr.outlier, background_ratio=settings.background_face_ratio)
    result = assign(face_in, hints, sims, cfg)

    assigned_faces: set[int] = set()
    assigned_persons: set[int] = set()
    for a in result.assignments:
        hint = hints.persons[a.hint_idx]
        if hint.person_id is None or hint.person_id in assigned_persons:
            continue
        face = faces[a.face_idx]
        conn.execute(
            "INSERT INTO face_assignments (face_id, person_id, method, confidence) VALUES (%s, %s, %s, %s)",
            (face["id"], hint.person_id, a.method, a.confidence if not a.needs_review else min(a.confidence, 0.6)))
        assigned_faces.add(a.face_idx)
        assigned_persons.add(hint.person_id)
        if a.needs_review:
            conn.execute(
                "INSERT INTO review_items (kind, media_id, face_id, payload) VALUES ('assign_face', %s, %s, %s)",
                (mid, face["id"], Jsonb({"person_id": hint.person_id, "name": hint.raw_name, "method": a.method,
                                          "reason": a.reason, "confidence": a.confidence})))

    open_faces = [faces[i]["id"] for i in range(len(faces)) if i not in assigned_faces]
    for hi in result.unmatched_hints:
        hint = hints.persons[hi]
        conn.execute(
            "INSERT INTO review_items (kind, media_id, payload) VALUES ('hint_unmatched', %s, %s)",
            (mid, Jsonb({"name": hint.raw_name, "person_id": hint.person_id, "candidate_face_ids": open_faces})))

    if hints.needs_review or result.problems:
        conn.execute(
            "INSERT INTO review_items (kind, media_id, payload) VALUES ('hint_problem', %s, %s)",
            (mid, Jsonb({"problems": hints.problems + result.problems, "layout": hints.layout})))

    # Wiedererkennung für Gesichter ohne Hinweis-Zuordnung
    recognized = suggested = 0
    for i, f in enumerate(faces):
        if i in assigned_faces or not f["usable"]:
            continue
        cands = [c for c in candidates(conn, f["embedding"], exclude_media=mid)
                 if c["person_id"] not in assigned_persons]
        if not cands:
            continue
        best = cands[0]
        margin = best["sim"] - (cands[1]["sim"] if len(cands) > 1 else 0.0)
        if best["sim"] >= thr.auto and margin >= RECOGNIZE_MARGIN:
            conn.execute(
                "INSERT INTO face_assignments (face_id, person_id, method, confidence) VALUES (%s, %s, 'recognized', %s)",
                (f["id"], best["person_id"], round(best["sim"], 3)))
            assigned_persons.add(best["person_id"])
            recognized += 1
        elif best["sim"] >= thr.suggest:
            conn.execute(
                "INSERT INTO review_items (kind, media_id, face_id, payload) VALUES ('suggestion', %s, %s, %s)",
                (mid, f["id"], Jsonb({"candidates": cands[:3]})))
            suggested += 1

    conn.execute("UPDATE media SET status = 'done', processed_at = now() WHERE id = %s", (mid,))
    summary = {"faces": len(faces), "layout": hints.layout, "hint_assigned": len(assigned_faces),
               "recognized": recognized, "suggested": suggested, "unmatched_hints": len(result.unmatched_hints)}
    audit(conn, "worker", "process", "media", mid, **summary)
    return summary
