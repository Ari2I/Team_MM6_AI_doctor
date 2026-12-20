import sqlite3

import pytest

from llm_rag.clinical_rag.database import ClinicalIndex
from llm_rag.clinical_rag.models import Block


def block(edition, ordinal, text, context=""):
    return Block(edition, ordinal, "section", f"p.{ordinal}", text, context=context)


def test_persistent_scoped_search_and_replace(tmp_path):
    path = tmp_path / "index.sqlite"
    first = block("e1", 1, "Alpha alpha alpha")
    second = block("e1", 2, "Beta", "alpha")
    third = block("e1", 3, "Gamma")
    other = block("e2", 1, "Alpha")
    with ClinicalIndex(path) as index:
        index.replace("e1", "v1", [third, second, first])
        index.replace("e2", "v2", [other])
    with ClinicalIndex(path) as index:
        assert index.fingerprint("e1") == "v1"
        assert index.fingerprint("unknown") is None
        assert index.blocks("e1") == [first, second, third]
        assert index.search("e1", ["Alpha"]) == [first, second]
        assert index.search("e1", ["Alpha", "Gamma"], limit=1) == [third]
        assert index.search("e1", ['alpha" OR "gamma']) == []
        assert index.search("e1", [" "]) == []
        index.replace("e1", "new", [third])
        assert index.search("e1", ["Alpha"]) == []
        assert index.search("e2", ["Alpha"]) == [other]


def test_invalid_replacement_keeps_previous_edition(tmp_path):
    initial = block("e1", 1, "Alpha")
    with ClinicalIndex(tmp_path / "index.sqlite") as index:
        index.replace("e1", "v1", [initial])
        for invalid in ([], [block("e2", 1, "other")], [initial, initial]):
            with pytest.raises(ValueError):
                index.replace("e1", "v2", invalid)
        with pytest.raises(sqlite3.IntegrityError):
            index.replace("e1", "v2", [block("e1", 2, None)])
        assert index.fingerprint("e1") == "v1"
        assert index.search("e1", ["Alpha"]) == [initial]


def test_vectors_store_complete_sets_and_reject_stale_writes(tmp_path):
    path = tmp_path / "index.sqlite"
    blocks = [block("e1", 1, "Alpha"), block("e1", 2, "Beta")]
    vectors = {1: [1.0, 0.0], 2: [0.0, 1.0]}
    with ClinicalIndex(path) as index, ClinicalIndex(path) as second:
        index.replace("e1", "v1", blocks)
        index.put_vectors("e1", "v1", "model", vectors)
        with pytest.raises(ValueError, match="every block"):
            index.put_vectors("e1", "v1", "model", {1: [1.0, 0.0]})
        assert second.vectors("e1", "model") == vectors
        assert second.vectors("e1", "other") == {}
        second.replace("e1", "v2", blocks)
        assert index.vectors("e1", "model") == {}
        with pytest.raises(ValueError, match="fingerprint"):
            index.put_vectors("e1", "v1", "model", vectors)
        index.put_vectors("e1", "v2", "model", vectors)
        assert second.vectors("e1", "model") == vectors
