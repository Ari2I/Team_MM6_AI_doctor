"""Positive treatment evidence from a thesis and its own explicit comment."""

import re

from ..ml2.classifier import _quote_options
from .groups import _key, _membership_candidates, _name_pattern, group_pattern, mentions
from .models import Block
from .structure import _COMMENT, _GRADE, _is_heading

Proof = tuple[tuple[int, str], ...]

_RECOMMEND = re.compile(r"^(?:[-•] )?рекоменд(?:уется|уются|овано|ованы|ована)\b")
_OTHER = re.compile(
    r"\b(?:не|кроме|исключ\w*|противопоказ\w*|"
    r"неэффектив\w*|непереносим\w*|вместо|исследован\w*|сравнен\w*|"
    r"сравни\w*|плацебо|чем|в отличие от|замен\w*|профилакти\w*|"
    r"например|только|симптоматическ\w*|сопутствующ\w*|"
    r"вспомогательн\w*|аналог\w*|"
    r"комбинаци\w*|совместно|параллельно|одновременно|может|могут|альтернатив\w*)\b"
)
_END_OBJECT = r"(?=\s+(?:для|при|пациент\w*|больн\w*|с целью)\b|[.,;\[(]|$)"
_CLASS = re.compile(
    r"(?:(?:назначени\w*|применени\w*|использовани\w*|назначать|применять|использовать) )?"
    r"препарат\w* (?:из )?группы (?P<group>[\w -]+?)" + _END_OBJECT
)
_ROUTE_CLASS = re.compile(
    r"(?P<route>\w+) (?:введени\w*|применени\w*) (?P<route_class>[\w -]+?)" + _END_OBJECT
)
_ROUTE_MEMBERS = re.compile(
    r"^к (?P<group>[\w -]+?) для (?P<method>[^.;:]+?) (?:относятся|относится) (?P<items>[^.;:]+)\.?$"
)
_ROUTES = {
    "parenteral": r"парентеральн\w*",
    "iv": r"в\s*/\s*в|внутривенн\w*",
    "im": r"в\s*/\s*м|внутримышечн\w*",
    "oral": r"per os|пероральн\w*|внутрь",
    "topical": r"наружн\w*|местное нанесение|втирани\w*",
    "inhaled": r"ингаляцион\w*|ингаляци\w*",
}
_EXPLICIT_ROUTES = {
    **{route: {route} for route in _ROUTES},
    "parenteral": {"parenteral", "iv", "im"},
}
_INVOKED_ROUTE = re.compile(
    r"\b(?:невозможност\w*|неэффективност\w*|непереносимост\w*)\s+"
    r"(?:[\w/]+\s+){0,3}(?:per os|пероральн\w*|внутрь)(?=\W|$)"
)
_CHOICE = r"препаратом выбора является"
_USE = r"(?:назначается|используется|применяется)"
_REFERENCE = r"\[[\d,\s–-]+\]"


def _routes(text: str) -> set[str]:
    text = _INVOKED_ROUTE.sub("", text)
    return {
        route for route, pattern in _ROUTES.items() if re.search(rf"(?<!\w)(?:{pattern})(?!\w)", text)
    }


def _consistent_routes(parent: str, member: str) -> bool:
    expected, actual = _routes(parent), _routes(member)
    return len(actual) <= 1 and (not expected or (len(expected) == 1 and actual <= _EXPLICIT_ROUTES[next(iter(expected))]))


def _same_group(left: str, right: str) -> bool:
    if left == right:
        return True
    # Plural oblique forms in group labels differ from nominative list headings.
    ending = re.compile(r"(?:ыми|ими|ых|их|ые|ие|ов|ам|ами|ах|ы|и)$")
    return [ending.sub("", word) for word in left.split()] == [
        ending.sub("", word) for word in right.split()
    ]


def _adjacent(block: Block, ordinal: int, blocks: dict[int, Block]) -> Block | None:
    candidate = blocks.get(ordinal)
    if (
        candidate
        and candidate.edition == block.edition
        and candidate.section == block.section
        and not candidate.table_id
        and not _is_heading(candidate)
    ):
        return candidate
    return None


def _pair(anchor: Block, blocks: dict[int, Block]) -> tuple[Block, Block] | None:
    is_comment = bool(_COMMENT.match(anchor.text.strip()))
    direction = -1 if is_comment else 1
    other = _adjacent(anchor, anchor.ordinal + direction, blocks)
    if other and _GRADE.match(other.text.strip()):
        other = _adjacent(anchor, other.ordinal + direction, blocks)
    if other:
        parent, comment = (other, anchor) if is_comment else (anchor, other)
        if _RECOMMEND.match(_key(parent.text)) and _COMMENT.match(comment.text.strip()):
            # A comment on a block containing two recommendations has ambiguous scope.
            if not re.search(r"[.!?]\s+(?:рекоменду|рекомендован|следует)", _key(parent.text)):
                return parent, comment
    return None


def _choice(text: str, name: str) -> bool:
    return bool(re.fullmatch(
        rf"{_CHOICE} {name}(?:, котор\w* {_USE} [^;!?+]+)?[.]?", text
    ))


def _named_use(text: str, name: str) -> bool:
    return bool(re.fullmatch(
        rf"(?:при [^;!?]+? )?{name} {_USE}(?: [^;!?+]+)?[.]?", text
    ))


def _route_member(text: str, name: str, group: str) -> bool:
    listing = _ROUTE_MEMBERS.fullmatch(text)
    if not listing or not _routes(listing["method"]) or not _same_group(group, listing["group"]):
        return False
    names = re.split(r"\s*,\s*|\s+(?:и|или)\s+", listing["items"])
    return any(re.fullmatch(name, item) for item in names)


def comment_proofs(inn: str, anchor: Block, quote: str, blocks: dict[int, Block]) -> list[Proof]:
    """Return exact parent/comment quote addresses for positive CORE_TREATMENT."""
    name = _name_pattern(inn)
    if not name or anchor.table_id or _is_heading(anchor) or quote not in _quote_options(anchor.text):
        return []
    pair = _pair(anchor, blocks)
    if not pair:
        return []
    parent, comment = pair
    parent_quotes = _quote_options(parent.text)
    comment_quotes = _quote_options(comment.text)
    if not parent_quotes or not comment_quotes:
        return []
    thesis = parent_quotes[0]
    if not (
        parent.text.lstrip().startswith(thesis)
        and comment.text.lstrip().startswith(comment_quotes[0])
    ):
        return []
    thesis_text = _key(thesis)
    recommendation = _RECOMMEND.match(thesis_text)
    if not recommendation or _OTHER.search(
        _INVOKED_ROUTE.sub("", thesis_text)
    ) or re.search(r"[;!?+]|\bв сочетании\b", thesis_text):
        return []
    object_text = thesis_text[recommendation.end() :].strip()
    target = _CLASS.match(object_text) or _ROUTE_CLASS.match(object_text)
    if not target:
        return []

    named_group = target.groupdict().get("group")
    group = named_group or target["route_class"]
    if not named_group and (
        not _routes(target["route"])
        or re.fullmatch(r"(?:лекарственн\w* )?(?:препарат\w*|средств\w*)", group)
    ):
        return []
    # A separate, explicit denial takes precedence over an apparent link
    # in an adjacent comment, even when it was sent in a different packet.
    denial = re.compile(r"\b(?:не (?:относ|принадлеж|вход|включа)\w*|кроме|исключая)\b")
    term = re.compile(rf"(?<![\w-]){group_pattern(group)}(?![\w-])")
    for block in blocks.values():
        if block.edition != anchor.edition or not denial.search(_key(block.text)):
            continue
        if any(
            denial.search(_key(sentence)) and term.search(_key(sentence)) and mentions(sentence, inn)
            for sentence in _quote_options(block.text)
        ):
            return []
    proofs = []
    lead = _COMMENT.sub("", _key(comment_quotes[0])).strip()
    for candidate in comment_quotes:
        if (anchor == parent and thesis != quote) or (anchor == comment and candidate != quote):
            continue
        member = _COMMENT.sub("", _key(candidate)).strip()
        member = re.sub(_REFERENCE, "", member).strip()
        if (
            _OTHER.search(member)
            or re.search(r"[;!?+]|\bв сочетании\b", member)
            or not _consistent_routes(thesis_text, member)
        ):
            continue
        addresses = [(parent.ordinal, thesis), (comment.ordinal, candidate)]
        membership = candidate == comment_quotes[0] and any(
            terms and _same_group(group, terms[0]) for terms in _membership_candidates(member, name)
        )
        if membership and (not _routes(thesis_text) or _routes(member)):
            proofs.append(tuple(addresses))
        elif candidate == comment_quotes[0] and _route_member(member, name, group):
            proofs.append(tuple(addresses))
        elif (
            named_group
            and _choice(lead, name)
            and not _OTHER.search(lead)
        ):
            if not _consistent_routes(thesis_text, lead) or not _consistent_routes(lead, member):
                continue
            if candidate == comment_quotes[0] or _named_use(member, name):
                addresses.insert(1, (comment.ordinal, comment_quotes[0]))
                proofs.append(tuple(dict.fromkeys(addresses)))
    return proofs
