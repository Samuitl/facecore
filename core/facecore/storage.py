"""Dateiablage für Originale und Gesichtsausschnitte.

v1 nutzt ein Docker-Volume. Die Schnittstelle (put/get/path) ist so gehalten,
dass später ein S3-/MinIO-Backend dahinter passt.
"""
import io
import os
from pathlib import Path

from PIL import Image

from .config import settings

EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/tiff": ".tif", "image/gif": ".gif"}


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root)

    def key_for(self, sha256: str, mime: str | None) -> str:
        return f"media/{sha256[:2]}/{sha256[2:4]}/{sha256}{EXT.get(mime or '', '.bin')}"

    def put(self, key: str, data: bytes) -> None:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)

    def get(self, key: str) -> bytes:
        return (self.root / key).read_bytes()

    def path(self, key: str) -> Path:
        return self.root / key

    def delete(self, key: str) -> None:
        (self.root / key).unlink(missing_ok=True)

    def face_crop(self, media_key: str, face_id: int, bbox: list[float], margin: float = 0.35) -> Path:
        """Erzeugt (einmalig) einen Ausschnitt des Gesichts mit etwas Rand."""
        out = self.root / "crops" / f"{face_id}.jpg"
        if out.exists():
            return out
        with Image.open(self.path(media_key)) as im:
            im = im.convert("RGB")
            x1, y1, x2, y2 = bbox
            w, h = x2 - x1, y2 - y1
            box = (max(0, int(x1 - w * margin)), max(0, int(y1 - h * margin)),
                   min(im.width, int(x2 + w * margin)), min(im.height, int(y2 + h * margin)))
            crop = im.crop(box)
            crop.thumbnail((256, 256))
            out.parent.mkdir(parents=True, exist_ok=True)
            buf = io.BytesIO()
            crop.save(buf, "JPEG", quality=88)
            out.write_bytes(buf.getvalue())
        return out

    def drop_crop(self, face_id: int) -> None:
        (self.root / "crops" / f"{face_id}.jpg").unlink(missing_ok=True)


storage = LocalStorage(settings.storage_root)
