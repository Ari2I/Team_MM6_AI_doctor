from contextlib import closing
from types import SimpleNamespace
import sqlite3

import pytest

from llm_rag.clinical_rag import benchmark
from llm_rag.clinical_rag.diagnosis import coding_aliases
from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.dense import Dense
from llm_rag.clinical_rag.lite import Lite
from llm_rag.clinical_rag.models import Block
from llm_rag.providers.base import ProviderError


def test_coding_is_scoped_to_official_section_and_code():
    e = SimpleNamespace(key="1_1", codes=("K29",))
    section = "1.4 Особенности кодирования заболевания"
    blocks = [
        Block(e.key, 1, section, "1", "К29.1 – Название [Второе название]"),
        Block(e.key, 2, section, "2", "- K29.2 Ещё одно название"),
        Block(e.key, 3, section, "3", "M20 – Вне паспорта"),
        Block(e.key, 4, "1.4 Клиническая картина", "4", "K29.5 – Другая строка"),
        Block(e.key, 5, section, "5", "K29.0 – M20.2"),
    ]
    assert [(a.edition, a.icd10, a.name) for a in coding_aliases(blocks, e)] == [
        (e.key, "K29.1", "Название"),
        (e.key, "K29.1", "Второе название"),
        (e.key, "K29.2", "Ещё одно название"),
    ]


def test_benchmark_checks_all_paragraphs_and_edition():
    excerpt = {
        "edition": "1_1",
        "official": {
            "paragraphs": [
                {"text": "Условие", "locator": "3.1"},
                {"text": "Рекомендация", "locator": "3.2"},
            ]
        },
    }
    a = SimpleNamespace(version="1_1", text="Условие", location="3.1")
    b = SimpleNamespace(version="1_2", text="Рекомендация", location="3.2")
    assert not benchmark.covered(excerpt, [[a, b]])
    assert not benchmark.covered_in_one_packet(excerpt, [[a, b]])
    b.version = "1_1"
    assert benchmark.covered(excerpt, [[a], [b]])
    assert not benchmark.covered_in_one_packet(excerpt, [[a], [b]])
    assert benchmark.covered_in_one_packet(excerpt, [[a, b]])
    b.location = "3.3"
    assert benchmark.covered(excerpt, [[a, b]])
    assert not benchmark.covered_in_one_packet(excerpt, [[a, b]])


def test_benchmark_counts_delivered_evidence_for_pair_needing_review(monkeypatch):
    pair = ("item", "diagnosis")
    request = SimpleNamespace(
        request_id="request",
        links=[
            SimpleNamespace(item_id=pair[0], diagnosis_id=pair[1]),
        ],
    )
    excerpt = {
        "id": "excerpt",
        "edition": "1_1",
        "official": {"edition": "1_1", "paragraphs": [{"text": "Условие", "locator": "3.1"}]},
    }
    gold = {
        "links": [
            {
                "request_id": "request",
                "item_id": pair[0],
                "diagnosis_id": pair[1],
                "expected_category": "А",
                "excerpts": [excerpt],
                "supporting_ids": ["excerpt"],
            }
        ]
    }
    fragment = SimpleNamespace(version="1_1", text="Условие", location="3.1")
    prepared = {pair: (SimpleNamespace(status="CANDIDATES"), "", [[fragment], [fragment]])}
    monkeypatch.setattr(
        benchmark,
        "prepare_snapshot",
        lambda *args, **kwargs: (
            None,
            {pair: "NEEDS_REVIEW"},
            None,
            prepared,
            None,
            None,
        ),
    )
    snapshot = (None, {"counts": {"1_1": 1}, "generation": "test", "checked": benchmark.time()})

    metrics = benchmark._measure([request], gold, None, {}, None, snapshot)

    assert metrics["outcomes"] == {"NEEDS_REVIEW": 1}
    assert metrics["packets"] == 2
    assert metrics["ready_with_manual_review"] == 1
    assert metrics["ready_with_expected_category"] == 0
    assert metrics["delivered"] == metrics["intact_delivered"] == 1
    assert metrics["positive_delivered"] == metrics["positive_intact_delivered"] == 1


@pytest.mark.parametrize("reason", ["length", "blacklist", "unknown"])
def test_split_only_response_truncated_by_length(tmp_path, reason):
    class Stub:
        last_finish_reason = reason
        last_total_tokens = 50

        def close(self):
            pass

        def complete_json(self, data, *args):
            if len(data["fragments"]) > 1:
                raise ProviderError("GIGACHAT_INCOMPLETE_COMPLETION")
            return {"links": [{"ref": "1", "inn": "Пример", "term": "Группа"}]}

    with closing(Lite(tmp_path / "lite", {}, Stub())) as lite:
        batch = [(3, "a", []), (7, "b", [])]
        answer = lite.resolve(batch, "test", "1_1")
        if reason == "length":
            assert lite.calls == 3 and lite.tokens == 150
            assert [x["ref"] for x in answer["links"]] == ["1", "2"]
            assert not lite.skipped and lite.resolve(batch, "test", "1_1") == answer and lite.calls == 3
        else:
            assert lite.calls == 1 and not answer["links"]
            assert lite.skipped == [("1_1", [3, 7])]
            assert lite.skip_reasons == [reason]
            assert not lite.db.execute("SELECT COUNT(*) FROM answers").fetchone()[0]


def test_reader_does_not_create_or_modify_cache(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        ClinicalIndex(tmp_path / "missing.sqlite", readonly=True)
    with closing(Dense(tmp_path / "vectors", {})):
        pass
    with closing(Dense(tmp_path / "vectors", {}, readonly=True)) as reader:
        with pytest.raises(ValueError):
            reader.warm([])
        with pytest.raises(sqlite3.OperationalError):
            reader.db.execute("DELETE FROM cache")
