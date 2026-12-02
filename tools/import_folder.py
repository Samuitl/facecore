#!/usr/bin/env python3
"""Ordner-Connector zum Testen: lädt alle Bilder eines Ordners über die Ingest-API hoch.

Zu jedem Bild kann eine Sidecar-Datei <bild>.json mit Metadaten im Ingest-Format liegen, z. B.:

  {"context": {"caption": "v.l.n.r.: Karl Huber, Anna Gruber", "date": "1905", "place": "Wien"},
   "source": {"url": "https://…", "license": "CC BY 4.0"},
   "hints": [{"name": "Karl Huber"}],
   "options": {"ocr": false}}

Ohne Sidecar wird optional eine gemeinsame Bildunterschrift-Datei captions.csv (Datei;Bildunterschrift) genutzt.

Aufruf:
  python3 tools/import_folder.py ./bilder --api http://localhost:8080 --key fc_…
Nur Python-Standardbibliothek, läuft auch außerhalb von Docker.
"""
import argparse
import csv
import json
import mimetypes
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp", ".gif"}


def multipart(fields: dict[str, str], file_field: str, path: Path) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{path.name}"\r\n'
                 f'Content-Type: {ctype}\r\n\r\n'.encode())
    parts.append(path.read_bytes())
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def load_captions(folder: Path) -> dict[str, str]:
    f = folder / "captions.csv"
    if not f.exists():
        return {}
    with f.open(encoding="utf-8-sig") as fh:
        return {row[0].strip(): row[1].strip() for row in csv.reader(fh, delimiter=";") if len(row) >= 2}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--api", default="http://localhost:8080")
    ap.add_argument("--key", required=True, help="API-Key (im Dashboard unter Quellen erzeugen)")
    ap.add_argument("--ocr", action="store_true", help="OCR für alle Bilder aktivieren")
    ap.add_argument("--recursive", action="store_true")
    args = ap.parse_args()

    captions = load_captions(args.folder)
    files = sorted(p for p in (args.folder.rglob("*") if args.recursive else args.folder.iterdir())
                   if p.suffix.lower() in IMAGE_EXT)
    ok = dup = err = 0
    for p in files:
        sidecar = p.with_name(p.name + ".json")
        meta = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
        meta.setdefault("source", {}).setdefault("connector", "folder")
        if p.name in captions:
            meta.setdefault("context", {}).setdefault("caption", captions[p.name])
        if args.ocr:
            meta.setdefault("options", {})["ocr"] = True
        body, ctype = multipart({"meta": json.dumps(meta, ensure_ascii=False)}, "file", p)
        req = urllib.request.Request(f"{args.api}/api/ingest/image", data=body, method="POST",
                                     headers={"Content-Type": ctype, "X-API-Key": args.key})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                res = json.loads(r.read())
            if res.get("duplicate"):
                dup += 1
                print(f"= {p.name} (bereits vorhanden: {res['media_id']})")
            else:
                ok += 1
                print(f"+ {p.name} -> Medium {res['media_id']}")
        except urllib.error.HTTPError as e:
            err += 1
            print(f"! {p.name}: HTTP {e.code} {e.read().decode(errors='replace')}", file=sys.stderr)
    print(f"\n{ok} neu, {dup} doppelt, {err} Fehler")


if __name__ == "__main__":
    main()
