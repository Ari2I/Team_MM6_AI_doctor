"""Input from a trusted review of a particular evidence snapshot, never from a request or LLM."""

from hashlib import sha256
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ..clinical_rag.groups import mentions
from ..corpus import normalize
from ..evidence_snapshot import EvidenceSnapshot
from ..ml2.classifier import _quote_options
from ..ml2.registry import inn_key
from .conditions import Condition

Text = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
Intent = Literal[
    "disease_treatment",
    "disease_control",
    "specific_attack",
    "symptom_relief",
    "supportive_care",
    "organ_protection",
    "complication_prevention",
    "unspecified",
]


class Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Passage(Record):
    fragment_id: Text
    quote: Text


class Span(Record):
    evidence: int = Field(ge=0, strict=True)
    text: Text


class Statement(Record):
    id: Text
    action: Literal["recommend", "no_effect", "optional", "restrict", "mention", "investigate"]
    target: Literal["drug", "investigation", "other", "combination"]
    intent: Intent
    passages: tuple[Passage, ...] = Field(min_length=1)
    drug: Span
    predicate: Span
    goal: Span | None = None
    # Any group is sufficient. Every condition in that group must hold.
    conditions: tuple[tuple[Condition, ...], ...] = ()

    @model_validator(mode="after")
    def check_references(self):
        for span in (self.drug, self.predicate, self.goal):
            if span and (
                span.evidence >= len(self.passages) or span.text not in self.passages[span.evidence].quote
            ):
                raise ValueError("Разметка не совпадает с дословной цитатой.")
        if any(not group for group in self.conditions):
            raise ValueError("Пустая альтернатива обходит обязательные условия.")
        if any(c.evidence >= len(self.passages) for group in self.conditions for c in group):
            raise ValueError("Нет ссылки на условие в КР.")
        if self.action == "restrict" and self.intent != "unspecified" and self.goal is None:
            raise ValueError("Для ограничения на отдельную цель нужна цитата с этой целью.")
        if self.target == "drug" and self.action in {"recommend", "optional", "no_effect"}:
            if not self.goal or self.intent == "unspecified":
                raise ValueError("Для роли нужны явная цель и её текстовое основание.")
        return self


class ReviewSet(Record):
    source_id: Text
    version: Text
    diagnosis: Text
    icd10: str = Field(pattern=r"^[A-Z][0-9]{2}(?:\.[0-9]{1,4})?$")
    inn: Text
    complete: bool = Field(strict=True)
    statements: tuple[Statement, ...]

    @model_validator(mode="after")
    def check_subject(self):
        if len({s.id for s in self.statements}) != len(self.statements):
            raise ValueError("Повторный идентификатор утверждения.")
        for s in self.statements:
            if not mentions(s.drug.text, self.inn):
                raise ValueError("Не подтверждена связь с МНН.")
            if s.target == "drug" and not mentions(s.passages[s.drug.evidence].quote, self.inn):
                raise ValueError("Отдельное МНН не подтверждено цитатой.")
        return self

    @property
    def key(self):
        return normalize(self.diagnosis), self.icd10, inn_key(self.inn)


class Catalog(Record):
    schema_version: Literal["reviewed-statements.1"] = "reviewed-statements.1"
    snapshot_version: Text
    snapshot_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    sets: tuple[ReviewSet, ...]

    @model_validator(mode="after")
    def unique_sets(self):
        if len({(s.key, s.version) for s in self.sets}) != len(self.sets):
            raise ValueError("Объедините все утверждения одной области и редакции до проверки.")
        return self

    def verify(self, snapshot: EvidenceSnapshot):
        """Fail the entire import if even one restriction cannot be traced to the snapshot."""
        if (
            snapshot.snapshot_version != self.snapshot_version
            or sha256(snapshot.model_dump_json().encode()).hexdigest() != self.snapshot_sha256
        ):
            raise ValueError("Версия или SHA-256 снимка не совпадает с каталогом.")
        docs = {(d.source_id, d.version, d.fragment_id): d for d in snapshot.documents}
        for item in self.sets:
            for statement in item.statements:
                for p in statement.passages:
                    doc = docs.get((item.source_id, item.version, p.fragment_id))
                    if (
                        not doc
                        or (p.quote != doc.text and p.quote not in _quote_options(doc.text))
                        or normalize(doc.diagnosis) != normalize(item.diagnosis)
                        or normalize(doc.inn) != normalize(item.inn)
                        or doc.required_context.get("icd10") != item.icd10
                        or doc.required_context.get("recommendation_edition", item.version) != item.version
                    ):
                        raise ValueError(
                            f"Цитата {p.fragment_id} не подтверждена для этой области и редакции."
                        )
        return docs
