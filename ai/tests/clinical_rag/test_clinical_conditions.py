import pytest

from llm_rag.clinical_rag.clinical_conditions import assess_conditions


@pytest.mark.parametrize(
    ("text", "facts", "expected"),
    [
        ("Рекомендуется лекарственная терапия у взрослых", {}, {}),
        (
            "При остром неосложнённом вирусном течении",
            {"diagnosis": "Острый неосложнённый вирусный процесс"},
            {"course": "confirmed", "complications": "confirmed", "etiology": "confirmed"},
        ),
        (
            "При остром неосложнённом вирусном течении",
            {"diagnosis": "Хронический осложнённый бактериальный процесс"},
            {"course": "contradicted", "complications": "contradicted", "etiology": "contradicted"},
        ),
        ("При тяжёлом течении", {"severity": "mild"}, {"severity": "contradicted"}),
        ("При течении средней тяжести", {"severity": "moderate"}, {"severity": "confirmed"}),
        ("При заболевании лёгких", {}, {}),
        ("При лёгком течении", {"severity": "лёгкая"}, {"severity": "confirmed"}),
        ("Тройная терапия", {"purpose": "монотерапия"}, {"regimen": "contradicted"}),
        ("При инфекционной этиологии", {"etiology": "viral"}, {"etiology": "unknown"}),
        ("Положительный тест на A. beta", {"test": "тест на A.gamma положительный"}, {"test": "unknown"}),
        ("Положительный тест на A. beta", {"test": "тест на A.beta положительный"}, {"test": "confirmed"}),
        ("Лёгкие поражаются при этом заболевании", {}, {}),
        (
            "При тяжёлом течении",
            {"severity": "severe", "diagnosis": "Лёгкое течение"},
            {"severity": "unknown"},
        ),
        ("При беременности", {}, {"pregnancy": "unknown"}),
        ("При беременности", {"pregnant": "false"}, {"pregnancy": "contradicted"}),
        ("Вне беременности", {"diagnosis": "Не беременна"}, {"pregnancy": "confirmed"}),
        ("В качестве монотерапии", {"purpose": "лечение"}, {"regimen": "unknown"}),
        ("В качестве монотерапии", {"purpose": "монотерапия"}, {"regimen": "confirmed"}),
        (
            "В качестве монотерапии",
            {"purpose": "в составе комбинированной терапии"},
            {"regimen": "contradicted"},
        ),
        (
            "В качестве монотерапии",
            {"regimen": "в составе комбинированной терапии"},
            {"regimen": "contradicted"},
        ),
        ("При обострении хронического процесса", {"course": "chronic"}, {"course": "unknown"}),
        (
            "При обострении хронического процесса",
            {"course": "хронический в стадии ремиссии"},
            {"course": "contradicted"},
        ),
        (
            "При обострении хронического процесса",
            {"course": "хронический, обострение"},
            {"course": "confirmed"},
        ),
        ("При рецидивирующем течении", {"course": "хронический"}, {"course": "unknown"}),
        ("При рецидивирующем течении", {"course": "хронический рецидивирующий"}, {"course": "confirmed"}),
        (
            "При положительном тесте на маркер-X рекомендуется наблюдение",
            {"diagnosis": "Тест на маркер-X положительный"},
            {"test": "confirmed"},
        ),
        ("Положительный тест на маркер-X", {"test": "тест на маркер-X положительный"}, {"test": "confirmed"}),
        (
            "При положительных результатах тестирования на маркер-X рекомендуется наблюдение",
            {"test": "тест на маркер-X положительный"},
            {"test": "confirmed"},
        ),
        (
            "Положительный тест на маркер-X",
            {"test": "тест на маркер-X не положительный"},
            {"test": "contradicted"},
        ),
        (
            "Отрицательный тест на маркер-X",
            {"test": "тест на маркер-X не положительный"},
            {"test": "unknown"},
        ),
        (
            "Положительный тест на маркер-X",
            {"test": "тест на маркер-X отрицательный"},
            {"test": "contradicted"},
        ),
        ("Положительный тест на маркер-X", {"test": "тест на маркер-X2 положительный"}, {"test": "unknown"}),
        (
            "Положительный тест на маркер-X",
            {"test": "Тест на маркер-X положительный; тест на маркер-X отрицательный"},
            {"test": "unknown"},
        ),
        (
            "При отсутствии симптома X рекомендуется наблюдение",
            {"diagnosis": "Симптома X нет"},
            {"negation": "confirmed"},
        ),
        (
            "При наличии симптома X рекомендуется наблюдение",
            {"diagnosis": "Симптома X нет"},
            {"negation": "contradicted"},
        ),
        (
            "При отсутствии симптома X рекомендуется наблюдение",
            {"diagnosis": "Симптома Y нет"},
            {"negation": "unknown"},
        ),
    ],
)
def test_assess_conditions(text, facts, expected):
    assert dict(assess_conditions(text, facts)) == expected
