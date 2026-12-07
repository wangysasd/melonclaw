"""把本地附件数据和已识别的正文保存为 Markdown 派生文件。"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import xlrd

INLINE_DOCUMENT_MAX_CHARS = 16_000
DOCUMENT_PART_SIZE = 100_000


class DocumentParser(Protocol):
    supported_extensions: frozenset[str]

    def parse(self, source: Path, output_dir: Path, *, max_chars: int) -> "ParsedDocument":
        ...


@dataclass(frozen=True)
class ParsedDocument:
    character_count: int
    files: tuple[str, ...]


class DocumentParseError(ValueError):
    """解析失败，错误码不会包含第三方库原始路径或堆栈。"""

    def __init__(self, message: str, code: str = "attachment_parse_failed"):
        super().__init__(message)
        self.error_code = code


def _plain(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value)).strip()


def write_document_parts(output_dir: Path, title: str, text: str, max_chars: int) -> ParsedDocument:
    text = text.strip()
    if len(text) > max_chars:
        raise DocumentParseError("解析后的附件内容过大。", "parse_output_too_large")
    output_dir.mkdir(parents=True, exist_ok=True)
    if not text:
        (output_dir / "index.md").write_text(
            f"# {title}\n\n字符数：0\n",
            encoding="utf-8",
        )
        return ParsedDocument(character_count=0, files=("index.md",))
    if len(text) <= INLINE_DOCUMENT_MAX_CHARS:
        (output_dir / "index.md").write_text(
            f"# {title}\n\n字符数：{len(text)}\n\n{text}\n",
            encoding="utf-8",
        )
        return ParsedDocument(character_count=len(text), files=("index.md",))
    parts: list[str] = []
    for offset in range(0, len(text), DOCUMENT_PART_SIZE):
        filename = f"part-{len(parts) + 1:03d}.md"
        (output_dir / filename).write_text(text[offset : offset + DOCUMENT_PART_SIZE], encoding="utf-8")
        parts.append(filename)
    index_lines = [f"# {title}", "", f"字符数：{len(text)}", ""]
    index_lines.extend(f"- [{filename}]({filename})" for filename in parts)
    (output_dir / "index.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    return ParsedDocument(
        character_count=len(text),
        files=tuple(["index.md", *parts]),
    )


def _parse_text(source: Path) -> str:
    return source.read_text(encoding="utf-8-sig")


def _parse_csv(source: Path, *, max_chars: int | None = None) -> str:
    with source.open(encoding="utf-8-sig", newline="") as handle:
        rows = ([_plain(cell) for cell in row] for row in csv.reader(handle))
        return _markdown_table(rows, max_chars=max_chars)


def _markdown_table(rows, *, max_chars: int | None = None) -> str:
    buffered: list[list[str]] = []
    approx_chars = 0
    for row in rows:
        buffered.append(row)
        if max_chars is not None:
            # 每行至少贡献单元格文本与分隔符；提前截停避免超大表把全部行物化进内存。
            approx_chars += sum(len(cell) for cell in row) + max(len(row), 1) * 3 + 2
            if approx_chars > max_chars:
                raise DocumentParseError("解析后的附件内容过大。", "parse_output_too_large")
    if not buffered:
        return ""
    width = max(len(row) for row in buffered)
    lines = [
        "| " + " | ".join(buffered[0] + [""] * (width - len(buffered[0]))) + " |",
        "| " + " | ".join("---" for _ in range(width)) + " |",
    ]
    total = len(lines[0]) + len(lines[1]) + 1
    if max_chars is not None and total > max_chars:
        raise DocumentParseError("解析后的附件内容过大。", "parse_output_too_large")
    for row in buffered[1:]:
        line = "| " + " | ".join(row + [""] * (width - len(row))) + " |"
        total += len(line) + 1
        if max_chars is not None and total > max_chars:
            raise DocumentParseError("解析后的附件内容过大。", "parse_output_too_large")
        lines.append(line)
    return "\n".join(lines)


def _parse_json(source: Path) -> str:
    try:
        return "```json\n" + json.dumps(json.loads(_parse_text(source)), ensure_ascii=False, indent=2) + "\n```"
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise DocumentParseError("JSON 文件格式无效。", "attachment_invalid") from exc


def _parse_xlsx(source: Path, *, max_chars: int | None = None) -> str:
    try:
        from openpyxl import load_workbook

        # 原件在存储层落盘为无扩展名的 blob，传只读二进制文件句柄可避免
        # openpyxl 拒绝无扩展名路径，同时避免整文件读入内存 BytesIO。
        with source.open("rb") as handle:
            workbook = load_workbook(
                handle,
                read_only=True,
                data_only=True,
            )
            try:
                sheets = (
                    (
                        sheet.title,
                        (
                            [_plain(cell) for cell in row]
                            for row in sheet.iter_rows(values_only=True)
                        ),
                    )
                    for sheet in workbook.worksheets
                )
                return _workbook_text(sheets, max_chars=max_chars)
            finally:
                workbook.close()
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("XLSX 解析失败。") from exc


def _xls_cell_text(cell: xlrd.sheet.Cell, datemode: int) -> str:
    if cell.ctype == xlrd.XL_CELL_DATE:
        return _plain(xlrd.xldate_as_datetime(cell.value, datemode))
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return _plain(bool(cell.value))
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(cell.value, "#ERROR!")
    return _plain(cell.value)


def _workbook_text(sheets, *, max_chars: int | None = None) -> str:
    sections: list[str] = []
    consumed = 0
    for title, rows in sheets:
        remaining = None if max_chars is None else max(max_chars - consumed, 0)
        table = _markdown_table((row for row in rows if any(row)), max_chars=remaining)
        if table:
            section = f"## {title}\n\n{table}"
            consumed += len(section) + (2 if sections else 0)
            if max_chars is not None and consumed > max_chars:
                raise DocumentParseError("解析后的附件内容过大。", "parse_output_too_large")
            sections.append(section)
    return "\n\n".join(sections)


def _parse_xls(source: Path, *, max_chars: int | None = None) -> str:
    try:
        with xlrd.open_workbook(str(source), on_demand=True) as workbook:
            sheets = (
                (
                    sheet.name,
                    (
                        [_xls_cell_text(cell, workbook.datemode) for cell in row]
                        for row in sheet.get_rows()
                    ),
                )
                for sheet in workbook.sheets()
            )
            return _workbook_text(sheets, max_chars=max_chars)
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError("XLS 解析失败。") from exc


def parse_document(
    source: Path,
    output_dir: Path,
    *,
    max_chars: int,
    original_name: str | None = None,
) -> ParsedDocument:
    """按上传时的安全展示名选择解析器，物理原文名可以固定为 ``blob``。"""

    display_name = original_name or source.name
    extension = Path(display_name).suffix.lower()
    try:
        if extension in {".txt", ".md"}:
            text = _parse_text(source)
        elif extension == ".csv":
            text = _parse_csv(source, max_chars=max_chars)
        elif extension == ".json":
            text = _parse_json(source)
        elif extension == ".xls":
            text = _parse_xls(source, max_chars=max_chars)
        elif extension == ".xlsx":
            text = _parse_xlsx(source, max_chars=max_chars)
        else:
            raise DocumentParseError("暂不支持该附件类型。", "unsupported_attachment_type")
    except DocumentParseError:
        raise
    except (OSError, UnicodeError) as exc:
        raise DocumentParseError("附件读取失败。") from exc
    return write_document_parts(output_dir, display_name, text, max_chars)
