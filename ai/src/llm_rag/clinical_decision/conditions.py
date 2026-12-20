"""Local evaluation of reviewed conditions against structured facts."""

import operator
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

ConditionField = Literal[
    "age",
    "age_group",
    "pregnant",
    "severity",
    "purpose",
    "stage",
    "course",
    "complications",
    "sex",
    "allergy",
    "test",
    "prior_therapy",
]
Status = Literal["MET", "NOT_MET", "UNKNOWN", "CONFLICT"]
_OPERATORS = {
    "eq": operator.eq,
    "ne": operator.ne,
    "ge": operator.ge,
    "gt": operator.gt,
    "le": operator.le,
    "lt": operator.lt,
}
_BOOLEANS = {"true": True, "false": False}
_AGE_GROUPS = {"дети": "child", "взрослые": "adult", "child": "child", "adult": "adult"}
# Different wording is not evidence that a contraindication is absent.
# Only compare unequal string labels inside a closed, structured vocabulary.
_LABELS = {
    "stage": {"i", "ii", "iii", "iv"},
    "sex": {"male", "female"},
    "severity": {"лёгкая", "средняя", "тяжёлая"},
    "course": {"acute", "chronic"},
    "test": {"negative", "positive"},
    "allergy": {"true", "false"},
    "purpose": {
        "disease_treatment",
        "disease_control",
        "specific_attack",
        "symptom_relief",
        "supportive_care",
        "organ_protection",
        "complication_prevention",
    },
}
_CHECK_FIELDS = {"age", "age_group", "severity", "purpose"}
_AGE_FORMAT = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?[0-9]+)?")


def _value(field: str, raw: str | None) -> Decimal | bool | str | None:
    if raw is None or not (value := raw.strip().casefold()):
        return None
    if field == "age":
        if not _AGE_FORMAT.fullmatch(value):
            return None
        try:
            age = Decimal(value)
        except InvalidOperation:
            return None
        return age if 0 <= age <= 130 else None
    if field == "age_group":
        return _AGE_GROUPS.get(value)
    if field in {"pregnant", "complications"}:
        return _BOOLEANS.get(value)
    return value


class Condition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: ConditionField
    op: Literal["eq", "ne", "ge", "gt", "le", "lt"] = "eq"
    value: str = Field(min_length=1)
    evidence: int = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def validate_operand(self) -> Self:
        if self.field != "age" and self.op not in {"eq", "ne"}:
            raise ValueError("Ordering comparisons require age in years.")
        if _value(self.field, self.value) is None:
            raise ValueError(f"Invalid condition value for {self.field}.")
        return self


@dataclass(frozen=True)
class Assessment:
    status: Status
    checks: tuple[dict, ...] = ()
    missing: tuple[str, ...] = ()


def _status(condition: Condition, facts: Mapping[str, str], age_conflict: bool) -> Status:
    if age_conflict and condition.field in {"age", "age_group"}:
        return "CONFLICT"
    actual = _value(condition.field, facts.get(condition.field))
    if actual is None:
        return "UNKNOWN"
    expected = _value(condition.field, condition.value)
    if isinstance(actual, str) and actual != expected:
        labels = _LABELS.get(condition.field, set())
        if not {actual, expected} <= labels:
            return "UNKNOWN"
    return "MET" if _OPERATORS[condition.op](actual, expected) else "NOT_MET"


def assess(groups: tuple[tuple[Condition, ...], ...], facts: Mapping[str, str]) -> Assessment:
    """Assess any of the conjunctions and identify one shortest clarification path."""
    age = _value("age", facts.get("age"))
    age_group = _value("age_group", facts.get("age_group"))
    age_conflict = (
        isinstance(age, Decimal)
        and age_group is not None
        and (age_group != ("adult" if age >= 18 else "child"))
    )
    checks = []
    met = not groups
    unknown_paths: list[tuple[str, ...]] = []
    conflict_paths: list[tuple[str, ...]] = []
    for group in groups:
        statuses = []
        missing = set()
        for condition in group:
            field = condition.field
            status = _status(condition, facts, age_conflict)
            statuses.append(status)
            if status == "UNKNOWN":
                missing.add(field)
            elif status == "CONFLICT":
                missing.update(("age", "age_group"))
            checks.append(
                dict(
                    text=f"{field} {condition.op} {condition.value}",
                    field=field if field in _CHECK_FIELDS else "other",
                    status=status,
                    value=facts.get(field),
                    source_cell=facts.get(f"source.{field}"),
                )
            )
        if "NOT_MET" in statuses:
            continue
        if "CONFLICT" in statuses:
            conflict_paths.append(tuple(sorted(missing)))
        elif missing:
            unknown_paths.append(tuple(sorted(missing)))
        else:
            met = True
    if met:
        return Assessment("MET", tuple(checks))
    if unknown_paths:
        return Assessment("UNKNOWN", tuple(checks), min(unknown_paths, key=lambda p: (len(p), p)))
    if conflict_paths:
        return Assessment("CONFLICT", tuple(checks), min(conflict_paths, key=lambda p: (len(p), p)))
    return Assessment("NOT_MET", tuple(checks))
