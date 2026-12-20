from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import pytest

from llm_rag.clinical_rag import role_pilot as pilot
from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.retriever import Retrieval
from llm_rag.integration_contracts import IntegrationDiagnosis, IntegrationPurchase
from llm_rag.network_policy import NetworkPolicy
from llm_rag.providers.base import ProviderError


edition = pilot.Edition("123_4", "Синдром", ("Z00",), "Взрослые", True, "digest", Path("test"))
blocks = (
    Block(edition.key, 3, "Лечение", "абз. 1", "Рекомендуется тестол."),
    Block(edition.key, 7, "Лечение", "абз. 2", "Для контроля симптомов."),
)
pack = pilot.EvidencePack(edition, "Тестол", blocks, False)
diagnosis = IntegrationDiagnosis(
    diagnosis_id="private-id",
    name="Синдром с уточнением",
    icd10="Z00.1",
    recommendation_edition=edition.key,
    conditions=dict(age_years="23", pregnant=False, severity="лёгкая", purpose="контроль"),
)
purchase = IntegrationPurchase(item_id="drug", name="Торговая марка")
answer = dict(category="А", refs=["b3"], conditions=[], reason="Прямое назначение.")


def test_separate_public_and_private_assessments(monkeypatch):
    reg = SimpleNamespace(resolve=lambda *_: SimpleNamespace(mnn="Тестол"))
    index = SimpleNamespace(blocks=lambda key: blocks)
    monkeypatch.setattr(
        pilot,
        "retrieve",
        lambda *a, **k: Retrieval(
            edition.key,
            f"{pilot.PARSER_VERSION}:eligible:{edition.digest}",
            "Тестол",
            "CANDIDATES",
            direct_count=1,
        ),
    )
    current = pilot.prepare_pack(index, {edition.key: edition}, reg, diagnosis, purchase)
    assert current.inn == pack.inn
    calls = []

    def complete(payload, prompt, schema):
        assert payload["diagnosis"] == edition.title and payload["inn"] == "Тестол"
        assert set(payload) == {"diagnosis", "inn", "fragments"}
        assert "уточнением" not in str(payload)
        assert "Торговая" not in str(payload)
        assert prompt == pilot.PUBLIC_PROMPT
        calls.append(payload)
        return answer

    provider = SimpleNamespace(
        network_policy=NetworkPolicy(("Синдром",), ("Тестол",)), complete_json=complete
    )
    public = current.public_vote(provider)
    assert public["role_candidate"] == "А" and public["case_candidate"] is None
    assert public["requires_review"] and public["citations"][0]["text"] == blocks[0].text
    provider.network_policy = NetworkPolicy()
    with pytest.raises(ProviderError):
        current.public_vote(provider)

    def private(task, prompt, schema):
        assert prompt == pilot.CASE_PROMPT
        assert "private-id" not in task
        assert all(w in task for w in ("уточнением", "23", "лёгкая", "контроль", '"pregnant": false', "b3"))
        return dict(answer, category="Б")

    result = current.local_vote(diagnosis, local_reader=private)
    assert result["case_candidate"] == "Б" and result["role_candidate"] is None
    assert result["requires_review"] and result["public_hash"] == public["public_hash"]
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("refs", "incomplete", "flag"),
    [
        (["b3", "b2"], False, "UNKNOWN_REFERENCE"),
        (["b7"], False, "NO_CITED_INN"),
        (["b3"], True, "INCOMPLETE_CONTEXT"),
    ],
)
def test_untraceable_vote_visible_but_no_candidate(refs, incomplete, flag):
    result = replace(pack, incomplete=incomplete).inspect(dict(answer, refs=refs), case=True)
    assert result["model_vote"]["category"] == "А"
    assert result["case_candidate"] is None and flag in result["flags"]


def test_workbook_reuses_only_public_result(monkeypatch, tmp_path):
    request = pilot.IntegrationRequest(
        schema_version="integration-request.1",
        request_id="synthetic",
        purchases=[purchase],
        diagnoses=[
            diagnosis,
            diagnosis.model_copy(update={"diagnosis_id": "other", "name": "Другая история"}),
        ],
        links=[dict(diagnosis_id=i, item_id=purchase.item_id) for i in ("private-id", "other")],
    )
    (tmp_path / "links.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pilot, "current", lambda *_: (tmp_path, dict(registry="r", model="v")))
    monkeypatch.setattr(pilot, "catalog", lambda *_: {edition.key: edition})
    monkeypatch.setattr(pilot, "RegistryIndex", lambda reg: reg)
    monkeypatch.setattr(pilot, "ClinicalIndex", lambda *a, **k: nullcontext())
    monkeypatch.setattr(pilot, "Dense", lambda *a, **k: SimpleNamespace(version="v", close=lambda: None))
    monkeypatch.setattr(pilot, "prepare_pack", lambda *a, **k: pack)
    calls = []
    provider = SimpleNamespace(
        network_policy=NetworkPolicy(("Синдром",), ("Тестол",)),
        complete_json=lambda *args: calls.append(args) or answer,
    )

    def reader(task, *_):
        if "Другая история" in task:
            return dict(answer, category="СВЕРКА", refs=[])
        return answer

    rows = pilot.pilot_request(
        request,
        SimpleNamespace(version="r"),
        root=tmp_path,
        cfg={},
        public_provider=provider,
        local_reader=reader,
    )
    assert len(calls) == 1 and len(rows) == 2
    assert [r["case"]["case_candidate"] for r in rows] == ["А", None]
    assert all(r["public"]["case_candidate"] is None and r["requires_review"] for r in rows)


def test_recheck_code_before_private_read():
    other = diagnosis.model_copy(update={"icd10": "Z01"})
    with pytest.raises(ValueError, match="ICD_MISMATCH"):
        pack.local_vote(other, local_reader=lambda *_: pytest.fail("wrong source"))
    manual = pack.inspect(dict(answer, category="СВЕРКА", refs=[]), case=True)
    assert manual["case_candidate"] is None and not manual["flags"]


def test_inn_conflict_stops_before_retrieval():
    reg = SimpleNamespace(resolve=lambda *_: SimpleNamespace(mnn="Тестол"))
    with pytest.raises(ValueError, match="INN_CONFLICT"):
        pilot.prepare_pack(
            None, {edition.key: edition}, reg, diagnosis, purchase.model_copy(update={"inn": "Другол"})
        )
