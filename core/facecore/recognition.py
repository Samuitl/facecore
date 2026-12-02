"""Wiedererkennung über pgvector: Ähnlichkeit zu bestätigten Referenzen einer Person."""
import numpy as np

# Referenzen: manuell bestätigt oder automatisch mit hoher Konfidenz zugeordnet
TRUSTED = "(fa.confirmed OR fa.confidence >= 0.85)"


def _vec(emb) -> np.ndarray:
    return np.asarray(emb, dtype=np.float32)


def person_similarity(conn, emb, person_id: int, exclude_media: int, k: int = 3) -> float | None:
    """Mittel der k ähnlichsten Referenzgesichter der Person (None = keine Referenzen)."""
    v = _vec(emb)
    rows = conn.execute(
        f"""SELECT 1 - (f.embedding <=> %(v)s) AS sim
            FROM faces f JOIN face_assignments fa ON fa.face_id = f.id
            WHERE fa.person_id = %(p)s AND {TRUSTED} AND f.usable AND f.media_id <> %(m)s
            ORDER BY f.embedding <=> %(v)s LIMIT %(k)s""",
        {"v": v, "p": person_id, "m": exclude_media, "k": k}).fetchall()
    if not rows:
        return None
    return float(np.mean([r["sim"] for r in rows]))


def candidates(conn, emb, exclude_media: int | None = None, k: int = 40, top: int = 5) -> list[dict]:
    """Ähnlichste Personen für ein Gesicht: [{person_id, display_name, sim, hits}] absteigend."""
    v = _vec(emb)
    conn.execute("SET LOCAL hnsw.ef_search = 100")
    rows = conn.execute(
        f"""SELECT fa.person_id, 1 - (f.embedding <=> %(v)s) AS sim
            FROM faces f JOIN face_assignments fa ON fa.face_id = f.id
            WHERE {TRUSTED} AND f.usable AND f.media_id <> %(m)s
            ORDER BY f.embedding <=> %(v)s LIMIT %(k)s""",
        {"v": v, "m": exclude_media or -1, "k": k}).fetchall()
    per: dict[int, list[float]] = {}
    for r in rows:
        per.setdefault(r["person_id"], []).append(float(r["sim"]))
    scored = [{"person_id": pid, "sim": float(np.mean(sorted(s, reverse=True)[:3])), "hits": len(s)}
              for pid, s in per.items()]
    scored.sort(key=lambda x: x["sim"], reverse=True)
    scored = scored[:top]
    if scored:
        names = {r["id"]: r["display_name"] for r in conn.execute(
            "SELECT id, display_name FROM persons WHERE id = ANY(%s)", ([s["person_id"] for s in scored],))}
        for s in scored:
            s["display_name"] = names.get(s["person_id"], "?")
    return scored
