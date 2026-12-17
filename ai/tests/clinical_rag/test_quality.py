from contextlib import closing
from types import SimpleNamespace
import sqlite3

import pytest

from llm_rag.clinical_rag.benchmark import covered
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
    excerpt = {"edition": "1_1", "official": {"paragraphs": [{"text": "Условие"}, {"text": "Рекомендация"}]}}
    a = SimpleNamespace(version="1_1", text="Условие")
    b = SimpleNamespace(version="1_2", text="Рекомендация")
    assert not covered(excerpt, [[a, b]])
    b.version = "1_1"
    assert covered(excerpt, [[a], [b]])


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
