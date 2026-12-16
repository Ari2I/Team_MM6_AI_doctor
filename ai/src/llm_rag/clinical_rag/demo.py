"""Synthetic four-sheet example for a first run."""

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from llm_rag.integration_excel import HEADERS, DIAGNOSIS_OPTIONAL_HEADERS


def make_demo(path):
    book = Workbook()
    book.remove(book.active)
    data = {
        "Заявка": [["ID заявки", "DEMO-01"]],
        "Диагнозы": [["D1", "Мигрень", "G43.0", 35, "adult", "295_4"]],
        "Покупки": [
            ["P1", "Кетопрофен", None, 2, 480, "RUB"],
            ["P2", "Метформин", None, 1, 310, "RUB"],
            ["P3", "Дроперидол", None, 1, 230, "RUB"],
        ],
        "Связи": [["P1", "D1"], ["P2", "D1"], ["P3", "D1"]],
    }
    for name, rows in data.items():
        sheet = book.create_sheet(name)
        headers = HEADERS[name] + (list(DIAGNOSIS_OPTIONAL_HEADERS[:2]) if name == "Диагнозы" else [])
        sheet.append(headers)
        for row in rows:
            sheet.append(row)
        sheet.freeze_panes = "A2"
        sheet.sheet_view.showGridLines = False
        for i, col in enumerate(sheet.columns, 1):
            sheet.column_dimensions[get_column_letter(i)].width = max(
                18, max(len(str(c.value)) for c in col) + 6
            )
            for cell in col:
                head = cell.row == 1
                cell.font = Font(name="Calibri", size=11, bold=head, color="FFFFFF" if head else "14344A")
                cell.fill = PatternFill(
                    "solid", fgColor="145F67" if head else ("EDF5F5" if cell.row % 2 == 0 else "F8FAFC")
                )
                cell.alignment = Alignment(vertical="center", indent=1)
                sheet.row_dimensions[cell.row].height = 29 if head else 25
    book.save(path)
