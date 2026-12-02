"""Zentrale Konfiguration über Umgebungsvariablen."""
import os
from dataclasses import dataclass, field


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, default))


@dataclass(frozen=True)
class Thresholds:
    """Cosine-Similarity-Schwellen (ArcFace, normierte Embeddings).

    Die Werte sind Startwerte und müssen an den eigenen Daten kalibriert werden.
    Historische Fotos (S/W, Körnung) liefern systematisch niedrigere Ähnlichkeiten.
    """
    auto: float          # ab hier automatische Wiedererkennung
    suggest: float       # ab hier Vorschlag in der Review-Queue
    anchor: float        # Gesicht gilt als sicherer Anker bei Bildunterschriften
    outlier: float       # darunter: Zuordnung widerspricht den Referenzen


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "postgresql://facecore:facecore@localhost:5432/facecore")
    redis_url: str = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    face_service_url: str = os.getenv("FACE_SERVICE_URL", "http://localhost:8000")
    ollama_url: str = os.getenv("OLLAMA_URL", "http://localhost:11434")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
    storage_root: str = os.getenv("STORAGE_ROOT", "./data/storage")
    dashboard_user: str = os.getenv("DASHBOARD_USER", "admin")
    dashboard_password: str = os.getenv("DASHBOARD_PASSWORD", "change-me")

    # Qualitätsfilter
    min_face_px: int = int(os.getenv("MIN_FACE_PX", "40"))
    min_det_score: float = _f("MIN_DET_SCORE", 0.6)
    min_blur: float = _f("MIN_BLUR", 25.0)
    min_frontal: float = _f("MIN_FRONTAL", 0.35)
    # Gesichter kleiner als dieser Anteil der Median-Größe gelten bei Positionsangaben als Hintergrund
    background_face_ratio: float = _f("BACKGROUND_FACE_RATIO", 0.45)

    modern: Thresholds = field(default_factory=lambda: Thresholds(
        auto=_f("THR_MODERN_AUTO", 0.55), suggest=_f("THR_MODERN_SUGGEST", 0.40),
        anchor=_f("THR_MODERN_ANCHOR", 0.50), outlier=_f("THR_MODERN_OUTLIER", 0.25)))
    historical: Thresholds = field(default_factory=lambda: Thresholds(
        auto=_f("THR_HIST_AUTO", 0.50), suggest=_f("THR_HIST_SUGGEST", 0.33),
        anchor=_f("THR_HIST_ANCHOR", 0.45), outlier=_f("THR_HIST_OUTLIER", 0.20)))
    historical_before_year: int = int(os.getenv("HISTORICAL_BEFORE_YEAR", "1960"))


settings = Settings()


def thresholds_for(taken_year: int | None, grayscale: bool | None) -> Thresholds:
    if taken_year is not None:
        return settings.historical if taken_year < settings.historical_before_year else settings.modern
    return settings.historical if grayscale else settings.modern
