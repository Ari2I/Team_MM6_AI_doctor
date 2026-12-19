"""Pure adjudication over reviewed propositions. No model, source parsing, or application IDs."""

from collections.abc import Mapping
from dataclasses import dataclass

from ..corpus import normalize
from ..ml2.classifier import Assessment as Role, ClassificationStatus as Status
from .conditions import Assessment, assess
from .models import ReviewSet, Statement

VERSION = "clinical-decision.1"
# The object and therapeutic intent are separately reviewed, not chosen from an
# offered letter. Optionality and lack of evidence are distinct source actions.
INTENTS = {
    "disease_treatment": Role.CORE_TREATMENT,
    "disease_control": Role.CORE_TREATMENT,
    "specific_attack": Role.CORE_TREATMENT,
    "symptom_relief": Role.SUPPORTIVE_TREATMENT,
    "supportive_care": Role.SUPPORTIVE_TREATMENT,
    "organ_protection": Role.SUPPORTIVE_TREATMENT,
    "complication_prevention": Role.SUPPORTIVE_TREATMENT,
}
LETTERS = {
    Role.CORE_TREATMENT: "А",
    Role.SUPPORTIVE_TREATMENT: "Б",
    Role.OPTIONAL_PRODUCT: "В",
}
REASONS = {
    Role.CORE_TREATMENT: "Подтверждена роль в лечении или контроле заболевания.",
    Role.SUPPORTIVE_TREATMENT: "Подтверждена вспомогательная цель применения.",
    Role.OPTIONAL_PRODUCT: "Источник прямо указывает на опциональность или недоказанную эффективность для этой цели.",
}


def role_of(statement: Statement) -> Role:
    if statement.target == "drug":
        if statement.action == "recommend":
            return INTENTS[statement.intent]
        if statement.action in {"no_effect", "optional"}:
            return Role.OPTIONAL_PRODUCT
        if statement.action == "restrict":
            return Role.EXPLICITLY_NOT_RECOMMENDED
    return Role.MENTIONED_ONLY


@dataclass(frozen=True)
class Finding:
    statement: Statement
    role: Role
    applicability: Assessment


@dataclass(frozen=True)
class Decision:
    status: Status
    reason: str
    findings: tuple[Finding, ...]
    role: Role | None = None
    missing: tuple[str, ...] = ()

    @property
    def category(self):
        return LETTERS.get(self.role)


def _check(statement: Statement, facts: Mapping[str, str]) -> Finding:
    role = role_of(statement)
    state = assess(statement.conditions, facts)
    # A purchase purpose is a fact, not a model-proposed substring. A different
    # free-text formulation cannot prove that a restriction does not apply.
    purpose = facts.get("purpose")
    purpose_scoped = statement.conditions and all(
        any(c.field == "purpose" for c in group) for group in statement.conditions
    )
    if role in LETTERS and purpose:
        label = normalize(purpose)
        if label in INTENTS:
            status = "MET" if label == statement.intent else "NOT_MET"
        elif not purpose_scoped and normalize(statement.goal.text) != label:
            status = "UNKNOWN"
        else:
            return Finding(statement, role, state)
        check = dict(
            text=statement.goal.text,
            field="purpose",
            value=purpose,
            source_cell=facts.get("source.purpose"),
            status=status,
        )
        if status == "NOT_MET" or state.status == "MET":
            state = Assessment(status, (*state.checks, check), ("purpose",) if status == "UNKNOWN" else ())
    return Finding(statement, role, state)


def decide(item: ReviewSet, facts: Mapping[str, str]) -> Decision:
    """Decide one already matched subject. Only final, applicable roles produce a letter."""
    if not item.complete:
        return Decision(Status.NEEDS_REVIEW, "Разбор оснований и ограничений для этой пары не завершён.", ())
    return decide_statements(item.statements, facts)


def decide_statements(statements: tuple[Statement, ...], facts: Mapping[str, str]) -> Decision:
    """Common policy after the caller has checked source scope and competing claims."""
    findings = tuple(_check(s, facts) for s in sorted(statements, key=lambda s: s.id))
    candidates = [f for f in findings if f.role in LETTERS]
    active = [f for f in candidates if f.applicability.status != "NOT_MET"]
    restrictions = [
        f
        for f in findings
        if f.role == Role.EXPLICITLY_NOT_RECOMMENDED and f.applicability.status != "NOT_MET"
    ]
    accepted = []
    uncertain = []
    blocked = []
    for candidate in active:
        relevant = [
            r for r in restrictions if r.statement.intent in {"unspecified", candidate.statement.intent}
        ]
        bans = [r for r in relevant if r.applicability.status == "MET"]
        if bans:
            blocked.extend([candidate, *bans])
        elif relevant or candidate.applicability.status != "MET":
            uncertain.append((candidate, relevant))
        else:
            accepted.append(candidate)

    roles = {f.role for f in accepted}
    if len(roles) > 1:
        return Decision(
            Status.CONFLICT,
            "Применимые основания указывают на разные роли. Сверьте цель покупки.",
            tuple(accepted),
        )
    unresolved = []
    for candidate, limits in uncertain:
        # A second conditional route to the very same role need not undo an
        # independent proof. A possible exception on the winning route does.
        if candidate.role not in roles or limits or candidate.applicability.status == "CONFLICT":
            unresolved.extend([candidate, *limits])
    if unresolved:
        missing = tuple(sorted({key for f in unresolved for key in f.applicability.missing}))
        relevant = tuple(f for f in findings if f in accepted or f in unresolved)
        if any(f.applicability.status == "CONFLICT" for f in unresolved):
            return Decision(
                Status.CONFLICT, "Условия заявки противоречат друг другу.", relevant, missing=missing
            )
        return Decision(
            Status.NEEDS_CONTEXT, "Уточните применимость основания или исключения.", relevant, missing=missing
        )
    if accepted:
        role = accepted[0].role
        return Decision(Status.PROPOSED, REASONS[role], tuple(accepted), role)
    if blocked or restrictions:
        affected = tuple(f for f in findings if f in blocked or f in restrictions)
        return Decision(
            Status.NEEDS_REVIEW, "В КР есть ограничение. Само ограничение не определяет категорию.", affected
        )
    if candidates:
        return Decision(Status.NEEDS_REVIEW, "Условия назначения не выполнены.", tuple(candidates))
    if findings:
        return Decision(
            Status.NEEDS_REVIEW, "Нет подтверждённого назначения или оценки роли этого МНН.", findings
        )
    return Decision(Status.NO_EVIDENCE, "Нет проверенных оснований для этой пары.", ())
