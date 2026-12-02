"""Dashboard (serverseitig gerendert, HTMX für kleine Interaktionen). Schutz per HTTP Basic Auth."""
import json
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.templating import Jinja2Templates

from ..config import settings
from ..db import Jsonb, audit, tx
from ..facts import (FactError, add_fact, apply_person_update, csv_to_updates, read_csv, release_quarantine,
                     revoke_consent)
from ..ingest import IngestError, create_api_key, ingest_image, requeue
from ..models import FactIn, ImageIngestMeta, IngestConsent, IngestContext, IngestHint, IngestOptions, \
    IngestSource, PersonUpdate
from ..persons import add_alias, create_person, delete_person, merge_persons, search_persons
from ..storage import storage
from .routes_api import search_by_image

security = HTTPBasic()


def user(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    ok = (secrets.compare_digest(credentials.username.encode(), settings.dashboard_user.encode())
          and secrets.compare_digest(credentials.password.encode(), settings.dashboard_password.encode()))
    if not ok:
        raise HTTPException(401, "Anmeldung erforderlich", headers={"WWW-Authenticate": "Basic"})
    return credentials.username


router = APIRouter(dependencies=[Depends(user)], include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["tojson_pretty"] = lambda v: json.dumps(v, ensure_ascii=False, indent=2, default=str)

PAGE = 60


def render(request: Request, name: str, **ctx):
    return templates.TemplateResponse(request, name, ctx)


def back(request: Request, default: str = "/"):
    return RedirectResponse(request.headers.get("referer") or default, status_code=303)


def assign_face(conn, face_id: int, person_id: int, actor: str, confirmed: bool = True):
    conn.execute(
        """INSERT INTO face_assignments (face_id, person_id, method, confidence, confirmed)
           VALUES (%s, %s, 'manual', 1.0, %s)
           ON CONFLICT (face_id) DO UPDATE SET person_id = EXCLUDED.person_id, method = 'manual',
             confidence = 1.0, confirmed = EXCLUDED.confirmed, updated_at = now()""",
        (face_id, person_id, confirmed))
    conn.execute("UPDATE review_items SET status = 'resolved', resolved_at = now() "
                 "WHERE face_id = %s AND status = 'open'", (face_id,))
    audit(conn, actor, "assign", "face", face_id, person_id=person_id)


async def person_from_form(conn, form, actor: str) -> int | None:
    """Formular liefert entweder person_id (Vorschlag angeklickt) oder einen neuen Namen."""
    if form.get("person_id"):
        return int(form["person_id"])
    name = (form.get("new_name") or form.get("q") or "").strip()
    if form.get("create") and name:
        return create_person(conn, name, status="confirmed", actor=actor)
    return None


# ---------- Übersicht ----------

@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    with tx() as conn:
        stats = {
            "media": {r["status"]: r["n"] for r in conn.execute("SELECT status, count(*) AS n FROM media GROUP BY status")},
            "faces": conn.execute("SELECT count(*) AS n FROM faces").fetchone()["n"],
            "assigned": conn.execute("SELECT count(*) AS n FROM face_assignments").fetchone()["n"],
            "confirmed": conn.execute("SELECT count(*) AS n FROM face_assignments WHERE confirmed").fetchone()["n"],
            "persons": conn.execute("SELECT count(*) AS n FROM persons WHERE merged_into IS NULL").fetchone()["n"],
            "review": conn.execute("SELECT count(*) AS n FROM review_items WHERE status = 'open'").fetchone()["n"],
        }
        recent = conn.execute("SELECT id, status, caption, created_at FROM media ORDER BY id DESC LIMIT 12").fetchall()
    return render(request, "index.html", stats=stats, recent=recent)


# ---------- Dateien ----------

@router.get("/files/media/{media_id}")
def media_file(media_id: int):
    with tx() as conn:
        m = conn.execute("SELECT storage_key, mime FROM media WHERE id = %s", (media_id,)).fetchone()
    if not m:
        raise HTTPException(404)
    return FileResponse(storage.path(m["storage_key"]), media_type=m["mime"])


@router.get("/files/face/{face_id}")
def face_file(face_id: int):
    with tx() as conn:
        f = conn.execute("SELECT f.bbox, m.storage_key FROM faces f JOIN media m ON m.id = f.media_id "
                         "WHERE f.id = %s", (face_id,)).fetchone()
    if not f:
        raise HTTPException(404)
    return FileResponse(storage.face_crop(f["storage_key"], face_id, f["bbox"]), media_type="image/jpeg")


# ---------- Upload ----------

@router.get("/upload", response_class=HTMLResponse)
def upload_form(request: Request):
    with tx() as conn:
        consents = conn.execute("SELECT id, subject FROM consents ORDER BY id DESC").fetchall()
    return render(request, "upload.html", consents=consents, results=None)


@router.post("/upload", response_class=HTMLResponse)
async def upload(request: Request, actor: str = Depends(user)):
    form = await request.form()
    names = [n.strip() for n in (form.get("names") or "").splitlines() if n.strip()]
    basis = form.get("basis") or "historical"
    consent_id = int(form["consent_id"]) if form.get("consent_id") else None
    results = []
    try:
        meta = ImageIngestMeta(
            source=IngestSource(connector="dashboard"),
            context=IngestContext(caption=form.get("caption") or None, date=form.get("date") or None,
                                  place=form.get("place") or None),
            hints=[IngestHint(name=n) for n in names],
            consent=IngestConsent(basis=basis, consent_id=consent_id),
            options=IngestOptions(ocr=bool(form.get("ocr"))))
    except ValueError as e:
        results.append({"file": "-", "error": str(e)})
        meta = None
    if meta:
        for f in form.getlist("files"):
            if not getattr(f, "filename", None):
                continue
            try:
                r = ingest_image(await f.read(), meta, "dashboard", actor)
                results.append({"file": f.filename, **r})
            except IngestError as e:
                results.append({"file": f.filename, "error": str(e)})
    with tx() as conn:
        consents = conn.execute("SELECT id, subject FROM consents ORDER BY id DESC").fetchall()
    return render(request, "upload.html", consents=consents, results=results)


# ---------- Medien ----------

@router.get("/media", response_class=HTMLResponse)
def media_list(request: Request, status: str = "", page: int = 0):
    with tx() as conn:
        rows = conn.execute(
            """SELECT m.id, m.status, m.caption, m.taken_raw, m.error,
                      (SELECT count(*) FROM faces f WHERE f.media_id = m.id) AS faces
               FROM media m WHERE (%s = '' OR m.status = %s) ORDER BY m.id DESC LIMIT %s OFFSET %s""",
            (status, status, PAGE, page * PAGE)).fetchall()
    return render(request, "media_list.html", rows=rows, status=status, page=page, page_size=PAGE)


@router.get("/media/{media_id}", response_class=HTMLResponse)
def media_detail(request: Request, media_id: int):
    with tx() as conn:
        m = conn.execute("SELECT m.*, s.key AS source_key FROM media m JOIN sources s ON s.id = m.source_id "
                         "WHERE m.id = %s", (media_id,)).fetchone()
        if not m:
            raise HTTPException(404)
        faces = conn.execute(
            """SELECT f.id, f.bbox, f.quality, f.usable, f.det_score, f.blur, f.frontal, f.face_px,
                      fa.person_id, fa.method, fa.confidence, fa.confirmed, p.display_name
               FROM faces f LEFT JOIN face_assignments fa ON fa.face_id = f.id
               LEFT JOIN persons p ON p.id = fa.person_id WHERE f.media_id = %s
               ORDER BY f.bbox[1]""", (media_id,)).fetchall()
        hints = conn.execute("SELECT * FROM hint_results WHERE media_id = %s", (media_id,)).fetchone()
        structured = conn.execute("SELECT raw_name, external_id, row_idx, position FROM media_hints "
                                  "WHERE media_id = %s AND source = 'structured'", (media_id,)).fetchall()
        reviews = conn.execute("SELECT id, kind, payload FROM review_items WHERE media_id = %s AND status = 'open'",
                               (media_id,)).fetchall()
    return render(request, "media.html", m=m, faces=faces, hints=hints, structured=structured, reviews=reviews)


@router.post("/media/{media_id}/reprocess")
def media_reprocess(request: Request, media_id: int, actor: str = Depends(user)):
    requeue(media_id)
    return back(request, f"/media/{media_id}")


@router.post("/media/{media_id}/caption")
async def media_caption(request: Request, media_id: int, actor: str = Depends(user)):
    form = await request.form()
    with tx() as conn:
        conn.execute("UPDATE media SET caption = %s WHERE id = %s", (form.get("caption") or None, media_id))
        audit(conn, actor, "edit_caption", "media", media_id)
    if form.get("reprocess"):
        requeue(media_id)
    return back(request, f"/media/{media_id}")


@router.post("/media/{media_id}/delete")
def media_delete(request: Request, media_id: int, actor: str = Depends(user)):
    with tx() as conn:
        m = conn.execute("SELECT storage_key FROM media WHERE id = %s", (media_id,)).fetchone()
        faces = conn.execute("SELECT id FROM faces WHERE media_id = %s", (media_id,)).fetchall()
        conn.execute("DELETE FROM media WHERE id = %s", (media_id,))
        audit(conn, actor, "delete", "media", media_id)
    if m:
        storage.delete(m["storage_key"])
        for f in faces:
            storage.drop_crop(f["id"])
    return RedirectResponse("/media", status_code=303)


# ---------- Gesichter ----------

@router.post("/faces/{face_id}/assign")
async def face_assign(request: Request, face_id: int, actor: str = Depends(user)):
    form = await request.form()
    with tx() as conn:
        pid = await person_from_form(conn, form, actor)
        if pid:
            assign_face(conn, face_id, pid, actor)
    return back(request)


@router.post("/faces/{face_id}/confirm")
def face_confirm(request: Request, face_id: int, actor: str = Depends(user)):
    with tx() as conn:
        conn.execute("UPDATE face_assignments SET confirmed = true, updated_at = now() WHERE face_id = %s", (face_id,))
        conn.execute("UPDATE review_items SET status = 'resolved', resolved_at = now() "
                     "WHERE face_id = %s AND status = 'open'", (face_id,))
        audit(conn, actor, "confirm", "face", face_id)
    return back(request)


@router.post("/faces/{face_id}/unassign")
def face_unassign(request: Request, face_id: int, actor: str = Depends(user)):
    with tx() as conn:
        conn.execute("DELETE FROM face_assignments WHERE face_id = %s", (face_id,))
        conn.execute("UPDATE review_items SET status = 'resolved', resolved_at = now() "
                     "WHERE face_id = %s AND status = 'open'", (face_id,))
        audit(conn, actor, "unassign", "face", face_id)
    return back(request)


@router.get("/ui/person-suggest", response_class=HTMLResponse)
def person_suggest(request: Request, q: str = ""):
    with tx() as conn:
        rows = search_persons(conn, q) if len(q.strip()) >= 2 else []
    return render(request, "_person_suggest.html", rows=rows, q=q)


# ---------- Review-Queue ----------

@router.get("/review", response_class=HTMLResponse)
def review(request: Request, kind: str = ""):
    with tx() as conn:
        counts = conn.execute("SELECT kind, count(*) AS n FROM review_items WHERE status = 'open' "
                              "GROUP BY kind ORDER BY kind").fetchall()
        items = conn.execute(
            """SELECT r.*, fa.person_id AS assigned_person, p.display_name AS assigned_name
               FROM review_items r
               LEFT JOIN face_assignments fa ON fa.face_id = r.face_id
               LEFT JOIN persons p ON p.id = fa.person_id
               WHERE r.status = 'open' AND (%s = '' OR r.kind = %s) ORDER BY r.id LIMIT 50""",
            (kind, kind)).fetchall()
        pids = set()
        for it in items:
            pl = it["payload"]
            pids.update(x for x in [pl.get("person_id")] + pl.get("similar_person_ids", []) +
                        pl.get("candidates", []) if isinstance(x, int))
        names = {r["id"]: r["display_name"] for r in conn.execute(
            "SELECT id, display_name FROM persons WHERE id = ANY(%s)", (list(pids),))} if pids else {}
    return render(request, "review.html", items=items, counts=counts, kind=kind, names=names)


@router.post("/review/{item_id}")
async def review_action(request: Request, item_id: int, actor: str = Depends(user)):
    form = await request.form()
    action = form.get("action")
    with tx() as conn:
        it = conn.execute("SELECT * FROM review_items WHERE id = %s", (item_id,)).fetchone()
        if not it:
            raise HTTPException(404)
        pl = it["payload"]
        if action == "assign_face" and form.get("face_id"):
            pid = int(form["person_id"]) if form.get("person_id") else await person_from_form(conn, form, actor)
            if pid:
                assign_face(conn, int(form["face_id"]), pid, actor)
        elif action == "merge":
            merge_persons(conn, int(form["source"]), int(form["target"]), actor)
        elif action == "apply_update":
            upd = PersonUpdate.model_validate(pl["update"])
            if form.get("person_id"):
                upd.person.person_id = int(form["person_id"])
            else:
                upd.person.person_id = create_person(conn, upd.person.name or "Unbenannt", actor=actor)
            apply_person_update(conn, upd, pl.get("source", "dashboard"), actor)
        conn.execute("UPDATE review_items SET status = %s, resolved_at = now() WHERE id = %s",
                     ("dismissed" if action == "dismiss" else "resolved", item_id))
        audit(conn, actor, f"review_{action}", "review_item", item_id)
    return back(request, "/review")


# ---------- Personen ----------

@router.get("/persons", response_class=HTMLResponse)
def persons(request: Request, q: str = "", page: int = 0):
    with tx() as conn:
        if q.strip():
            rows = search_persons(conn, q, limit=PAGE)
            ids = [r["id"] for r in rows]
        else:
            ids = [r["id"] for r in conn.execute(
                "SELECT id FROM persons WHERE merged_into IS NULL ORDER BY display_name LIMIT %s OFFSET %s",
                (PAGE, page * PAGE))]
        rows = conn.execute(
            """SELECT p.id, p.display_name, p.status, p.consent_id,
                      count(fa.face_id) AS faces, count(fa.face_id) FILTER (WHERE fa.confirmed) AS confirmed,
                      (SELECT fa2.face_id FROM face_assignments fa2 JOIN faces f2 ON f2.id = fa2.face_id
                        WHERE fa2.person_id = p.id ORDER BY fa2.confirmed DESC, f2.quality DESC LIMIT 1) AS thumb
               FROM persons p LEFT JOIN face_assignments fa ON fa.person_id = p.id
               WHERE p.id = ANY(%s) GROUP BY p.id ORDER BY p.display_name""", (ids,)).fetchall()
    return render(request, "persons.html", rows=rows, q=q, page=page, page_size=PAGE)


@router.get("/persons/{person_id}", response_class=HTMLResponse)
def person_detail(request: Request, person_id: int):
    with tx() as conn:
        p = conn.execute("SELECT * FROM persons WHERE id = %s", (person_id,)).fetchone()
        if not p:
            raise HTTPException(404)
        if p["merged_into"]:
            return RedirectResponse(f"/persons/{p['merged_into']}", status_code=303)
        aliases = conn.execute("SELECT alias FROM person_aliases WHERE person_id = %s ORDER BY alias",
                               (person_id,)).fetchall()
        faces = conn.execute(
            """SELECT f.id, f.media_id, f.quality, f.usable, fa.method, fa.confidence, fa.confirmed, m.taken_raw
               FROM face_assignments fa JOIN faces f ON f.id = fa.face_id JOIN media m ON m.id = f.media_id
               WHERE fa.person_id = %s ORDER BY fa.confirmed DESC, f.quality DESC LIMIT 200""",
            (person_id,)).fetchall()
        facts = conn.execute(
            """SELECT pf.*, d.label, d.type, d.sensitivity FROM person_facts pf
               JOIN attribute_definitions d ON d.key = pf.key WHERE pf.person_id = %s
               ORDER BY d.label, pf.preferred DESC, pf.valid_from NULLS LAST""", (person_id,)).fetchall()
        defs = conn.execute("SELECT * FROM attribute_definitions ORDER BY label").fetchall()
        quarantined = conn.execute("SELECT * FROM fact_quarantine WHERE person_id = %s", (person_id,)).fetchall()
    return render(request, "person.html", p=p, aliases=aliases, faces=faces, facts=facts, defs=defs,
                  quarantined=quarantined)


@router.post("/persons/new")
async def person_new(request: Request, actor: str = Depends(user)):
    form = await request.form()
    name = (form.get("name") or "").strip()
    if not name:
        return back(request, "/persons")
    with tx() as conn:
        pid = create_person(conn, name, status="confirmed", actor=actor)
    return RedirectResponse(f"/persons/{pid}", status_code=303)


@router.post("/persons/{person_id}/edit")
async def person_edit(request: Request, person_id: int, actor: str = Depends(user)):
    form = await request.form()
    with tx() as conn:
        if form.get("display_name"):
            conn.execute("UPDATE persons SET display_name = %s WHERE id = %s", (form["display_name"].strip(), person_id))
            add_alias(conn, person_id, form["display_name"])
        if form.get("status") in ("provisional", "confirmed"):
            conn.execute("UPDATE persons SET status = %s WHERE id = %s", (form["status"], person_id))
        if "notes" in form:
            conn.execute("UPDATE persons SET notes = %s WHERE id = %s", (form.get("notes") or None, person_id))
        if form.get("alias"):
            add_alias(conn, person_id, form["alias"])
        audit(conn, actor, "edit", "person", person_id)
    return back(request, f"/persons/{person_id}")


@router.post("/persons/{person_id}/merge")
async def person_merge(request: Request, person_id: int, actor: str = Depends(user)):
    form = await request.form()
    if form.get("person_id"):
        target = int(form["person_id"])
        with tx() as conn:
            merge_persons(conn, person_id, target, actor)
        return RedirectResponse(f"/persons/{target}", status_code=303)
    return back(request)


@router.post("/persons/{person_id}/delete")
def person_delete(request: Request, person_id: int, actor: str = Depends(user)):
    with tx() as conn:
        delete_person(conn, person_id, actor)
    return RedirectResponse("/persons", status_code=303)


@router.post("/persons/{person_id}/facts")
async def fact_add(request: Request, person_id: int, actor: str = Depends(user)):
    form = await request.form()
    fact = FactIn(key=form["key"], value=form.get("value"), valid_from=form.get("valid_from") or None,
                  valid_to=form.get("valid_to") or None)
    with tx() as conn:
        try:
            add_fact(conn, person_id, fact, f"dashboard:{actor}", form.get("source_url") or None, None, actor)
        except (FactError, KeyError) as e:
            raise HTTPException(422, f"Wert ungültig: {e}") from e
    return back(request, f"/persons/{person_id}")


@router.post("/facts/{fact_id}/prefer")
def fact_prefer(request: Request, fact_id: int, actor: str = Depends(user)):
    with tx() as conn:
        f = conn.execute("SELECT person_id, key FROM person_facts WHERE id = %s", (fact_id,)).fetchone()
        if f:
            conn.execute("UPDATE person_facts SET preferred = (id = %s) WHERE person_id = %s AND key = %s",
                         (fact_id, f["person_id"], f["key"]))
            audit(conn, actor, "prefer_fact", "person", f["person_id"], fact_id=fact_id)
    return back(request)


@router.post("/facts/{fact_id}/delete")
def fact_delete(request: Request, fact_id: int, actor: str = Depends(user)):
    with tx() as conn:
        f = conn.execute("DELETE FROM person_facts WHERE id = %s RETURNING person_id, key, value",
                         (fact_id,)).fetchone()
        if f:
            audit(conn, actor, "delete_fact", "person", f["person_id"], key=f["key"], value=f["value"])
    return back(request)


# ---------- Attribut-Definitionen & Quarantäne ----------

@router.get("/attributes", response_class=HTMLResponse)
def attributes(request: Request):
    with tx() as conn:
        defs = conn.execute(
            """SELECT d.*, (SELECT count(*) FROM person_facts f WHERE f.key = d.key) AS used
               FROM attribute_definitions d ORDER BY d.label""").fetchall()
        quarantine = conn.execute(
            """SELECT q.key, count(*) AS n, min(q.reason) AS reason,
                      (array_agg(q.value ORDER BY q.id))[1:3] AS examples
               FROM fact_quarantine q GROUP BY q.key ORDER BY n DESC""").fetchall()
    return render(request, "attributes.html", defs=defs, quarantine=quarantine)


@router.post("/attributes")
async def attribute_create(request: Request, actor: str = Depends(user)):
    form = await request.form()
    key = (form.get("key") or "").strip().lower().replace(" ", "_")
    if not key:
        return back(request, "/attributes")
    validation = {"pattern": form["pattern"]} if form.get("pattern") else None
    with tx() as conn:
        conn.execute(
            """INSERT INTO attribute_definitions (key, label, type, multi_valued, time_bound, sensitivity, validation)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (key) DO UPDATE SET label = EXCLUDED.label, type = EXCLUDED.type,
                 multi_valued = EXCLUDED.multi_valued, time_bound = EXCLUDED.time_bound,
                 sensitivity = EXCLUDED.sensitivity, validation = EXCLUDED.validation""",
            (key, form.get("label") or key, form.get("type") or "string", bool(form.get("multi_valued")),
             bool(form.get("time_bound")), form.get("sensitivity") or "normal",
             Jsonb(validation) if validation else None))
        moved = release_quarantine(conn, key, actor)
        audit(conn, actor, "define_attribute", "attribute", None, key=key, released=moved)
    return RedirectResponse("/attributes", status_code=303)


@router.post("/attributes/quarantine/{key}/discard")
def quarantine_discard(request: Request, key: str, actor: str = Depends(user)):
    with tx() as conn:
        conn.execute("DELETE FROM fact_quarantine WHERE key = %s", (key,))
        audit(conn, actor, "discard_quarantine", "attribute", None, key=key)
    return RedirectResponse("/attributes", status_code=303)


# ---------- CSV-Import ----------

@router.get("/import", response_class=HTMLResponse)
def import_form(request: Request):
    return render(request, "import.html", step=1)


@router.post("/import", response_class=HTMLResponse)
async def import_csv(request: Request, actor: str = Depends(user)):
    form = await request.form()
    if form.get("step") == "1":
        upload = form.get("file")
        text = (await upload.read()).decode("utf-8-sig", errors="replace") if upload else ""
        columns, rows = read_csv(text)
        with tx() as conn:
            defs = conn.execute("SELECT key, label FROM attribute_definitions ORDER BY label").fetchall()
        return render(request, "import.html", step=2, columns=columns, preview=rows[:10], total=len(rows),
                      csv_text=text, defs=defs)
    columns, rows = read_csv(form.get("csv_text") or "")
    mapping = {c: form.get(f"map__{c}") or "" for c in columns}
    updates = csv_to_updates(rows, form["id_column"], form["id_kind"], mapping)
    source = f"import:{form.get('source_name') or 'csv'}"
    summary = {"ok": 0, "created": 0, "facts": 0, "quarantined": 0, "review": 0, "errors": []}
    with tx() as conn:
        for i, u in enumerate(updates):
            try:
                with conn.transaction():
                    r = apply_person_update(conn, u, source, actor)
            except (FactError, ValueError) as e:
                summary["errors"].append(f"Zeile {i + 2}: {e}")
                continue
            if r["status"] == "review":
                summary["review"] += 1
                continue
            summary["ok"] += 1
            summary["created"] += int(r["created"])
            summary["facts"] += r["facts_added"]
            summary["quarantined"] += r["quarantined"]
    return render(request, "import.html", step=3, summary=summary)


# ---------- Suche per Bild ----------

@router.get("/search", response_class=HTMLResponse)
def search_form(request: Request):
    return render(request, "search.html", result=None)


@router.post("/search", response_class=HTMLResponse)
async def search(request: Request):
    form = await request.form()
    upload = form.get("file")
    result = search_by_image(await upload.read()) if upload else None
    return render(request, "search.html", result=result)


# ---------- Einwilligungen & Quellen ----------

@router.get("/consents", response_class=HTMLResponse)
def consents(request: Request):
    with tx() as conn:
        rows = conn.execute(
            """SELECT c.*, (SELECT count(*) FROM persons p WHERE p.consent_id = c.id) AS persons,
                      (SELECT count(*) FROM media m WHERE m.consent_id = c.id) AS media
               FROM consents c ORDER BY c.id DESC""").fetchall()
    return render(request, "consents.html", rows=rows, revoked=None)


@router.post("/consents")
async def consent_create(request: Request, actor: str = Depends(user)):
    form = await request.form()
    with tx() as conn:
        cid = conn.execute("INSERT INTO consents (subject, scope, document_ref) VALUES (%s, %s, %s) RETURNING id",
                           (form["subject"], form.get("scope") or None, form.get("document_ref") or None)
                           ).fetchone()["id"]
        audit(conn, actor, "create", "consent", cid)
    return RedirectResponse("/consents", status_code=303)


@router.post("/consents/{consent_id}/revoke", response_class=HTMLResponse)
def consent_revoke(request: Request, consent_id: int, actor: str = Depends(user)):
    with tx() as conn:
        revoked = revoke_consent(conn, consent_id, actor)
        rows = conn.execute(
            """SELECT c.*, (SELECT count(*) FROM persons p WHERE p.consent_id = c.id) AS persons,
                      (SELECT count(*) FROM media m WHERE m.consent_id = c.id) AS media
               FROM consents c ORDER BY c.id DESC""").fetchall()
    return render(request, "consents.html", rows=rows, revoked=revoked)


@router.get("/sources", response_class=HTMLResponse)
def sources(request: Request):
    with tx() as conn:
        rows = conn.execute(
            """SELECT s.id, s.key, s.kind, s.description, s.api_key_hash IS NOT NULL AS has_key, s.created_at,
                      (SELECT count(*) FROM media m WHERE m.source_id = s.id) AS media
               FROM sources s ORDER BY s.id""").fetchall()
    return render(request, "sources.html", rows=rows, token=None)


@router.post("/sources", response_class=HTMLResponse)
async def source_create(request: Request, actor: str = Depends(user)):
    form = await request.form()
    key = (form.get("key") or "").strip()
    with tx() as conn:
        token = create_api_key(conn, key, form.get("kind") or "api", form.get("description") or None) if key else None
        audit(conn, actor, "api_key", "source", None, key=key)
        rows = conn.execute(
            """SELECT s.id, s.key, s.kind, s.description, s.api_key_hash IS NOT NULL AS has_key, s.created_at,
                      (SELECT count(*) FROM media m WHERE m.source_id = s.id) AS media
               FROM sources s ORDER BY s.id""").fetchall()
    return render(request, "sources.html", rows=rows, token=token, token_key=key)
