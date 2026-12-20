"""Exercise the reviewed decision path with fictional Excel and evidence inputs."""

from hashlib import sha256

import pytest
from openpyxl import Workbook

from llm_rag.clinical_decision import Catalog, analyze_reviewed, read_reviewed_card
from llm_rag.clinical_rag.application import facts
from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.indexer import PARSER_VERSION
from llm_rag.clinical_rag.parser import parse_edition
from llm_rag.clinical_rag.pro import select_packets
from llm_rag.clinical_rag.retriever import retrieve
from llm_rag.evidence_snapshot import EvidenceDocument, EvidenceSnapshot
from llm_rag.integration_excel import HEADERS, read_integration_card
from llm_rag.ml2.registry import RegistrySnapshot

DIAGNOSIS = "Учебное заболевание"
EDITION = "900001_1"
DATE = "2026-01-01"
TREATMENT = "для лечения заболевания"
RELIEF = "для облегчения боли"


def claim(
    inn,
    predicate="рекомендуется",
    goal=TREATMENT,
    *,
    action="recommend",
    target="drug",
    intent="disease_treatment",
    conditions=None,
    quote=None,
):
    return {
        "action": action,
        "target": target,
        "intent": intent,
        "passages": [{"quote": quote or f"{inn} {predicate} {goal}."}],
        "drug": {"text": inn, "evidence": 0},
        "predicate": {"text": predicate, "evidence": 0},
        "goal": {"text": goal, "evidence": 0},
        "conditions": conditions or [],
    }


def run_workflow(
    tmp_path, purchases, *, age=30, form="", dosage=None, declared=None, stage=None, purposes=None
):
    workbook = Workbook()
    workbook.remove(workbook.active)
    rows = {
        "Заявка": [["ID заявки", "DEMO"]],
        "Диагнозы": [["D", DIAGNOSIS, "X10", age]],
        "Покупки": [[f"P{i}", f"Марка{i}", dosage, 1, 1, "RUB"] for i in range(len(purchases))],
        "Связи": [[f"P{i}", "D"] for i in range(len(purchases))],
    }
    for name, sheet_rows in rows.items():
        sheet = workbook.create_sheet(name)
        sheet.append(HEADERS[name])
        for row in sheet_rows:
            sheet.append(row)
    if stage is not None:
        workbook["Диагнозы"]["E1"] = "Стадия"
        workbook["Диагнозы"]["E2"] = stage
    if purposes is not None:
        workbook["Связи"]["C1"] = "Цель назначения"
        for i, purpose in enumerate(purposes, 2):
            workbook["Связи"][f"C{i}"] = purpose
    path = tmp_path / "fictional.xlsx"
    workbook.save(path)
    workbook.close()
    if stage is not None or purposes is not None:
        request, local_facts = read_reviewed_card(path)
    else:
        request, local_facts = read_integration_card(path), None

    if declared:
        request.purchases[0].inn = declared
    registry = RegistrySnapshot(
        version="SYNTHETIC",
        as_of=DATE,
        registrations=[
            {
                "registration": f"FAKE{i}",
                "trade_name": f"Марка{i}",
                "mnn": inn,
                "form": form,
                "source": {
                    "title": "SYNTHETIC",
                    "url": "https://minzdrav.gov.ru/",
                    "version": "FAKE",
                    "location": "fixture",
                    "retrieved_at": DATE,
                    "quote": f"Марка{i} — {inn}",
                },
            }
            for i, (inn, _) in enumerate(purchases)
        ],
    )

    documents, sets = [], []
    for inn, statements in purchases:
        if not statements:
            continue
        paragraphs = "".join(f"<p>{item['passages'][0]['quote']}</p>" for item in statements)
        source = {
            "id": EDITION,
            "obj": {"sections": [{"title": "3. Лечение", "content": paragraphs}]},
        }
        with ClinicalIndex(":memory:") as index:
            index.replace(
                EDITION,
                PARSER_VERSION + ":eligible:" + sha256(paragraphs.encode()).hexdigest(),
                parse_edition(source),
            )
            retrieved = retrieve(index, EDITION, inn, extra=0)
        _, packets = select_packets(retrieved, DIAGNOSIS, facts(request.diagnoses[0]))
        fragments = [
            EvidenceDocument(
                **vars(fragment),
                diagnosis=DIAGNOSIS,
                inn=inn,
                required_context={"icd10": "X10"},
                retrieved_at=DATE + "T00:00:00Z",
            )
            for fragment in packets[0]
        ]
        documents.extend(fragments)
        reviewed = []
        for i, statement in enumerate(statements):
            quote = statement["passages"][0]["quote"]
            fragment = next(doc for doc in fragments if quote in doc.text)
            reviewed.append(
                {
                    **statement,
                    "id": f"s{i}",
                    "passages": [{"fragment_id": fragment.fragment_id, "quote": quote}],
                }
            )
        sets.append(
            {
                "source_id": fragments[0].source_id,
                "version": EDITION,
                "diagnosis": DIAGNOSIS,
                "icd10": "X10",
                "inn": inn,
                "complete": True,
                "statements": reviewed,
            }
        )

    evidence = EvidenceSnapshot(snapshot_version="FAKE", documents=documents)
    catalog = Catalog.model_validate(
        {
            "snapshot_version": evidence.snapshot_version,
            "snapshot_sha256": sha256(evidence.model_dump_json().encode()).hexdigest(),
            "sets": sets,
        }
    )
    result = analyze_reviewed(
        request, registry=registry, evidence=evidence, catalog=catalog, local_facts=local_facts
    )
    assert result.usage.calls == 0
    assert not result.unprocessed_pairs
    assert type(result).model_validate(result.model_dump()) == result
    return result


def test_three_categories_from_one_excel_card(tmp_path):
    a = claim("Моделин")
    b = claim("Макетин", goal=RELIEF, intent="symptom_relief")
    c = claim(
        "Шаблонин",
        "не доказана",
        action="no_effect",
        quote=f"Эффективность средства Шаблонин {TREATMENT} не доказана.",
    )
    result = run_workflow(tmp_path, [("Моделин", [a]), ("Макетин", [b]), ("Шаблонин", [c])])

    assert [pair.decision.proposed_category for pair in result.pairs] == ["А", "Б", "В"]
    for pair, statement in zip(result.pairs, [a, b, c], strict=True):
        assert pair.evidence_status == "VERIFIED"
        citation = next(c for c in pair.citations if c.quote == statement["passages"][0]["quote"])
        assert citation.version == EDITION
        assert citation.location


@pytest.mark.parametrize(
    "statements,age,reason",
    [
        pytest.param([], 30, "NO_EVIDENCE", id="no-evidence"),
        pytest.param(
            [
                claim(
                    "Моделин",
                    action="investigate",
                    target="investigation",
                    intent="unspecified",
                    quote=f"Перед назначением средства Моделин рекомендуется исследование {TREATMENT}.",
                )
            ],
            30,
            "NEEDS_REVIEW",
            id="investigation-is-the-object",
        ),
        pytest.param(
            [claim("Моделин", "не рекомендуется", action="restrict")], 30, "NEEDS_REVIEW", id="restriction"
        ),
        pytest.param(
            [
                claim(
                    "Моделин",
                    conditions=[[{"field": "age", "op": "ge", "value": "18", "evidence": 0}]],
                    quote=f"Моделин рекомендуется {TREATMENT} пациентам от 18 лет.",
                )
            ],
            None,
            "NEEDS_CONTEXT",
            id="missing-age",
        ),
        pytest.param(
            [claim("Моделин"), claim("Моделин", goal=RELIEF, intent="symptom_relief")],
            30,
            "CATEGORY_CONFLICT",
            id="conflicting-roles",
        ),
    ],
)
def test_review_when_category_cannot_be_assigned(tmp_path, statements, age, reason):
    result = run_workflow(tmp_path, [("Моделин", statements)], age=age)
    assert len(result.pairs) == 1
    assert result.pairs[0].decision.proposed_category is None
    assert result.pairs[0].decision.requires_review
    assert result.pairs[0].reasons == [reason]
    if reason == "NEEDS_CONTEXT":
        assert result.pairs[0].explanation.missing_context == ["age"]
        assert "возраст в годах" in result.pairs[0].explanation.comment


def test_explicit_mnn_conflict_cannot_be_overridden_by_the_review(tmp_path):
    result = run_workflow(tmp_path, [("Моделин", [claim("Моделин")])], declared="Иной препарат")
    pair = result.pairs[0]
    assert pair.decision.proposed_category is None and pair.evidence_status == "SOURCE_CONFLICT"
    assert "МНН заявки" in pair.explanation.comment


def test_final_form_veto_always_has_a_reason(tmp_path):
    result = run_workflow(tmp_path, [("Моделин", [claim("Моделин")])], form="10 мг", dosage="25 мг")
    pair = result.pairs[0]
    assert pair.decision.proposed_category is None and pair.explanation.category is None
    assert pair.reasons == ["NEEDS_REVIEW", "FORM_MISMATCH"]
    assert pair.explanation.ml2_status == "NEEDS_REVIEW"


def test_matching_age_in_alternative_does_not_require_more_facts(tmp_path):
    a = claim(
        "Моделин",
        conditions=[
            [{"field": "test", "value": "positive", "evidence": 0}],
            [{"field": "age", "op": "ge", "value": "18", "evidence": 0}],
        ],
        quote=f"При положительном тесте или у взрослых Моделин рекомендуется {TREATMENT}.",
    )
    pair = run_workflow(tmp_path, [("Моделин", [a])]).pairs[0]
    assert pair.decision.proposed_category == "А"
    assert not pair.explanation.missing_context
    assert [(c.status, c.source_cell) for c in pair.pro_grounds[0].conditions] == [("MET", "Диагнозы!D2")]


@pytest.mark.parametrize(
    ("stage", "status", "letter"), [(2, "MET", "А"), ("III", "NOT_MET", None), (None, "UNKNOWN", None)]
)
def test_stage_from_diagnosis_sheet(tmp_path, stage, status, letter):
    statement = claim(
        "Моделин",
        conditions=[[{"field": "stage", "value": "II", "evidence": 0}]],
        quote=f"При II стадии Моделин рекомендуется {TREATMENT}.",
    )
    pair = run_workflow(tmp_path, [("Моделин", [statement])], stage=stage).pairs[0]
    assert pair.decision.proposed_category == letter
    (check,) = pair.pro_grounds[0].conditions
    assert check.status == status
    assert check.source_cell == ("Диагнозы!E2" if stage is not None else None)


def test_purpose_separates_roles_without_crossing_purchase_boundaries(tmp_path):
    purchases = [
        (inn, [claim(inn), claim(inn, goal=RELIEF, intent="symptom_relief")])
        for inn in ("Моделин", "Макетин", "Эталонин")
    ]
    result = run_workflow(tmp_path, purchases, purposes=["купирование симптомов", "disease_treatment", None])
    assert [p.decision.proposed_category for p in result.pairs] == ["Б", "А", None]
    assert result.pairs[2].reasons == ["CATEGORY_CONFLICT"]
    for row, pair in enumerate(result.pairs[:2], 2):
        (check,) = pair.pro_grounds[0].conditions
        assert (check.status, check.source_cell) == ("MET", f"Связи!C{row}")
