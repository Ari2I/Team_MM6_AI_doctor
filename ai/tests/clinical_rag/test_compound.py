"""Exercise the same retrieval, packet and validation path as LivePro, using local replies."""

from dataclasses import replace
import json

import pytest

from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.engines import local_extract
from llm_rag.clinical_rag.indexer import PARSER_VERSION
from llm_rag.clinical_rag.parser import parse_edition
from llm_rag.clinical_rag.pro import evaluate, packets_for
from llm_rag.clinical_rag.report import card
from llm_rag.clinical_rag.retriever import retrieve
from llm_rag.integration_contracts import ProEvidenceGround

TITLE = "Учебное заболевание"
INN = "Тестонол"
ADVICE = "Рекомендуется назначение препаратов группы модельных средств для лечения заболевания."
MEMBER = "Тестонол относится к группе модельных средств."
COMMENT = "Комментарии: К группе модельных средств относится Тестонол."
GRADE = "Уровень убедительности рекомендаций С."


def source(*parts):
    html = "".join(p if p.startswith("<") else f"<p>{p}</p>" for p in parts)
    blocks = parse_edition({"id": "41_2", "obj": {"sections": [{"title": "3. Лечение", "content": html}]}})
    with ClinicalIndex(":memory:") as db:
        db.replace("41_2", f"{PARSER_VERSION}:eligible:hash", blocks)
        return retrieve(db, "41_2", INN, extra=0)


def reply(text, *, purpose="", restrict=None, **changes):
    def complete(system, payload):
        assert "PRIVATE" not in system + payload
        refs = {s["text"]: s["id"] for f in json.loads(payload)["fragments"] for s in f["sentences"]}
        if text not in refs:
            return {"claims": []}
        claim = dict(
            ref=refs[text], role="CORE_TREATMENT", action="recommend", category="А",
            purpose=purpose, conditions=[], target_ref=None, explanation="Предложение модели.",
        )
        claims = [claim | changes]
        if restrict:
            claims.append(dict(
                ref=refs[restrict], role="EXPLICITLY_NOT_RECOMMENDED", category=None, action="restrict",
                purpose="", conditions=[], target_ref=refs[MEMBER], explanation="Проверить ограничение.",
            ))
        return {"claims": claims}
    return complete


@pytest.mark.parametrize("text", [ADVICE, COMMENT])
def test_comment_both_directions_keep_parent_and_recompute_context(text):
    sample = source("<h2>Лечение у беременных</h2>", ADVICE, GRADE, COMMENT)
    for facts, expected, category in (({}, "UNKNOWN", None), ({"pregnant": "false"}, "NOT_MET", None),
                                      ({"pregnant": "true"}, "MET", "А")):
        result = evaluate(sample, TITLE, reply(text), context=facts, local_diagnosis="PRIVATE")
        ground = result.grounds[0]
        assert ground["grounding_reason"] == "COMMENT"
        assert ground["applicability"] == expected
        assert result.proposed_category == category
        assert [p["quote"] for p in ground["proof"]][0] == text
        assert {p["quote"] for p in ground["proof"]} == {ADVICE, COMMENT}
        assert len({p["ref"] for p in ground["proof"]}) == 2
        assert {c.quote for c in result.citations} == {ADVICE, COMMENT}


def test_group_proof_is_preserved_in_team_schema_and_cannot_cross_packets():
    sample = source(MEMBER, "Введение.", "Пояснение.", ADVICE)
    result = evaluate(sample, TITLE, reply(ADVICE), diagnostics=False)
    assert result.proposed_category == "А"
    assert ProEvidenceGround.model_validate(result.grounds[0]).grounded
    assert {c.quote for c in result.citations} == {ADVICE, MEMBER}
    (packet,) = packets_for(sample, TITLE)
    split = tuple((f,) for f in packet if f.text in {MEMBER, ADVICE})
    partial = evaluate(sample, TITLE, reply(ADVICE), prepared=split)
    assert len(split) == 2 and not partial.proposed_category
    assert not partial.grounds[0]["grounded"] and not partial.grounds[0]["proof"]


def test_restriction_on_membership_sentence_blocks_treatment_even_without_matching_purpose():
    restriction = "Не рекомендуется применять Тестонол."
    sample = source(MEMBER, ADVICE, restriction)
    result = evaluate(sample, TITLE, reply(ADVICE, purpose="для лечения заболевания", restrict=restriction))
    assert result.grounds[0]["grounding_reason"] == "GROUP"
    assert not result.proposed_category


@pytest.mark.parametrize("changes", [
    {"purpose": "недословная цель"},
    {"category": "Б"},
    {"action": "mention", "role": "MENTIONED_ONLY", "category": None},
])
def test_compound_evidence_cannot_repair_invalid_purpose_role_or_a_mention(changes):
    sample = source(ADVICE, GRADE, COMMENT)
    result = evaluate(sample, TITLE, reply(ADVICE, **changes))
    assert not result.proposed_category and not result.grounds[0]["proof"]


@pytest.mark.parametrize("field", ["version", "text", "source_id", "url", "location"])
def test_foreign_or_modified_source_is_blocked_before_completion(field):
    sample = source(ADVICE, GRADE, COMMENT)
    (packet,) = packets_for(sample, TITLE)
    forged = (replace(packet[0], **{field: "foreign"}), *packet[1:])
    result = evaluate(sample, TITLE, lambda *_: pytest.fail("unverified source"), prepared=(forged,))
    assert result.status == "SOURCE_ERROR" and not result.proposed_category


def test_table_is_one_proof_and_not_a_license_to_drop_age_cell():
    sample = source(
        "<table><tr><th>МНН</th><th>Рекомендация</th><th>Возраст</th></tr>"
        f"<tr><td>{INN}</td><td>Рекомендуется для лечения</td><td>Детям</td></tr>"
        "<tr><td>Альфанол</td><td>Рекомендуется для лечения</td><td>Взрослым</td></tr></table>"
    )
    (packet,) = packets_for(sample, TITLE)
    for age, expected in (("9", "А"), ("36", None)):
        result = evaluate(sample, TITLE, reply(INN), context={"age": age})
        assert result.proposed_category == expected
        proof = result.grounds[0]["proof"]
        assert len(proof) == 6 and proof[0]["quote"] == INN
        assert {p["quote"] for p in proof} == {
            INN, "МНН", "Рекомендация", "Возраст", "Детям", "Рекомендуется для лечения"
        }
    partial = tuple(f for f in packet if f.text != "Детям")
    result = evaluate(sample, TITLE, reply(INN), prepared=(partial,), context={"age": "36"})
    assert not result.proposed_category and result.grounds[0]["grounding_reason"] == "INCOMPLETE_TABLE"


def test_repeated_group_claim_cannot_borrow_a_definition_from_a_different_block():
    sample = source(MEMBER, "Вводное замечание.", ADVICE, "Ещё один раздел.", MEMBER)
    answer = evaluate(sample, TITLE, reply(ADVICE))
    assert answer.grounds[0]["grounding_reason"] == "AMBIGUOUS_EVIDENCE"
    assert not answer.proposed_category


@pytest.mark.parametrize("kind, parts", [
    ("COMMENT", (ADVICE, GRADE, COMMENT)),
    ("GROUP", ("Группа тестовые модуляторы включает Тестонол и Макетол.",
               "Введение.", "Пояснение.", "Рекомендуется применение тестовых модуляторов для лечения заболевания.")),
    ("TABLE", ("<table><tr><th>Препараты первой линии</th></tr><tr><td>Тестонол</td></tr></table>",)),
])
def test_local_extractor_proposes_only_verified_chains(kind, parts):
    sample = source(*parts)
    offline = evaluate(sample, TITLE, local_extract)
    assert offline.proposed_category == "А" and offline.grounds[0]["grounding_reason"] == kind
    assert len(offline.grounds[0]["proof"]) == 2
    empty = evaluate(sample, TITLE, lambda *_: {"claims": []})
    assert not empty.grounds and empty.proposed_category is None


def test_reference_table_cannot_prove_treatment_by_its_name_or_dose():
    sample = source("<table><tr><th>МНН</th><th>Дозировка</th></tr>"
                    "<tr><td>Тестонол</td><td>100 мг</td></tr></table>")
    result = evaluate(sample, TITLE, reply(INN))
    assert result.proposed_category is None and not result.grounds[0]["proof"]
    assert result.grounds[0]["grounding_reason"] == "REFERENCE_ROW"
    assert {c.quote for c in result.citations} == {"МНН", "Дозировка", INN, "100 мг"}
    assert evaluate(sample, TITLE, local_extract).proposed_category is None


def test_alias_chain_is_printable_and_all_quotes_keep_their_addresses():
    definition = "ТМС — тестовые модельные средства."
    membership = "К группе тестовые модельные средства относится Тестонол."
    treatment = "Для лечения заболевания рекомендуются ТМС."
    sample = source(definition, "Другой текст.", membership, "Введение.", "Пояснение.", treatment)
    answer = evaluate(sample, TITLE, reply(treatment))
    assert answer.proposed_category == "А"
    (ground,) = answer.grounds
    assert {p["quote"] for p in ground["proof"]} == {definition, membership, treatment}
    assert len({p["location"] for p in ground["proof"]}) == 3
    page = card(dict(
        category="А", inn=INN, groups=[], evidence=[vars(c) for c in answer.citations], grounds=[ground],
        item="I", diagnosis_id="D", amount=None, currency=None, purchase=INN, icd="X", diagnosis=TITLE,
        reason="test", status="PROPOSED", mentions=1, packets=1, candidates=[],
    ))
    assert "Назначение группы и подтверждение состава" in page
    assert all(page.count(t) == 1 for t in (definition, membership, treatment))


@pytest.mark.parametrize("evidence", [(MEMBER, ADVICE), (ADVICE, GRADE, COMMENT)])
def test_other_packet_cannot_hide_a_contradictory_membership(evidence):
    exclusion = "Тестонол не относится к группе модельных средств."
    sample = source(*evidence, "Прочее.", exclusion)
    fragments = {f.text: f for packet in packets_for(sample, TITLE) for f in packet}
    split = (tuple(fragments[t] for t in evidence), (fragments[exclusion],))
    answer = evaluate(sample, TITLE, reply(ADVICE), prepared=split)
    assert not answer.proposed_category and not answer.grounds[0]["grounded"]
