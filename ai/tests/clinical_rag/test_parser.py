from llm_rag.clinical_rag.parser import parse_edition


def _edition(*sections):
    return {
        "id": "123_4",
        "obj": {"sections": [{"title": title, "content": html} for title, html in sections]},
    }


def test_preserves_repeated_paragraphs_and_original_text():
    blocks = parse_edition(
        _edition(
            ("Исходный документ", "<p>А&nbsp;<strong>Б</strong><br>В</p>"),
            ("Пустой раздел", ""),
            ("3. Лечение", "<ul><li><p>А&nbsp;<em>Б</em><br/>В</p></li></ul>"),
        ),
    )

    assert [block.text for block in blocks] == ["А\u00a0Б\nВ", "А\u00a0Б\nВ"]
    assert [block.edition for block in blocks] == ["123_4", "123_4"]
    assert [block.ordinal for block in blocks] == [1, 2]
    assert [block.locator for block in blocks] == [
        "Исходный документ, абз. 1",
        "3. Лечение, абз. 1",
    ]


def test_keeps_duplicate_table_fragments_with_their_own_row_context():
    blocks = parse_edition(
        _edition(
            (
                "3. Лечение",
                """
            <p><strong>Таблица 7. Стартовая терапия</strong></p>
            <table>
              <thead><tr><td><p>Состояние</p></td><td><p>Вариант терапии</p></td></tr></thead>
              <tbody>
                <tr><td><p>Условие 1</p></td><td><p>Фраза 1</p><p>Препарат А</p></td></tr>
                <tr><td><p>Условие 2</p></td><td><p>Фраза 2</p><p>Препарат А</p></td></tr>
              </tbody>
            </table>
            <p>Текст после таблицы</p>
        """,
            )
        ),
    )
    first, second = [block for block in blocks if block.text == "Препарат А"]

    assert first.table_id and first.table_id == second.table_id
    assert (first.row, first.column) == (2, 2)
    assert (second.row, second.column) == (3, 2)
    assert first.locator == "3. Лечение, абз. 6"
    assert second.locator == "3. Лечение, абз. 9"
    assert first.context.splitlines() == [
        "Таблица 7. Стартовая терапия",
        "Вариант терапии",
        "Условие 1",
        "Фраза 1",
    ]
    assert second.context.splitlines() == [
        "Таблица 7. Стартовая терапия",
        "Вариант терапии",
        "Условие 2",
        "Фраза 2",
    ]
    assert blocks[-1].table_id == ""


def test_uses_spans_for_headers_and_conditions_without_joining_cells():
    blocks = parse_edition(
        _edition(
            (
                "3. Лечение",
                """
            <table>
              <caption>Возрасты</caption>
              <thead>
                <tr><th rowspan="2">Условие</th><th colspan="2">Терапия</th></tr>
                <tr><th>Взрослые</th><th>Дети</th></tr>
              </thead>
              <tbody>
                <tr><th scope="rowgroup" rowspan="0">Тяжёлое течение</th><td>А</td><td>Б</td></tr>
                <tr><td colspan="2">В</td></tr>
              </tbody>
              <tbody><tr><th scope="row">Другое течение</th><td>Г</td><td>Д</td></tr></tbody>
            </table>
        """,
            )
        ),
    )
    by_text = {block.text: block for block in blocks}

    assert (by_text["Б"].row, by_text["Б"].column) == (3, 3)
    assert by_text["Б"].context.splitlines() == ["Возрасты", "Терапия", "Дети", "Тяжёлое течение"]
    assert (by_text["В"].row, by_text["В"].column) == (4, 2)
    assert by_text["В"].context.splitlines() == [
        "Возрасты",
        "Терапия",
        "Взрослые",
        "Дети",
        "Тяжёлое течение",
    ]
    assert by_text["Д"].context.splitlines() == ["Возрасты", "Терапия", "Дети", "Другое течение"]
    assert len({block.locator for block in blocks}) == len(blocks)
