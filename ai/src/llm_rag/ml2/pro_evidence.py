"""Разбор оснований GigaChat Pro и консервативная локальная проверка."""

from dataclasses import dataclass
from hashlib import sha256
import json
import re

from jsonschema import Draft202012Validator

from .classifier import (
    Assessment, ClassificationResult, ClassificationStatus, InvalidModelResponse,
    _RULES, _citation, _group_support, _quote_options, _role_supported, policy_fingerprint, prompt_for,
)
from .pro_conditions import check_conditions, check_purpose, purpose_key
from .pro_recommendations import is_recommendation_structure, supports_recommendation
from .registry import inn_key


_PROMPT = """Разбери публичные выдержки КР для указанных диагноза и МНН.
Верни отдельный тезис для каждой рекомендации, запрета и несовместимой цели.
ref — ID исходного предложения. Не копируй и не пересказывай его как цитату.
purpose — дословная цель из этого предложения или пустая строка.
conditions — ID предложений с обязательными ограничениями именно этого тезиса,
включая его собственный ID, если ограничение находится в нём.
target_ref — ID правила, на которое явно распространяется исключение, иначе null.
Учитывай отдельное основание принадлежности МНН к группе в той же редакции.
Не принимай дозировку, описание исследования, мониторинг или направление к врачу за назначение.
action recommend и role CORE_TREATMENT соответствуют А для лечения и контроля
заболевания или купирования специфического приступа. SUPPORTIVE_TREATMENT соответствует Б
для облегчения симптома. Первая линия симптоматической терапии требует сверки.
action no_effect и role OPTIONAL_PRODUCT соответствуют В только при прямом указании
на отсутствие установленной эффективности именно для данной цели.
Явный запрет обозначь action restrict и EXPLICITLY_NOT_RECOMMENDED без буквы.
Для упоминания без назначения укажи action mention, MENTIONED_ONLY и null.
explanation — краткая интерпретация роли. Условий конкретной заявки в пакете нет.
При отсутствии релевантных тезисов верни пустой claims."""

_REF = {"type": "string", "pattern": "^q-[0-9a-f]{24}$"}
_CLAIM_FIELDS = {
    "ref": _REF,
    "role": {"enum": [str(a) for a in Assessment]},
    "action": {"enum": ["recommend", "restrict", "no_effect", "mention"]},
    "category": {"enum": ["А", "Б", "В", None]},
    "purpose": {"type": "string", "maxLength": 200},
    "conditions": {"type": "array", "maxItems": 12, "uniqueItems": True, "items": _REF},
    "target_ref": {"anyOf": [_REF, {"type": "null"}]},
    "explanation": {"type": "string", "maxLength": 500},
}
SCHEMA = {
    "type": "object", "required": ["claims"], "additionalProperties": False,
    "properties": {"claims": {"type": "array", "maxItems": 20, "items": {
        "type": "object", "required": list(_CLAIM_FIELDS),
        "additionalProperties": False, "properties": _CLAIM_FIELDS,
    }}},
}
_VALIDATOR = Draft202012Validator(SCHEMA)
POLICY_VERSION = "ml2-pro-pilot.3"
_NO_EFFECT = r"эффективност\w*.{0,30}не (?:доказан|подтвержден|установлен)|нет доказательств эффективности"
_NOT_ACTION = r"изучал[а-я]*|наблюдал[а-я]*|оценивал[а-я]*|участвовал[а-я]*|\bв исследовании\b|\bмониторинг\b"
_HAS_ACTION = r"рекоменду|рекомендован|показан|назнача|применя|использу|перв.{0,12}лини"
_LINKED_CONDITION = r"данн(?:ое|ая|ый) (?:назначение|терапия|препарат)|это назначение|такая терапия"
_ACTS = {
    "CORE_TREATMENT": ("recommend", "А"),
    "SUPPORTIVE_TREATMENT": ("recommend", "Б"),
    "OPTIONAL_PRODUCT": ("no_effect", "В"),
    "EXPLICITLY_NOT_RECOMMENDED": ("restrict", None),
    "MENTIONED_ONLY": ("mention", None),
}


def pro_policy_fingerprint():
    _, parent = policy_fingerprint()
    payload = json.dumps([POLICY_VERSION, parent, _PROMPT, SCHEMA], ensure_ascii=False, sort_keys=True)
    return POLICY_VERSION, sha256(payload.encode()).hexdigest()


def sentence_index(request):
    """Адрес предложения зависит от редакции, фрагмента и исходного текста."""
    return {
        "q-" + sha256(json.dumps(
            [f.source_id, f.version, f.url, f.fragment_id, f.location, quote], ensure_ascii=False
        ).encode()).hexdigest()[:24]: _citation(f, quote)
        for f in request.fragments for quote in _quote_options(f.text)
    }


def pro_prompt(request):
    _, original = prompt_for(request)
    payload = json.loads(original)
    index = sentence_index(request)
    for fragment in payload["fragments"]:
        fragment.pop("quote_options")
        fragment["sentences"] = [
            {"id": ref, "text": citation.quote} for ref, citation in index.items()
            if citation.fragment_id == fragment["fragment_id"]
        ]
    return _PROMPT, json.dumps(payload, ensure_ascii=False)


@dataclass(frozen=True)
class Claim:
    ref: str
    category: str | None
    action: str
    role: Assessment
    purpose: str
    target_ref: str | None
    explanation: str
    grounded: bool
    citations: tuple
    conditions: tuple
    grounding_reason: str = ""
    proof_refs: tuple[str, ...] = ()


def _anchor(request, citation, role, action, *, clinical=False):
    """Return exact evidence and a local decision code. Never trust a model-supplied verdict."""
    quote = citation.quote
    rule = _RULES.assessments[role]
    if action == "mention":
        return (citation,), "MENTION"
    if action == "restrict":
        core = _RULES.assessments[Assessment.CORE_TREATMENT]
        rule = core.model_copy(update={"quote_patterns": core.reject_patterns, "reject_patterns": ()})
    elif action == "no_effect":
        rule = rule.model_copy(update={"quote_patterns": [_NO_EFFECT]})
    elif re.search(_NOT_ACTION, quote, re.I):
        return (), "NON_THERAPEUTIC_CONTEXT"
    elif re.search(r"симптоматическ.{0,30}перв.{0,12}лини|перв.{0,12}лини.{0,30}симптоматическ", quote, re.I):
        return (), "AMBIGUOUS_ROLE"
    elif clinical and role == Assessment.CORE_TREATMENT and is_recommendation_structure(quote):
        if supports_recommendation(request.inn, quote, rule):
            return (citation,), "RECOMMENDATION_STRUCTURE"
        return (), "UNVERIFIED_STRUCTURE"
    elif not re.search(_HAS_ACTION, quote, re.I):
        return (), "NO_ACTION"
    inn = re.escape(inn_key(request.inn)).replace(r"\ ", r"\s+")
    if _role_supported(request.inn, quote, rule):
        # Отдельные предложения и части с другим подлежащим не наследуют действие.
        if any(_role_supported(request.inn, clause, rule) for clause in re.split(
            r";|:(?=\s)|,\s*(?:а\s|но\s|рекомендуется\s)|\s[—–]\s", quote
        )) and not re.search(inn + r"[а-я]{0,3}\s+(?:изучал|исследовал|упомина)", quote, re.I):
            return (citation,), "DIRECT"
        return (), "UNLINKED_CLAUSE"
    # For clinical treatment the packet verifier requires explicit citable
    # membership. In particular, do not attach an inferred ATC path here.
    linked = () if clinical and role == Assessment.CORE_TREATMENT else _group_support(request, citation, rule)
    if linked:
        return (citation, *linked), "GROUP"
    if not re.search(r"(?<!\w)" + inn + r"[а-я]{0,3}(?!\w)", quote, re.I):
        return (), "NO_INN_LINK"
    return (), "UNVERIFIED_ROLE"


def parse_claims(request, response, *, clinical=False):
    """Восстановить цитаты и проверить роль, цель и условия каждого тезиса."""
    if not _VALIDATOR.is_valid(response):
        raise InvalidModelResponse("Ответ Pro не соответствует схеме разбора оснований.")
    index = sentence_index(request)
    result = []
    for row in response["claims"]:
        ref, target = row["ref"], row["target_ref"]
        condition_refs = list(row["conditions"])
        if any(r not in index for r in [ref, *condition_refs, *([target] if target else [])]):
            raise InvalidModelResponse("Pro сослался на отсутствующее предложение КР.")
        anchor = index[ref]
        scope = (anchor.source_id, anchor.version, anchor.url)
        if any((index[r].source_id, index[r].version, index[r].url) != scope for r in condition_refs):
            raise InvalidModelResponse("Условие и основание относятся к разным редакциям КР.")
        purpose = row["purpose"].strip()
        action, category, role = row["action"], row["category"], Assessment(row["role"])
        citations = ()
        if _ACTS.get(role) != (action, category):
            reason = "ROLE_MISMATCH"
        elif (purpose and purpose not in anchor.quote) or (action == "no_effect" and not purpose):
            reason = "INVALID_PURPOSE"
        else:
            citations, reason = _anchor(request, anchor, role, action, clinical=clinical)
        conditions = []
        if action != "mention":
            condition_refs += [
                other for other, quote in index.items()
                if other != ref and other not in condition_refs and quote.fragment_id == anchor.fragment_id
                and re.search(_LINKED_CONDITION, quote.quote, re.I)
            ]
            conditions = check_conditions(anchor.quote, request.context, required=ref in condition_refs)
            for condition_ref in condition_refs:
                if condition_ref != ref:
                    conditions += check_conditions(index[condition_ref].quote, request.context, required=True)
            conditions += check_purpose(purpose, request.context)
        related = tuple(dict.fromkeys((*(citations or (anchor,)), *(index[r] for r in condition_refs))))
        result.append(Claim(ref, category, action, role, purpose, target, row["explanation"],
                            bool(citations), related, tuple(conditions), reason))
    # Сохранить явно выраженный запрет по этому МНН, даже если модель его пропустила.
    reported_restrictions = {claim.ref for claim in result if claim.action == "restrict" and claim.grounded}
    role = Assessment.EXPLICITLY_NOT_RECOMMENDED
    negatives = _RULES.assessments[Assessment.CORE_TREATMENT].reject_patterns
    for ref, citation in index.items():
        if ref in reported_restrictions or not any(re.search(p, citation.quote, re.I) for p in negatives):
            continue
        citations, reason = _anchor(request, citation, role, "restrict")
        if citations:
            result.append(Claim(
                ref, None, "restrict", role, "", None, "", True, citations,
                tuple(check_conditions(citation.quote, request.context)), reason,
            ))
    return result


def _applicability(claim):
    statuses = {c["status"] for c in claim.conditions}
    if not statuses and claim.category and not claim.grounded:
        return "UNKNOWN"
    for status in ("CONFLICT", "NOT_MET", "UNKNOWN"):
        if status in statuses:
            return status
    return "MET"


def merge_claims(request, claims, failures):
    """Сопоставить результаты пакетов по применимости и области явных исключений."""
    eligible = [c for c in claims if c.category and c.grounded and _applicability(c) != "NOT_MET"]
    restrictions = [c for c in claims if c.action == "restrict" and _applicability(c) != "NOT_MET"]
    blocked, uncertain = set(), False
    for restriction in restrictions:
        anchor = restriction.citations[0]
        matches = [
            c for c in eligible
            if (anchor.source_id, anchor.version, anchor.url)
            == (c.citations[0].source_id, c.citations[0].version, c.citations[0].url)
            and (restriction.target_ref == c.ref or restriction.target_ref in c.proof_refs)
            and purpose_key(restriction.purpose) == purpose_key(c.purpose)
        ]
        explicitly_scoped = re.search(r"кроме|исключен|исключени", anchor.quote, re.I) and (
            restriction.purpose or all(c.citations[0].fragment_id == anchor.fragment_id for c in matches)
        )
        if restriction.grounded and matches and explicitly_scoped and _applicability(restriction) == "MET":
            blocked.update(c.ref for c in matches)
        elif not restriction.target_ref or matches or any(
            restriction.target_ref in c.proof_refs for c in eligible
        ):
            # A restriction on a secondary sentence may have no purpose of
            # its own. Never ignore it just because the main claim has one.
            uncertain = True
    active = [c for c in eligible if c.ref not in blocked]
    applicable = [c for c in active if _applicability(c) == "MET"]
    letters = {c.category for c in applicable}
    conditions_missing = any(_applicability(c) != "MET" for c in active)
    ungrounded = any(c.category and not c.grounded for c in claims)
    status, reason = ClassificationStatus.NEEDS_REVIEW, "Связь рекомендации с МНН и целью требует сверки."
    accepted = None
    if failures:
        status, reason = failures[0]
    elif len(letters) > 1:
        status, reason = ClassificationStatus.CONFLICT, "Применимые основания КР дают разные категории."
    elif conditions_missing or uncertain:
        status, reason = ClassificationStatus.NEEDS_CONTEXT, "Уточните применимость условий и исключений КР."
    elif letters and not ungrounded:
        accepted = applicable[0]
        status, reason = ClassificationStatus.PROPOSED, _RULES.assessments[accepted.role].reason
    elif blocked:
        reason = "На эту покупку распространяется явно указанное исключение из КР."
    elif any(c.category and c.grounded and _applicability(c) == "NOT_MET" for c in claims):
        reason = "Указанные в заявке сведения не соответствуют условиям рекомендации."
    elif not claims:
        status, reason = ClassificationStatus.NO_EVIDENCE, "Основание для категории не найдено."
    reported = applicable if accepted else claims
    citations = tuple(dict.fromkeys(s for c in reported for s in c.citations))
    return ClassificationResult(
        request.request_id, request.item_id, request.diagnosis, request.inn,
        accepted.role if accepted else None, accepted.category if accepted else None, status,
        citations=citations, review_reason=reason, policy_version=POLICY_VERSION,
        grounds=tuple(dict(ref=c.ref, role=str(c.role), action=c.action, model_category=c.category,
                           purpose=c.purpose, explanation=c.explanation, grounded=c.grounded,
                           conditions=list(c.conditions), applicability=_applicability(c),
                           target_ref=c.target_ref, fragment_id=c.citations[0].fragment_id,
                           quote=c.citations[0].quote) for c in claims),
    )
