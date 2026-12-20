"""Compare express conditions in a clinical statement with local patient facts."""

from __future__ import annotations

import re
from collections.abc import Iterable
from unicodedata import normalize


_PATTERNS = {
    "course": {
        "acute": r"остр(?:ый|ого|ом|ая|ой|ое|ые|ых)|острое течение",
        "chronic": r"хроническ(?:ий|ого|ом|ая|ой|ое|ие|их)",
        "recurrent": r"рецидивирующ\w*",
        "exacerbation": r"обострени\w*",
        "remission": r"ремисси\w*",
    },
    "complications": {
        "no": r"неосложненн\w*|без осложнений|отсутстви\w* осложнений|осложнений нет",
        "yes": r"осложненн\w*|с осложнениями|при наличии осложнений|осложнения (?:есть|выявлены)",
    },
    "etiology": {
        "viral": r"вирусн\w*",
        "bacterial": r"бактериальн\w*",
        "fungal": r"грибков\w*",
        "allergic": r"аллергическ\w*",
        "infectious": r"инфекционн\w*",
    },
    "severity": {
        "mild": r"легк\w*\s+(?:течени\w*|форм\w*|степен\w*|тяжест\w*)"
        r"|(?:форм\w*|течени\w*|степен\w*|тяжест\w*)\s*[:=]?\s+легк\w*",
        "moderate": r"средн(?:ей|яя|юю) тяжести|среднетяжел\w*|умеренн\w*",
        "severe": r"тяжел\w*",
    },
    "regimen": {
        "mono": r"монотерапи\w*",
        "combination": r"в составе (?:комбинированной |комплексной )?(?:терапии|лечения|схемы)\b"
        r"|(?:комбинированн|двойн|тройн|комплексн)\w* (?:терапи\w*|лечени\w*)"
        r"|в (?:комбинации|сочетании) с|в составе схем\w*|компонент\w* схем\w*",
    },
    "pregnancy": {
        "no": r"вне беременности|небеременн\w*|не беременн\w*|при отсутствии беременности"
        r"|беременности нет|без беременности",
        "yes": r"беременн\w*",
    },
}
_COMPILED = {
    key: {value: re.compile(r"\b(?:" + pattern + r")\b") for value, pattern in values.items()}
    for key, values in _PATTERNS.items()
}
_NEGATIVE_PREFIX = re.compile(r"\b(?:не|без|нет|отсутствие|отсутствии)\s*$")
_NEGATIVE_SUFFIX = re.compile(r"^\s+(?:нет|отсутствует|исключен[ао]?|не (?:выявлен[ао]?|подтвержден[ао]?))\b")
_OBJECT = r"[а-яa-z0-9][а-яa-z0-9-]{0,40}(?:\s+[а-яa-z0-9][а-яa-z0-9-]{0,40}){0,3}?"
_TEST = re.compile(
    r"\b(?P<result>положительн\w*|отрицательн\w*)\s+"
    r"(?:результат\w*\s+)?(?:экспресс-)?(?:тест\w*|анализ\w*|исследовани\w*)"
    r"(?:\s+на)?\s+(?P<object>"
    + _OBJECT
    + r")(?=$|[;,.:!?)]|\s+(?:рекоменд\w*|показан\w*|следует|назнач\w*|примен\w*)\b)"
    r"|\b(?:экспресс-)?(?:тест\w*|анализ\w*|исследовани\w*)"
    r"(?:\s+на)?\s+(?P<post_object>" + _OBJECT + r")\s*[:=]?\s+"
    r"(?P<post_negation>не\s+)?(?P<post_result>положительн\w*|отрицательн\w*)\b"
)
_UNSPECIFIED_TEST = re.compile(
    r"\b(?:положительн\w*|отрицательн\w*)\s+(?:экспресс-)?(?:тест\w*|анализ\w*|результат\w*)\b"
    r"|\b(?:экспресс-)?(?:тест|анализ|результат)\s*[:=]?\s+(?:положительн\w*|отрицательн\w*)\b"
)
_STATE = re.compile(
    r"\b(?:при\s+)?(?P<marker>наличи[еи]|отсутстви[еи]|без|нет)\s+(?P<object>" + _OBJECT + r")"
    r"(?=$|[;,.:!?)]|\s+(?:рекоменд\w*|показан\w*|следует|назнач\w*|примен\w*)\b)"
    r"|(?:^|[;,.:!?]\s*)(?P<pre_object>" + _OBJECT + r")\s+"
    r"(?P<post_marker>нет|есть|отсутствует|выявлен[ао]?|исключен[ао]?|не выявлен[ао]?)\b"
)
_GENERIC_STATE_STOP = re.compile(
    r"\b(?:эффект\w*|возможност\w*|препарат\w*|лечени\w*|терапи\w*|беременност\w*|осложнени\w*)\b"
)
_PREPOSITION_OR_COORDINATION = re.compile(r"\b(?:и|или|с|без|но|для|при|из|на|у|по|не|прием|приема)\b")
_BOOLEAN = {
    "true": "yes",
    "yes": "yes",
    "да": "yes",
    "1": "yes",
    "false": "no",
    "no": "no",
    "нет": "no",
    "0": "no",
}


def _norm(text: str) -> str:
    return " ".join(normalize("NFC", text).casefold().replace("ё", "е").split())


def _labels(key: str, text: str) -> set[str]:
    spans = [
        (match.start(), match.end(), value)
        for value, pattern in _COMPILED[key].items()
        for match in pattern.finditer(text)
    ]
    labels = set()
    for start, end, value in spans:
        if any(
            other_start <= start and end <= other_end and (start, end) != (other_start, other_end)
            for other_start, other_end, _ in spans
        ):
            continue
        if _NEGATIVE_PREFIX.search(text[:start]) or _NEGATIVE_SUFFIX.match(text[end:]):
            labels.add("no" if key in {"complications", "pregnancy"} and value == "yes" else "!" + value)
        else:
            labels.add(value)
    return labels


def _classify(required: set[str], observed: set[str]) -> str:
    if not observed:
        return "unknown"
    if len(required) > 1 or len(observed) > 1:
        return "unknown"
    if required == observed:
        return "confirmed"
    (expected,) = required
    (actual,) = observed
    if expected.lstrip("!") == actual.lstrip("!"):
        return "contradicted"
    if expected.startswith("!") or actual.startswith("!"):
        return "unknown"
    return "contradicted"


def _course_status(required: set[str], observed: set[str]) -> str:
    groups = ({"acute", "chronic"}, {"recurrent"}, {"exacerbation", "remission"})
    statuses = []
    for group in groups:
        expected = {value for value in required if value.lstrip("!") in group}
        actual = {value for value in observed if value.lstrip("!") in group}
        if expected:
            statuses.append(_classify(expected, actual))
    if "contradicted" in statuses:
        return "contradicted"
    return "confirmed" if statuses and all(status == "confirmed" for status in statuses) else "unknown"


def _tests(text: str) -> Iterable[tuple[str, str]]:
    # Keep both parts of abbreviated names. A first initial alone is not
    # a sufficient target to match two different test results.
    text = re.sub(r"\b([а-яa-z])\.\s*(?=[а-яa-z]{2,}\b)", r"\1-", text)
    for match in _TEST.finditer(text):
        target = match["object"] or match["post_object"]
        result = match["result"] or match["post_result"]
        if _PREPOSITION_OR_COORDINATION.search(target):
            continue
        status = "positive" if result.startswith("положительн") else "negative"
        if match["post_negation"] or _NEGATIVE_PREFIX.search(text[: match.start()]):
            status = "!" + status
        yield target, status


def _states(text: str) -> Iterable[tuple[str, str]]:
    for match in _STATE.finditer(text):
        target = match["object"] or match["pre_object"]
        marker = match["marker"] or match["post_marker"]
        if _GENERIC_STATE_STOP.search(target):
            continue
        if _PREPOSITION_OR_COORDINATION.search(target):
            yield "", ""
            continue
        positive = marker.startswith(("наличи", "есть", "выявлен"))
        yield target, "yes" if positive else "no"


def _relations(requirements: Iterable[tuple[str, str]], evidence: Iterable[tuple[str, str]]) -> str:
    required: dict[str, set[str]] = {}
    observed: dict[str, set[str]] = {}
    for target, label in requirements:
        required.setdefault(target, set()).add(label)
    for target, label in evidence:
        observed.setdefault(target, set()).add(label)
    statuses = {
        _classify(labels, observed.get(target, set())) if target else "unknown"
        for target, labels in required.items()
    }
    if "contradicted" in statuses:
        return "contradicted"
    if statuses == {"confirmed"}:
        return "confirmed"
    return "unknown"


_STAGE_VALUE = r"(?P<value>iv|iii|ii|i|[1-4])"
_STAGE = re.compile(
    rf"\bстади\w*\s*[:=]?\s*{_STAGE_VALUE}\b"
    rf"|\b(?P<before>iv|iii|ii|i|[1-4])(?:-?[яй])?\s+стади\w*\b"
)
_STAGE_RANGE = re.compile(
    r"\bстади\w*\s*[:=]?\s*(?:iv|iii|ii|i|[1-4])\s*(?:[-–—/]|(?:,|и\b|или\b)\s*(?:iv|iii|ii|i|[1-4])\b)"
    r"|(?:[-–—/]|\b(?:iv|iii|ii|i|[1-4])\s*(?:,|и\b|или\b))\s*(?:iv|iii|ii|i|[1-4])(?:-?[яй])?\s+стади\w*\b"
)
_STAGE_ALIASES = {"i": "1", "ii": "2", "iii": "3", "iv": "4"}


def _stages(text: str) -> set[str]:
    return {
        _STAGE_ALIASES.get(value, value)
        for match in _STAGE.finditer(text)
        if (value := match["value"] or match["before"])
    }


def assess_conditions(text: str, facts: dict[str, str]) -> tuple[tuple[str, str], ...]:
    """Return one status per detected non-age condition, using exact test/state targets."""
    statement = _norm(text)
    fields = {key: _norm(value) for key, value in facts.items() if isinstance(value, str)}
    diagnosis = fields.get("diagnosis", "")
    assessed = []
    for key, values in _COMPILED.items():
        required = _labels(key, statement)
        if not required:
            continue
        field = "pregnant" if key == "pregnancy" else key
        explicit = fields.get(field, "")
        observed = _labels(key, diagnosis) | _labels(key, explicit)
        if key == "regimen":
            observed.update(_labels(key, fields.get("purpose", "")))
        if key == "severity" and re.fullmatch(r"легк(?:ая|ой|ое|ий)", explicit):
            observed.add("mild")
        if explicit in values:
            observed.add(explicit)
        if key in {"pregnancy", "complications"} and explicit in _BOOLEAN:
            observed.add(_BOOLEAN[explicit])
        status = _course_status(required, observed) if key == "course" else _classify(required, observed)
        if key == "etiology" and "infectious" in required | observed and status == "contradicted":
            status = "unknown"
        assessed.append((key, status))

    stages = _stages(statement)
    if stages:
        explicit_stage = fields.get("stage", "")
        observations = (diagnosis, f"стадия {explicit_stage}")
        observed_stages = {value for text in observations for value in _stages(text)}
        ambiguous = any(_STAGE_RANGE.search(text) for text in (statement, *observations))
        assessed.append(("stage", "unknown" if ambiguous else _classify(stages, observed_stages)))

    tests = tuple(_tests(statement))
    if tests or _UNSPECIFIED_TEST.search(statement):
        evidence = (*_tests(diagnosis), *_tests(fields.get("test", "")))
        assessed.append(("test", _relations(tests, evidence)))

    states = tuple(_states(statement))
    if states:
        evidence = (*_states(diagnosis), *_states(fields.get("negation", "")))
        assessed.append(("negation", _relations(states, evidence)))
    return tuple(assessed)
