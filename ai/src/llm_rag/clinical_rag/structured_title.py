"""Extract explicit facts from a narrowly matched, locally verified diagnosis."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from llm_rag.integration_contracts import IntegrationDiagnosis
from llm_rag.network_policy import DiagnosisAlias

from .diagnosis import _CODE_PREFIX, _key, _names, match_title
from .diagnosis_context import parse_diagnosis
from .diagnosis_review import review_candidate

if TYPE_CHECKING:
    from .application import Edition


_ADJECTIVES = (
    (re.compile(r"остр(ый|ая|ое|ые)"), "course", "acute"),
    (re.compile(r"хроническ(ий|ая|ое|ие)"), "course", "chronic"),
    (re.compile(r"осложненн(ый|ая|ое|ые)"), "complications", "true"),
    (re.compile(r"неосложненн(ый|ая|ое|ые)"), "complications", "false"),
)
_AGREEMENT = {"ый": "m", "ий": "m", "ая": "f", "ое": "n", "ые": "p", "ие": "p"}
_FEMALE = {"женщины", "женщин", "пациентки", "пациенток"}
_MALE = {"мужчины", "мужчин"}
_SINGULAR = {"женщины", "пациентки"}
_POPULATION = (
    r"у (?:(?P<pregnancy>(?:не)?беременн(?:ой|ых))(?: (?P<qualified>женщины?|пациент(?:ки|ок)))?"
    r"|(?P<person>женщины?|пациент(?:ки|ок)|мужчины?))"
)
_POPULATION_PREFIX = re.compile(_POPULATION + " ")
_POPULATION_SUFFIX = re.compile(" " + _POPULATION + "$")
_WORD = re.compile(r"[а-яa-z]+(?:-[а-яa-z]+)*")
_UNSUPPORTED_SCOPE = re.compile(
    r"(?:не|нет|без|или|либо|и|в|во|у|для|с|со|на|по|при|после|до|кроме|исключая"
    r"|предполагаем\w*|сомнительн\w*|неподтвержден\w*|исключен\w*|возможн\w*)"
)


def _label(text: str) -> tuple[str, dict[str, str]] | None:
    if not text or len(text) > 160:
        return None

    facts: dict[str, str] = {}
    population = _POPULATION_PREFIX.match(text) or _POPULATION_SUFFIX.search(text)
    if population:
        text = (text[: population.start()] + text[population.end() :]).strip()
        pregnancy = population["pregnancy"]
        person = population["qualified"] or population["person"]
        if pregnancy:
            if person and pregnancy.endswith("ой") != (person in _SINGULAR):
                return None
            facts["pregnant"] = "false" if pregnancy.startswith("не") else "true"
        if person in _FEMALE:
            facts["sex"] = "female"
        elif person in _MALE:
            facts["sex"] = "male"

    base = []
    agreement = None
    for word in text.split():
        if not _WORD.fullmatch(word) or any(_UNSUPPORTED_SCOPE.fullmatch(part) for part in word.split("-")):
            return None
        for pattern, field, value in _ADJECTIVES:
            modifier = pattern.fullmatch(word)
            if not modifier:
                continue
            form = _AGREEMENT[modifier[1]]
            if field in facts or (agreement and agreement != form):
                return None
            facts[field] = value
            agreement = form
            break
        else:
            base.append(word)

    return (" ".join(base), facts) if base else None


def _includes(facts: dict[str, str], required: dict[str, str]) -> bool:
    return all(facts.get(key) == value for key, value in required.items())


def structured_facts(
    d: IntegrationDiagnosis, e: Edition, aliases: tuple[DiagnosisAlias, ...] = ()
) -> dict[str, str] | None:
    """After choose(), accept a complete, verified local label or return None.

    Only the input label supplies facts. The official title may require some
    of those facts even when the disease name matches a code-specific alias.
    """
    code = d.icd10
    if not code or "\n" in d.name or "\r" in d.name:
        return None
    text = _key(d.name)
    prefix = _CODE_PREFIX.match(text)
    if prefix:
        if prefix[1].upper() != code:
            return None
        text = text[prefix.end() :]

    parsed = _label(text)
    if not parsed or not match_title(d.model_copy(update={"name": e.title}), e):
        return None
    base, facts = parsed
    pregnant = d.conditions.pregnant
    if pregnant is not None and "pregnant" in facts and facts["pregnant"] != str(pregnant).lower():
        return None

    official = _key(e.title)
    names = _names(e, code, ())
    # A parenthetical expansion can be dropped only if the existing title
    # matcher confirms it is the definition of the official abbreviation.
    heading, _, _ = official.partition(" (")
    title = _label(heading if heading in names else official)
    if not title or not _includes(facts, title[1]):
        return None
    candidates = names | {
        _key(alias.name) for alias in aliases if alias.edition == e.key and alias.icd10 == code
    }
    for name in candidates:
        candidate = _label(name)
        if candidate and candidate[0] == base and _includes(facts, candidate[1]):
            return facts
    return None


@dataclass(frozen=True)
class DiagnosisScope:
    title: str
    local: tuple[tuple[str, str], ...] | None
    manual: bool
    direct_only: bool

    def prepare(self, result, facts, max_packets=4):
        from .pro import select_packets

        result = replace(result, diagnosis_facts=self.local, require_direct_proof=self.direct_only)
        # New local modifiers must not change the public selection. They
        # are checked against the selected evidence after model extraction.
        query = dict(facts, diagnosis=self.title) if self.direct_only else facts
        return select_packets(result, self.title, query, max_packets, manual=self.manual)


def resolve_scope(d: IntegrationDiagnosis, e: Edition, aliases=()) -> DiagnosisScope | None:
    """One admission policy for the managed bridge and standalone application."""
    ordinary = match_title(d, e, aliases)
    extracted = structured_facts(d, e, aliases)
    if ordinary or extracted is not None:
        local = None if extracted is None else tuple(sorted(extracted.items()))
        return DiagnosisScope(e.title, local, manual=False, direct_only=not ordinary)
    if parse_diagnosis(d, e, aliases) or review_candidate(d, e, aliases):
        return DiagnosisScope(e.title, None, manual=True, direct_only=False)
    return None
