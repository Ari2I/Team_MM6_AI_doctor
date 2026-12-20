"""Provisional public treatment roles for locally matched, unparsed diagnoses."""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
import re

from ..ml2.classifier import Citation, ClassificationStatus, EvidenceFragment
from ..providers.base import ProviderError
from .diagnosis import _key, _names
from .diagnosis_review import _CODE, _GENERIC, _UNSAFE
from .groups import mentions
from .structure import _ADVICE
from .role_context import context_blocks
from .role_pilot import EvidencePack, PUBLIC_PROMPT, Vote

VERSION = "ml2-pro-role.1"
_POPULATION = re.compile(r" у (?:детей|взрослых|детей и взрослых|взрослых и детей)$")
_SUBJECT_CONFLICT = re.compile(
    r"\b(?:друг\w* диагноз\w*|отвергнут\w*|снят\w*|опровергнут\w*)\b"
    r"|(?:[.,;] *|\bдиагноз\s+)(?:исключен\w*|не подтвер[дж]\w*|под вопросом)\b"
)
_NEGATIVE = re.compile(
    r"\b(?:не\s+(?:рекоменду|рекомендован|показан|следует|назнача)|противопоказ|запрещ|нецелесообраз)", re.I
)
_SUPPORT = re.compile(
    r"\b(?:облегчени|уменьшени|снижени\w* (?:боли|выраженности)|купировани|профилактик|защит|"
    r"поддерживающ|вспомогательн|симптоматическ|сопроводительн|сопутствующ\w* терап|устранени)",
    re.I,
)
_OPTIONAL = re.compile(
    r"не доказан|не подтвержден|нет доказательств|опциональн|необязательн|по желанию", re.I
)


def fingerprint(parent):
    payload = [
        VERSION,
        parent,
        PUBLIC_PROMPT,
        Vote.model_json_schema(),
        _SUBJECT_CONFLICT.pattern,
        _NEGATIVE.pattern,
        _SUPPORT.pattern,
        _OPTIONAL.pattern,
    ]
    return VERSION, sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def has_subject(diagnosis, edition, aliases):
    """Проверить название в начале записи и исключить явное опровержение диагноза во всём тексте."""
    text = _key(diagnosis.name)
    if _CODE.search(text) or "?" in text or _SUBJECT_CONFLICT.search(text):
        return False
    first = re.split(r"[.;,\n]", text, maxsplit=1)[0].strip()
    if _UNSAFE.search(first):
        return False
    for name in _names(edition, diagnosis.icd10, aliases):
        term = _POPULATION.sub("", name)
        if not term or _GENERIC.fullmatch(term):
            continue
        if re.match(r"(?:[а-я-]+(?:ый|ий|ая|ое|ие|ые) ){0,3}" + re.escape(term) + r"(?![\w-])", first):
            return True
    return False


@dataclass(frozen=True)
class RoleRoute:
    pack: EvidencePack
    fragments: dict[str, EvidenceFragment]

    @classmethod
    def create(cls, result, edition, blocks, namespace):
        chosen, incomplete = context_blocks(result, blocks, max_chars=18000)
        if not chosen or incomplete:
            return None
        pack = EvidencePack(edition, result.inn, chosen, False)
        # Snapshot addresses are unique per local context. Pro sees only public ordinals.
        fragments = {}
        for f in pack.public()["fragments"]:
            ref = f["fragment_id"]
            local_id = sha256(f"role/{namespace}/{edition.digest}/{ref}".encode()).hexdigest()[:24]
            fragments[ref] = EvidenceFragment(**{**f, "fragment_id": local_id}, url=edition.url)
        return cls(pack, fragments)

    def evaluate(self, base, complete):
        try:
            raw = complete(PUBLIC_PROMPT, json.dumps(self.pack.public(), ensure_ascii=False))
            answer = self.pack.inspect(raw)
        except (ValueError, TypeError, KeyError, ProviderError) as exc:
            status = (
                ClassificationStatus.PROVIDER_ERROR
                if isinstance(exc, ProviderError)
                else ClassificationStatus.INVALID_RESPONSE
            )
            return replace(base, status=status, review_reason="Нет корректной оценки роли по КР.")
        vote = answer["model_vote"]
        category = answer["role_candidate"]
        quotes = []
        for ref in answer["citations"]:
            fragment = self.fragments[ref["fragment_id"]]
            quotes.append(
                Citation(
                    fragment.fragment_id,
                    fragment.source_id,
                    fragment.title,
                    fragment.version,
                    fragment.url,
                    fragment.location,
                    fragment.text,
                )
            )
        text = "\n".join(q.quote for q in quotes)
        reason = vote["reason"]
        sentences = re.split(r"(?<=[.!?])\s+|\n+", text)
        cautions = [s for s in sentences if _NEGATIVE.search(s)]
        direct = any(
            mentions(s, base.inn) and _ADVICE.search(s) and not _NEGATIVE.search(s) for s in sentences
        )
        conditions = [c for c in vote["conditions"] if c.strip()]
        if answer["flags"]:
            reason = "Модель не подтвердила ссылками роль указанного МНН."
        elif category and (
            _NEGATIVE.search(reason)
            or any(mentions(s, base.inn) for s in cautions)
            or (cautions and not direct)
        ):
            category = None
            reason = "В основании есть ограничение или отрицание назначения. Сверьте его область действия."
        elif category == "Б" and not _SUPPORT.search(text):
            category = None
            reason = "В цитатах не подтверждена вспомогательная цель назначения."
        elif category == "В" and not _OPTIONAL.search(text.casefold().replace("ё", "е")):
            category = None
            reason = "В цитатах нет явного основания для опциональности или недоказанной эффективности."
        if category and cautions:
            # A separate recommendation names the target. Leave other restrictions
            # visible without claiming to have resolved their clinical scope.
            conditions.extend("Уточните область ограничения. " + s for s in cautions)
        return replace(
            base,
            status=ClassificationStatus.PROPOSED if category else ClassificationStatus.NEEDS_REVIEW,
            citations=tuple(quotes),
            proposed_category=category,
            policy_version=VERSION,
            missing_context=("clinical_applicability",),
            conditions=tuple(dict.fromkeys(conditions)),
            review_reason=reason,
        )
