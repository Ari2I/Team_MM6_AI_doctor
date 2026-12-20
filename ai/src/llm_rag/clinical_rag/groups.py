"""Find possible group membership from the text of one guideline edition."""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterator

from .models import Block, GroupLink

_DASHES = str.maketrans("‐‑‒–—−", "------")
_FOOTNOTES = str.maketrans("", "", "*⁎∗†‡")
_TOKEN = re.compile(r"[\w]+")
_ABBR = r"[A-ZА-ЯЁ][A-ZА-ЯЁ0-9-]{1,14}"
_WORD = r"[\w]+(?:[ -][\w]+){0,8}"
_TERM = re.compile(rf"(?P<full>{_WORD})(?: \((?P<abbr>{_ABBR})\))?")
_ATC = re.compile(r"\b(?:атх|atc|[a-z]\d{2}[a-z0-9]*)\b", re.I)
_LIMITATION = re.compile(
    r"\b(?:не|кроме|исключая|исключени\w*|исключен\w*|в отличие от|"
    r"некоторые|только)\b",
    re.I,
)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?;])\s+")
_MEMBERSHIP = re.compile(
    r"\b(?:относ(?:ится|ятся)|принадлеж(?:ит|ат)) к (?:лекарственной )?группе\s*[:\-]?\s*"
    r"|\b(?:препарат\w*|представител\w*) (?:из )?группы\s*[:\-]?\s*"
    r"|\s+-\s+(?:лекарственная )?группа\s*[:\-]?\s*",
    re.I,
)
_MEMBERS = re.compile(
    r"\b(?:(?:в группу|к группе) (?P<before>.+?) "
    r"(?:входят|входит|относятся|относится)|"
    r"группа (?P<after>.+?) включа(?:ет|ют))\s*[:\-]?\s+(?P<items>.+)",
    re.I,
)
_DEFINITION = re.compile(rf"(?P<abbr>{_ABBR})\s+[-:]\s*(?P<full>{_WORD})")
_LISTED = re.compile(rf"^(?P<term>{_ABBR})\s*\((?P<items>[^()]*)\)\.?$")
_GROUP_LABEL = re.compile(r"^группа (?P<term>[^:]+):\s*(?P<items>.+)", re.I)
_NAMED_GROUP = re.compile(
    r"\b(?:эта|данная) группа(?: препаратов)? называется\s*[:\-]?\s*(?P<term>.+)",
    re.I,
)
_GROUP_REFERENCE = re.compile(r"\b(?:препарат\w* )?данной группы\b", re.I)


def _clean(text: str) -> str:
    # Drop superscript references before NFKC turns them into regular digits.
    text = text.translate(str.maketrans("", "", "¹²³⁰⁴⁵⁶⁷⁸⁹"))
    text = unicodedata.normalize("NFKC", text)
    return " ".join(text.translate(_DASHES).translate(_FOOTNOTES).split())


def _key(text: str) -> str:
    return _clean(text).casefold().replace("ё", "е")


def _word_pattern(word: str) -> str:
    literal = re.escape(word)
    if len(word) < 6 or not re.fullmatch(r"[а-я]+", word):
        return literal
    if word.endswith("а"):
        return rf"(?:{literal}|{re.escape(word[:-1])}(?:ы|е|у|ой|ою))"
    if word.endswith("я"):
        return rf"(?:{literal}|{re.escape(word[:-1])}(?:и|е|ю|ей|ею))"
    if re.search(r"[бвгджзклмнпрстфхцчшщ]$", word):
        return rf"{literal}(?:а|у|ом|е)?"
    return literal


def _name_pattern(inn: str) -> str | None:
    name = _key(inn)
    parts = re.split(r"\s*[+/]\s*", name)
    patterns = []
    for part in parts:
        words = _TOKEN.findall(part)
        if not words:
            return None
        patterns.append(r"[ -]+".join(_word_pattern(word) for word in words))
    return r"\s*[+/]\s*".join(patterns)


def mentions(text: str, inn: str) -> bool:
    """Match the whole INN with common case endings and composition separators."""
    pattern = _name_pattern(inn)
    if not pattern:
        return False
    text = _key(text)
    return any(
        not re.search(r"[+/]\s*$", text[: match.start()]) and not re.match(r"\s*[+/]", text[match.end() :])
        for match in re.finditer(rf"(?<![\w-]){pattern}(?![\w-])", text)
    )


def group_pattern(term: str) -> str:
    words = []
    for word in term.split():
        if word.endswith(("ые", "ие")):
            words.append(re.escape(word[:-1]) + r"[ех]")
        elif len(word) >= 5 and word.endswith(("ы", "и")):
            words.append(re.escape(word[:-1]) + rf"(?:{word[-1]}|ов|ей)")
        else:
            words.append(re.escape(word))
    return " ".join(words)


def _terms(text: str) -> tuple[str, ...]:
    text = text.strip(' .,:;«»"')
    match = _TERM.fullmatch(text)
    if not match or _ATC.search(text) or _LIMITATION.search(text):
        return ()
    full, abbr = match.group("full", "abbr")
    return (full, abbr) if abbr else (full,)


def _membership_candidates(text: str, name_pattern: str) -> Iterator[tuple[str, ...]]:
    for match in _MEMBERSHIP.finditer(text):
        subject = _key(text[: match.start()]).strip(' ,«»"')
        if re.fullmatch(rf"(?:(?:препарат|мнн) )?{name_pattern}", subject):
            yield _terms(text[match.end() :])
    members = _MEMBERS.search(text)
    label = _GROUP_LABEL.search(text) or _LISTED.fullmatch(text)
    if members:
        term, items = members.group("before") or members.group("after"), members.group("items")
    elif label:
        term, items = label.group("term", "items")
    else:
        return
    names = re.split(r"\s*[,]\s*|\s+(?:и|или)\s+", _key(items).rstrip("."))
    if any(re.fullmatch(name_pattern, name.strip(' «»"')) for name in names):
        yield _terms(term)


def _definition(text: str, *, exact: bool = False) -> tuple[str, str] | None:
    text = text.rstrip(".")
    match = _DEFINITION.fullmatch(text) if exact else _DEFINITION.match(text)
    if not match and not (_MEMBERSHIP.search(text) or _MEMBERS.match(text)):
        match = _TERM.fullmatch(text)
    if not match or not match["abbr"]:
        return None
    full, abbr = match.group("full", "abbr")
    if _ATC.search(full) or _LIMITATION.search(full) or " " not in full:
        return None
    return full, abbr


def find_groups(blocks: list[Block], inn: str) -> list[GroupLink]:
    """Return candidate terms and block ordinals for use in further retrieval."""
    if len({block.edition for block in blocks}) > 1:
        raise ValueError("Group recognition requires blocks from one edition")
    name_pattern = _name_pattern(inn)
    if name_pattern is None:
        return []
    aliases: dict[str, set[tuple[str, int]]] = defaultdict(set)
    links: set[GroupLink] = set()
    for block in blocks:
        text = _clean(block.search_text or block.text)
        definition = _definition(text)
        if definition:
            full, abbr = definition
            aliases[_key(abbr)].add((full, block.ordinal))
            aliases[_key(full)].add((abbr, block.ordinal))
        sentences = _SENTENCE_BREAK.split(text)
        for index, sentence in enumerate(sentences):
            if _LIMITATION.search(sentence):
                continue
            for terms in _membership_candidates(sentence, name_pattern):
                links.update(GroupLink(term, (block.ordinal,), "explicit") for term in terms)
            named = _NAMED_GROUP.search(sentence)
            following = sentences[index + 1 : index + 3]
            if (
                named
                and len(following) == 2
                and mentions(following[0], inn)
                and _GROUP_REFERENCE.search(following[1])
                and not any(_LIMITATION.search(item) for item in following)
            ):
                for term in _terms(named.group("term")):
                    links.add(GroupLink(term, (block.ordinal,), "context"))

    results: set[GroupLink] = set()
    for link in links:
        definitions = aliases.get(_key(link.term), set())
        if len({_key(term) for term, _ in definitions}) > 1:
            results.add(GroupLink(link.term, link.proof, "context"))
            continue
        results.add(link)
        for term, ordinal in definitions:
            reverse = aliases[_key(term)]
            if len({_key(alias) for alias, _ in reverse}) == 1:
                proof = tuple(sorted({*link.proof, ordinal}))
                results.add(GroupLink(term, proof, link.kind))
    return sorted(results, key=lambda link: (link.kind != "explicit", link.proof, _key(link.term), link.term))
