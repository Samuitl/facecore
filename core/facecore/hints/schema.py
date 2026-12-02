"""Datenstrukturen des Hint-Resolvers."""
from typing import Literal

from pydantic import BaseModel, Field

Layout = Literal["rows", "unordered", "single", "ocr_labels", "none"]
HintSource = Literal["structured", "caption_rule", "caption_llm", "ocr"]


class ParsedRow(BaseModel):
    names: list[str | None]                # von links nach rechts; None = unbekannte Person


class ParsedCaption(BaseModel):
    """Ergebnis von Regel-Parser oder LLM: nur Text, noch ohne Personen-IDs."""
    layout: Literal["rows", "unordered", "single", "none"]
    rows: list[ParsedRow] = Field(default_factory=list)   # vorne -> hinten
    unordered: list[str] = Field(default_factory=list)
    unplaced: list[str] = Field(default_factory=list)

    def all_names(self) -> list[str]:
        names = [n for r in self.rows for n in r.names if n]
        return names + list(self.unordered)


class PersonHint(BaseModel):
    raw_name: str
    external_id: str | None = None
    person_id: int | None = None
    row: int | None = None
    position: int | None = None
    ocr_box: list[float] | None = None
    source: HintSource
    confidence: float = 1.0


class ResolvedHints(BaseModel):
    layout: Layout
    persons: list[PersonHint] = Field(default_factory=list)
    row_lengths: list[int] = Field(default_factory=list)  # inkl. unbekannter Plätze
    unplaced: list[str] = Field(default_factory=list)
    method: str = "none"
    problems: list[str] = Field(default_factory=list)
    needs_review: bool = False
