from facecore.hints.combine import combine, ocr_name_labels
from facecore.hints.llm import to_parsed
from facecore.hints.normalize import looks_like_name, norm_name, normalize_text
from facecore.hints.rules import parse_caption
from facecore.hints.validate import name_in_text, validate_parsed


def names(p):
    return [r.names for r in p.rows]


def test_normalize_order_variants():
    assert "v.l.n.r." in normalize_text("Von links nach rechts: A")
    assert "v.l.n.r." in normalize_text("v. l. n. r.: A")
    assert "v.r.n.l." in normalize_text("v. r. n. l. A")
    assert normalize_text("(v.l.n.r.) Karl Huber").startswith("v.l.n.r.:")


def test_single_row():
    p = parse_caption("Gruppenbild, v.l.n.r.: Karl Huber, Dr. Maria Gruber und Josef Bauer. Wien 1905.")
    assert p.layout == "rows"
    assert names(p) == [["Karl Huber", "Dr. Maria Gruber", "Josef Bauer"]]


def test_initials_and_placeholder():
    p = parse_caption("Von links: K. Huber, unbekannt, Anna M. Gruber")
    assert names(p) == [["K. Huber", None, "Anna M. Gruber"]]


def test_right_to_left():
    p = parse_caption("v.r.n.l.: Anna Gruber, Karl Huber")
    assert names(p) == [["Karl Huber", "Anna Gruber"]]


def test_rows_front_back():
    p = parse_caption("Stehend: Anton Berger, Josef Zach; sitzend v.l.n.r.: Dr. Karl Huber, Gräfin Maria Esterházy (geb. Pálffy)")
    assert names(p) == [["Dr. Karl Huber", "Gräfin Maria Esterházy"], ["Anton Berger", "Josef Zach"]]


def test_rows_numbered_merged_markers():
    p = parse_caption("1. Reihe sitzend: Anna Huber, Karl Huber. 2. Reihe: Josef Bauer, Franz Wagner")
    assert names(p) == [["Anna Huber", "Karl Huber"], ["Josef Bauer", "Franz Wagner"]]


def test_photographer_unplaced():
    p = parse_caption("v.l.n.r.: Karl Huber, Anna Gruber. Foto: Max Muster")
    assert names(p) == [["Karl Huber", "Anna Gruber"]]
    assert p.unplaced == ["Max Muster"]


def test_rules_give_up_on_prose():
    assert parse_caption("Bertha von Suttner mit ihrem Mann beim Friedenskongress") is None
    assert parse_caption("v.l.n.r.: der Bürgermeister mit seiner Frau") is None


def test_empty_caption():
    assert parse_caption("").layout == "none"


def test_looks_like_name():
    assert looks_like_name("Bertha von Suttner")
    assert looks_like_name("K. Huber")
    assert not looks_like_name("mit seiner Frau")
    assert not looks_like_name("Wien 1905")


def test_norm_name_strips_titles():
    assert norm_name("Dr. Karl Huber") == "karl huber"
    assert norm_name("Gräfin Maria Esterházy (geb. Pálffy)") == "maria esterhazy"


def test_validate_drops_hallucinations():
    text = "Bertha von Suttner und ihr Gatte Arthur beim Kongress"
    parsed = to_parsed({"rows": [{"row": "single", "order": "none",
                                  "names": ["Bertha von Suttner", "Arthur Gundaccar von Suttner"]}],
                        "unplaced": []})
    clean, problems = validate_parsed(parsed, text)
    assert clean.layout == "single"
    assert clean.unordered == ["Bertha von Suttner"]
    assert any(p.startswith("name_not_in_text") for p in problems)


def test_validate_order_requires_marker():
    text = "Karl Huber und Anna Gruber"
    parsed = to_parsed({"rows": [{"row": "single", "order": "left_to_right",
                                  "names": ["Karl Huber", "Anna Gruber"]}], "unplaced": []})
    clean, problems = validate_parsed(parsed, text)
    assert clean.layout == "unordered"
    assert "order_without_marker" in problems


def test_name_in_text_fuzzy():
    assert name_in_text("Karl Hubert", "v.l.n.r. Karl Huber")
    assert not name_in_text("Franz Wagner", "Karl Huber")


def test_combine_ocr_prefers_caption_name():
    labels = ocr_name_labels([{"text": "K. Huber", "score": 0.9, "box": [0, 100, 50, 110]}])
    parsed = parse_caption("v.l.n.r.: Karl Huber")
    res = combine([], parsed, "caption_rule", "v.l.n.r.: Karl Huber", labels, [])
    assert res.layout == "ocr_labels"
    assert res.persons[0].raw_name == "Karl Huber"


def test_combine_structured_takes_caption_order():
    parsed = parse_caption("v.l.n.r.: Karl Huber, Anna Gruber")
    res = combine([{"name": "Anna Gruber"}, {"name": "Karl Huber"}], parsed, "caption_rule", "x", [], [])
    assert res.layout == "rows"
    assert [(p.raw_name, p.position) for p in res.persons] == [("Karl Huber", 0), ("Anna Gruber", 1)]
