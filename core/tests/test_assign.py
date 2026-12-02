from facecore.assign.matcher import FaceIn, assign, split_rows
from facecore.hints.combine import combine, ocr_name_labels
from facecore.hints.rules import parse_caption


def face(idx, x, y, size=50):
    return FaceIn(idx, (x, y, x + size, y + size))


def resolved(caption):
    return combine([], parse_caption(caption), "caption_rule", caption, [], [])


def by_name(res, hints):
    return {hints.persons[a.hint_idx].raw_name: (a.face_idx, a.method, a.needs_review) for a in res.assignments}


def test_split_rows_two_rows():
    faces = [face(0, 100, 300), face(1, 200, 305), face(2, 150, 150), face(3, 250, 148)]
    rows = split_rows(faces, 2)
    assert [[f.idx for f in r] for r in rows] == [[0, 1], [2, 3]]


def test_simple_left_to_right():
    hints = resolved("v.l.n.r.: Karl Huber, Anna Gruber, Josef Bauer")
    faces = [face(0, 400, 100), face(1, 100, 100), face(2, 250, 110)]
    m = by_name(assign(faces, hints, {}), hints)
    assert m["Karl Huber"][0] == 1 and m["Anna Gruber"][0] == 2 and m["Josef Bauer"][0] == 0
    assert all(not v[2] for v in m.values())


def test_rows_front_back():
    hints = resolved("Sitzend v.l.n.r.: Anna Huber, Karl Huber; stehend: Josef Bauer, Franz Wagner")
    faces = [face(0, 100, 300), face(1, 220, 300), face(2, 90, 150), face(3, 230, 150)]
    m = by_name(assign(faces, hints, {}), hints)
    assert m["Anna Huber"][0] == 0 and m["Karl Huber"][0] == 1
    assert m["Josef Bauer"][0] == 2 and m["Franz Wagner"][0] == 3


def test_unknown_slot_skipped():
    hints = resolved("v.l.n.r.: Karl Huber, unbekannt, Josef Bauer")
    faces = [face(0, 100, 100), face(1, 200, 100), face(2, 300, 100)]
    m = by_name(assign(faces, hints, {}), hints)
    assert m == {"Karl Huber": (0, "caption_position", False), "Josef Bauer": (2, "caption_position", False)}


def test_count_mismatch_resolved_by_anchor():
    # 4 Gesichter, 3 Namen: Anna (Mitte) ist bekannt -> Segmente links/rechts sind eindeutig
    hints = resolved("v.l.n.r.: Karl Huber, Anna Gruber, Josef Bauer")
    faces = [face(0, 100, 100), face(1, 200, 100), face(2, 300, 100), face(3, 400, 100)]
    sims = {(1, 1): 0.7}   # Gesicht 1 ist sicher Anna (Hinweis-Index 1)
    res = assign(faces, hints, sims)
    m = by_name(res, hints)
    assert m["Anna Gruber"] == (1, "embedding_anchor", False)
    assert m["Karl Huber"] == (0, "caption_position", False)
    assert m["Josef Bauer"][2] is True or m["Josef Bauer"][0] in (2, 3)


def test_count_mismatch_without_anchor_goes_to_review():
    hints = resolved("v.l.n.r.: Karl Huber, Anna Gruber")
    faces = [face(0, 100, 100), face(1, 200, 100), face(2, 300, 100)]
    res = assign(faces, hints, {})
    assert all(a.needs_review for a in res.assignments)


def test_background_faces_ignored():
    hints = resolved("v.l.n.r.: Karl Huber, Anna Gruber")
    faces = [face(0, 100, 100, 80), face(1, 50, 20, 15), face(2, 300, 100, 80)]
    m = by_name(assign(faces, hints, {}), hints)
    assert m["Karl Huber"][0] == 0 and m["Anna Gruber"][0] == 2


def test_outlier_flagged():
    hints = resolved("v.l.n.r.: Karl Huber, Anna Gruber")
    faces = [face(0, 100, 100), face(1, 200, 100)]
    res = assign(faces, hints, {(0, 0): 0.05})
    # Gesicht 0 widerspricht Karls Referenzen deutlich -> Karl wird nicht blind zugeordnet
    assert 0 in res.unmatched_hints
    assert not any(a.hint_idx == 0 and not a.needs_review for a in res.assignments)


def test_single_name_single_face():
    hints = combine([], parse_caption(None), None, "", [], [])
    hints = combine([{"name": "Bertha von Suttner"}], None, None, "", [], [])
    res = assign([face(0, 10, 10)], hints, {})
    assert res.assignments[0].method == "single_face"


def test_unordered_elimination():
    hints = combine([{"name": "Karl Huber"}, {"name": "Anna Gruber"}], None, None, "", [], [])
    faces = [face(0, 100, 100), face(1, 200, 100)]
    res = assign(faces, hints, {(0, 1): 0.8})
    m = by_name(res, hints)
    assert m["Anna Gruber"] == (0, "embedding_anchor", False)
    assert m["Karl Huber"] == (1, "elimination", False)


def test_ocr_labels_below_faces():
    labels = ocr_name_labels([
        {"text": "Anna Gruber", "score": 0.9, "box": [200, 170, 260, 185]},
        {"text": "Karl Huber", "score": 0.9, "box": [95, 172, 160, 186]},
    ])
    hints = combine([], None, None, "", labels, [])
    faces = [face(0, 100, 100), face(1, 205, 100)]
    m = by_name(assign(faces, hints, {}), hints)
    assert m["Karl Huber"][0] == 0 and m["Anna Gruber"][0] == 1
