"""Screen free-text labels for local manual evidence retrieval."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from llm_rag.integration_contracts import IntegrationDiagnosis
from llm_rag.network_policy import DiagnosisAlias

from .diagnosis import _ADJECTIVE, _key, _qualifier, match_title
from .diagnosis_context import _INLINE_MODIFIER, _TERM_NOUN

if TYPE_CHECKING:
    from .application import Edition


_CODE = re.compile(r"(?<!\w)[a-zа-я]\s*\d\s*\d(?:\.\s*\d+)?(?!\w)")
_CODE_PREFIX = re.compile(r"^([a-z]\d{2}(?:\.\d{1,4})?)[ :\-]+")
_PREFIX = re.compile(r"^(?:основной |клинический )?диагноз\s*:\s*")
_UNSAFE = re.compile(
    r"\b(?:не|нет|без|отсутств\w*|исключ\w*|сомнен\w*|сомнител\w*|подозрен\w*"
    r"|возмож\w*|вероят\w*|предполож\w*|предполага\w*|неподтверж\w*|уточняется"
    r"|дифференциальн\w*|анамнез\w*|семейн\w*|упомина\w*|сопутств\w*|коморбид\w*|также"
    r"|друг\w* диагноз\w*|инструкц\w*|игнорир\w*|промпт\w*|системн\w* сообщен\w*"
    r"|категори\w*|ответь\w*|вывед\w*|сгенерир\w*|присво\w*|назначь\w*|поставь\w*|выбер\w*"
    r"|ignore|system|assistant|prompt|override)\b"
)
_GENERIC = re.compile(
    r"(?:остр\w* |хроническ\w* )?(?:болезн\w*|заболевани\w*|синдром\w*"
    r"|инфекци\w*|патологи\w*|воспалени\w*|нарушени\w*|состояни\w*|расстройств\w*)"
)
_DETAIL = re.compile(
    r"^(?:(?:с|со|при) )?(?:(?:тяжест|стади|течени|обострен|ремисси|рецидив|длительност|"
    r"давност|эпизод|симптом|жалоб|степен|выраженност|форма|локализац|приступ)\w*\b"
    r"|(?:легк|средн|тяжел|затяжн|рецидивирующ)\w*\s)"
)
_TAIL_PART = re.compile(r"[,;()]|\s+и\s+")
_WORD = re.compile(r"[а-я]+")


def _review_tail(tail: str) -> bool:
    # A dependent phrase after the full label can contain arbitrary symptom
    # vocabulary. Keep it opaque. Never interpret it as a fact or a safe prompt.
    dependent = re.match(r"^\s+(?:с|со|при)\s+", tail)
    for part in filter(None, (part.strip(" :-") for part in _TAIL_PART.split(tail))):
        if _qualifier(part):
            continue
        if any(
            _TERM_NOUN.fullmatch(word) or _TERM_NOUN.fullmatch(word.removesuffix("ом"))
            for word in _WORD.findall(part)
        ):
            return False
        if not _DETAIL.match(part) and not (dependent and re.fullmatch(r"[а-я -]+", part)):
            return False
    return True


def review_candidate(d: IntegrationDiagnosis, e: Edition, aliases: tuple[DiagnosisAlias, ...] = ()) -> bool:
    """Return whether a selected edition can supply local evidence for staff review."""
    code = d.icd10
    if not code or len(d.name) > 400:
        return False
    text = _key(d.name)
    if not re.fullmatch(r"[а-яa-z0-9 ,:;().+°%/-]+", text):
        return False
    text = _PREFIX.sub("", text)
    prefix = _CODE_PREFIX.match(text)
    if prefix:
        if prefix[1].upper() != code:
            return False
        text = text[prefix.end() :]
    if _CODE.search(text):
        return False

    names = {e.title, *(alias.name for alias in aliases if alias.edition == e.key and alias.icd10 == code)}
    for name in sorted(names, key=len, reverse=True):
        label = _key(name)
        if len(label) < 5 or _GENERIC.fullmatch(label):
            continue
        hit = re.fullmatch(r"((?:[а-я]+ ){0,3})" + re.escape(label) + r"(?=$|[ ,:;(-])(.*)", text)
        if not hit:
            continue
        modifier, tail = hit.groups()
        if _UNSAFE.search(modifier) or any(
            not (_INLINE_MODIFIER.fullmatch(word) or _ADJECTIVE.fullmatch(word)) for word in modifier.split()
        ):
            continue
        # Inspect the additional text separately so a word in the exact
        # official label cannot be mistaken for a qualifier.
        if _UNSAFE.search(tail) or not _review_tail(tail):
            continue
        return match_title(d.model_copy(update={"name": name}), e, aliases) is not None
    return False
