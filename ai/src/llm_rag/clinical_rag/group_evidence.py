"""Verify explicit group evidence using citable text from one guideline edition."""

import re
from collections import defaultdict

from llm_rag.ml2.classifier import _quote_options

from .groups import (
    _ATC,
    _GROUP_LABEL,
    _LIMITATION,
    _MEMBERS,
    _MEMBERSHIP,
    _LISTED,
    _definition,
    group_pattern,
    _clean,
    _key,
    _membership_candidates,
    _name_pattern,
    mentions,
)
from .models import Block, GroupLink

_LIMITS = re.compile(
    r"\b(?:либо|однако|кроме|исключ\w*|лишь|без|вместо|совместно|комбинаци\w*|"
    r"некотор\w*|отдельн\w*|возможн\w*|например|предпочтительн\w*|"
    r"противопоказ\w*|огранич\w*|нежелательн\w*|котор\w*|если|при|после|возможно)\b",
    re.I,
)
_RECOMMEND = r"(?:рекоменду(?:ется|ются)|рекомендован[аоы]?)"
_USE = r"(?:(?:назначать|применять|использовать|назначение|применение|использование) )?"
_PURPOSE = r"для (?:лечения|контроля|купирования) [^,;:]+"
_NON_CORE = re.compile(
    r"\b(?:профилактик\w*|диагностик\w*|сравнени\w*|мониторинг\w*|"
    r"исследован\w*|симптом\w*|облегчени\w*|уменьшени\w*|оценк\w*|наблюдени\w*)\b",
    re.I,
)
_CLASS = r"(?:(?:препарат(?:ы|ов)?|лекарственн\w+ средств\w+) группы )?"


def _recommends(text: str, term: str) -> bool:
    target = _CLASS + group_pattern(term)
    return bool(
        re.fullmatch(rf"{_RECOMMEND} {_USE}{target} {_PURPOSE}", text)
        or re.fullmatch(rf"{target} {_RECOMMEND} {_PURPOSE}", text)
        or re.fullmatch(rf"{_PURPOSE} {_RECOMMEND} {_USE}{target}", text)
    )


def group_proofs(
    inn: str, anchor: Block, quote: str, blocks: dict[int, Block], groups: tuple[GroupLink, ...]
) -> list[tuple[tuple[int, str], ...]]:
    """Return exact recommendation and membership quotes, plus a glossary quote when needed."""
    name_pattern = _name_pattern(inn)
    recommendation = _key(quote).strip(" .!-•")
    if (
        not name_pattern
        or quote not in _quote_options(anchor.text)
        or _LIMITATION.search(recommendation)
        or _LIMITS.search(recommendation)
        or _NON_CORE.search(recommendation)
    ):
        return []

    candidates = {ordinal for link in groups if link.kind == "explicit" for ordinal in link.proof}
    aliases = defaultdict(lambda: defaultdict(list))
    memberships = []
    exclusions = []
    for ordinal, block in blocks.items():
        if block.edition != anchor.edition or block.table_id:
            continue
        for sentence in _quote_options(block.text):
            if _LIMITATION.search(sentence) or _LIMITS.search(sentence):
                if mentions(sentence, inn):
                    exclusions.append(_key(sentence))
                continue
            if _ATC.search(sentence):
                continue
            if pair := _definition(_clean(sentence), exact=True):
                full, short = map(_key, pair)
                aliases[short][full].append((ordinal, sentence))
                aliases[full][short].append((ordinal, sentence))
            if ordinal not in candidates:
                continue
            cleaned = _clean(sentence)
            if not (_MEMBERS.match(cleaned) or _GROUP_LABEL.match(cleaned) or _MEMBERSHIP.search(cleaned) or _LISTED.fullmatch(cleaned)):
                continue
            for terms in _membership_candidates(cleaned, name_pattern):
                if not terms:
                    continue
                names = tuple(map(_key, terms))
                memberships.append(((ordinal, sentence), names))
                if len(names) == 2:
                    full, short = names
                    aliases[short][full].append((ordinal, sentence))
                    aliases[full][short].append((ordinal, sentence))

    proofs = []
    for source, terms in memberships:
        for term in terms:
            equivalents = aliases.get(term, {})
            relevant_terms = (term, *equivalents)
            if len(equivalents) > 1 or any(
                re.search(rf"(?<![\w-]){group_pattern(name)}(?![\w-])", sentence)
                for name in relevant_terms
                for sentence in exclusions
            ):
                continue
            prefix = ((anchor.ordinal, quote), source)
            if _recommends(recommendation, term):
                proofs.append(tuple(dict.fromkeys(prefix)))
            for alias, definitions in equivalents.items():
                if len(aliases[alias]) == 1 and _recommends(recommendation, alias):
                    proofs.extend(tuple(dict.fromkeys((*prefix, definition))) for definition in definitions)
    return list(dict.fromkeys(proofs))
