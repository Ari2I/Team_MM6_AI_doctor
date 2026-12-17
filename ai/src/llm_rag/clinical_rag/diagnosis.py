"""Conservative local matching after edition, ICD and population selection."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING
from unicodedata import normalize

from llm_rag.integration_contracts import IntegrationDiagnosis
from llm_rag.network_policy import DiagnosisAlias
from .models import Block

if TYPE_CHECKING:
    from .application import Edition


_DASH = re.compile(r"\s*[-‐‑–—]\s*")
_CODE_PREFIX = re.compile(r"^([a-z]\d{2}(?:\.\d{1,4})?)(?=[:\s])[:\s]+")
# An official title may itself contain a limitation. Parenthesised text only
# stands alone if the title explicitly defines the corresponding abbreviation.
_ABBREVIATION = re.compile(r"([^()]+?)\s*\(([А-ЯЁA-Z]{2,12})\)")
# Closed set of local context words. A symptom keyword anywhere in an
# arbitrary clause would let "symptom + another diagnosis" pass unchecked.
# Matching these words does not promote them to structured patient facts.
_ATTRIBUTE = re.compile(
    r"приступ(?:а|ов|ы)?|течени[ея]|эпизод[аы]?|степен[ьи]|тяжест[ьи]|стади[яи]|форм[аы]"
    r"|каш(?:ель|лем|ля)|мокрот(?:а|ы|ой|у)|отека?|дыха(?:ть|ни[ея])|заложенност[ьи]"
    r"|симптом(?:ы|ов)?|бол[ьи]|лихорадк[аи]|противопоказани[яй]|неэффективност[ьи]"
    r"|обострени[ея]|рецидив[аы]?|ремисси[яи]|длительность|д(?:ень|ня|ней)|недел[ьи]|сут(?:ок|ки)"
    r"|неэффективн(?:ы|а|о|ый)|анальгетик(?:и|ов)|антибиотик(?:и|ов)|терапии|лечения"
    r"|секрета?|слиз[ьи]|выделени[яй]|насморка?|риноре[ия]|осиплост[ьи]"
    r"|обструкци[яию]|обструкцией|отечност[ьи]|отхождени[ея]|откашливани[ея]|отделени[ея]"
    r"|слизистая|носоглотк[аи]|горло|терапи[яю]|лечени[ея]"
    r"|заложен|отделяем(?:ое|ого)|выделение|дискомфорта?|температур[аы]|жара?"
)
_MODIFIERS = frozenset(
    """
    с со к на в от для при до после по из во
    заболевания болезни начала жалоб уже более менее i ii iii iv
    клинически раз обострением впервые основная выражены
    отделением отхождением носа нос носом горле голове животе
    врач врача врачом других препараты препаратов первой линии ранее помогли нпвп эффекта эффект
    терапия лечение цель нужна требуется снятие удаление облегчение купирование
    уменьшение облегчить купировать уменьшить снять профилактика профилактики осложнений
    отделяется отходит скудно плохо трудно откашливается отделить вывести откашлять
    мешает спать сон нарушение нарушено отсутствие затруднение затруднено
    ходов пазухах лице глотке кратковременно курс курсом терапию разжижение
    разжижения разжижить выведение выведения облегчения уменьшения устранение устранения
    откашливанием
    назначил назначена назначено назначены рекомендована рекомендовано рекомендовал рекомендованы
    назначению назначение рекомендации назначением согласно указанию показана показано
    """.split()
)
# Bound inflection-like modifiers to simple words, and only before a known
# attribute. A trailing name, denial or additional clause must be rejected.
_ADJECTIVE = re.compile(r"[а-я]{3,30}(?:ый|ий|ая|ое|ой|ым|ие|ые|ого|ых)")
_NEGATIVE_DETAIL = re.compile(
    r"(?:нет|без) (?:известных )?противопоказаний(?: к (?:лекарствам|лечению|терапии))?"
    r"|противопоказания(?: к [а-я-]+(?:ам|ю))? (?:отсутствуют|исключены|не (?:выявлены|известны|указаны))"
    r"|(?:отсутствие|нет) (?:эффекта|боли|рецидивов|осложнений|противопоказаний)"
    r"|(?:неэффективность|без эффекта от) (?:других |обычных )?(?:анальгетиков|нпвп|терапии)"
    r"|(?:анальгетики|нпвп|препараты первой линии) (?:без эффекта|не помогают)"
    r"|(?:другие |обычные )?(?:анальгетики|нпвп|препараты первой линии) не помогли"
    r"|без (?:эффекта|боли|рецидивов|осложнений)"
    r"|(?:аллергии|непереносимости) на [а-я-]+ (?:нет|не отмечено|не выявлено)"
    r"|(?:аллергия|непереносимость) на [а-я-]+ (?:отсутствует|исключена|не выявлена)"
)
_MEASUREMENT = re.compile(
    r"(?:температура(?: тела)? )?[34]\d(?:[.,]\d)?\s*°\s*[сc]?"
    r"|(?:болен|болеет|длительность|давность|продолжительность) [0-9]{1,3} (?:дн\.?|сут\.?|нед\.?)"
    r"|(?:[а-яa-z]{2,12}[- ])?(?:экспресс-)?тест(?: (?:на )?[а-яa-z-]{2,16})? (?:\+|-|положительный|отрицательный)"
    r"|(?:положительный|отрицательный) (?:экспресс-)?тест (?:на )?[а-яa-z-]{2,16}"
    r"|[а-яa-z]{2,12} (?:положительный|отрицательный|подтвержден[ао]?|выявлен[ао]?) (?:экспресс-)?тест(?:ом)?"
    r"|(?:болен|болеет|длительность|давность|продолжительность|симптомы|возраст) \d{1,3} "
    r"(?:ч\.?|д\.?|дней|часа|часов|суток|дня|день|месяцев|недель)"
)


def _qualifier(text: str) -> bool:
    parts = text.split(" и ")
    if re.search(r"\b(?:исключенн\w*|сомнительн\w*|неподтвержденн\w*|предполагаем\w*|возможн\w*)\b", text):
        return False
    if len(parts) == 2 and _ADJECTIVE.fullmatch(parts[0]):
        # A pair of coordinated adjectives can share a final attribute.
        adjective, sep, noun = parts[1].partition(" ")
        return bool(sep and _ADJECTIVE.fullmatch(adjective) and _ATTRIBUTE.fullmatch(noun))
    return len(parts) <= 3 and all(_simple_part(p) for p in parts)


def _simple_part(text: str) -> bool:
    if _NEGATIVE_DETAIL.fullmatch(text) or _MEASUREMENT.fullmatch(text):
        return True
    words = text.split()
    if not 0 < len(words) <= 8 or not any(_ATTRIBUTE.fullmatch(w) for w in words):
        return False
    for i, word in enumerate(words):
        if _ATTRIBUTE.fullmatch(word) or word in _MODIFIERS or re.fullmatch(r"[0-9]{1,3}", word):
            continue
        if _ADJECTIVE.fullmatch(word) and any(_ATTRIBUTE.fullmatch(w) for w in words[i + 1 :]):
            continue
        return False
    return True


def _key(text: str) -> str:
    text = normalize("NFC", text).casefold().replace("ё", "е")
    return _DASH.sub("-", " ".join(text.split())).removesuffix(".").rstrip()


def _names(edition: Edition, code: str, aliases: tuple[DiagnosisAlias, ...]) -> set[str]:
    official = _key(edition.title)
    names = {official}
    match = _ABBREVIATION.fullmatch(edition.title)
    if match:
        name, abbreviation = match.groups()
        initials = "".join(word[0] for word in name.split())
        if _key(initials) == _key(abbreviation):
            names.update((_key(name), _key(abbreviation)))
    course, _, noun = official.partition(" ")
    for alias in aliases:
        if alias.edition != edition.key or alias.icd10 != code:
            continue
        name = _key(alias.name)
        if not name or ";" in name:
            continue
        names.add(name)
        # Preserve a course qualifier only when it is explicit in the
        # edition heading and the code-specific term ends in the same noun.
        if re.fullmatch(r"(?:остр|хроническ)(?:ый|ий|ая|ое)", course) and not re.match(
            r"(?:остр|хроническ)", name
        ):
            subject = noun.partition(" ")[0]
            if name.endswith(" " + subject) and re.fullmatch(r"[а-я-]+ [а-я-]+", name):
                names.add(course + " " + name)
    return names


def match_title(d: IntegrationDiagnosis, e: Edition, aliases: tuple[DiagnosisAlias, ...] = ()) -> str | None:
    """Return only the selected source's title. Call choose() first for age and ambiguity."""
    code = d.icd10
    if not code or not e.active or (d.recommendation_edition and d.recommendation_edition != e.key):
        return None
    if not {code, code.partition(".")[0]}.intersection(e.codes):
        return None
    if e.population not in ("Взрослые, дети", d.conditions.recommendation_population):
        return None

    text = _key(d.name)
    prefix = _CODE_PREFIX.match(text)
    if prefix:
        if prefix[1].upper() != code:
            return None
        text = text[prefix.end() :]

    names = _names(e, code, aliases)
    if text == _key(e.title):
        return e.title
    if "?" in text or not text:
        return None
    head, *details = [part.strip().removesuffix(".") for part in text.split(";")]
    if any(part and not _qualifier(part) for part in details):
        return None
    if not head:
        return None
    if head in names:
        return e.title
    for name in names:
        tail = head.removeprefix(name)
        if tail != head and tail.startswith((",", "-", ":", " ")) and _qualifier(tail[1:].strip()):
            return e.title
    return None


_CODE_NAME = re.compile(
    r"(?:[-•]\s*)?([A-ZАВЕКМНОРСТУХ]\d{2}(?:\.\d{1,4})?)(?:\s*[-–—:]\s*|\s+)([^;\n]{3,160})"
)
_CODE_LETTERS = str.maketrans("АВЕКМНОРСТУХ", "ABEKMHOPCTYX")
_CODING = re.compile(r"^1\.4(?:\.|\s|$)")
_LIST_ITEM = re.compile(r"[-‐‑–—•·]\s+\S")


def coding_aliases(blocks: Iterable[Block], edition: Edition) -> Iterator[DiagnosisAlias]:
    """Only explicit code → name entries from the selected guideline's coding section."""
    coding = [
        block
        for block in blocks
        if block.edition == edition.key
        and _CODING.match(block.section)
        and "кодирован" in block.section.casefold()
    ]
    for i, block in enumerate(coding):
        match = _CODE_NAME.fullmatch(block.text.strip())
        if not match:
            continue
        code = match[1].translate(_CODE_LETTERS)
        name = match[2].strip().rstrip(".")
        if not {code, code.partition(".")[0]}.intersection(edition.codes):
            continue
        if not name or not name[0].isalpha() or re.search(r"\b[A-ZА-Я]\d{2}", name):
            continue
        # A bracketed literal alternative is common in the ICD coding section.
        alternative = re.fullmatch(r"([^\[\]]+?)\s+\[([а-яёА-ЯЁ -]{4,80})\]", name)
        for label in alternative.groups() if alternative else (name,):
            if len(label.strip()) >= 3:
                yield DiagnosisAlias(icd10=code, edition=edition.key, name=label.strip())
        # Some ICD entries repeat the base name as a literal heading over
        # included variants. Require the exact heading and its adjacent list
        # under the same code. Never infer the shortened name from the code
        # description alone or assign the list entries to other codes.
        following = coding[i + 1 : i + 3]
        if len(following) != 2 or any(
            candidate.section != block.section
            or candidate.table_id
            or candidate.ordinal != block.ordinal + offset
            for offset, candidate in enumerate(following, start=1)
        ):
            continue
        heading, item = following
        stem, _, qualifier = _key(name).rpartition(" ")
        literal = heading.text.strip().removesuffix(":").strip()
        if (
            not block.table_id
            and stem
            and qualifier in {"неуточненный", "неуточненная", "неуточненное", "неуточненные"}
            and heading.text.rstrip().endswith(":")
            and _key(literal) == stem
            and _LIST_ITEM.match(item.text.strip())
        ):
            yield DiagnosisAlias(icd10=code, edition=edition.key, name=literal)
