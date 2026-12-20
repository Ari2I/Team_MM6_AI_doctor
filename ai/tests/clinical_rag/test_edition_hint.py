from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from llm_rag.clinical_rag import bridge
from llm_rag.clinical_rag.application import Edition, MESSAGES


@pytest.mark.parametrize("requested", ["295_1", "295_1 arbitrary text", "٢٩٥_١", None])
def test_missing_edition_hint_stays_local(monkeypatch, tmp_path, requested):
    def edition(key, title="Мигрень", population="Взрослые, дети", codes=("G43",), active=True):
        return Edition(key, title, codes, population, active, "", tmp_path)

    editions = {
        candidate.key: candidate
        for candidate in (
            edition("295_2"),
            edition("295_3", title="Другое название"),
            edition("295_4", population="Дети"),
            edition("295_5", codes=("J45",)),
            edition("295_6", active=False),
            edition("296_2"),
        )
    }

    class Diagnosis(SimpleNamespace):
        def model_copy(self, *, update):
            return Diagnosis(**(vars(self) | update))

    diagnosis = Diagnosis(
        diagnosis_id="D1",
        name="Мигрень",
        icd10="G43.0" if requested else "A01",
        conditions=SimpleNamespace(recommendation_population="Взрослые"),
        recommendation_edition=requested,
    )
    purchase = SimpleNamespace(item_id="P1")
    link = SimpleNamespace(item_id="P1", diagnosis_id="D1")
    request = SimpleNamespace(diagnoses=[diagnosis], purchases=[purchase])
    registry = SimpleNamespace(version="registry")
    state = {"registry": registry.version, "model": "dense", "generation": "sample"}
    dense = SimpleNamespace(version="dense", model_id="dense", revision="1", dimension=1, close=lambda: None)
    (tmp_path / "dense.sqlite").touch()
    (tmp_path / "links.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(bridge, "catalog", lambda _: editions)
    monkeypatch.setattr(bridge, "RegistryIndex", lambda _: None)
    monkeypatch.setattr(bridge, "Dense", lambda *_, **__: dense)
    monkeypatch.setattr(
        bridge, "ClinicalIndex", lambda *_, **__: nullcontext(SimpleNamespace(blocks=lambda _: ()))
    )
    monkeypatch.setattr(bridge, "retrieve", lambda *_, **__: pytest.fail("No replacement retrieval"))

    snapshot, issues, titles, prepared, _, actions = bridge.prepare_snapshot(
        request, registry, float("inf"), [link], (), tmp_path, None, (tmp_path, state)
    )

    key = "P1", "D1"
    assert issues == {key: "NEEDS_REVIEW"}
    assert not (snapshot.documents or titles or prepared)
    if requested == "295_1":
        assert actions[key] == (
            MESSAGES["EDITION_MISSING"] + " Запрошена редакция 295_1."
            " Название подтверждено для редакций 295_2."
            " Сверьте название вручную для редакций 295_3. Автозамена отключена."
        )
    else:
        assert actions[key] == MESSAGES["EDITION_MISSING"]
