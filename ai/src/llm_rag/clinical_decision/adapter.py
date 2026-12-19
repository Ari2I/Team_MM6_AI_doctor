"""Bind reviewed statements to the independent snapshot and the shared integration path."""

from collections import defaultdict
from dataclasses import replace
from hashlib import sha256
import json

from ..corpus import normalize
from ..evidence_snapshot import EvidenceSnapshot
from ..ml2.classifier import Citation, ClassificationStatus as Status
from ..ml2.registry import inn_key
from .engine import INTENTS, LETTERS, VERSION, decide
from .models import Catalog


_FIELDS = {
    "age": "Возраст в годах",
    "age_group": "Возрастная группа",
    "severity": "Тяжесть",
    "pregnant": "Беременность",
    "course": "Течение",
    "purpose": "Цель назначения",
    "stage": "Стадия",
    "sex": "Пол",
    "complications": "Осложнения",
    "allergy": "Аллергия",
    "test": "Результат исследования",
    "prior_therapy": "Предшествующая терапия",
}
_SIGNS = {"eq": "=", "ne": "≠", "ge": "≥", "gt": ">", "le": "≤", "lt": "<"}


def _checks(finding, citations):
    """Show one satisfied alternative instead of asking for already irrelevant facts."""
    s = finding.statement
    checks = iter(finding.applicability.checks)
    for branch in s.conditions:
        values = [(term, next(checks)) for term in branch]
        if finding.applicability.status == "MET" and any(c["status"] != "MET" for _, c in values):
            continue
        if finding.applicability.status == "UNKNOWN" and any(c["status"] == "NOT_MET" for _, c in values):
            continue
        for term, check in values:
            ref = citations[s.passages[term.evidence]]
            text = f"{_FIELDS[term.field]} {_SIGNS[term.op]} {term.value} · {ref.location} · {ref.quote}"
            yield dict(check, text=text)
        if finding.applicability.status == "MET":
            # Other branches are not required. Keep any independent purpose check.
            count = sum(map(len, s.conditions))
            yield from finding.applicability.checks[count:]
            return
    yield from checks


def _reason(decision):
    """State the specific next check in the shared JSON and HTML explanation."""
    if decision.missing:
        fields = ", ".join(_FIELDS[key].lower() for key in decision.missing)
        return f"{decision.reason} Требуются сведения по полям «{fields}»."
    if decision.status == Status.NEEDS_REVIEW:
        for finding in decision.findings:
            for check in finding.applicability.checks:
                if check["status"] == "NOT_MET" and check["field"] == "purpose":
                    source = check["source_cell"]
                    location = f" в ячейке {source}" if source else ""
                    return f"{decision.reason} Сверьте цель назначения{location} с целью в цитате."
    return decision.reason


class ReviewedIndex:
    def __init__(self, catalog: Catalog, snapshot: EvidenceSnapshot):
        self.catalog = Catalog.model_validate(catalog.model_dump())
        self.docs = self.catalog.verify(snapshot)
        self.index = defaultdict(list)
        for group in self.catalog.sets:
            self.index[group.key].append(group)

    def fingerprint(self):
        payload = [VERSION, INTENTS, LETTERS, self.catalog.model_dump(mode="json")]
        return VERSION, sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def classify(self, evaluation, context, declared_inn=None):
        base = evaluation.classification
        if evaluation.rule_applied or base.status != Status.NO_EVIDENCE or not base.inn:
            return evaluation

        def finish(status, reason, **kwargs):
            result = replace(base, status=status, review_reason=reason, policy_version=VERSION, **kwargs)
            return replace(evaluation, classification=result)

        if declared_inn and inn_key(declared_inn) != inn_key(base.inn):
            return finish(Status.CONFLICT, "МНН заявки расходится с результатом разрешения по ГРЛС.")
        if "+" in base.inn or "/" in base.inn:
            return finish(Status.NEEDS_REVIEW, "Нужна сверка полного состава.")
        if not context.get("icd10"):
            return finish(Status.NEEDS_CONTEXT, "Укажите код МКБ-10.", missing_context=("icd10",))
        key = normalize(base.diagnosis), context["icd10"], inn_key(base.inn)
        edition = context.get("recommendation_edition")
        groups = [g for g in self.index.get(key, ()) if not edition or g.version == edition]
        if not groups:
            return finish(
                Status.NO_EVIDENCE, "Нет проверенного комплекта для этого МНН, диагноза, кода и редакции."
            )
        if len(groups) != 1:
            return finish(
                Status.NEEDS_CONTEXT, "Уточните редакцию КР.", missing_context=("recommendation_edition",)
            )
        group = groups[0]
        citations = {}
        missing = set()
        # Verify the scope of every passage, including restrictions, before
        # reducing the set to the evidence that supports the final decision.
        for statement in group.statements:
            for part in statement.passages:
                doc = self.docs[group.source_id, group.version, part.fragment_id]
                for field, value in doc.required_context.items():
                    actual = context.get(field)
                    if actual is None:
                        missing.add(field)
                    elif actual != value:
                        return finish(
                            Status.NEEDS_REVIEW, "Контекст заявки не соответствует области источника."
                        )
                citations[part] = Citation(
                    doc.fragment_id,
                    doc.source_id,
                    doc.title,
                    doc.version,
                    doc.url,
                    doc.location,
                    part.quote,
                    doc.copy_url,
                )
        if missing:
            return finish(
                Status.NEEDS_CONTEXT,
                "Уточните область применения источника.",
                missing_context=tuple(sorted(missing)),
            )

        decision = decide(group, context)
        reason = _reason(decision)
        grounds = []
        used = {}
        for finding in decision.findings:
            s = finding.statement
            for part in s.passages:
                used[part] = citations[part]
            anchor = s.passages[s.predicate.evidence]
            grounds.append(
                dict(
                    ref=s.id,
                    fragment_id=anchor.fragment_id,
                    quote=anchor.quote,
                    role=finding.role,
                    action=s.action,
                    purpose=s.goal.text if s.goal else "",
                    model_category=None,
                    explanation=reason,
                    grounded=True,
                    target_ref=None,
                    conditions=list(_checks(finding, citations)),
                    applicability=finding.applicability.status,
                )
            )
        return finish(
            decision.status,
            reason,
            assessment=decision.role,
            proposed_category=decision.category,
            missing_context=decision.missing,
            citations=tuple(used.values()),
            grounds=tuple(grounds),
        )
