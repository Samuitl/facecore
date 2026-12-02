"""Ingest: einheitlicher Eingang für alle Connectoren, API-Clients und das Dashboard."""
import hashlib
import io
import re
import secrets

from PIL import Image, UnidentifiedImageError

from .db import Jsonb, audit, tx
from .models import ImageIngestMeta
from .queue import enqueue_media
from .storage import storage

MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "TIFF": "image/tiff",
        "GIF": "image/gif", "BMP": "image/bmp", "MPO": "image/jpeg"}


class IngestError(ValueError):
    pass


def parse_year(date: str | None) -> int | None:
    if not date:
        return None
    m = re.search(r"\b(1[5-9]\d\d|20\d\d)\b", date)
    return int(m.group(1)) if m else None


def get_or_create_source(conn, key: str, kind: str = "api") -> int:
    row = conn.execute("SELECT id FROM sources WHERE key = %s", (key,)).fetchone()
    if row:
        return row["id"]
    return conn.execute("INSERT INTO sources (key, kind) VALUES (%s, %s) RETURNING id", (key, kind)).fetchone()["id"]


def create_api_key(conn, key: str, kind: str, description: str | None) -> str:
    """Legt eine Quelle mit API-Key an. Der Key wird nur einmal im Klartext zurückgegeben."""
    token = "fc_" + secrets.token_urlsafe(32)
    h = hashlib.sha256(token.encode()).hexdigest()
    conn.execute(
        "INSERT INTO sources (key, kind, description, api_key_hash) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (key) DO UPDATE SET api_key_hash = EXCLUDED.api_key_hash, description = EXCLUDED.description",
        (key, kind, description, h))
    return token


def source_for_api_key(conn, token: str) -> dict | None:
    h = hashlib.sha256(token.encode()).hexdigest()
    return conn.execute("SELECT id, key, kind FROM sources WHERE api_key_hash = %s", (h,)).fetchone()


def ingest_image(data: bytes, meta: ImageIngestMeta, source_key: str, actor: str) -> dict:
    if not data:
        raise IngestError("Leere Datei")
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = im.format
            im.verify()
    except (UnidentifiedImageError, OSError) as e:
        raise IngestError(f"Keine gültige Bilddatei: {e}") from e
    mime = MIME.get(fmt or "", "application/octet-stream")
    sha = hashlib.sha256(data).hexdigest()

    with tx() as conn:
        existing = conn.execute("SELECT id FROM media WHERE sha256 = %s", (sha,)).fetchone()
        if existing:
            return {"media_id": existing["id"], "duplicate": True}
        if meta.consent.consent_id is not None:
            if not conn.execute("SELECT 1 FROM consents WHERE id = %s", (meta.consent.consent_id,)).fetchone():
                raise IngestError(f"Einwilligung {meta.consent.consent_id} existiert nicht")
        source_id = get_or_create_source(conn, source_key, meta.source.connector)
        key = storage.key_for(sha, mime)
        storage.put(key, data)
        c = meta.context
        mid = conn.execute(
            """INSERT INTO media (source_id, sha256, storage_key, mime, source_url, license, retrieved_at,
                                  taken_raw, taken_year, place, caption, alt_text, title, options, basis, consent_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (source_id, sha, key, mime, meta.source.url, meta.source.license, meta.source.retrieved_at,
             c.date, parse_year(c.date), c.place, c.caption, c.alt_text, c.title,
             Jsonb(meta.options.model_dump()), meta.consent.basis, meta.consent.consent_id)).fetchone()["id"]
        for h in meta.hints:
            conn.execute(
                "INSERT INTO media_hints (media_id, raw_name, external_id, row_idx, position, source) "
                "VALUES (%s, %s, %s, %s, %s, 'structured')",
                (mid, h.name, h.external_id, h.row, h.position))
        audit(conn, actor, "ingest", "media", mid, source=source_key, sha256=sha)
    enqueue_media(mid)
    return {"media_id": mid, "duplicate": False}


def requeue(media_id: int) -> None:
    with tx() as conn:
        conn.execute("UPDATE media SET status = 'queued' WHERE id = %s", (media_id,))
    enqueue_media(media_id)
