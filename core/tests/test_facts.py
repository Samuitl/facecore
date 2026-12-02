import pytest

pytest.importorskip("psycopg")  # läuft im Container (dort sind alle Abhängigkeiten installiert)

from facecore.facts import FactError, coerce, csv_to_updates, parse_place, read_csv  # noqa: E402


def test_parse_place():
    assert parse_place("1010 Wien") == {"raw": "1010 Wien", "plz": "1010", "ort": "Wien"}
    assert parse_place("A-4020 Linz")["land"] == "A"
    assert parse_place("Pressburg") == {"raw": "Pressburg"}


def test_coerce_types():
    assert coerce({"type": "date"}, "um 1905") == {"raw": "um 1905", "year": 1905}
    assert coerce({"type": "number"}, "3,5") == 3.5
    with pytest.raises(FactError):
        coerce({"type": "url"}, "kein-link")
    with pytest.raises(FactError):
        coerce({"type": "string", "validation": {"pattern": "[0-9]{4}"}}, "12")


def test_csv_import_mapping():
    cols, rows = read_csv("Name;PLZ;Ort\nKarl Huber;1010;Wien\n;;\n")
    assert cols == ["Name", "PLZ", "Ort"] and len(rows) == 1
    ups = csv_to_updates(rows, "Name", "name", {"PLZ": "plz", "Ort": "", "Name": ""})
    assert ups[0].person.name == "Karl Huber"
    assert [(f.key, f.value) for f in ups[0].facts] == [("plz", "1010")]
