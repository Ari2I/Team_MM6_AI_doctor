from pathlib import Path
from types import SimpleNamespace

import pytest

from llm_rag.clinical_rag import review
from llm_rag.clinical_rag.models import Block
from llm_rag.clinical_rag.retriever import Hit, Retrieval


def _request():
    return SimpleNamespace(
        request_id="private-request",
        links=[
            SimpleNamespace(item_id="private-item", diagnosis_id="private-diagnosis"),
            SimpleNamespace(item_id="another-private-item", diagnosis_id="private-diagnosis"),
        ],
    )


def test_review_shows_complete_bundles_and_escapes_source_fields():
    request = _request()
    pair = ("private-item", "private-diagnosis")
    primary = Block("1_1", 1, "Лечение", "<раздел>, абз. 1", "Цитата <script>")
    context = Block("1_1", 2, "Лечение", "Абз. 2", "Условие & ограничение")
    duplicate = Block("1_1", 3, "Исходный документ", "Абз. 3", primary.text)
    hits = (
        Hit(primary, "direct", True, (context,), checks=((2, "<условие>", "unknown"),)),
        Hit(duplicate, "direct", False, (), checks=((3, "возраст", "contradicted"),)),
    )
    result = Retrieval(
        "1_1",
        "fingerprint",
        "private-inn",
        "CANDIDATES",
        hits=hits,
        review_only=True,
        deferred=(1,),
        aliases=((1, (3,)),),
    )
    packet = [SimpleNamespace(version="1_1", location=primary.locator, text=primary.text)]
    report = "".join(
        review.render_review(
            request,
            {pair: "NEEDS_REVIEW"},
            {pair: (result, "КР <1>", (packet,))},
        )
    )

    for text in (
        "Подготовлено пакетов: 1",
        "Пакетов нет",
        "Только ручная сверка",
        "NEEDS_REVIEW",
        "Применимость требует уточнения",
        "Распознанное условие не выполнено",
        "Вне подборки · обязательный комплект",
        "повтор блока №1",
        "КР &lt;1&gt;",
        "&lt;раздел&gt;, абз. 1",
        "Цитата &lt;script&gt;",
        "Условие &amp; ограничение",
        "&lt;условие&gt;",
    ):
        assert text in report
    assert "private-" not in report
    assert "<script>" not in report


def test_cli_pins_one_snapshot_and_never_overwrites(tmp_path, monkeypatch):
    request = _request()
    snapshot = object()
    calls = []

    def current(root, cfg):
        calls.append((root, cfg))
        return snapshot

    def prepare(request_arg, registry, deadline, links, aliases, root, cfg, pinned):
        assert request_arg is request
        assert pinned is snapshot
        assert links is request.links
        return None, {}, None, {}, None, None

    cfg = {}
    monkeypatch.setattr(review, "config", lambda: (tmp_path, cfg))
    monkeypatch.setattr(review, "paths", lambda *_: (tmp_path, tmp_path / "registry"))
    monkeypatch.setattr(review, "current", current)
    monkeypatch.setattr(review, "prepare_snapshot", prepare)
    monkeypatch.setattr(review.RegistrySnapshot, "load", lambda _: None)
    monkeypatch.setattr(review, "read_integration_card", lambda card: request)
    output = tmp_path / "review.html"
    args = ["--card", str(Path("card.xlsx")), "--output", str(output)]
    review.main(args)
    contents = output.read_text(encoding="utf-8")
    assert contents.count("Пакетов нет.") == 2
    with pytest.raises(SystemExit):
        review.main(args)
    assert output.read_text(encoding="utf-8") == contents
    assert calls == [(tmp_path, cfg)]
