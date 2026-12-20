"""Проверка локального режима чтения Excel на синтетических карточках."""

import json
from dataclasses import replace
from decimal import Decimal

import pytest
from openpyxl import Workbook

from llm_rag.clinical_decision.intake import read_reviewed_card, read_reviewed_input
from llm_rag.integration_contracts import IntegrationRequest
from llm_rag.integration_excel import HEADERS, read_integration_card


@pytest.fixture
def card(tmp_path):
    book = Workbook()
    book.remove(book.active)
    for name, headers in HEADERS.items():
        book.create_sheet(name).append(headers)
    book["Заявка"].append(["ID заявки", "synthetic-intake"])
    book["Диагнозы"].append(["d1", "Диагноз один", "J45.0", 37])
    book["Диагнозы"].append(["d2", "Диагноз два", "J45.1", 37])
    book["Покупки"].append(["p1", "Препарат один", "5 мг", 2, 123.45, "RUB"])
    book["Покупки"].append(["p2", "Препарат два", None, 1, 25, "RUB"])
    book["Связи"].append(["p1", "d1"])
    book["Связи"].append(["p1", "d2"])
    book["Связи"].append(["p2", "d1"])
    yield book, tmp_path / "card.xlsx"
    book.close()


def test_facts_follow_diagnosis_and_purchase_pair(card):
    book, path = card
    for cell, value in {
        "E1": "Стадия",
        "F1": "Течение",
        "G1": "Осложнения",
        "H1": "Беременность",
        "E2": "II",
        "F2": "острое",
        "G2": "нет",
        "H2": "да",
        "F3": "хроническое",
    }.items():
        book["Диагнозы"][cell] = value
    book["Связи"]["C1"] = "Цель назначения"
    book["Связи"]["C2"] = "купирование симптомов"
    book.save(path)

    request, facts = read_reviewed_card(path)

    assert isinstance(request, IntegrationRequest)
    assert request.request_id == "synthetic-intake"
    assert request.diagnoses[0].name == "Диагноз один"
    purchase = request.purchases[0]
    assert (purchase.item_id, purchase.name, purchase.dosage) == ("p1", "Препарат один", "5 мг")
    assert purchase.quantity == Decimal("2")
    assert purchase.amount == Decimal("123.45")
    assert purchase.currency == "RUB"
    assert [(link.item_id, link.diagnosis_id) for link in request.links] == [
        ("p1", "d1"),
        ("p1", "d2"),
        ("p2", "d1"),
    ]

    shared = {
        "stage": "II",
        "course": "acute",
        "complications": "false",
        "pregnant": "true",
        "source.stage": "Диагнозы!E2",
        "source.course": "Диагнозы!F2",
        "source.complications": "Диагнозы!G2",
        "source.pregnant": "Диагнозы!H2",
    }
    one = facts.for_pair("p1", "d1")
    two = facts.for_pair("p2", "d1")
    other_diagnosis = facts.for_pair("p1", "d2")
    assert shared.items() <= one.items()
    assert shared.items() <= two.items()
    assert one["purpose"] == "symptom_relief"
    assert one["source.purpose"] == "Связи!C2"
    assert {"purpose", "source.purpose"}.isdisjoint(two)
    assert other_diagnosis["course"] == "chronic"
    assert other_diagnosis["source.course"] == "Диагнозы!F3"
    assert {
        "stage",
        "pregnant",
        "complications",
        "purpose",
        "source.stage",
        "source.pregnant",
        "source.complications",
        "source.purpose",
    }.isdisjoint(other_diagnosis)

    with pytest.raises(ValueError):
        read_integration_card(path)


def test_wrong_request_and_untrusted_context_are_rejected(card):
    book, path = card
    book.save(path)
    request, facts = read_reviewed_card(path)
    request.diagnoses[0].name = "Новый диагноз"
    with pytest.raises(ValueError, match="другой версии"):
        facts.check_request(request)
    with pytest.raises(ValueError, match="Недопустимое поле"):
        replace(facts, diagnoses={"d1": {"icd10": "X00"}})
    with pytest.raises(ValueError, match="ячейку"):
        replace(
            facts, links={("p1", "d1"): {"purpose": "disease_treatment", "source.purpose": "Диагнозы!D3"}}
        )


def test_local_input_round_trip_and_duplicate_detection(card):
    book, path = card
    book["Связи"]["C1"] = "Цель назначения"
    book["Связи"]["C2"] = "защита органов"
    book.save(path)
    request, facts = read_reviewed_input(path)
    saved = path.with_suffix(".json")
    saved.write_text(request.model_dump_json(), encoding="utf-8")
    restored, empty = read_reviewed_input(saved)
    assert restored == request and not empty.links
    data = {"request": request.model_dump(mode="json"), "local_facts": facts.as_dict()}
    saved.write_text(json.dumps(data), encoding="utf-8")
    assert read_reviewed_input(saved) == (request, facts)
    data["local_facts"]["links"] *= 2
    saved.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="Повторная"):
        read_reviewed_input(saved)


def test_standard_card_remains_supported(card):
    book, path = card
    book.save(path)

    request, facts = read_reviewed_card(path)

    assert request == read_integration_card(path)
    assert not {"stage", "course", "complications", "pregnant", "purpose"}.intersection(
        facts.for_pair("p1", "d1")
    )


@pytest.mark.parametrize(
    ("header", "value"),
    [
        pytest.param("Стадия", "V", id="unknown-stage"),
        pytest.param("Осложнения", "неизвестно", id="invalid-boolean"),
        pytest.param("Беременность", "=TRUE()", id="formula"),
        pytest.param("Дополнительная колонка", "да", id="unexpected-column"),
    ],
)
def test_invalid_extension_is_rejected(card, header, value):
    book, path = card
    book["Диагнозы"]["E1"] = header
    book["Диагнозы"]["E2"] = value
    book.save(path)

    with pytest.raises(ValueError):
        read_reviewed_card(path)


def test_purpose_from_both_sheets_is_rejected(card):
    book, path = card
    book["Диагнозы"]["E1"] = "Цель назначения"
    book["Диагнозы"]["E2"] = "купирование симптомов"
    book["Связи"]["C1"] = "Цель назначения"
    book["Связи"]["C2"] = "купирование симптомов"
    book.save(path)

    with pytest.raises(ValueError):
        read_reviewed_card(path)
