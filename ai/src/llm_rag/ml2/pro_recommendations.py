"""Локальная привязка МНН к явно рекомендованному перечислению."""

import re

from .registry import inn_key, name_key


_CHOICE = r"препарат(?:ом|ами|ы|а)?\s+(?:(?:первого|первой)\s+)?выбора"
_CHOICE_HEAD = re.compile(rf"(?:{_CHOICE}\s+явля(?:ется|ются)|явля(?:ется|ются)\s+{_CHOICE})\s+(.+)")
_CHOICE_END = re.compile(rf"(.+?)\s+явля(?:ется|ются)\s+{_CHOICE}\.?")
_PREFIX = re.compile(r"^\s*комментарии\s*:\s*", re.I)
_NOTES = re.compile(r"\*+|\[\s*\d+(?:\s*[,–-]\s*\d+)*\s*\]")
_SEPARATOR = re.compile(r":|\s+[—–]\s+")
_RECOMMEND = re.compile(
    r"\b(?:рекоменду(?:ется|ются|ем)|рекомендован[аоы]?)\b"
)
_LIST_OBJECT = re.compile(
    _RECOMMEND.pattern + r"\s+(?:для\s+(?:лечени|контрол|купирован)\w*\s+[\w -]+?\s+)?"
    r"(?:следующ\w*\s+)?(?:применени\w*|использовани\w*|назначени\w*|препарат\w*|схем\w*)\b"
)
_UNSAFE = re.compile(
    r"[;:!?\n+/]|\b(?:не|без|но|однако|кроме|исключ\w*|лишь|только|при|если|после|перед|"
    r"отмен\w*|запре\w*|воздерж\w*|избега\w*|прекра\w*|вместо|вместе|совместно|плюс|сочетан\w*|комбинаци\w*|сравн\w*|исследован\w*|изуча\w*|"
    r"оценивал\w*|наблюдал\w*|мониторинг\w*|назнача\w*|упомина\w*|добавля\w*|получа\w*|симптоматическ\w*|вспомогательн\w*|"
    r"предпочтительн\w*|эксперимент\w*|испытан\w*|в\s+отличие|в\s+зависимости|на\s+фоне|в\s+случае)\b"
)
_GROUP = re.compile(r"([\w -]+)\s*\((особенно|например|в том числе|кроме)\s+([^()]*)\)")
_LIST_SPLIT = re.compile(r",\s*(?![^()]*\))")
_WORDS = re.compile(r"\w+(?:[ -]\w+)*")
_TAIL = re.compile(r"[\w -]+(?:,\s+[\w -]+)*")
_DOSAGE = re.compile(r"\s+(?:в дозе\s+)?\d+(?:[.,]\d+)?\s*(?:мкг|мг|г|мл|%)(?:\s[\w -]+)?$")


def is_recommendation_structure(quote: str) -> bool:
    """Выделить конструкции, для которых общего совпадения МНН и действия мало."""
    quote = _PREFIX.sub("", quote)
    return bool(
        re.search(rf"\b{_CHOICE}\b", name_key(quote))
        or (_SEPARATOR.search(quote) and _RECOMMEND.search(name_key(quote)))
    )


def supports_recommendation(inn: str, quote: str, rule) -> bool:
    """Проверить прямое перечисление МНН для CORE_TREATMENT.

    Применимость цели, пациента и других предложений проверяется вызывающим кодом.
    Не выводит принадлежность к группе и не разделяет комбинированную схему.
    """
    ingredient = inn_key(inn)
    if rule.category != "А" or not _WORDS.fullmatch(ingredient):
        return False

    quote = _PREFIX.sub("", _NOTES.sub("", quote))
    parts = _SEPARATOR.split(quote.strip(), maxsplit=1)
    if len(parts) == 2:
        head, body = map(name_key, parts)
        if not _LIST_OBJECT.search(head) and not re.fullmatch(_CHOICE, head):
            return False
    else:
        match = _CHOICE_HEAD.fullmatch(name_key(quote)) or _CHOICE_END.fullmatch(name_key(quote))
        if not match:
            return False
        head, body = "", match[1]

    body = body.rstrip(". ")
    tail = re.split(r",\s+котор\w+\s+назнача\w+\s+при\b|\s+с\s+целью\s+", body, maxsplit=1)
    body = tail[0]
    if len(tail) == 2 and (not _TAIL.fullmatch(tail[1].strip()) or _UNSAFE.search(tail[1])):
        return False
    normalized = name_key(quote)
    if any(re.search(pattern, normalized) for pattern in rule.reject_patterns):
        return False
    # Ограничения в заголовке сохраняются в исходной цитате для check_conditions.
    condition_head = re.sub(r"^при\s+[\w -]+,?\s+(?=рекоменду)", "", head)
    # A negated participle following the object can describe a property of the
    # regimen. Never remove negation from the action or from the item list.
    condition_head = re.sub(r",\s+не\s+(?=[а-яё]+[уюая]щихся\b)", ", ", condition_head)
    if "\n" in quote or _UNSAFE.search(condition_head) or "." in head or "." in body:
        return False

    target = re.compile(r"(?<!\w)" + re.escape(ingredient) + r"(?:а|у|е|ом|ы|и|ов|ам|ами|ах|я|ю|ем|ям|ями|ях)?(?!\w)")
    matched = False
    regimen = bool(re.search(r"\bсхем\w*\b", head))
    for item in _LIST_SPLIT.split(body):
        item = item.strip()
        group = _GROUP.fullmatch(item)
        if group:
            label, marker, members = group.groups()
            if _UNSAFE.search(label) or target.search(label):
                return False
            if marker == "кроме":
                if _UNSAFE.search(members) or target.search(members):
                    return False
                continue
            item = members
        if _UNSAFE.search(item) or (not group and regimen and re.search(r"\bи\b", item)):
            return False
        members = re.split(r",\s*|\s+(?:и|или|либо)\s+", item)
        members = [_DOSAGE.sub("", member) for member in members]
        if not all(_WORDS.fullmatch(member) for member in members):
            return False
        matched |= any(target.fullmatch(member) for member in members)
    return matched
