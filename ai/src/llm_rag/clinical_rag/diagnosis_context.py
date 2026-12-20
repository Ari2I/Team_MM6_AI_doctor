"""Separate unstructured clinical qualifiers from a verified diagnosis name."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from llm_rag.integration_contracts import IntegrationDiagnosis
from llm_rag.network_policy import DiagnosisAlias

from .diagnosis import _CODE_PREFIX, _key, _names, _qualifier, match_title

if TYPE_CHECKING:
    from .application import Edition


_INLINE_MODIFIER = re.compile(
    r"(?:неосложненн|осложненн|вирусн|бактериальн|аллергическ|"
    r"рецидивирующ|двусторонн|односторонн)(?:ый|ий|ая|яя|ое|ее|ые|ие)"
)
_DURATION = re.compile(
    r"(?:(?:длительность|давность|продолжительность)[: ]+)?"
    r"[1-9]\d{0,2} (?:день|дня|дней|сутки|суток|неделя|недели|недель|"
    r"час|часа|часов|месяц|месяца|месяцев)"
)
_NEGATION = re.compile(
    r"(?P<term>[а-я]{4,30}(?: [а-я]{4,30}){0,2}) "
    r"(?:нет|не выявлен[ао]?|отсутствует|отсутствуют|исключен[ао]?)"
)
_NEGATED_TERM = re.compile(r"[а-я]{4,30}(?: [а-я]{4,30}){0,2}")
_TERM_NOUN = re.compile(
    r"(?:[а-я]{3,}(?:ит|ит[ауеы]|оз|оз[ауеы]|ом[аыуе]|еми[яию]|опати[яию])"
    r"|болезн[ьи]|синдром[ауе]?|грипп[ауе]?)"
)
_NON_TERM = re.compile(r"\b(?:диагноз\w*|заболевани\w*|патологи\w*|сведени\w*|данн\w*|также|никак\w*)\b")
_TAIL_SEPARATOR = re.compile(r"[,‐‑–—:]|\s+-\s+")


@dataclass(frozen=True)
class DiagnosisContext:
    title: str
    qualifiers: tuple[str, ...] = ()


def parse_diagnosis(
    d: IntegrationDiagnosis, e: Edition, aliases: tuple[DiagnosisAlias, ...] = ()
) -> DiagnosisContext | None:
    """Keep accepted qualifiers as text for manual review, never as patient facts."""
    code = d.icd10
    if not code:
        return None

    raw = d.name.strip()
    prefix = _CODE_PREFIX.match(raw.casefold())
    if prefix:
        if prefix[1].upper() != code:
            return None
        raw = raw[prefix.end() :]

    names = _names(e, code, aliases)
    if _key(raw) in names:
        title = match_title(d, e, aliases)
        return DiagnosisContext(title) if title else None
    if "?" in raw:
        return None

    head, *details = (part.strip() for part in raw.split(";"))
    if not head or any(not part for part in details):
        return None
    for base, qualifiers in _base_candidates(head, names):
        if _key(base) not in names:
            continue
        if not all(_valid_detail(part, names) for part in details):
            continue
        title = match_title(d.model_copy(update={"name": base}), e, aliases)
        if title:
            return DiagnosisContext(title, (*qualifiers, *details))
    return None


def _base_candidates(head: str, names: set[str]) -> Iterator[tuple[str, tuple[str, ...]]]:
    yield head, ()
    for separator in (*_TAIL_SEPARATOR.finditer(head), *re.finditer(r"\s+", head)):
        base = head[: separator.start()].strip()
        tail = head[separator.end() :].strip()
        if not _valid_detail(tail, names):
            continue
        if _key(base) in names:
            yield base, (tail,)
        stripped, modifiers = _inline_modifiers(base)
        if modifiers:
            yield stripped, (*modifiers, tail)

    stripped, modifiers = _inline_modifiers(head)
    if modifiers:
        yield stripped, modifiers


def _inline_modifiers(text: str) -> tuple[str, tuple[str, ...]]:
    words = text.split()
    modifiers = tuple(word for word in words if _INLINE_MODIFIER.fullmatch(_key(word)))
    return " ".join(word for word in words if word not in modifiers), modifiers


def _valid_detail(part: str, names: set[str]) -> bool:
    text = _key(part)
    if _DURATION.fullmatch(text) or _qualifier(text):
        return True
    negation = _NEGATION.fullmatch(text)
    if negation:
        return _valid_negative_term(negation["term"], names)
    prefix, _, term = text.partition(" ")
    return prefix in {"нет", "без"} and _valid_negative_term(term, names)


def _valid_negative_term(term: str, names: set[str]) -> bool:
    if not _NEGATED_TERM.fullmatch(term) or _NON_TERM.search(term):
        return False
    if not any(_TERM_NOUN.fullmatch(word) for word in term.split()):
        return False
    # Compare conservative stem prefixes to catch ordinary case inflection
    # of the name or an alias. Shared stems also require manual reconciliation.
    stems = {word[:4] for name in names for word in re.findall(r"[а-я]{4,}", name)}
    return not any(word[:4] in stems for word in term.split())
