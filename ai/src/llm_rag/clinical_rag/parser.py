"""Structure the HTML in a single Ministry of Health guideline edition."""

from dataclasses import dataclass, field
from html.parser import HTMLParser
import re

from .models import Block


_LEGACY_BOUNDARIES = frozenset({"p", "tr", "li", "div"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_ROW_GROUPS = frozenset({"thead", "tbody", "tfoot"})
_CELLS = frozenset({"td", "th"})
_FRAGMENT_BOUNDARIES = _HEADINGS | _CELLS | _ROW_GROUPS | {"table", "caption"}
_IGNORED = frozenset({"script", "style", "template"})
_TABLE_TITLE = re.compile(r"^Таблица\s+(?:№\s*)?\d", re.IGNORECASE)


def _span(value: str | None, *, limit: int, default: int = 1) -> int:
    if not value or not re.fullmatch(r"[0-9]+", value.strip()):
        return default
    digits = value.strip().lstrip("0")
    return min(limit, int(digits[:6] or "0"))


@dataclass
class _Cell:
    row: int
    column: int
    width: int
    column_header: bool
    row_header: bool
    parts: list[str] = field(default_factory=list)

    @property
    def columns(self) -> range:
        return range(self.column, self.column + self.width)


@dataclass
class _Table:
    table_id: str
    caption: str
    row: int = 0
    column: int = 1
    group: str = ""
    active: bool = False
    in_caption: bool = False
    cell: _Cell | None = None
    rows: dict[int, list[_Cell]] = field(default_factory=dict)
    headers: list[_Cell] = field(default_factory=list)
    occupied: dict[int, tuple[int | None, _Cell]] = field(default_factory=dict)

    def start_row(self) -> None:
        self.row += 1
        self.column = 1
        self.active = True
        self.occupied = {
            column: (end, cell)
            for column, (end, cell) in self.occupied.items()
            if end is None or end >= self.row
        }
        self.rows[self.row] = list({cell.column: cell for _, cell in self.occupied.values()}.values())

    def start_cell(self, tag: str, attrs: dict[str, str | None]) -> None:
        if not self.active:
            self.start_row()
        width = _span(attrs.get("colspan"), limit=1000) or 1
        height = _span(attrs.get("rowspan"), limit=65534)
        column = self.column
        while any(index in self.occupied for index in range(column, column + width)):
            column += 1
        scope = (attrs.get("scope") or "").lower()
        row_header = scope in {"row", "rowgroup"}
        column_header = self.group == "thead" or scope in {"col", "colgroup"}
        if tag == "th" and not row_header and not column_header:
            column_header = self.row == 1
            row_header = not column_header
        self.cell = _Cell(self.row, column, width, column_header, row_header)
        self.rows[self.row].append(self.cell)
        if column_header:
            self.headers.append(self.cell)
        end = self.row + height - 1 if height else None
        for index in self.cell.columns:
            self.occupied[index] = (end, self.cell)
        self.column = column + width

    def context_cells(self, cell: _Cell):
        if not cell.column_header:
            for header in self.headers:
                if (
                    header.row < cell.row
                    and header.column < cell.columns.stop
                    and cell.column < header.columns.stop
                ):
                    yield header
            for source in sorted(self.rows[cell.row], key=lambda item: item.column):
                if (
                    source is not cell
                    and not source.column_header
                    and (source.column == 1 or source.row_header)
                ):
                    yield source
        yield cell


@dataclass(frozen=True)
class _Fragment:
    text: str
    table: _Table | None
    cell: _Cell | None
    part: int
    search_text: str
    heading_level: int


class _SectionParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.number = 0
        self.tables: list[_Table] = []
        self.table_count = 0
        self.ignored: list[str] = []
        self.parts: list[str] = []
        self.search_parts: list[str] = []
        self.pending: list[_Fragment] = []
        self.fragments: list[tuple[int, int, _Fragment]] = []
        self.last_text = ""
        self.heading_level = 0

    @property
    def table(self) -> _Table | None:
        return self.tables[-1] if self.tables else None

    def capture(self) -> None:
        text = "".join(self.parts).strip()
        self.parts.clear()
        search_text = "".join(self.search_parts).strip()
        self.search_parts.clear()
        if not text:
            return
        table = self.table
        cell = table.cell if table else None
        part = len(cell.parts) if cell else 0
        if cell:
            cell.parts.append(text)
        elif table and table.in_caption:
            table.caption = "\n".join(filter(None, (table.caption, text)))
        self.pending.append(
            _Fragment(text, table, cell, part, search_text if search_text != text else "", self.heading_level)
        )
        self.last_text = text

    def boundary(self) -> None:
        self.capture()
        if not self.pending:
            return
        self.number += 1
        self.fragments.extend((self.number, part, fragment) for part, fragment in enumerate(self.pending, 1))
        self.pending.clear()

    def handle_data(self, data: str) -> None:
        if not self.ignored:
            self.parts.append(data)
            self.search_parts.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _IGNORED:
            self.ignored.append(tag)
            return
        if self.ignored:
            return
        if tag == "br":
            self.handle_data("\n")
        elif tag == "sup":
            # In the original quote a superscript may touch the preceding INN.
            self.search_parts.append(" ")
        elif tag in _LEGACY_BOUNDARIES:
            self.boundary()
        elif tag in _FRAGMENT_BOUNDARIES:
            self.capture()

        if tag in _HEADINGS:
            self.heading_level = int(tag[1]) if self.table is None else 0

        if tag == "table":
            self.table_count += 1
            caption = self.last_text if _TABLE_TITLE.match(self.last_text) else ""
            self.tables.append(_Table(f"table-{self.table_count}", caption))
            self.last_text = ""
            return
        table = self.table
        if table is None:
            return
        if tag in _ROW_GROUPS:
            table.group = tag
            table.active = False
            table.cell = None
            table.occupied.clear()
        elif tag == "tr":
            table.cell = None
            table.start_row()
        elif tag in _CELLS:
            table.start_cell(tag, dict(attrs))
        elif tag == "caption":
            table.caption = ""
            table.in_caption = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "sup" and not self.ignored:
            self.search_parts.append(" ")
        if self.ignored:
            if self.ignored[-1] == tag:
                self.ignored.pop()
            return
        if tag in _LEGACY_BOUNDARIES:
            self.boundary()
        elif tag in _FRAGMENT_BOUNDARIES:
            self.capture()

        if tag in _HEADINGS:
            self.heading_level = 0

        table = self.table
        if table is None:
            return
        if tag == "table":
            self.tables.pop()
            self.last_text = ""
        elif tag in _CELLS:
            table.cell = None
        elif tag == "tr":
            table.cell = None
            table.active = False
        elif tag in _ROW_GROUPS:
            table.group = ""
            table.cell = None
            table.active = False
            table.occupied.clear()
        elif tag == "caption":
            table.in_caption = False


def parse_edition(raw: dict) -> list[Block]:
    """Return searchable fragments with their original document ordinals and locators.

    Table coordinates are one-based starting at the first header row, if present.
    """
    edition = raw["id"]
    obj = raw.get("obj")
    sections = obj.get("sections") if isinstance(obj, dict) else None
    if not isinstance(sections, list):
        return []
    blocks = []
    whole_document = []
    ordinal = 0
    for section_number, section in enumerate(sections, 1):
        if not isinstance(section, dict) or not isinstance(section.get("content"), str):
            continue
        parser = _SectionParser()
        parser.feed(section["content"])
        parser.close()
        parser.boundary()
        offset = ordinal + 1
        ordinal += len(parser.fragments)
        title = section.get("title")
        # Missing flags occur in older snapshots. A flag supplied by the
        # source must explicitly permit searching before its text can be used.
        if section.get("donotsearch", False) is not False or not isinstance(title, str) or not title.strip():
            continue
        target = whole_document if section.get("id") == "doc_whole" else blocks
        # Keep the originating cell even when two rows have identical text.
        ordinals = {
            (id(f.cell), f.part): i for i, (_, _, f) in enumerate(parser.fragments, offset) if f.cell
        }
        captions = {}
        for block_ordinal, (number, part, fragment) in enumerate(parser.fragments, offset):
            locator = f"{title}, абз. {number}"
            if part > 1:
                locator += f", фрагмент {part}"
            table = fragment.table
            cell = fragment.cell
            refs = []
            if table:
                if table.table_id not in captions:
                    captions[table.table_id] = (
                        [target[-1].ordinal]
                        if block_ordinal > offset and target[-1].text == table.caption
                        else []
                    )
                if cell is None and fragment.text in table.caption:
                    captions[table.table_id].append(block_ordinal)
                if cell:
                    refs.extend(captions[table.table_id])
                    for source in table.context_cells(cell):
                        refs.extend(
                            ordinals[id(source), i]
                            for i in range(len(source.parts))
                            if source is not cell or i != fragment.part
                        )
            # Original addresses also distinguish identical text in different table rows.
            refs = tuple(dict.fromkeys(refs))
            context = [parser.fragments[i - offset][2].text for i in refs]
            target.append(
                Block(
                    edition=edition,
                    ordinal=block_ordinal,
                    section=title,
                    locator=locator,
                    text=fragment.text,
                    table_id=f"{section_number}:{table.table_id}" if table else "",
                    row=cell.row if cell else 0,
                    column=cell.column if cell else 0,
                    context="\n".join(context),
                    context_ordinals=refs,
                    search_text=fragment.search_text,
                    heading_level=fragment.heading_level,
                )
            )
    return blocks or whole_document
