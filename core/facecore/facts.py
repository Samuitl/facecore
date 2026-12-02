"""Flexible Personen-Infos (Fakten mit Herkunft), Quarantäne, CSV-Import, Einwilligungen."""
import csv
import io
import re

from .db import Jsonb, audit
from .models import FactIn, PersonRef, PersonUpdate
from .persons import add_alias, create_person, find_by_name
from .storage import storage


class FactError(ValueError):
    pass


# ---------- Werte prüfen und normalisieren ----------

def parse_place(v) -> dict:
    if isinstance(v, dict):
        if not (v.get("raw") or v.get("ort")):
            raise FactError("Ort braucht 'raw' oder 'ort'")
        out = dict(v)
        out.setdefault("raw", " ".join(str(x) for x in (v.get("plz"), v.get("ort")) if x))
        return out
    raw = str(v).strip()
    if not raw:
        raise FactError("leerer Ort")
    out = {"raw": raw}
    m = re.match(r"^(?:([A-Z]{1,2})-)?(\d{4,5})\s+(.+)$", raw)
    if m:
        if m.group(1):
            out["land"] = m.group(1)
        out["plz"], out["ort"] = m.group(2), m.group(3).strip()
    return out


def coerce(definition: dict, value):
    t = definition["type"]
    if value is None or (isinstance(value, str) and not value.strip()):
        raise FactError("leerer Wert")
    if t == "string":
        v = str(value).strip()
    elif t == "number":
        try:
            v = float(str(value).replace(",", "."))
        except ValueError as e:
            raise FactError(f"keine Zahl: {value}") from e
    elif t == "date":
        raw = str(value).strip()
        m = re.search(r"\b(1[0-9]\d\d|20\d\d)\b", raw)
        v = {"raw": raw, "year": int(m.group(1)) if m else None}
    elif t == "place":
        v = parse_place(value)
    elif t == "url":
        v = str(value).strip()
        if not re.match(r"^https?://", v):
            raise FactError(f"keine URL: {v}")
    elif t == "person_ref":
        try:
            v = {"person_id": int(value)}
        except (TypeError, ValueError):
            v = {"name": str(value).strip()}
    else:
        raise FactError(f"unbekannter Typ {t}")
    pattern = (definition.get("validation") or {}).get("pattern")
    if pattern:
        text = v if isinstance(v, str) else (v.get("raw") if isinstance(v, dict) else str(v))
        if not re.fullmatch(pattern, str(text)):
            raise FactError(f"passt nicht zum Muster {pattern}")
    return v


# ---------- Personen-Update ----------

def resolve_person_ref(conn, ref: PersonRef, consent_id: int | None, actor: str) -> tuple[int | None, bool, list[int]]:
    """-> (person_id, neu_angelegt, mehrdeutige_ids)"""
    if ref.person_id:
        row = conn.execute("SELECT id, merged_into FROM persons WHERE id = %s", (ref.person_id,)).fetchone()
        if not row:
            raise FactError(f"Person {ref.person_id} existiert nicht")
        return row["merged_into"] or row["id"], False, []
    if ref.wikidata_id:
        qid = ref.wikidata_id.split(":")[-1].upper()
        row = conn.execute("SELECT id FROM persons WHERE wikidata_id = %s AND merged_into IS NULL", (qid,)).fetchone()
        if row:
            return row["id"], False, []
        if ref.name:
            return create_person(conn, ref.name, qid, consent_id, actor=actor), True, []
        raise FactError(f"Keine Person mit Wikidata-ID {qid} und kein Name zum Anlegen")
    ids = find_by_name(conn, ref.name)
    if len(ids) == 1:
        return ids[0], False, []
    if len(ids) > 1:
        return None, False, ids
    return create_person(conn, ref.name, None, consent_id, actor=actor), True, []


def add_fact(conn, person_id: int, fact: FactIn, source: str, source_url: str | None,
             consent_id: int | None, actor: str) -> int | None:
    d = conn.execute("SELECT * FROM attribute_definitions WHERE key = %s", (fact.key,)).fetchone()
    if not d:
        raise KeyError(fact.key)
    value = coerce(d, fact.value)
    dup = conn.execute(
        "SELECT id FROM person_facts WHERE person_id = %s AND key = %s AND value = %s "
        "AND valid_from IS NOT DISTINCT FROM %s AND source = %s",
        (person_id, fact.key, Jsonb(value), fact.valid_from, source)).fetchone()
    if dup:
        return None
    if d["multi_valued"]:
        preferred = True
    else:
        preferred = not conn.execute(
            "SELECT 1 FROM person_facts WHERE person_id = %s AND key = %s AND preferred",
            (person_id, fact.key)).fetchone()
    fid = conn.execute(
        """INSERT INTO person_facts (person_id, key, value, valid_from, valid_to, source, source_url,
                                     confidence, preferred, consent_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (person_id, fact.key, Jsonb(value), fact.valid_from, fact.valid_to, source, source_url,
         fact.confidence, preferred, consent_id)).fetchone()["id"]
    audit(conn, actor, "add_fact", "person", person_id, key=fact.key, value=value, source=source)
    return fid


def quarantine(conn, person_id: int | None, ref: dict, fact: FactIn, source: str, url: str | None, reason: str):
    conn.execute(
        """INSERT INTO fact_quarantine (person_id, person_ref, key, value, valid_from, valid_to, source, source_url, reason)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (person_id, Jsonb(ref), fact.key, Jsonb(fact.value), fact.valid_from, fact.valid_to, source, url, reason))


def apply_person_update(conn, upd: PersonUpdate, source_key: str, actor: str) -> dict:
    pid, created, ambiguous = resolve_person_ref(conn, upd.person, upd.consent_id, actor)
    if pid is None:
        conn.execute(
            "INSERT INTO review_items (kind, payload) VALUES ('person_ambiguous', %s)",
            (Jsonb({"update": upd.model_dump(mode="json"), "candidates": ambiguous, "source": source_key}),))
        return {"status": "review", "candidates": ambiguous}
    for a in upd.aliases:
        add_alias(conn, pid, a)
    added = quarantined = 0
    for f in upd.facts:
        try:
            if add_fact(conn, pid, f, source_key, upd.source.url, upd.consent_id, actor):
                added += 1
        except KeyError:
            quarantine(conn, pid, upd.person.model_dump(), f, source_key, upd.source.url, "unbekannter Schlüssel")
            quarantined += 1
        except FactError as e:
            quarantine(conn, pid, upd.person.model_dump(), f, source_key, upd.source.url, str(e))
            quarantined += 1
    return {"status": "ok", "person_id": pid, "created": created, "facts_added": added, "quarantined": quarantined}


def release_quarantine(conn, key: str, actor: str) -> int:
    """Übernimmt Quarantäne-Einträge eines Schlüssels, nachdem eine Definition angelegt wurde."""
    moved = 0
    for q in conn.execute("SELECT * FROM fact_quarantine WHERE key = %s AND person_id IS NOT NULL", (key,)).fetchall():
        fact = FactIn(key=key, value=q["value"], valid_from=q["valid_from"], valid_to=q["valid_to"])
        try:
            add_fact(conn, q["person_id"], fact, q["source"], q["source_url"], None, actor)
        except FactError as e:
            conn.execute("UPDATE fact_quarantine SET reason = %s WHERE id = %s", (str(e), q["id"]))
            continue
        conn.execute("DELETE FROM fact_quarantine WHERE id = %s", (q["id"],))
        moved += 1
    return moved


# ---------- CSV-Import ----------

def read_csv(text: str) -> tuple[list[str], list[dict]]:
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    rows = [r for r in reader if any((v or "").strip() for v in r.values())]
    return list(reader.fieldnames or []), rows


def csv_to_updates(rows: list[dict], id_column: str, id_kind: str, mapping: dict[str, str],
                   source_url: str | None = None) -> list[PersonUpdate]:
    """mapping: CSV-Spalte -> Attribut-Schlüssel ('' = ignorieren)."""
    out = []
    for r in rows:
        ident = (r.get(id_column) or "").strip()
        if not ident:
            continue
        ref = PersonRef(**({"person_id": int(ident)} if id_kind == "person_id" else
                           {"wikidata_id": ident} if id_kind == "wikidata_id" else {"name": ident}))
        facts = [FactIn(key=key, value=r[col].strip()) for col, key in mapping.items()
                 if key and col in r and (r[col] or "").strip()]
        out.append(PersonUpdate(person=ref, facts=facts))
    return out


# ---------- Einwilligungen ----------

def revoke_consent(conn, consent_id: int, actor: str) -> dict:
    """Widerruf: löscht Personen, Medien (inkl. Dateien), Gesichter und Fakten dieser Einwilligung."""
    media = conn.execute("SELECT id, storage_key FROM media WHERE consent_id = %s", (consent_id,)).fetchall()
    faces = conn.execute(
        "SELECT f.id FROM faces f JOIN media m ON m.id = f.media_id WHERE m.consent_id = %s", (consent_id,)).fetchall()
    n_persons = conn.execute("SELECT count(*) AS n FROM persons WHERE consent_id = %s", (consent_id,)).fetchone()["n"]
    conn.execute("DELETE FROM consents WHERE id = %s", (consent_id,))   # Kaskade
    for m in media:
        storage.delete(m["storage_key"])
    for f in faces:
        storage.drop_crop(f["id"])
    audit(conn, actor, "revoke_consent", "consent", consent_id,
          media=len(media), persons=n_persons)
    return {"media": len(media), "persons": n_persons}
