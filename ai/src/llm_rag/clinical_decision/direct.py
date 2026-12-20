"""Convert a bounded class of Pro selections to auditable treatment statements.

Only a complete prescription clause is accepted. Patient modifiers never go into
a model prompt. An unclassified competing claim blocks a proposal.
"""

import re
from dataclasses import replace

from ..clinical_rag.diagnosis import _key
from ..clinical_rag.groups import mentions
from ..clinical_rag.structured_title import _label
from ..ml2.classifier import ClassificationStatus as Status
from ..ml2.registry import name_key
from .conditions import Condition
from .engine import decide_statements
from .models import Passage, Span, Statement

# A recommendation to perform a test before starting a drug has a different
# grammatical object. Do not locate the INN with a substring search in a clause.
_ITEM = r"[а-яёa-z][а-яёa-z-]*\**"
_DIRECT = re.compile(
    r"(?P<group>пациентам|пациенткам|женщинам|мужчинам)\s+с\s+"
    r"(?P<indication>[а-яё-]+(?:\s+[а-яё-]+){0,6})\s+"
    r"(?P<action>рекомендуется\s+(?:назначение|применение|использование))\s+"
    rf"(?P<options>{_ITEM}(?:(?:,\s+|\s+(?:или|либо)\s+){_ITEM})*)"
    r"(?:\s+в\s+доз(?:е|ах),?\s+(?:соответствующ\w*\s+|согласно\s+)"
    r"инструкции(?:\s+к\s+препарату)?)?"
    r"(?:\s*\[[\d\s,–—-]+\])?\s*\.?",
    re.I,
)
_MODIFIERS = {
    "острым": ("course", "acute"),
    "острой": ("course", "acute"),
    "хроническим": ("course", "chronic"),
    "хронической": ("course", "chronic"),
    "осложненным": ("complications", "true"),
    "осложненной": ("complications", "true"),
    "неосложненным": ("complications", "false"),
    "неосложненной": ("complications", "false"),
}
_SUBJECT = {"пациенткам": "female", "женщинам": "female", "мужчинам": "male"}
_LABELS = {"course": "Течение заболевания", "complications": "Осложнения", "sex": "Пол"}
_VALUES = {
    "acute": "острое",
    "chronic": "хроническое",
    "true": "есть",
    "false": "нет",
    "female": "женский",
    "male": "мужской",
}


def _instrumental(noun):
    # Only regular, unambiguous forms. Unknown inflections require review.
    if noun.endswith("а"):
        return noun[:-1] + "ой"
    if noun.endswith("ия"):
        return noun[:-1] + "ей"
    if noun.endswith("ие"):
        return noun[:-1] + "ем"
    if re.fullmatch(r"[а-я-]+[бвгджзклмнпрстфхцчшщ]", noun):
        return noun + "ом"
    return None


def _requirements(match, title):
    label = _label(_key(title))
    if label is None:
        return None
    words = name_key(match["indication"]).split()
    required = {}
    if sex := _SUBJECT.get(name_key(match["group"])):
        required["sex"] = sex
    while words and words[0] in _MODIFIERS:
        key, value = _MODIFIERS[words.pop(0)]
        if key in required:
            return None
        required[key] = value
    if len(words) != 1 or _instrumental(label[0]) != words[0]:
        return None
    # Conditions in the official title constrain every recommendation in it.
    if any(key in required and required[key] != value for key, value in label[1].items()):
        return None
    return required


def extract(claim, title, inn, section):
    """Treat Pro as an address selector. Derive action, patient group and target locally."""
    if not (
        claim.grounded
        and claim.grounding_reason == "DIRECT"
        and claim.action == "recommend"
        and claim.category
        and not claim.target_ref
        and len(claim.citations) == 1
    ):
        return None
    if not re.fullmatch(
        r"(?:\d+\.?\s+)?(?:лечение|медикаментозное лечение|лекарственная терапия)", _key(section)
    ):
        return None
    citation = claim.citations[0]
    match = _DIRECT.fullmatch(citation.quote.strip())
    if not match:
        return None
    required = _requirements(match, title)
    if required is None:
        return None
    options = re.split(r",\s+|\s+(?:или|либо)\s+", match["options"], flags=re.I)
    if len(options) > 1 and not re.search(r"\s+(?:или|либо)\s+", match["options"], re.I):
        return None
    targets = [drug.rstrip("*") for drug in options if mentions(drug, inn)]
    if len(targets) != 1:
        return None

    def span(text):
        return Span(text=text, evidence=0)

    terms = tuple(Condition(field=k, value=v, evidence=0) for k, v in required.items())
    return Statement(
        id=claim.ref,
        action="recommend",
        target="drug",
        intent="disease_treatment",
        drug=span(targets[0]),
        predicate=span(match["action"]),
        goal=span(match["indication"]),
        passages=(Passage(fragment_id=citation.fragment_id, quote=citation.quote),),
        conditions=(terms,) if terms else (),
    )


_HARD_STOP = re.compile(
    r"\b(?:не\s+(?:рекоменду|назнач|следует|примен|показан|использу)|противопоказ|избег|"
    r"запре|отмен|огранич|недопуст|исключ|нецелесообраз|не\s+доказан|не\s+установлен|"
    r"не\s+допуска|не\s+входит|нельзя|воздерж|не\s+показан|не\s+следует|не\s+эффективен)"
)
_TEST = re.compile(r"\b(?:исследовани[ея]|анализ|тестирование|обследование)\b")
_PREVENT = re.compile(r"\b[а-я-]*профилактик[иауюе]\b")


def _separate_scope(claim, section, inn):
    """Explain a different action. Lack of a target link alone never dismisses a restriction."""
    text = name_key(claim.citations[0].quote)
    if (
        claim.action == "restrict"
        and not claim.target_ref
        and not mentions(text, inn)
        and claim.grounding_reason == "NO_INN_LINK"
        and _TEST.search(text)
        and re.search(r"исследовани|диагностик", name_key(section))
        and not re.search(r"лечени|терапи|препарат|назначен|применени[ея] лекарств", text)
    ):
        return "Объект ограничения — диагностическое исследование."
    if _HARD_STOP.search(text) or not mentions(text, inn):
        return None
    if (
        _PREVENT.search(name_key(section))
        and _PREVENT.search(text)
        and "рекомендуется" in text
        and not claim.target_ref
        and not re.search(r"\bлечени|\bтерапи|\bдля контроля", text)
        and (
            claim.action == "recommend"
            or (
                claim.action == "restrict"
                and re.search(r"при неэффективности (?:других|прочих|предыдущих|иных)\b", text)
            )
        )
    ):
        return "Указана отдельная цель профилактики. Её условия не подтверждают лечение."
    # A conditional recommendation *of another medicine* is not a blanket
    # prohibition of every prior-line option listed inside parentheses.
    if claim.action == "restrict" and not claim.grounded and claim.grounding_reason == "UNVERIFIED_ROLE":
        alternative = re.search(
            r"\b(?:в качестве альтернативы|как альтернативу) рекоменду(?:ется|ют) (?:назначение|применение|назначить|применять) [а-я-]+\b",
            text,
        )
        if alternative:
            before, after = text[: alternative.start()], text[alternative.start() :]
            group = re.search(r"препаратам? (?:первой|второй|предыдущей) линии\s*\(([^()]+)\)", before)
            if (
                group
                and mentions(group[1], inn)
                and not mentions(after, inn)
                and not mentions(before[: group.start()] + before[group.end() :], inn)
                and re.search(r"\b(?:в случае|при|если)\b", before)
            ):
                return "В КР предложено другое средство как альтернатива. Условия его выбора требуют отдельной сверки."
    return None


def _unresolved_safety(retrieval):
    """The model can omit a prohibition or mislabel it as a mention."""
    blocks = {b.ordinal: b for h in retrieval.hits for b in (h.block, *h.related)}
    for block in blocks.values():
        for quote in re.split(r"(?<=[.!?])\s+", block.text):
            if not mentions(quote, retrieval.inn):
                continue
            text = name_key(quote)
            if _HARD_STOP.search(text):
                return True
            remaining = re.sub(r"\bпри неэффективности (?:других|прочих|предыдущих|иных)\b", "", text)
            if re.search(r"\bнеэффектив", remaining):
                return True
    return False


def _withheld(baseline, reason):
    return replace(
        baseline, proposed_category=None, assessment=None, status=Status.NEEDS_REVIEW, review_reason=reason
    )


def adjudicate(request, retrieval, claims, baseline):
    """Decide only for unambiguous prescriptions, preserving the trace of other claims."""
    local = dict(retrieval.diagnosis_facts or ())
    sections = {b.locator: b.section for h in retrieval.hits for b in (h.block, *h.related)}
    selected = {}
    separated = {}
    uncertain = False
    for claim in claims:
        anchor = claim.citations[0]
        section = sections.get(anchor.location, "")
        statement = extract(claim, request.diagnosis, request.inn, section)
        if statement is not None:
            # External conditions, header restrictions and contradictory facts
            # cannot be discharged by parsing the single sentence.
            if any(c["status"] != "MET" for c in claim.conditions):
                uncertain = True
            selected[claim.ref] = statement
        elif claim.action != "mention":
            note = _separate_scope(claim, section, request.inn)
            if note:
                separated[(claim.ref, claim.action)] = note
            else:
                uncertain = True
    if not selected:
        if not retrieval.require_direct_proof or baseline.status in {Status.NO_EVIDENCE, Status.CONFLICT}:
            return baseline
        return _withheld(baseline, "Не подтверждено прямое назначение для уточнённого диагноза.")

    if any(field in request.context and request.context[field] != value for field, value in local.items()):
        return _withheld(baseline, "Уточнения диагноза противоречат структурированным данным.")
    facts = {**request.context, **local}
    decision = decide_statements(tuple(selected.values()), facts)
    if decision.category and (uncertain or _unresolved_safety(retrieval)):
        return _withheld(
            baseline, "Проверьте дополнительные условия, ограничения и конкурирующие назначения."
        )
    if decision.category and any(
        c.category and c.ref in selected and c.category != decision.category for c in claims
    ):
        return _withheld(baseline, "Объект назначения и предложенная роль требуют сверки.")

    reason = decision.reason
    if decision.missing:
        reason += " Уточните " + ", ".join(_LABELS.get(k, k).lower() for k in decision.missing) + "."
    if decision.category:
        reason += " Прямое назначение в разделе лечения относится к указанной группе пациентов."
    if separated:
        reason += " " + " ".join(dict.fromkeys(separated.values()))

    findings = {f.statement.id: f for f in decision.findings}
    grounds = []
    for ground in baseline.grounds:
        key = (ground["ref"], ground["action"])
        if key in separated:
            ground = dict(ground, grounded=False, explanation=separated[key], conditions=[])
        elif ground["action"] == "recommend" and ground["ref"] in findings:
            f = findings[ground["ref"]]
            checks = list(f.applicability.checks)
            for i, term in enumerate(next(iter(f.statement.conditions), ())):
                check = checks[i]
                checks[i] = dict(
                    check,
                    text=f"{_LABELS[term.field]} — {_VALUES[term.value]}. Условие из цитаты КР.",
                    value=_VALUES.get(check["value"], check["value"]),
                )
            ground = dict(
                ground,
                conditions=checks,
                applicability=f.applicability.status,
                purpose=f.statement.goal.text,
                explanation=decision.reason,
            )
        grounds.append(ground)
    # Other model claims stay in the local audit. Only the supporting
    # quotations can be displayed as evidence for the proposed category.
    citations = baseline.citations
    if decision.category:
        citations = tuple(
            dict.fromkeys(c.citations[0] for c in claims if c.ref in findings and c.action == "recommend")
        )
    return replace(
        baseline,
        citations=citations,
        proposed_category=decision.category,
        assessment=decision.role,
        status=decision.status,
        review_reason=reason,
        missing_context=decision.missing,
        grounds=tuple(grounds),
    )
