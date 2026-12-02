"""Ingest-Formate: der Vertrag zwischen Connectoren und Kern."""
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class IngestSource(BaseModel):
    connector: str = "api"                 # scraper | video | folder | api | dashboard
    site: str | None = None
    url: str | None = None
    license: str | None = None
    retrieved_at: datetime | None = None


class IngestContext(BaseModel):
    caption: str | None = None
    alt_text: str | None = None
    title: str | None = None
    date: str | None = None                # wie geliefert: "1905", "um 1900", "1905-06-12"
    place: str | None = None


class IngestHint(BaseModel):
    """Strukturierter Hinweis, wenn der Connector schon weiß, wer abgebildet ist."""
    name: str
    external_id: str | None = None         # z. B. "wikidata:Q78568"
    row: int | None = None                 # 0 = vorderste Reihe
    position: int | None = None            # Index in der Reihe, von links


class IngestConsent(BaseModel):
    basis: Literal["historical", "consent", "other"] = "historical"
    consent_id: int | None = None

    @model_validator(mode="after")
    def _consent_needs_id(self):
        if self.basis == "consent" and self.consent_id is None:
            raise ValueError("basis 'consent' erfordert eine consent_id")
        return self


class IngestOptions(BaseModel):
    ocr: bool = False                      # Namen im Bild per OCR suchen


class ImageIngestMeta(BaseModel):
    source: IngestSource = Field(default_factory=IngestSource)
    context: IngestContext = Field(default_factory=IngestContext)
    hints: list[IngestHint] = Field(default_factory=list)
    consent: IngestConsent = Field(default_factory=IngestConsent)
    options: IngestOptions = Field(default_factory=IngestOptions)


class PersonRef(BaseModel):
    person_id: int | None = None
    wikidata_id: str | None = None
    name: str | None = None

    @model_validator(mode="after")
    def _any(self):
        if not (self.person_id or self.wikidata_id or self.name):
            raise ValueError("person braucht person_id, wikidata_id oder name")
        return self


class FactIn(BaseModel):
    key: str
    value: Any
    valid_from: str | None = None
    valid_to: str | None = None
    confidence: float = 1.0


class PersonUpdate(BaseModel):
    type: Literal["person_update"] = "person_update"
    person: PersonRef
    facts: list[FactIn] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)
    source: IngestSource = Field(default_factory=IngestSource)
    consent_id: int | None = None
