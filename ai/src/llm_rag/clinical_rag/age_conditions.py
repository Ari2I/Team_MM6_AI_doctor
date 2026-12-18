"""Conservative applicability check for age wording in a single claim."""

from decimal import Decimal, InvalidOperation
import re


_NUMBER = r"\d{1,3}(?:[.,]\d+)?"
_UNIT = r"(?:лет|год(?:а|ов)?|мес(?:яц(?:а|ев)?)?\.?)"
_AGE = r"\b(?:в\s+возрасте|возраст\w*)\b"
_CHILD = r"дети|дет(?:ей|ям|ьми|ях|ский|ского|ском|ская|ской)|реб[её]н(?:ок|к\w*)"
_GROUP_NUMBER = (
    rf"\b(?:{_CHILD}|взросл\w*|пациент\w*|подрост\w*|новорожд[её]н\w*)\b\s+"
    r"(?=\d|(?:до|от|с|старше|младше|не\s+(?:старше|младше|менее|более))\s+\d|[≥≤><])"
)
_RANGE = (
    rf"(?P<lower>{_NUMBER})\s*(?P<lower_unit>{_UNIT})?\s*"
    rf"(?:[-–—]|\bдо\b|\bпо\b)\s*(?P<upper>{_NUMBER})\s*(?P<unit>{_UNIT})(?!\w)"
    r"(?P<inclusive>\s+включительно)?"
)
_BOUND = (
    r"(?P<operator>\b(?:не\s+младше|не\s+старше|не\s+менее|не\s+более|"
    r"старше|младше|более|менее|начиная\s+с|до|от|с)\b|>=|<=|[≥≤><])"
    rf"\s*(?P<number>{_NUMBER})\s*(?P<unit>{_UNIT})(?!\w)"
    r"(?P<inclusive>\s+включительно)?"
)
_POSTFIX = rf"(?P<number>{_NUMBER})\s*(?P<unit>{_UNIT})(?!\w)\s+и\s+(?P<direction>старше|младше)\b"
_TIME = re.compile(rf"(?<!\d){_NUMBER}\s*{_UNIT}(?!\w)")
_DURATION = re.compile(
    r"\b(?:курс\w*|длительност\w*|продолжительност\w*|в\s+течение|на\s+протяжении|через|спустя)\b"
    r"(?:\s+(?:лечения|терапии|при[её]ма|составляет|составила|до|от|не|более|менее))*\s*[:=]?\s*$"
)
_GROUPS = {
    "child": re.compile(rf"\b(?:{_CHILD}|подрост\w*|новорожд[её]н\w*)\b"),
    "adult": re.compile(r"\bвзросл\w*\b"),
}
_COMPLEX = re.compile(
    r"\b(?:кроме|исключая|исключени\w*|за\s+вычетом|если|либо|или|однако|"
    r"запрещ\w*|противопоказ\w*|не\s+(?!младше\b|старше\b|менее\b|более\b)\w+)"
    r"\b|\bно\b"
)
_FACT_GROUPS = {"дети": "child", "ребёнок": "child", "child": "child", "взрослые": "adult", "adult": "adult"}


def _years(value, unit):
    amount = Decimal(value.replace(",", "."))
    return amount / 12 if unit and unit.startswith("мес") else amount


def _unqualified_time(text):
    return any(not _DURATION.search(text[: match.start()]) for match in _TIME.finditer(text))


def _implicit_bound(text, groups):
    for bound in re.finditer(_BOUND, text):
        prefix = text[: bound.start()]
        operator = " ".join(bound["operator"].split())
        if _DURATION.search(prefix):
            continue
        if operator in {"старше", "младше", "не старше", "не младше"}:
            return bound.start()
        if (
            groups
            and operator in {"с", "от", "начиная с"}
            and re.search(r"\b(?:разрешен\w*|рекомендован\w*|показан\w*|применя\w*|допуска\w*)\s*$", prefix)
        ):
            return bound.start()
    return None


_ADULTS_AND_CHILDREN = re.compile(
    rf"\bвзросл\w*\s+и\s+дет(?:ям|ей|и)\s+(?:в\s+возрасте\s+)?"
    rf"(?P<limit>(?:с|от)\s+(?:года|{_NUMBER}\s*{_UNIT}))(?!\w)"
)


def _joint_lower_bound(text: str, facts: dict[str, str]) -> str | None:
    """A single lower bound after a coordinated adult and child population."""
    match = _ADULTS_AND_CHILDREN.search(text)
    if not match:
        return None
    rest = text[:match.start()] + " " + text[match.end():]
    if (
        _COMPLEX.search(text) or _unqualified_time(rest) or re.search(_AGE, rest)
        or any(pattern.search(rest) for pattern in _GROUPS.values())
        or re.match(r"\s*(?:и|до|от|[-–—])\s*\d", text[match.end():])
    ):
        return "unknown"
    limit = re.sub(r"^(с|от) года$", "от 1 года", match["limit"])
    bound = re.fullmatch(_BOUND, limit)
    if not bound or _years(bound["number"], bound["unit"]) >= 18:
        return "unknown"
    if assess_age("Взрослые", facts) == "confirmed":
        return "confirmed"
    return assess_age("Дети " + limit, facts)


def assess_age(text: str, facts: dict[str, str]) -> str | None:
    text = text.casefold()
    groups = {group for group, pattern in _GROUPS.items() if pattern.search(text)}
    unusual_child_group = re.search(r"\b(?:подрост\w*|новорожд[её]н\w*|с\s+рождения)\b", text)
    anchors = list(re.finditer(_AGE, text)) + list(re.finditer(_GROUP_NUMBER, text))
    implicit = _implicit_bound(text, groups) if not anchors else None
    if not (groups or anchors or unusual_child_group or implicit is not None):
        return None
    if len(groups) > 1:
        return _joint_lower_bound(text, facts) or "unknown"
    if _COMPLEX.search(text) or len(anchors) > 1:
        return "unknown"

    try:
        age = Decimal(facts.get("age", "").replace(",", "."))
    except InvalidOperation:
        age = None
    if age is not None and (not age.is_finite() or age < 0):
        age = None
    group = _FACT_GROUPS.get(facts.get("age_group", "").strip().casefold())
    implied_group = ("child" if age < 18 else "adult") if age is not None else None
    if group and implied_group and group != implied_group:
        return "unknown"
    group = group or implied_group
    if groups and group and group not in groups:
        return "contradicted"

    if not anchors and implicit is None:
        if unusual_child_group or _unqualified_time(text):
            return "unknown"
        return "confirmed" if groups and group else "unknown"
    offset = anchors[0].end() if anchors else implicit
    suffix = text[offset:].lstrip(" :")
    interval = re.match(rf"(?:от\s+|с\s+)?{_RANGE}", suffix)
    bound = re.match(_BOUND, suffix)
    postfix = re.match(_POSTFIX, suffix)
    numeric = interval or bound or postfix
    if numeric is None:
        return "unknown"
    tail = suffix[numeric.end() :]
    if (
        age is None
        or _unqualified_time(tail)
        or re.match(r"\s*(?:и|до|от|[-–—])\s*(?:\d|старше|младше)", tail)
    ):
        return "unknown"
    if implicit is not None and _unqualified_time(text[:implicit]):
        return "unknown"
    if interval:
        low = _years(interval["lower"], interval["lower_unit"] or interval["unit"])
        high = _years(interval["upper"], interval["unit"])
        upper_inclusive = bool(interval["inclusive"]) or not re.search(r"\bдо\b", interval[0])
        if high < low:
            return "unknown"
        return (
            "confirmed" if low <= age and (age < high or upper_inclusive and age == high) else "contradicted"
        )
    if postfix:
        limit = _years(postfix["number"], postfix["unit"])
        applies = age >= limit if postfix["direction"] == "старше" else age <= limit
        return "confirmed" if applies else "contradicted"

    limit = _years(bound["number"], bound["unit"])
    operator = " ".join(bound["operator"].split())
    if operator in {"от", "с", "начиная с", "не младше", "не менее", ">=", "≥"}:
        applies = age >= limit
    elif operator in {"не старше", "не более", "<=", "≤"} or operator == "до" and bound["inclusive"]:
        applies = age <= limit
    elif operator in {"до", "младше", "менее", "<"}:
        applies = age < limit
    else:
        applies = age > limit
    return "confirmed" if applies else "contradicted"
