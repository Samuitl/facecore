-- facecore – Datenbankschema (Postgres 17 + pgvector)
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Quellen (Connectoren, Dashboard, API-Clients)
CREATE TABLE sources (
  id            serial PRIMARY KEY,
  key           text UNIQUE NOT NULL,          -- z. B. scraper:archiv-x, dashboard
  kind          text NOT NULL DEFAULT 'api',   -- scraper | api | dashboard | folder | video
  description   text,
  api_key_hash  text UNIQUE,                   -- sha256 des API-Keys
  created_at    timestamptz NOT NULL DEFAULT now()
);
INSERT INTO sources (key, kind, description) VALUES ('dashboard', 'dashboard', 'Uploads und Eingaben im Dashboard');

-- Einwilligungen; Widerruf löscht alles, was daran hängt
CREATE TABLE consents (
  id            bigserial PRIMARY KEY,
  subject       text NOT NULL,                 -- Name/Kennung der einwilligenden Person
  scope         text,                          -- was umfasst ist (Bilder, Wohnort, …)
  document_ref  text,                          -- Verweis auf das Einwilligungsdokument
  granted_at    date NOT NULL DEFAULT current_date,
  created_at    timestamptz NOT NULL DEFAULT now()
);

-- Personen
CREATE TABLE persons (
  id            bigserial PRIMARY KEY,
  display_name  text NOT NULL,
  status        text NOT NULL DEFAULT 'provisional' CHECK (status IN ('provisional', 'confirmed')),
  wikidata_id   text UNIQUE,                   -- für später
  consent_id    bigint REFERENCES consents(id) ON DELETE CASCADE,
  merged_into   bigint REFERENCES persons(id) ON DELETE SET NULL,
  notes         text,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE person_aliases (
  person_id     bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
  alias         text NOT NULL,
  norm          text NOT NULL,                 -- normalisierte Form für den Abgleich
  PRIMARY KEY (person_id, norm)
);
CREATE INDEX person_aliases_norm_trgm ON person_aliases USING gin (norm gin_trgm_ops);
CREATE INDEX person_aliases_norm ON person_aliases (norm);

-- Medien (Bilder; Videos später über face_tracks)
CREATE TABLE media (
  id            bigserial PRIMARY KEY,
  source_id     int NOT NULL REFERENCES sources(id),
  sha256        text UNIQUE NOT NULL,
  type          text NOT NULL DEFAULT 'image' CHECK (type IN ('image', 'video')),
  storage_key   text NOT NULL,
  mime          text,
  width         int,
  height        int,
  grayscale     boolean,
  source_url    text,
  license       text,
  retrieved_at  timestamptz,
  taken_raw     text,                          -- Datum wie geliefert ("um 1905")
  taken_year    int,
  place         text,
  caption       text,
  alt_text      text,
  title         text,
  options       jsonb NOT NULL DEFAULT '{}',   -- {"ocr": true}
  basis         text NOT NULL DEFAULT 'historical' CHECK (basis IN ('historical', 'consent', 'other')),
  consent_id    bigint REFERENCES consents(id) ON DELETE CASCADE,
  status        text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'processing', 'done', 'error')),
  error         text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  processed_at  timestamptz
);
CREATE INDEX media_status ON media (status);

-- Gesichter
CREATE TABLE faces (
  id            bigserial PRIMARY KEY,
  media_id      bigint NOT NULL REFERENCES media(id) ON DELETE CASCADE,
  bbox          real[] NOT NULL,               -- [x1, y1, x2, y2] in Originalpixeln
  det_score     real NOT NULL,
  blur          real,                          -- Laplace-Varianz (höher = schärfer)
  frontal       real,                          -- 0..1 (1 = frontal)
  face_px       int NOT NULL,                  -- kürzere Kante der Box
  quality       real NOT NULL,                 -- 0..1 kombiniert
  usable        boolean NOT NULL,              -- erfüllt Qualitätsfilter
  embedding     vector(512) NOT NULL,
  frame_ts      real,                          -- für Videos (später)
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX faces_media ON faces (media_id);
CREATE INDEX faces_embedding_hnsw ON faces USING hnsw (embedding vector_cosine_ops);

-- Zuordnung Gesicht -> Person (eine pro Gesicht, Historie im audit_log)
CREATE TABLE face_assignments (
  face_id       bigint PRIMARY KEY REFERENCES faces(id) ON DELETE CASCADE,
  person_id     bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
  method        text NOT NULL,                 -- manual | single_face | caption_position | ocr_label | embedding_anchor | elimination | recognized
  confidence    real NOT NULL,
  confirmed     boolean NOT NULL DEFAULT false,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX face_assignments_person ON face_assignments (person_id);

-- Hinweise pro Medium (strukturiert vom Connector oder vom Hint-Resolver)
CREATE TABLE media_hints (
  id            bigserial PRIMARY KEY,
  media_id      bigint NOT NULL REFERENCES media(id) ON DELETE CASCADE,
  raw_name      text NOT NULL,
  external_id   text,
  person_id     bigint REFERENCES persons(id) ON DELETE SET NULL,
  row_idx       int,                           -- 0 = vorderste Reihe
  position      int,                           -- Index in der Reihe von links
  ocr_box       real[],
  source        text NOT NULL,                 -- structured | caption_rule | caption_llm | ocr
  confidence    real NOT NULL DEFAULT 1.0
);
CREATE INDEX media_hints_media ON media_hints (media_id);

CREATE TABLE hint_results (
  media_id      bigint PRIMARY KEY REFERENCES media(id) ON DELETE CASCADE,
  layout        text NOT NULL,
  method        text NOT NULL,
  unplaced      text[] NOT NULL DEFAULT '{}',
  problems      text[] NOT NULL DEFAULT '{}',
  needs_review  boolean NOT NULL DEFAULT false,
  model         text,
  prompt_version text,
  raw           jsonb,
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE hint_cache (
  text_hash     text PRIMARY KEY,
  result        jsonb NOT NULL,
  model         text NOT NULL,
  prompt_version text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now()
);

-- Review-Queue
CREATE TABLE review_items (
  id            bigserial PRIMARY KEY,
  kind          text NOT NULL,                 -- assign_face | suggestion | outlier | hint_problem | name_ambiguous | person_ambiguous
  media_id      bigint REFERENCES media(id) ON DELETE CASCADE,
  face_id       bigint REFERENCES faces(id) ON DELETE CASCADE,
  payload       jsonb NOT NULL DEFAULT '{}',
  status        text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'dismissed')),
  created_at    timestamptz NOT NULL DEFAULT now(),
  resolved_at   timestamptz
);
CREATE INDEX review_items_open ON review_items (status, created_at);

-- Flexible Personen-Infos
CREATE TABLE attribute_definitions (
  key           text PRIMARY KEY,
  label         text NOT NULL,
  type          text NOT NULL CHECK (type IN ('string', 'number', 'date', 'place', 'url', 'person_ref')),
  multi_valued  boolean NOT NULL DEFAULT false,
  time_bound    boolean NOT NULL DEFAULT false,
  sensitivity   text NOT NULL DEFAULT 'normal' CHECK (sensitivity IN ('normal', 'personal', 'sensitive')),
  validation    jsonb
);
INSERT INTO attribute_definitions (key, label, type, multi_valued, time_bound, sensitivity) VALUES
  ('geburtsdatum', 'Geburtsdatum', 'date',   false, false, 'normal'),
  ('sterbedatum',  'Sterbedatum',  'date',   false, false, 'normal'),
  ('geburtsort',   'Geburtsort',   'place',  false, false, 'normal'),
  ('wohnort',      'Wohnort',      'place',  true,  true,  'personal'),
  ('beruf',        'Beruf',        'string', true,  true,  'normal');

CREATE TABLE person_facts (
  id            bigserial PRIMARY KEY,
  person_id     bigint NOT NULL REFERENCES persons(id) ON DELETE CASCADE,
  key           text NOT NULL REFERENCES attribute_definitions(key) ON UPDATE CASCADE,
  value         jsonb NOT NULL,
  valid_from    text,                          -- bewusst Text: "1876", "1890-05", "um 1900"
  valid_to      text,
  source        text NOT NULL,
  source_url    text,
  confidence    real NOT NULL DEFAULT 1.0,
  preferred     boolean NOT NULL DEFAULT false,
  consent_id    bigint REFERENCES consents(id) ON DELETE CASCADE,
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX person_facts_person ON person_facts (person_id, key);

CREATE TABLE fact_quarantine (
  id            bigserial PRIMARY KEY,
  person_id     bigint REFERENCES persons(id) ON DELETE CASCADE,
  person_ref    jsonb NOT NULL,
  key           text NOT NULL,
  value         jsonb NOT NULL,
  valid_from    text,
  valid_to      text,
  source        text NOT NULL,
  source_url    text,
  reason        text,                          -- unbekannter Schlüssel, Validierungsfehler …
  created_at    timestamptz NOT NULL DEFAULT now()
);

-- Bevorzugte Werte pro Person als ein JSON-Objekt (mehrwertige Felder als Liste)
CREATE VIEW person_profile AS
SELECT p.id AS person_id,
       COALESCE(jsonb_object_agg(x.key, x.value) FILTER (WHERE x.key IS NOT NULL), '{}'::jsonb) AS profile
FROM persons p
LEFT JOIN (
  SELECT f.person_id, f.key,
         CASE WHEN d.multi_valued THEN jsonb_agg(f.value ORDER BY f.valid_from NULLS LAST, f.id)
              ELSE (array_agg(f.value ORDER BY f.created_at DESC))[1] END AS value
  FROM person_facts f JOIN attribute_definitions d ON d.key = f.key
  WHERE f.preferred
  GROUP BY f.person_id, f.key, d.multi_valued
) x ON x.person_id = p.id
GROUP BY p.id;

-- Audit-Log
CREATE TABLE audit_log (
  id            bigserial PRIMARY KEY,
  at            timestamptz NOT NULL DEFAULT now(),
  actor         text NOT NULL,
  action        text NOT NULL,
  entity        text NOT NULL,
  entity_id     bigint,
  details       jsonb NOT NULL DEFAULT '{}'
);
