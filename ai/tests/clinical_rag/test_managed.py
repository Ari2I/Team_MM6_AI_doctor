from contextlib import closing
from types import SimpleNamespace as Record
import json

import pytest

from llm_rag.clinical_rag import sync, sources
from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.dense import Dense, chunks
from llm_rag.clinical_rag.lite import Lite, checked
from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.retriever import retrieve

CFG = {"RAG_CLINICAL_IDS": "295", "GIGACHAT_EMBEDDING_DIMENSION": "2"}
REG = Record(version="v1", registrations=[])


class Transport:
    def __init__(self):
        self.sent = []

    def embeddings(self, texts, model):
        self.sent.extend(texts)
        return Record(
            model=model,
            data=[
                Record(index=i, embedding=[1.0, int("цель" in t)])
                for i, t in reversed(list(enumerate(texts)))
            ],
        )

    def close(self):
        pass


def test_long_text_and_cache(tmp_path):
    client = Transport()
    b = Block("295_4", 1, "a", "b", "слово " * 2000 + "цель")
    assert len(list(chunks(b))) > 1
    with closing(Dense(tmp_path / "vectors", CFG, transport=client, batch=1)) as d:
        assert d.warm([b, b]) > 1
        assert d.warm([b]) == 0
        assert all(len(t.encode()) <= 3900 for t in client.sent)
        assert d.materialize([b])[1][1] > 0
        other = Block("295_4", 2, "a", "b", "new")
        with pytest.raises(ValueError):
            d.materialize([other])


def test_lite_proof_cache_and_negative(tmp_path):
    batch = [(3, "Фиктозол не относится к группе ААА.", ["фиктозол"])]
    answer = {"links": [{"ref": "1", "inn": "Фиктозол", "term": "ААА"}]}
    assert checked(batch, answer) == []
    for name in ("тройная схема лечения", "лечебная терапия", "ДАИ", "J05AX препараты"):
        assert not checked(
            [(1, "Фиктозол " + name, ["фиктозол"])], {"links": [dict(answer["links"][0], term=name)]}
        )
    calls = []

    def complete(data, *args):
        calls.append(data)
        return answer

    b = Block("295_4", 3, "a", "b", "Фиктозол относится к группе ААА.")
    with closing(Lite(tmp_path / "lite", {}, Record(complete_json=complete, close=lambda: None))) as l:
        for i in range(2):
            assert l.extract([b], {"фиктозол"}, "title") == ({"фиктозол": [["ААА", 3]]}, 1)
    assert len(calls) == 1 and set(calls[0]) == {"fragments"}


def test_neural_expansion_requires_literal_inn(tmp_path):
    rows = ["Фиктозол и ААА", "ААА нужны", "цель", "другой контекст"]
    blocks = [Block("295_4", i, "a", str(i), s) for i, s in enumerate(rows, 1)]
    with (
        ClinicalIndex(tmp_path / "db") as db,
        closing(Dense(tmp_path / "vectors", CFG, transport=Transport())) as dense,
    ):
        db.replace("295_4", sync.PARSER_VERSION + ":eligible:x", blocks)
        assert retrieve(db, "295_4", "Другозол", links=[("ААА", 1)], dense=dense).status == "NO_MENTION"
        dense.warm(blocks)
        result = retrieve(db, "295_4", "Фиктозол", extra=1, links=[("ААА", 1), ("цель", 3)], dense=dense)
        assert [g.kind for g in result.groups] == ["lite"]
        assert [(h.block.ordinal, h.reason) for h in result.hits if h.reason == "semantic"] == [
            (4, "semantic")
        ]
        assert any(h.block.ordinal == 2 and blocks[0] in h.related for h in result.hits)


def test_refresh_switch_and_failure(tmp_path, monkeypatch):
    client = Transport()
    monkeypatch.setattr(sync, "Dense", lambda p, c: Dense(p, c, transport=client))
    row = dict(id="295_4", name="КР", code=295, status=0, apply_status="Применяется", age=3)

    def fetch(op, **kw):
        if op == "GetJsonClinrecs":
            return [row]
        return dict(
            row,
            adult=True,
            child=True,
            mkb="G43",
            obj={"sections": [{"title": "3. Лечение", "content": "<p>Пример</p>"}]},
        )

    monkeypatch.setattr(sources, "fetch", fetch)
    path, state = sync.refresh(tmp_path, CFG, REG)
    assert path.is_dir() and state["embedding_calls"] == 1
    assert sync.refresh(tmp_path, CFG, REG)[0] == path
    row["id"] = "295_5"
    new, second = sync.refresh(tmp_path, CFG, REG, force=True)
    assert new != path and list(second["counts"]) == ["295_5"]
    assert second["embedding_calls"] == 0 and path.is_dir()
    row["id"] = "invalid"
    with pytest.raises(ValueError):
        sync.refresh(tmp_path, CFG, REG, force=True)
    assert sync.current(tmp_path, CFG)[0] == new
    pointer = tmp_path / "current.json"
    pointer.write_text(json.dumps(dict(second, checked=0)))
    with pytest.raises(ValueError):
        sync.current(tmp_path, CFG)


def test_corrupt_response_is_not_cached(tmp_path):
    client = Transport()
    client.embeddings = lambda *a: Record(model="other", data=[])
    with closing(Dense(tmp_path / "dense", CFG, transport=client)) as d:
        with pytest.raises(ValueError):
            d.warm([Block("1_1", 1, "A", "B", "текст")])
        assert d.db.execute("SELECT COUNT(*) FROM cache").fetchone()[0] == 0
