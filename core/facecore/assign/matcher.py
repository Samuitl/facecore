"""Zuordnung von Personen-Hinweisen zu Gesichtern (ohne IO).

Grundsatz: Das LLM/der Parser liefert nur Struktur. Hier entscheidet deterministische
Geometrie, ergänzt um Embedding-Anker für bereits bekannte Personen.
"""
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

from ..hints.schema import ResolvedHints


@dataclass
class FaceIn:
    idx: int
    bbox: tuple[float, float, float, float]
    usable: bool = True

    @property
    def cx(self): return (self.bbox[0] + self.bbox[2]) / 2

    @property
    def cy(self): return (self.bbox[1] + self.bbox[3]) / 2

    @property
    def w(self): return self.bbox[2] - self.bbox[0]

    @property
    def h(self): return self.bbox[3] - self.bbox[1]


@dataclass
class Assignment:
    face_idx: int
    hint_idx: int
    method: str
    confidence: float
    needs_review: bool = False
    reason: str | None = None


@dataclass
class AssignResult:
    assignments: list[Assignment] = field(default_factory=list)
    unmatched_hints: list[int] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class MatchConfig:
    anchor: float = 0.50                    # Ähnlichkeit, ab der ein Gesicht als Anker gilt
    outlier: float = 0.25                   # darunter widerspricht das Gesicht den Referenzen
    background_ratio: float = 0.45          # kleinere Gesichter = Hintergrund
    skip_penalty: float = 0.6


def foreground(faces: list[FaceIn], ratio: float) -> list[FaceIn]:
    if not faces:
        return []
    med = float(np.median([f.h for f in faces]))
    return [f for f in faces if f.h >= ratio * med]


def split_rows(faces: list[FaceIn], k: int | None = None) -> list[list[FaceIn]]:
    """Gruppiert Gesichter in Reihen (vorne = unten im Bild zuerst), jede Reihe von links nach rechts.

    Mit bekanntem k wird an den k-1 größten vertikalen Lücken getrennt,
    sonst überall, wo die Lücke größer als 60 % der Median-Gesichtshöhe ist.
    """
    if not faces:
        return []
    fs = sorted(faces, key=lambda f: f.cy, reverse=True)          # unten zuerst
    gaps = [fs[i].cy - fs[i + 1].cy for i in range(len(fs) - 1)]
    if k is None:
        med_h = float(np.median([f.h for f in fs]))
        cuts = sorted(i for i, g in enumerate(gaps) if g > 0.6 * med_h)
    else:
        if k > len(fs):
            return []
        cuts = sorted(sorted(range(len(gaps)), key=lambda i: gaps[i], reverse=True)[:k - 1])
    rows, start = [], 0
    for c in cuts:
        rows.append(fs[start:c + 1])
        start = c + 1
    rows.append(fs[start:])
    return [sorted(r, key=lambda f: f.cx) for r in rows]


def _align(faces: list[FaceIn], slots: list[int | None], sims: dict, cfg: MatchConfig):
    """Monotones Alignment (wie Needleman-Wunsch) zwischen Gesichtern und Namensplätzen."""
    n, m = len(faces), len(slots)
    NEG = -1e9
    dp = np.full((n + 1, m + 1), NEG)
    bt = np.zeros((n + 1, m + 1), dtype=int)       # 0 = match, 1 = Gesicht überspringen, 2 = Platz überspringen
    dp[0, 0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            if i > 0 and j > 0:
                h = slots[j - 1]
                s = 1.0
                if h is not None:
                    sim = sims.get((faces[i - 1].idx, h))
                    if sim is not None:
                        s += 3.0 if sim >= cfg.anchor else (-3.0 if sim < cfg.outlier else 0.0)
                v = dp[i - 1, j - 1] + s
                if v > dp[i, j]:
                    dp[i, j], bt[i, j] = v, 0
            if i > 0 and dp[i - 1, j] - cfg.skip_penalty > dp[i, j]:
                dp[i, j], bt[i, j] = dp[i - 1, j] - cfg.skip_penalty, 1
            if j > 0 and dp[i, j - 1] - cfg.skip_penalty > dp[i, j]:
                dp[i, j], bt[i, j] = dp[i, j - 1] - cfg.skip_penalty, 2
    pairs, i, j = [], n, m
    while i > 0 or j > 0:
        step = bt[i, j]
        if i > 0 and j > 0 and step == 0:
            pairs.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif i > 0 and (j == 0 or step == 1):
            i -= 1
        else:
            j -= 1
    return list(reversed(pairs))


def _assign_rows(faces, hints: ResolvedHints, sims, cfg, res: AssignResult):
    k = len(hints.row_lengths)
    rows = split_rows(faces, k)
    if len(rows) != k:
        res.problems.append("row_count_mismatch")
        res.unmatched_hints = [i for i in range(len(hints.persons))]
        return
    slot_map = {(p.row, p.position): i for i, p in enumerate(hints.persons)}
    multi = k > 1
    for r, (row_faces, length) in enumerate(zip(rows, hints.row_lengths)):
        slots = [slot_map.get((r, pos)) for pos in range(length)]
        pairs = _align(row_faces, slots, sims, cfg)
        exact = len(row_faces) == length
        anchored = [(fi, sj) for fi, sj in pairs
                    if slots[sj] is not None and sims.get((row_faces[fi].idx, slots[sj]), -1) >= cfg.anchor]
        bounds = [(-1, -1)] + anchored + [(len(row_faces), length)]
        safe_segments = {}
        for (fa, sa), (fb, sb) in zip(bounds, bounds[1:]):
            safe_segments[(fa, sa)] = (fb - fa) == (sb - sa)

        def segment_safe(fi, sj):
            for (fa, sa), (fb, sb) in zip(bounds, bounds[1:]):
                if fa < fi < fb and sa < sj < sb:
                    return safe_segments[(fa, sa)]
            return False

        matched_slots = set()
        for fi, sj in pairs:
            h = slots[sj]
            if h is None:
                continue
            matched_slots.add(sj)
            sim = sims.get((row_faces[fi].idx, h))
            if sim is not None and sim < cfg.outlier:
                res.assignments.append(Assignment(row_faces[fi].idx, h, "caption_position", 0.3, True, "outlier"))
            elif sim is not None and sim >= cfg.anchor:
                res.assignments.append(Assignment(row_faces[fi].idx, h, "embedding_anchor", round(sim, 3)))
            elif exact:
                res.assignments.append(Assignment(row_faces[fi].idx, h, "caption_position", 0.85 if multi else 0.9))
            elif segment_safe(fi, sj):
                res.assignments.append(Assignment(row_faces[fi].idx, h, "caption_position", 0.75))
            else:
                res.assignments.append(Assignment(row_faces[fi].idx, h, "caption_position", 0.5, True,
                                                  "count_mismatch"))
        for sj, h in enumerate(slots):
            if h is not None and sj not in matched_slots:
                res.unmatched_hints.append(h)
        if not exact:
            res.problems.append(f"row{r}_faces{len(row_faces)}_names{length}")


def _hungarian(score: np.ndarray, valid: np.ndarray):
    if score.size == 0:
        return []
    cost = np.where(valid, -score, 1e6)
    rows, cols = linear_sum_assignment(cost)
    return [(r, c) for r, c in zip(rows, cols) if valid[r, c]]


def _assign_unordered(faces, hints: ResolvedHints, sims, cfg, res: AssignResult):
    H = list(range(len(hints.persons)))
    usable = [f for f in faces if f.usable] or faces
    score = np.zeros((len(usable), len(H)))
    valid = np.zeros_like(score, dtype=bool)
    for a, f in enumerate(usable):
        for b, h in enumerate(H):
            s = sims.get((f.idx, h))
            if s is not None and s >= cfg.anchor:
                score[a, b], valid[a, b] = s, True
    used_f, used_h = set(), set()
    for a, b in _hungarian(score, valid):
        res.assignments.append(Assignment(usable[a].idx, H[b], "embedding_anchor", round(float(score[a, b]), 3)))
        used_f.add(usable[a].idx)
        used_h.add(H[b])
    rest_h = [h for h in H if h not in used_h]
    rest_f = [f for f in usable if f.idx not in used_f]
    if len(rest_h) == 1 and len(rest_f) == 1:
        f, h = rest_f[0], rest_h[0]
        sim = sims.get((f.idx, h))
        method = "single_face" if len(H) == 1 else "elimination"
        if sim is not None and sim < cfg.outlier:
            res.assignments.append(Assignment(f.idx, h, method, 0.3, True, "outlier"))
        else:
            res.assignments.append(Assignment(f.idx, h, method, 0.95 if method == "single_face" else 0.8))
        return
    if len(rest_h) == 1 and len(rest_f) > 1 and len(H) == 1:
        # ein Name, mehrere Gesichter: deutlich größtes Gesicht ist meist die Hauptperson
        by_size = sorted(rest_f, key=lambda f: f.h * f.w, reverse=True)
        if by_size[0].h * by_size[0].w >= 2.5 * by_size[1].h * by_size[1].w:
            res.assignments.append(Assignment(by_size[0].idx, rest_h[0], "largest_face", 0.6, True, "largest_face"))
            return
    res.unmatched_hints.extend(rest_h)
    if rest_h:
        res.problems.append(f"unordered_unresolved_{len(rest_h)}_names_{len(rest_f)}_faces")


def _assign_ocr(faces, hints: ResolvedHints, sims, cfg, res: AssignResult):
    H = list(range(len(hints.persons)))
    score = np.zeros((len(faces), len(H)))
    valid = np.zeros_like(score, dtype=bool)
    for a, f in enumerate(faces):
        for b, h in enumerate(H):
            x1, y1, x2, y2 = hints.persons[h].ocr_box
            lcx, lcy = (x1 + x2) / 2, (y1 + y2) / 2
            below = f.cy < lcy <= f.bbox[3] + 4 * f.h
            near_x = abs(lcx - f.cx) <= f.w + (x2 - x1) / 2
            if below and near_x:
                dist = np.hypot(lcx - f.cx, lcy - f.bbox[3]) / max(f.h, 1)
                score[a, b], valid[a, b] = 10.0 - dist, True
    used = set()
    for a, b in _hungarian(score, valid):
        f, h = faces[a], H[b]
        used.add(h)
        sim = sims.get((f.idx, h))
        if sim is not None and sim < cfg.outlier:
            res.assignments.append(Assignment(f.idx, h, "ocr_label", 0.3, True, "outlier"))
        else:
            res.assignments.append(Assignment(f.idx, h, "ocr_label", 0.85))
    res.unmatched_hints.extend(h for h in H if h not in used)


def assign(faces: list[FaceIn], hints: ResolvedHints, sims: dict[tuple[int, int], float],
           cfg: MatchConfig = MatchConfig()) -> AssignResult:
    """sims: (face_idx, hint_idx) -> Ähnlichkeit des Gesichts zu den Referenzen der Hinweis-Person.
    Fehlt ein Eintrag, hat die Person noch keine Referenzen."""
    res = AssignResult()
    if not hints.persons or not faces:
        res.unmatched_hints = list(range(len(hints.persons)))
        return res
    fg = foreground(faces, cfg.background_ratio)
    if hints.layout == "rows":
        _assign_rows(fg, hints, sims, cfg, res)
    elif hints.layout in ("unordered", "single"):
        _assign_unordered(fg, hints, sims, cfg, res)
    elif hints.layout == "ocr_labels":
        _assign_ocr(faces, hints, sims, cfg, res)
    return res
