"""Многодиагнозный Excel → фасад → сохранённые JSON и HTML одной заявки."""

from io import BytesIO
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZipFile, BadZipFile
from zlib import error as CompressionError

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError

from llm_rag.integration_contracts import IntegrationRequest, IntegrationResult
from llm_rag.excel_amount import check_numeric_amounts
from llm_rag.human_report import render_human_report


HEADERS = {
    "Заявка": ["Поле", "Значение"],
    "Диагнозы": ["ID диагноза", "Диагноз", "Код МКБ-10", "Возраст"],
    "Покупки": ["ID позиции", "Препарат", "Дозировка", "Количество", "Сумма", "Валюта"],
    "Связи": ["ID позиции", "ID диагноза"],
}

DIAGNOSIS_OPTIONAL_HEADERS = ("Возрастная группа", "Редакция КР", "Тяжесть заболевания", "Цель назначения")


def _diagnosis_row(fields, headers, row):
    values = dict(zip(headers, fields))
    sources = {}
    for key, header in (
        ("age", "Возраст"), ("age_group", "Возрастная группа"), ("severity", "Тяжесть заболевания"),
        ("purpose", "Цель назначения"),
    ):
        if values.get(header) is not None:
            sources[key] = f"Диагнозы!{get_column_letter(headers.index(header) + 1)}{row}"
    return dict(
        diagnosis_id=fields[0], name=fields[1], icd10=fields[2],
        conditions=dict(age_years=_decimal(fields[3]), age_group=values.get("Возрастная группа"),
                        severity=values.get("Тяжесть заболевания"), purpose=values.get("Цель назначения"),
                        source_cells=sources),
        recommendation_edition=values.get("Редакция КР"),
    )


class WorkbookFormatError(ValueError):
    """Расширение файла или набор листов не соответствует шаблону."""


class WorkbookReadError(ValueError):
    """Файл не удалось прочитать как книгу XLSX."""


@dataclass(frozen=True, repr=False)
class IntegrationWorkbook:
    request: IntegrationRequest
    rows_by_item_id: dict[str, int]


def _decimal(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Логическое значение недопустимо вместо числа.")
    return str(value)


def read_integration_card(path: Path) -> IntegrationRequest:
    """Проверить файл до обработки; формулы, внешние ссылки и лишние поля не использовать."""
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise WorkbookFormatError("Загрузите файл с расширением .xlsx.")
    if path.stat().st_size > 10_000_000:
        raise ValueError("Размер XLSX превышает 10 МБ.")
    return read_integration_bytes(path.read_bytes())


def read_integration_bytes(content: bytes) -> IntegrationRequest:
    """Разобрать заявку из байтов без временного файла."""
    return read_integration_workbook(content).request


def read_integration_workbook(content: bytes) -> IntegrationWorkbook:
    return _validated_workbook(content)


def _validated_workbook(content: bytes, *, extension=None) -> IntegrationWorkbook:
    """Optional collector is private to the offline reviewer. Keep the public contract strict."""
    if len(content) > 10_000_000:
        raise ValueError("Размер XLSX превышает 10 МБ.")
    try:
        return _read_content(content, extension=extension)
    except (
        BadZipFile, CompressionError, EOFError, InvalidFileException, LookupError,
        NotImplementedError, OverflowError, SyntaxError, TypeError,
    ):
        # Общие строки и другие части книги могут читаться лениво при обходе листов.
        raise WorkbookReadError("Не удалось прочитать структуру XLSX.") from None


def _read_content(content: bytes, *, extension=None) -> IntegrationWorkbook:
    with ZipFile(BytesIO(content)) as archive:
        if sum(info.file_size for info in archive.infolist()) > 100_000_000:
            raise ValueError("Распакованный XLSX превышает 100 МБ.")
        if any(info.flag_bits & 1 for info in archive.infolist()):
            raise ValueError("Зашифрованные книги XLSX не поддерживаются.")
    book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    try:
        if set(book.sheetnames) != set(HEADERS):
            sheets = ", ".join(f"«{name}»" for name in HEADERS)
            raise WorkbookFormatError(f"В XLSX должны быть ровно четыре листа: {sheets}.")
        check_numeric_amounts(book["Покупки"], 10001)
        sheets = {}
        diagnosis_rows = []
        purchase_rows = {}
        for name, base_headers in HEADERS.items():
            headers = list(base_headers)
            sheet = book[name]
            sheet.reset_dimensions()
            values = []
            for index, row in enumerate(sheet.iter_rows(), 1):
                if index > 10001 or len(row) > 100:
                    raise ValueError("Превышен предел строк или столбцов XLSX.")
                if any(c.data_type in {"f", "e"} for c in row):
                    raise ValueError("Используйте значения без формул и ошибок Excel.")
                fields = [cell.value for cell in row]
                if index == 1 and (name == "Диагнозы" or (extension and name in extension.headers)):
                    allowed = DIAGNOSIS_OPTIONAL_HEADERS if name == "Диагнозы" else ()
                    if extension:
                        allowed += tuple(extension.headers.get(name, ()))
                    while fields and fields[-1] is None:
                        fields.pop()
                    optional = fields[len(base_headers):]
                    if (fields[:len(base_headers)] != base_headers
                            or len(set(optional)) != len(optional)
                            or any(h not in allowed for h in optional)):
                        raise ValueError("Заголовки XLSX не совпадают с контрактом.")
                    headers = list(fields)
                if any(value is not None for value in fields[len(headers) :]):
                    raise ValueError("Лишние столбцы в XLSX.")
                fields = (fields + [None] * len(headers))[: len(headers)]
                if index == 1:
                    if fields != headers:
                        raise ValueError("Заголовки XLSX не совпадают с контрактом.")
                elif any(value is not None for value in fields):
                    values.append(fields)
                    if extension and name in extension.headers:
                        extension.collect(name, index, headers, fields)
                    if name == "Покупки":
                        purchase_rows[fields[0]] = index
                    elif name == "Диагнозы":
                        diagnosis_rows.append(_diagnosis_row(fields, headers, index))
            sheets[name] = values
        if len(sheets["Заявка"]) != 1 or sheets["Заявка"][0][0] != "ID заявки":
            raise ValueError("На листе Заявка должен быть только ID заявки.")
        value = dict(
            schema_version="integration-request.1",
            request_id=sheets["Заявка"][0][1],
            diagnoses=diagnosis_rows,
            purchases=[
                dict(
                    item_id=p[0],
                    name=p[1],
                    dosage=p[2],
                    quantity=_decimal(p[3]),
                    amount=_decimal(p[4]),
                    currency=p[5],
                )
                for p in sheets["Покупки"]
            ],
            links=[dict(item_id=p[0], diagnosis_id=p[1]) for p in sheets["Связи"]],
        )
        try:
            return IntegrationWorkbook(IntegrationRequest.model_validate(value), purchase_rows)
        except ValidationError:
            raise ValueError("Некорректные ID, связи, диагнозы или поля покупок в XLSX.") from None
    finally:
        book.close()


def write_integration_report(result: IntegrationResult, output: Path):
    """HTML строится из сохранённого human_report без обращения к модели."""
    result = IntegrationResult.model_validate(result.model_dump())
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    (output / "result.json").write_text(result.model_dump_json(indent=2), encoding="utf-8")
    saved = IntegrationResult.model_validate_json((output / "result.json").read_bytes())
    (output / "report.html").write_text(render_human_report(saved.human_report), encoding="utf-8")
