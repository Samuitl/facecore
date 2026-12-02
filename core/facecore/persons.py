"""Personen: Anlegen, Namensabgleich, Zusammenführen, Löschen."""
from .db import Jsonb, audit
from .hints.normalize import norm_name

FUZZY_SIMILAR = 0.6


def create_person(conn, name: str, wikidata_id: str | None = None, consent_id: int | None = None,
                  status: str = "provisional", actor: str = "system") -> int:
    pid = conn.execute(
        "INSERT INTO persons (display_name, wikidata_id, consent_id, status) VALUES (%s, %s, %s, %s) RETURNING id",
        (name.strip(), wikidata_id, consent_id, status)).fetchone()["id"]
    add_alias(conn, pid, name)
    audit(conn, actor, "create", "person", pid, name=name)
    return pid


def add_alias(conn, person_id: int, alias: str) -> None:
    n = norm_name(alias)
    if n:
        conn.execute("INSERT INTO person_aliases (person_id, alias, norm) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                     (person_id, alias.strip(), n))


def find_by_name(conn, name: str) -> list[int]:
    n = norm_name(name)
    if not n:
        return []
    rows = conn.execute(
        "SELECT DISTINCT p.id FROM person_aliases a JOIN persons p ON p.id = a.person_id "
        "WHERE a.norm = %s AND p.merged_into IS NULL", (n,)).fetchall()
    return [r["id"] for r in rows]


def similar_names(conn, name: str, exclude: int | None = None, limit: int = 5) -> list[int]:
    n = norm_name(name)
    rows = conn.execute(
        "SELECT p.id, max(similarity(a.norm, %s)) AS s FROM person_aliases a JOIN persons p ON p.id = a.person_id "
        "WHERE p.merged_into IS NULL AND similarity(a.norm, %s) >= %s GROUP BY p.id ORDER BY s DESC LIMIT %s",
        (n, n, FUZZY_SIMILAR, limit)).fetchall()
    return [r["id"] for r in rows if r["id"] != exclude]


def link_name(conn, name: str, external_id: str | None = None, consent_id: int | None = None,
              create: bool = True) -> tuple[int | None, list[int]]:
    """Ordnet einen Namen einer Person zu.

    Rückgabe: (person_id, ähnliche_person_ids). Exakte Treffer werden verknüpft,
    mehrdeutige oder nur ähnliche Namen erzeugen eine vorläufige Person plus Hinweis
    für die Review-Queue (Zusammenführen ist einfacher als falsches Trennen).
    """
    wikidata_id = None
    if external_id and external_id.lower().startswith("wikidata:"):
        wikidata_id = external_id.split(":", 1)[1].strip().upper()
        row = conn.execute("SELECT id FROM persons WHERE wikidata_id = %s AND merged_into IS NULL",
                           (wikidata_id,)).fetchone()
        if row:
            add_alias(conn, row["id"], name)
            return row["id"], []

    exact = find_by_name(conn, name)
    if len(exact) == 1:
        return exact[0], []
    if not create:
        return None, exact or similar_names(conn, name)
    if len(exact) > 1:
        pid = create_person(conn, name, wikidata_id, consent_id)
        return pid, exact
    similar = similar_names(conn, name)
    pid = create_person(conn, name, wikidata_id, consent_id)
    return pid, similar


def merge_persons(conn, source_id: int, target_id: int, actor: str) -> None:
    """Führt source in target zusammen; source bleibt als Verweis erhalten."""
    if source_id == target_id:
        return
    conn.execute("UPDATE face_assignments SET person_id = %s, updated_at = now() WHERE person_id = %s",
                 (target_id, source_id))
    conn.execute("UPDATE person_facts SET person_id = %s, preferred = false WHERE person_id = %s",
                 (target_id, source_id))
    conn.execute(
        "INSERT INTO person_aliases (person_id, alias, norm) SELECT %s, alias, norm FROM person_aliases "
        "WHERE person_id = %s ON CONFLICT DO NOTHING", (target_id, source_id))
    conn.execute("DELETE FROM person_aliases WHERE person_id = %s", (source_id,))
    conn.execute("UPDATE persons SET merged_into = %s WHERE id = %s", (target_id, source_id))
    conn.execute("UPDATE persons SET merged_into = %s WHERE merged_into = %s", (target_id, source_id))
    audit(conn, actor, "merge", "person", target_id, merged=source_id)


def delete_person(conn, person_id: int, actor: str) -> None:
    """Löscht Person samt Zuordnungen, Fakten und Aliasen (Gesichter bleiben, ohne Zuordnung)."""
    conn.execute("DELETE FROM persons WHERE id = %s", (person_id,))
    audit(conn, actor, "delete", "person", person_id)


def search_persons(conn, q: str, limit: int = 15) -> list[dict]:
    n = norm_name(q)
    if not n:
        return []
    return conn.execute(
        "SELECT p.id, p.display_name, p.status, max(similarity(a.norm, %s)) AS s "
        "FROM person_aliases a JOIN persons p ON p.id = a.person_id "
        "WHERE p.merged_into IS NULL AND (a.norm LIKE %s OR similarity(a.norm, %s) > 0.3) "
        "GROUP BY p.id ORDER BY s DESC LIMIT %s",
        (n, f"%{n}%", n, limit)).fetchall()


__all__ = ["create_person", "add_alias", "link_name", "merge_persons", "delete_person", "search_persons", "Jsonb"]
