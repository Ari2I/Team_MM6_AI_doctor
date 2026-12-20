import json
from hashlib import sha256

from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.indexer import LocalTrigrams, PARSER_VERSION, prepare, vector_key
from llm_rag.clinical_rag.parser import parse_edition
from llm_rag.clinical_rag.retriever import retrieve


def section(key, title, content, **metadata):
    return dict(id=key, title=title, content=content, **metadata)


def edition(*sections):
    return dict(
        id="1_1",
        name="Учебная КР",
        status=0,
        apply_status="Применяется",
        obj={"sections": list(sections)},
    )


def test_exclude_duplicate_and_hidden_sections_preserving_citation_addresses():
    duplicate = section("doc_whole", "Исходный документ", "<p>Копия</p>")
    hidden = section("doc_title", "Титульный лист", "<p>Скрыто</p>", donotsearch=True)
    usable = section(
        "doc_5", "5. Другой раздел",
        "<table><tr><th>Название</th></tr><tr><td>Фиктозол</td></tr></table>",
    )
    blocks = parse_edition(edition(duplicate, hidden, usable))
    assert [b.text for b in blocks] == ["Название", "Фиктозол"]
    assert [b.ordinal for b in blocks] == [3, 4]
    assert blocks[-1].context_ordinals == (3,)
    assert blocks[-1].table_id == "3:table-1"
    assert blocks[-1].locator == "5. Другой раздел, абз. 2"


def test_whole_document_fallback_requires_a_searchable_flag():
    assert parse_edition(edition(section("doc_whole", "Исходный документ", "<p>Текст</p>")))
    assert not parse_edition(edition(
        section("doc_whole", "Исходный документ", "<p>Скрыто</p>", donotsearch=True)
    ))


def test_old_index_rebuilt_and_unusable_source_removes_search_hits_and_vectors(tmp_path):
    usable = section("doc_3", "3. Лечение", "<p>Фиктозол</p>")
    duplicate = section("doc_whole", "Исходный документ", "<p>Неактуальный тезис</p>")
    path = tmp_path / "1_1.raw.json"
    path.write_text(json.dumps(edition(duplicate, usable)), encoding="utf-8")
    digest = sha256(path.read_bytes()).hexdigest()
    encoder = LocalTrigrams()
    with ClinicalIndex(":memory:") as db:
        db.replace("1_1", f"structural-v4:eligible:{digest}", parse_edition(edition(duplicate)))
        assert retrieve(db, "1_1", "Неактуальный тезис").status == "INDEX_UNAVAILABLE"
        assert prepare(db, path, encoder)["encoded"]
        assert db.fingerprint("1_1") == f"{PARSER_VERSION}:eligible:{digest}"
        assert db.search("1_1", ["Фиктозол"])
        assert not db.search("1_1", ["Неактуальный тезис"])
        assert db.vectors("1_1", vector_key(encoder))

        appendix = section("appendix", "Приложение", "<p>Фиктозол</p>")
        path.write_text(json.dumps(edition(usable | {"donotsearch": True}, appendix)), encoding="utf-8")
        result = prepare(db, path, encoder)
        assert result["changed"] and not result["eligible"] and not result["encoded"]
        assert not db.blocks("1_1")
        assert not db.search("1_1", ["Фиктозол"])
        assert not db.vectors("1_1", vector_key(encoder))
        assert retrieve(db, "1_1", "Фиктозол").status == "EDITION_EXCLUDED"
        assert not prepare(db, path, encoder)["changed"]
