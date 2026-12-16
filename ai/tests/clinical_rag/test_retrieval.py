import json

import pytest

from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.indexer import LocalTrigrams, prepare
from llm_rag.clinical_rag.pro import evaluate, packets_for
from llm_rag.clinical_rag.retriever import retrieve

TITLE = "Учебная КР"
INN = "Фиктозол"


def source(tmp_path, html, edition="1_1", status=0):
    raw = dict(
        id=edition,
        status=status,
        apply_status="Применяется",
        name=TITLE,
        obj={"sections": [{"title": "3. Лечение", "content": html}]},
    )
    path = tmp_path / (edition + ".raw.json")
    path.write_text(json.dumps(raw), encoding="utf-8")
    return path


def test_index_reuse_and_invalidation(tmp_path):
    path = source(tmp_path, "<p>Фиктозол</p>")
    encoder = LocalTrigrams()
    with ClinicalIndex(tmp_path / "test.sqlite") as db:
        assert prepare(db, path, encoder)["encoded"]
        assert not prepare(db, path, encoder)["encoded"]
        assert retrieve(db, "1_1", INN, encoder).hits
        with pytest.raises(ValueError):
            prepare(db, path, expected_sha256="wrong")
        prepare(db, source(tmp_path, "<p>Фиктозол и новое условие</p>"))
        assert retrieve(db, "1_1", INN, encoder).status == "VECTORS_UNAVAILABLE"
        assert retrieve(db, "1_1", INN).hits


def test_absent_inn_stops_before_query_and_pro(tmp_path):
    with ClinicalIndex(":memory:") as db:
        prepare(db, source(tmp_path, "<p>Рекомендуется группа ТЕСТ.</p>"))
        prepare(db, source(tmp_path, "<p>Фиктозол относится к группе ТЕСТ.</p>", "2_1"))
        result = retrieve(db, "1_1", INN, LocalTrigrams())
        assert result.status == "NO_MENTION" and not result.hits
        assert evaluate(result, TITLE, lambda *_: pytest.fail("No network")).proposed_category is None
        assert retrieve(db, "3_1", INN).status == "INDEX_UNAVAILABLE"
        prepare(db, source(tmp_path, "<p>Фиктозол</p>", status=4))
        assert retrieve(db, "1_1", INN).status == "EDITION_EXCLUDED"


def test_repeated_rows_keep_separate_context_and_group_proof(tmp_path):
    html = """
    <p>ТЕСТ (Фиктозол).</p><p>Таблица 1. Схемы</p>
    <table><thead><tr><th>Условие</th><th>Терапия</th></tr></thead>
    <tbody><tr><td>Условие 1</td><td>ТЕСТ рекомендуется</td></tr>
    <tr><td>Условие 2</td><td>ТЕСТ рекомендуется</td></tr></tbody></table>
    <p>ТЕСТ не рекомендуется при другом условии.</p>
    """
    with ClinicalIndex(":memory:") as db:
        prepare(db, source(tmp_path, html), LocalTrigrams())
        result = retrieve(db, "1_1", INN, LocalTrigrams(), extra=0)
        assert any(h.caution and "не рекомендуется" in h.block.text for h in result.hits)
        rows = [h for h in result.hits if h.block.text == "ТЕСТ рекомендуется"]
        assert len(rows) == 2
        packets = packets_for(result, TITLE)
        for hit in rows:
            expected = {"ТЕСТ (Фиктозол).", "Таблица 1. Схемы", "Терапия", f"Условие {hit.block.row - 1}"}
            assert {b.text for b in hit.related} == expected
            addresses = {b.locator for b in (hit.block, *hit.related)}
            assert any(addresses <= {f.location for f in packet} for packet in packets)


def test_pro_replay_checks_refs_and_keeps_context_local(tmp_path):
    with ClinicalIndex(":memory:") as db:
        prepare(db, source(tmp_path, "<p>Фиктозол рекомендуется для лечения заболевания.</p>"))
        result = retrieve(db, "1_1", INN)

    def complete(system, payload):
        assert "LOCAL_ONLY" not in payload + system
        sentence = json.loads(payload)["fragments"][0]["sentences"][0]
        return {
            "claims": [
                dict(
                    ref=sentence["id"],
                    target_ref=None,
                    conditions=[],
                    role="CORE_TREATMENT",
                    action="recommend",
                    category="А",
                    purpose="для лечения заболевания",
                    explanation="Учебный пример",
                )
            ]
        }

    valid = evaluate(result, TITLE, complete, context={"note": "LOCAL_ONLY"})
    assert valid.proposed_category == "А" and valid.citations
    assert evaluate(result, TITLE, lambda *_: {"claims": []}).proposed_category is None
    assert evaluate(result, TITLE, lambda *_: {}).status == "INVALID_RESPONSE"

    def failure(*args):
        raise TimeoutError

    assert evaluate(result, TITLE, failure).status == "PROVIDER_ERROR"


def test_vector_retrieval_sees_blocks_outside_fts(tmp_path):
    class Stub:
        model_id, revision, dimension = "stub", "1", 2

        def embed_documents(self, texts):
            assert len(texts) == 3
            return [[0, 1], [0, 1], [1, 0]]

        def embed_query(self, query):
            assert query == INN
            return [1, 0]

    with ClinicalIndex(":memory:") as db:
        prepare(db, source(tmp_path, "<p>Фиктозол.</p><p>Примечание.</p><p>Отдельное условие.</p>"), Stub())
        assert len(retrieve(db, "1_1", INN).hits) == 1
        hits = retrieve(db, "1_1", INN, Stub()).hits
        assert [h.block.ordinal for h in hits] == [1, 3]


def test_lsa_persists_per_edition(tmp_path):
    pytest.importorskip("numpy")
    from llm_rag.clinical_rag.lsa import LocalLSA

    path = source(tmp_path, "<p>Фиктозол при условии.</p><p>Описание условия.</p><p>Другое.</p>")
    with ClinicalIndex(tmp_path / "store.db") as db:
        assert prepare(db, path, LocalLSA())["encoded"]
    with ClinicalIndex(tmp_path / "store.db") as db:
        assert not prepare(db, path, LocalLSA())["encoded"]
        assert retrieve(db, "1_1", INN, LocalLSA()).direct_count == 1
        assert retrieve(db, "1_1", "Неттакогопрепарата", LocalLSA()).status == "NO_MENTION"


def test_over_budget_never_calls_model(tmp_path):
    with ClinicalIndex(":memory:") as db:
        prepare(db, source(tmp_path, "".join(f"<p>Фиктозол в разделе {i}.</p>" for i in range(24))))
        retrieval = retrieve(db, "1_1", INN)
        result = evaluate(retrieval, TITLE, lambda *_: pytest.fail("Unexpected call"), max_packets=1)
        assert result.status == "NEEDS_REVIEW" and result.proposed_category is None


def test_oversized_quote_is_not_silently_truncated(tmp_path):
    with ClinicalIndex(":memory:") as db:
        prepare(db, source(tmp_path, "<p>Фиктозол " + "текст " * 600 + "</p>"))
        retrieval = retrieve(db, "1_1", INN)
        result = evaluate(retrieval, TITLE, lambda *_: pytest.fail("Unexpected call"))
        assert result.status == "NEEDS_REVIEW" and result.proposed_category is None


def test_superscript_is_a_search_boundary_but_quote_stays_verbatim(tmp_path):
    with ClinicalIndex(":memory:") as db:
        prepare(db, source(tmp_path, "<p>Применение фиктозола<sup>ж</sup>.</p>"))
        result = retrieve(db, "1_1", INN)
        assert result.direct_count == 1
        assert result.hits[0].block.text == "Применение фиктозолаж."
        assert result.hits[0].block.text == db.blocks("1_1")[0].text
