"""Read optional, local-only facts without changing integration-request.1."""

from __future__ import annotations

import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType
from collections.abc import Mapping

from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, TypeAdapter

from ..integration_contracts import IntegrationRequest
from ..integration_excel import WorkbookFormatError, _validated_workbook
from .engine import INTENTS

_BINARY = {"да": "true", "нет": "false", "true": "true", "false": "false"}
_STAGE = {x.lower(): x for x in ("I", "II", "III", "IV")}
_STAGE.update({str(i): x for i, x in enumerate(("I", "II", "III", "IV"), 1)})
_COURSE = {"острое": "acute", "хроническое": "chronic", "acute": "acute", "chronic": "chronic"}
_PURPOSE = {
    **{name: name for name in INTENTS},
    "лечение заболевания": "disease_treatment",
    "контроль заболевания": "disease_control",
    "купирование специфического приступа": "specific_attack",
    "купирование симптомов": "symptom_relief",
    "поддерживающая терапия": "supportive_care",
    "защита органов": "organ_protection",
    "профилактика осложнений": "complication_prevention",
}
_FIELDS = {
    "Диагнозы": {
        "Стадия": ("stage", _STAGE),
        "Течение": ("course", _COURSE),
        "Осложнения": ("complications", _BINARY),
        "Беременность": ("pregnant", _BINARY),
    },
    "Связи": {"Цель назначения": ("purpose", _PURPOSE)},
}


def _digest(request: IntegrationRequest):
    return sha256(request.model_dump_json().encode()).hexdigest()


@dataclass(frozen=True, repr=False)
class LocalFacts:
    """Facts travel with a single request, never inside a network payload."""

    request_sha256: str
    diagnoses: Mapping[str, Mapping[str, str]]
    links: Mapping[tuple[str, str], Mapping[str, str]]

    def __post_init__(self):
        # Also validate direct Python construction. Never merge arbitrary context keys.
        for attr, sheet in (("diagnoses", "Диагнозы"), ("links", "Связи")):
            frozen = {}
            for key, row in getattr(self, attr).items():
                row = dict(row)
                allowed = set()
                for field, labels in _FIELDS[sheet].values():
                    if field in row:
                        source = "source." + field
                        if row[field] not in labels.values() or not re.fullmatch(
                            rf"{sheet}![A-Z]{{1,2}}[1-9][0-9]{{0,4}}", row.get(source, "")
                        ):
                            raise ValueError("Проверьте значение и ячейку дополнительного факта.")
                        allowed.update((field, source))
                if row.keys() != allowed:
                    raise ValueError("Недопустимое поле дополнительного контекста.")
                frozen[key] = MappingProxyType(row)
            object.__setattr__(self, attr, MappingProxyType(frozen))

    def check_request(self, request: IntegrationRequest):
        if self.request_sha256 != _digest(request):
            raise ValueError("Дополнительные факты относятся к другой версии заявки.")

        diagnoses = {d.diagnosis_id: d.conditions for d in request.diagnoses}
        links = {(p.item_id, p.diagnosis_id) for p in request.links}
        if not self.links.keys() <= links or not self.diagnoses.keys() <= diagnoses.keys():
            raise ValueError("Дополнительные факты относятся к неизвестной строке.")
        for d, row in self.diagnoses.items():
            if "pregnant" in row and diagnoses[d].pregnant is not None:
                raise ValueError("Беременность указана в двух источниках.")
        for (_, d), row in self.links.items():
            if "purpose" in row and diagnoses[d].purpose is not None:
                raise WorkbookFormatError("Укажите цель либо в диагнозе, либо на связях с покупками.")

    def for_pair(self, item_id: str, diagnosis_id: str) -> dict[str, str]:
        return {
            **self.diagnoses.get(diagnosis_id, {}),
            **self.links.get((item_id, diagnosis_id), {}),
        }

    def as_dict(self):
        return {
            "request_sha256": self.request_sha256,
            "diagnoses": [{"diagnosis_id": k, "facts": dict(row)} for k, row in self.diagnoses.items()],
            "links": [
                {"item_id": i, "diagnosis_id": d, "facts": dict(row)} for (i, d), row in self.links.items()
            ],
        }


class _DiagnosisFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    diagnosis_id: str
    facts: dict[str, str]


class _PairFacts(_DiagnosisFacts):
    item_id: str


class _StoredFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_sha256: str
    diagnoses: list[_DiagnosisFacts]
    links: list[_PairFacts]

    def restore(self, request: IntegrationRequest):
        diagnoses = {d.diagnosis_id: d.facts for d in self.diagnoses}
        links = {(p.item_id, p.diagnosis_id): p.facts for p in self.links}
        if len(diagnoses) != len(self.diagnoses) or len(links) != len(self.links):
            raise ValueError("Повторная строка дополнительных фактов.")
        facts = LocalFacts(self.request_sha256, diagnoses, links)
        facts.check_request(request)
        return facts


class _LocalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: IntegrationRequest
    local_facts: _StoredFacts


class _Collector:
    headers = _FIELDS

    def __init__(self):
        self.rows = []

    def collect(self, sheet, row, headers, fields):
        values = {}
        for j, (name, value) in enumerate(zip(headers, fields, strict=True), 1):
            if name not in self.headers[sheet] or value is None:
                continue
            field, labels = self.headers[sheet][name]
            cell = f"{sheet}!{get_column_letter(j)}{row}"
            key = str(value).strip().casefold()
            if key not in labels:
                raise WorkbookFormatError(f"{cell} · Проверьте значение поля «{name}».")
            values[field] = labels[key]
            values["source." + field] = cell
        # Resolve IDs from the validated request in the same row order.
        self.rows.append((sheet, values))

    def finish(self, request):
        diagnoses = iter(request.diagnoses)
        links = iter(request.links)
        by_diagnosis, by_link = {}, {}
        for sheet, values in self.rows:
            if sheet == "Диагнозы":
                d = next(diagnoses)
                if values:
                    by_diagnosis[d.diagnosis_id] = values
            else:
                link = next(links)
                if values:
                    by_link[link.item_id, link.diagnosis_id] = values
        facts = LocalFacts(_digest(request), by_diagnosis, by_link)
        facts.check_request(request)
        return facts


def read_reviewed_card(path: Path) -> tuple[IntegrationRequest, LocalFacts]:
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise WorkbookFormatError("Загрузите файл с расширением .xlsx.")
    if path.stat().st_size > 10_000_000:
        raise ValueError("Размер XLSX превышает 10 МБ.")
    collector = _Collector()
    request = _validated_workbook(path.read_bytes(), extension=collector).request
    return request, collector.finish(request)


def read_reviewed_input(path: Path) -> tuple[IntegrationRequest, LocalFacts]:
    """Accept an Excel card, integration-request.1 JSON or the local CLI round trip."""
    path = Path(path)
    if path.suffix.casefold() != ".json":
        return read_reviewed_card(path)
    content = path.read_bytes()
    data = TypeAdapter(IntegrationRequest | _LocalInput).validate_json(content)
    if isinstance(data, IntegrationRequest):
        return data, LocalFacts(_digest(data), {}, {})
    return data.request, data.local_facts.restore(data.request)
