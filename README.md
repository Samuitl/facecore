# facecore – Kern des Gesichtserkennungssystems

Erste Version des Kerns: Ingest-API, Gesichtserkennung (InsightFace, CPU), Hint-Resolver
(Regeln + lokales LLM + OCR), geometrische Zuordnung, Wiedererkennung über pgvector,
Review-Queue, flexible Personen-Infos, Einwilligungsverwaltung und ein schlankes Dashboard.
Wikidata, Scraper und Video-Import folgen in späteren Schritten.

```
facecore/
├── docker-compose.yml        db (Postgres+pgvector), redis, ollama, face-service, api, worker
├── db/schema.sql             komplettes Datenbankschema (wird beim ersten Start angelegt)
├── face-service/             InsightFace (buffalo_l) + RapidOCR als HTTP-Dienst
├── core/facecore/
│   ├── models.py             Ingest-Format (Vertrag mit den Connectoren)
│   ├── ingest.py             Eingang für API, Dashboard und Connectoren
│   ├── pipeline.py           Worker: Gesichter → Hinweise → Zuordnung → Wiedererkennung
│   ├── hints/                Hint-Resolver: normalize, rules, llm, validate, combine, resolver
│   ├── assign/matcher.py     Reihen-Erkennung, Alignment, Hungarian, OCR-Labels
│   ├── recognition.py        Ähnlichkeitssuche gegen bestätigte Referenzen
│   ├── persons.py, facts.py  Personen, Aliase, Fakten, CSV-Import, Einwilligungen
│   └── api/                  JSON-API (/api/…) und Dashboard (/)
├── core/tests/               Tests für Parser, Zuordnung, Fakten
└── tools/import_folder.py    Ordner-Connector zum Testen (nur Standardbibliothek)
```

## Start

Voraussetzung: Docker mit Compose v2.24 oder neuer, Internetzugang beim ersten Build.

```bash
cp .env.example .env          # Passwörter anpassen!
docker compose up -d --build
docker compose exec ollama ollama pull qwen2.5:3b     # einmalig, ca. 2 GB
docker compose logs -f face-service                   # erster Start lädt buffalo_l (~300 MB)
```

Dashboard: <http://localhost:8080> (Benutzer/Passwort aus `.env`).

Tests im Container:

```bash
docker compose run --rm api pytest -q tests
```

Mehr Durchsatz: `docker compose up -d --scale worker=3`. Die Gesichtserkennung ist der Engpass;
bei vielen Workern lohnt sich auch eine zweite face-service-Instanz.

## Vorschlag für den ersten Test

1. **Einzelporträt:** Ein Bild mit einer Person hochladen, unter „Abgebildete Personen“ den Namen
   eintragen → Zuordnung `single_face`. Im Medium bestätigen. Bestätigte Gesichter sind Referenzen.
2. **Gruppenbild mit Bildunterschrift:** z. B. „Sitzend v.l.n.r.: A, B; stehend: C, D“
   → Layout `rows`, Methode `caption_rule`, Zuordnung `caption_position`.
3. **Wiedererkennung:** Ein weiteres Bild derselben Person ohne Text hochladen
   → `recognized` (sicher) oder ein Vorschlag in der Review-Queue.
4. **Freitext:** Bildunterschrift ohne festes Muster („Bertha von Suttner mit ihrem Mann …“)
   → das LLM greift (`caption_llm`). Nicht im Text stehende Namen werden verworfen.
5. **Namen im Bild:** Bild mit Beschriftungen unter den Gesichtern, Häkchen „OCR“ → `ocr_label`.
6. **Personen-Infos:** Unter „Attribute“ ein Feld `plz` anlegen, unter „Import“ eine CSV laden.
   Unbekannte Spalten landen in der Quarantäne und werden übernommen, sobald das Feld existiert.
7. **Einwilligung:** Einwilligung anlegen, Bild mit Grundlage „Einwilligung“ hochladen, widerrufen
   → Bild, Gesichter, Person und Infos werden gelöscht.

Für größere Testmengen gibt es den Ordner-Connector. Vorher im Dashboard unter „Quellen“
einen API-Key erzeugen:

```bash
python3 tools/import_folder.py ./testbilder --api http://localhost:8080 --key fc_…
```

Metadaten pro Bild kommen aus einer Sidecar-Datei `bild.jpg.json` (Format siehe unten)
oder aus einer `captions.csv` (`Datei;Bildunterschrift`).

## API für Connectoren

Alle Aufrufe brauchen den Header `X-API-Key`.

**Bild einspeisen:** `POST /api/ingest/image` (multipart: `file` + `meta` als JSON)

```json
{
  "source":  {"connector": "scraper", "url": "https://…/foto/1234", "license": "CC BY 4.0"},
  "context": {"caption": "v.l.n.r.: Karl Huber, Anna Gruber", "date": "1905", "place": "Wien"},
  "hints":   [{"name": "Karl Huber", "external_id": "wikidata:Q…", "row": 0, "position": 0}],
  "consent": {"basis": "historical"},
  "options": {"ocr": false}
}
```

Alle Felder sind optional. Doppelte Bilder (gleicher SHA-256) werden erkannt.

**Personen-Infos:** `POST /api/ingest/person`

```json
{
  "person": {"name": "Karl Huber"},
  "facts": [{"key": "wohnort", "value": "1010 Wien", "valid_from": "1890", "valid_to": "1905"}],
  "aliases": ["K. Huber"],
  "source": {"url": "https://…"}
}
```

Weitere Endpunkte: `GET /api/media/{id}`, `GET /api/persons?q=`, `GET /api/persons/{id}`,
`POST /api/search/face`. Die interaktive Doku liegt unter <http://localhost:8080/docs>.

## Kalibrieren

Die Schwellenwerte (Cosine-Similarity) in `core/facecore/config.py` sind Startwerte und
lassen sich per Umgebungsvariable überschreiben. Für historische Fotos (Aufnahmejahr vor 1960
oder Schwarz-Weiß) gelten eigene, niedrigere Werte. Sobald einige hundert Zuordnungen bestätigt sind,
solltest du die Verteilung der Ähnlichkeiten (gleiche vs. verschiedene Personen) auswerten und die
Werte daran anpassen.

| Variable | Bedeutung | modern | historisch |
|---|---|---|---|
| `THR_*_AUTO` | automatische Wiedererkennung | 0,55 | 0,50 |
| `THR_*_SUGGEST` | Vorschlag in der Review-Queue | 0,40 | 0,33 |
| `THR_*_ANCHOR` | Gesicht gilt als Anker bei Bildunterschriften | 0,50 | 0,45 |
| `THR_*_OUTLIER` | Zuordnung widerspricht den Referenzen | 0,25 | 0,20 |

Als Referenz zählen nur bestätigte Zuordnungen oder automatische mit Konfidenz ≥ 0,85
(z. B. eindeutige Positionsangaben). Unsichere Zuordnungen werden nie als Referenz verwendet.

## Bekannte Grenzen dieser Version

- Unbekannte Gesichter werden noch nicht geclustert; sie bleiben unzugeordnet, bis sie per
  Wiedererkennung oder manuell zugeordnet werden.
- Gleiche Namen werden automatisch derselben Person zugeordnet. Die Embedding-Prüfung markiert
  Widersprüche, aber zwei verschiedene „Karl Huber“ müssen im Dashboard getrennt werden.
- Neu verarbeiten ersetzt die Gesichter und Zuordnungen des Bildes, auch bestätigte.
- Dateien liegen in einem Docker-Volume. Für ein S3/MinIO-Backend gibt es eine passende
  Schnittstelle in `storage.py`.
- Das Dashboard nutzt einen einzigen Login (HTTP Basic). Für den Betrieb außerhalb des eigenen
  Rechners gehört ein Reverse Proxy mit HTTPS davor.
