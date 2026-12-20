"""Local applicability of a specific paragraph and its structural dependencies."""

from dataclasses import replace
import re

from .age_conditions import assess_age
from .clinical_conditions import assess_conditions
from .retriever import Retrieval
from .table_evidence import age_label
from .structure import _ITEM, heading_context, same_branch, structural_context

_LABELS = {
    "age": "возраст",
    "course": "течение заболевания",
    "stage": "стадия заболевания",
    "purpose": "цель назначения",
    "complications": "осложнения",
    "etiology": "этиология",
    "severity": "тяжесть",
    "test": "результат исследования",
    "regimen": "схема терапии",
    "negation": "наличие или отсутствие состояния",
    "pregnancy": "беременность",
    "restriction": "ограничение в связанном фрагменте",
    "condition": "дополнительное условие",
}
_STATUS = {"confirmed": "MET", "contradicted": "NOT_MET", "unknown": "UNKNOWN"}
_RESTRICTION = re.compile(
    r"\b(?:не\s+(?:рекоменд|назнач|следует|примен|показан)|противопоказ|избег|кроме|запрещ|исключени)", re.I
)
_ADVICE = re.compile(r"\b(?:рекоменду(?:ется|ются)|рекомендован[аоы]?|назнача(?:ют|ется)|следует)\b", re.I)
_FOLLOWUP = re.compile(r"^(?:только|ограничение|противопоказ|исключение|допускается только)\b", re.I)


_AGE_FOLLOWUP = re.compile(r"^(?:для |у )?(?:взросл\w*|детям|детей|реб[её]нк\w*)\b", re.I)
_HEADING_QUALIFIER = re.compile(
    r"\b(?:у |для )?пациент\w*\s+(?:с|без)\b"
    r"|\b(?:только|при наличии|при отсутствии|стади\w*)\b",
    re.I,
)
_UNRESOLVED = re.compile(r"\b(?:при условии|только при|если|в случае|исключительно при)\b", re.I)


def _scope(block, by_id, structures, headings):
    """Do not treat an unrelated recommendation in the same packet as a condition."""
    yield block
    for ordinal in headings.get(block.ordinal, ()):
        if ordinal in by_id:
            yield by_id[ordinal]
    if block.table_id:
        for i in block.context_ordinals:
            if i in by_id:
                yield by_id[i]
        return
    members = structures.get(block.ordinal, (block.ordinal,))
    for i in members:
        # Sibling alternatives can have different target populations.
        if i != block.ordinal and not (
            _ITEM.match(block.text.strip()) and _ITEM.match(by_id[i].text.strip())
        ):
            yield by_id[i]
    for i in (members[0] - 1, members[-1] + 1):
        neighbour = by_id.get(i)
        if not neighbour or neighbour.table_id or not same_branch(block, neighbour, headings) or i in structures:
            continue
        text = neighbour.text.strip()
        if (
            _FOLLOWUP.match(text)
            or (i < block.ordinal and text.endswith(":"))
            or (i > block.ordinal and not _ADVICE.search(text) and _AGE_FOLLOWUP.match(text))
        ):
            yield neighbour


def _checks(source, facts, *, section=False):
    text = source.section if section else source.text
    # A generated table context normally has separate addressed header cells.
    if not section and source.table_id and source.context and not source.context_ordinals:
        text += " " + source.context
    age = assess_age(text, facts)
    if age is not None:
        yield source.ordinal, "age", age
    conditions = assess_conditions(text, facts)
    for name, state in conditions:
        yield source.ordinal, name, state
    if not conditions and age is None and _UNRESOLVED.search(text):
        yield source.ordinal, "condition", "unknown"


def _heading_checks(text, facts, names):
    if (_UNRESOLVED.search(text) or _HEADING_QUALIFIER.search(text)) and (
        not names or re.search(r"\bстади\w*\b", text, re.I) and "stage" not in names
    ):
        yield "condition", "unknown"

    # A treatment purpose in the heading governs every recommendation below it.
    if re.search(r"\bпрофилактик\w*", text, re.I):
        purpose = facts.get("purpose", "").strip().casefold()
        if re.fullmatch(r"лечени\w*|терапи\w*", purpose):
            yield "purpose", "contradicted"
        else:
            level = re.search(r"\b(первичн|вторичн|третичн)\w*", text.casefold())
            required = rf"{level[1]}\w*\s+" if level else ""
            matched = re.fullmatch(required + r"профилактик\w*", purpose)
            yield "purpose", "confirmed" if matched else "unknown"


def conditions_for(blocks, facts, headings=None):
    by_id = {b.ordinal: b for b in blocks}
    ordered = sorted(by_id.values(), key=lambda b: b.ordinal)
    structures = structural_context(ordered)
    if headings is None:
        headings = heading_context(ordered)
    header_ordinals = {ordinal for parents in headings.values() for ordinal in parents}
    conditions = {i: tuple(_checks(b, facts)) for i, b in by_id.items()}
    for block in by_id.values():
        checks = [
            (block.ordinal, f"section.{name}", status)
            for _, name, status in _checks(block, facts, section=True)
        ]
        section_names = {name.removeprefix("section.") for _, name, _ in checks}
        checks.extend(
            (block.ordinal, f"section.{name}", status)
            for name, status in _heading_checks(block.section, facts, section_names)
        )
        for source in _scope(block, by_id, structures, headings):
            checks.extend(conditions[source.ordinal])
            if source.ordinal in header_ordinals:
                names = {name for _, name, _ in conditions[source.ordinal]}
                checks.extend(
                    (source.ordinal, name, status)
                    for name, status in _heading_checks(source.text, facts, names)
                )
            if source != block and _RESTRICTION.search(source.text):
                checks.append((source.ordinal, "restriction", "unknown"))
        yield block, tuple(dict.fromkeys(checks))


def rank_for_patient(result: Retrieval, facts: dict) -> Retrieval:
    """Rank complete bundles. Neither a low score nor a mismatch deletes a restriction."""
    if not result.hits:
        return result
    blocks = (b for h in result.hits for b in (h.block, *h.related))
    headings = dict(result.headings) or None
    by_id = {b.ordinal: checks for b, checks in conditions_for(blocks, facts, headings)}

    def priority(hit):
        statuses = {status for _, _, status in hit.checks}
        # Keep the original hybrid score as the stable final tie breaker.
        return (
            0
            if hit.reason == "direct"
            else 1
            if hit.reason == "anchor" or (hit.reason == "group" and not hit.weak_group)
            else 2,
            not hit.caution,
            "contradicted" in statuses,
            "лечени" not in hit.block.section.casefold(),
            "unknown" in statuses,
            not bool(statuses),
            not bool(_ADVICE.search(hit.block.text)),
        )

    hits = [replace(h, checks=by_id[h.block.ordinal]) for h in result.hits]
    return replace(result, hits=tuple(sorted(hits, key=priority)))


def local_claims(claims, packet, result, facts):
    """Add source-backed checks even when the model omitted a parent or table heading."""
    # The same paragraph can also occur as a neighbour in an unrelated
    # packet. Its parent conditions must not disappear in that occurrence.
    blocks = {b.ordinal: b for h in result.hits for b in (h.block, *h.related)}
    available = {(f.version, f.location, f.text) for f in packet}
    headings = dict(result.headings) or None
    linked = {(b.edition, b.locator): checks for b, checks in conditions_for(blocks.values(), facts, headings)}
    for claim in claims:
        if not claim.category or claim.action == "restrict":
            # Never weaken a restriction on the basis of a local heuristic.
            yield claim
            continue
        checks = list(claim.conditions)
        age_headers = set()
        if claim.grounding_reason == "TABLE":
            # "Возраст" names a column. Only skip it when the proven row
            # contains its own age value, checked below with the original text.
            locations = {c.location for c in claim.citations[:len(claim.proof_refs)]}
            for cell in blocks.values():
                if cell.locator in locations and cell.table_id and assess_age(cell.text, facts) is not None:
                    age_headers.update(
                        i for i in cell.context_ordinals
                        if i in blocks and blocks[i].column == cell.column and age_label(blocks[i])
                    )
        for citation in claim.citations:
            for ordinal, name, state in linked.get((citation.version, citation.location), ()):
                if ordinal in age_headers and name == "age":
                    continue
                source = blocks[ordinal]
                section = name.startswith("section.")
                name = name.removeprefix("section.")
                field = name if name in {"age", "severity"} else "other"
                visible = (source.edition, source.locator, source.text) in available
                if not visible:
                    state = "unknown"
                detail = (source.section if section else source.text) if visible else "условие отсутствует в пакете"
                condition = dict(
                    text=f"{_LABELS.get(name, name)} · {source.locator} · {detail}",
                    field=field,
                    status=_STATUS[state],
                    value=None,
                    source_cell=facts.get(f"source.{field}"),
                )
                if condition not in checks:
                    checks.append(condition)
        yield replace(claim, conditions=tuple(checks))


def review_conditions(result: Retrieval) -> str:
    messages = []
    for state, description in (
        ("contradicted", "Есть несовпадение с отдельными фрагментами"),
        ("unknown", "Требуют уточнения"),
    ):
        fields = {
            _LABELS.get(name.removeprefix("section."), name)
            for h in result.hits
            if h.reason == "direct"
            for _, name, status in h.checks
            if status == state
        }
        if fields:
            messages.append(f" {description} — {', '.join(sorted(fields))}.")
    return "".join(messages)
