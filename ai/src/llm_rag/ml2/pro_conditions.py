"""Локальная сверка поддерживаемых ограничений КР с полями заявки."""

from decimal import Decimal, InvalidOperation
import re

from llm_rag.corpus import normalize


_AGE = re.compile(
    r"(?:(?:в возрасте|возраст)\s+)?"
    r"(?P<op>от|с|не младше|старше|до|младше|не старше|не менее|не более)\s+"
    r"(?P<years>\d{1,3}(?:[.,]\d+)?)\s+лет\b", re.I
)
_SEVERITY = {
    "лёгкая": r"легк\w*",
    "средняя": r"(?:средн\w*\s+(?:степен\w*|тяжест\w*)|среднетяжел\w*|умеренн\w*)",
    "тяжёлая": r"тяжел\w*",
}
_RESTRICTION = re.compile(
    r"(?:\bпри\b|\bпосле\b|\bтолько\b|\bесли\b|\bкроме\b|\bдо\b|"
    r"возраст|\bлет\b|беремен|триместр|стади[яиюей]|тяжест|"
    r"непереносим|резистент|рефрактер|недостаточн|сопутствующ|подтип|фенотип)"
)
_PURPOSE = {
    "лечение заболевания": r"(?:лечени\w*|контрол\w*)\s+(?:самого\s+)?заболевани\w*",
    "облегчение боли": r"(?:облегчени\w*|купировани\w*|сняти\w*|уменьшени\w*)\s+бол[ьи]\w*",
}
_POPULATION = {"Дети": r"дет(?:и|ям|ей|ьми)|ребен(?:ок|ка|ку)", "Взрослые": r"взросл\w*"}


def _normalized(value):
    return normalize(value).replace("ё", "е")


def _tag(value, patterns):
    found = [tag for tag, pattern in patterns.items() if re.search(r"\b" + pattern + r"\b", value)]
    return found[0] if len(found) == 1 else None


def purpose_key(value):
    text = _normalized(value)
    return _tag(text, _PURPOSE) or text


def _age_value(value, op, limit):
    try:
        years = Decimal(value.replace(",", "."))
        if not years.is_finite() or not 0 <= years <= 130:
            return None
    except InvalidOperation:
        return None
    if op in {"от", "с", "не младше", "не менее"}:
        return years >= limit
    if op == "старше":
        return years > limit
    if op in {"не старше", "не более"}:
        return years <= limit
    return years < limit


def _check(text, key, predicate, context):
    raw = context.get(key)
    values = {predicate(v.strip()) for v in re.split(r"[/;]", raw)} if raw else {None}
    if True in values and False in values:
        status = "CONFLICT"
    elif None in values:
        status = "UNKNOWN"
    else:
        status = "MET" if True in values else "NOT_MET"
    return dict(text=text, field=key, status=status, value=raw, source_cell=context.get(f"source.{key}"))


def check_conditions(text, context, *, required=False):
    """Проверить ясное ограничение, оставить составные и неизвестные условия на сверке."""
    normalized = _normalized(text)
    age = list(_AGE.finditer(normalized))
    if len(age) == 1 and not re.search(r"\b(?:и|или|кроме)\b|[-–]\s*\d", normalized[age[0].start():]):
        op, years = age[0].group("op", "years")
        limit = Decimal(years.replace(",", "."))
        remainder = (normalized[:age[0].start()] + normalized[age[0].end():]).strip()
        if not _RESTRICTION.search(remainder) and not _tag(remainder, _POPULATION):
            return [_check(text, "age", lambda v: _age_value(v, op, limit), context)]
    population = _tag(normalized, _POPULATION)
    if population and not _RESTRICTION.search(normalized) and not re.search(r"\b(?:не|кроме|или)\b", normalized):
        return [_check(text, "age_group", lambda v: v.casefold() == population.casefold(), context)]
    severity = _tag(normalized, _SEVERITY)
    if severity and re.search(r"\b(?:при|с)\s+.{0,35}(?:тяжест|течени|форм)", normalized) and not re.search(
        r"\b(?:не|и|или|кроме)\b|возраст|\bлет\b|после", normalized
    ):
        def matches(value):
            fact = _tag(_normalized(value), _SEVERITY)
            return fact == severity if fact else None

        return [_check(text, "severity", matches, context)]
    if required or _RESTRICTION.search(normalized) or population:
        return [dict(text=text, field="other", status="UNKNOWN", value=None, source_cell=None)]
    return []


def check_purpose(text, context):
    """Учитывать явно записанную цель назначения среди конкурирующих оснований."""
    if not context.get("purpose"):
        return []
    def matches(value):
        if not text:
            return None
        expected, supplied = purpose_key(text), purpose_key(value)
        if expected == supplied:
            return True
        if expected in _PURPOSE and supplied in _PURPOSE:
            return False
        return None

    return [_check(text or "Цель назначения в выдержке КР не установлена.", "purpose", matches, context)]
