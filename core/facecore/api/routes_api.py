"""JSON-API für Connectoren (Authentifizierung per X-API-Key)."""
import json

import httpx
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import ValidationError

from ..config import settings
from ..db import tx
from ..facts import FactError, apply_person_update
from ..ingest import IngestError, ingest_image, source_for_api_key
from ..models import ImageIngestMeta, PersonUpdate
from ..persons import search_persons
from ..recognition import candidates

router = APIRouter(prefix="/api", tags=["api"])


def api_source(x_api_key: str = Header(...)) -> dict:
    with tx() as conn:
        src = source_for_api_key(conn, x_api_key)
    if not src:
        raise HTTPException(401, "Ungültiger API-Key")
    return src


@router.post("/ingest/image")
async def ingest_image_endpoint(file: UploadFile = File(...), meta: str = Form("{}"),
                                src: dict = Depends(api_source)):
    """Multipart: file = Bild, meta = JSON nach ImageIngestMeta."""
    try:
        m = ImageIngestMeta.model_validate(json.loads(meta or "{}"))
    except (json.JSONDecodeError, ValidationError) as e:
        raise HTTPException(422, f"Ungültige Metadaten: {e}") from e
    try:
        return ingest_image(await file.read(), m, src["key"], actor=src["key"])
    except IngestError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/ingest/person")
def ingest_person(update: PersonUpdate, src: dict = Depends(api_source)):
    try:
        with tx() as conn:
            return apply_person_update(conn, update, src["key"], actor=src["key"])
    except FactError as e:
        raise HTTPException(422, str(e)) from e


@router.get("/media/{media_id}")
def get_media(media_id: int, src: dict = Depends(api_source)):
    with tx() as conn:
        m = conn.execute("SELECT id, status, error, caption, taken_raw, place, source_url, width, height "
                         "FROM media WHERE id = %s", (media_id,)).fetchone()
        if not m:
            raise HTTPException(404)
        m["faces"] = conn.execute(
            """SELECT f.id, f.bbox, f.quality, f.usable, fa.person_id, p.display_name, fa.method,
                      fa.confidence, fa.confirmed
               FROM faces f LEFT JOIN face_assignments fa ON fa.face_id = f.id
               LEFT JOIN persons p ON p.id = fa.person_id WHERE f.media_id = %s ORDER BY f.id""",
            (media_id,)).fetchall()
        m["hints"] = conn.execute("SELECT layout, method, problems, needs_review, raw FROM hint_results "
                                  "WHERE media_id = %s", (media_id,)).fetchone()
    return m


@router.get("/persons")
def list_persons(q: str, src: dict = Depends(api_source)):
    with tx() as conn:
        return search_persons(conn, q)


@router.get("/persons/{person_id}")
def get_person(person_id: int, src: dict = Depends(api_source)):
    with tx() as conn:
        p = conn.execute("SELECT id, display_name, status, wikidata_id, merged_into FROM persons WHERE id = %s",
                         (person_id,)).fetchone()
        if not p:
            raise HTTPException(404)
        p["profile"] = conn.execute("SELECT profile FROM person_profile WHERE person_id = %s",
                                    (person_id,)).fetchone()["profile"]
        p["aliases"] = [r["alias"] for r in conn.execute(
            "SELECT alias FROM person_aliases WHERE person_id = %s", (person_id,))]
        p["face_count"] = conn.execute("SELECT count(*) AS n FROM face_assignments WHERE person_id = %s",
                                       (person_id,)).fetchone()["n"]
    return p


def search_by_image(data: bytes) -> dict:
    r = httpx.post(f"{settings.face_service_url}/analyze", files={"file": ("query", data)}, timeout=300)
    r.raise_for_status()
    analysis = r.json()
    out = []
    with tx() as conn:
        for f in analysis["faces"]:
            out.append({"bbox": f["bbox"], "det_score": f["det_score"],
                        "candidates": candidates(conn, f["embedding"])})
    return {"width": analysis["width"], "height": analysis["height"], "faces": out}


@router.post("/search/face")
async def search_face(file: UploadFile = File(...), src: dict = Depends(api_source)):
    return search_by_image(await file.read())
