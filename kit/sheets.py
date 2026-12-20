"""The only module that touches Excel. Everything else asks for rows (plain dicts).

Reading is read-only: we never save the workbook here, so the file cannot be changed
by accident. Each call re-opens the file, so edits you make in Excel show up on the
next question (fine for a demo; a real system would use a database).
"""
from datetime import date, datetime, time
from pathlib import Path

from openpyxl import load_workbook

from kit.settings import PROJECT_ROOT

DATA_FILE = PROJECT_ROOT / "data" / "clinic.xlsx"
FIX = "Run:  python make_data.py"


class DataError(RuntimeError):
    """The clinic workbook is missing or does not look right. The message says how to fix it."""


def _open(path: Path):
    if not path.exists():
        raise DataError(f"{path.name} was not found. {FIX}")
    try:
        return load_workbook(path, read_only=True, data_only=True)
    except Exception as error:  # a corrupt file, or one locked by another program
        raise DataError(f"{path.name} could not be opened ({type(error).__name__}). "
                        f"Close it in Excel if it is open, or recreate it. {FIX}") from error


def _plain(value):
    """Excel may hand back dates or times; the rest of the kit expects plain strings."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat(sep=" ", timespec="seconds") if value.time() != time(0) else value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.strftime("%H:%M")
    return value


def load_sheet(name: str, path: Path | None = None) -> list[dict]:
    """All rows of one sheet as a list of {column: value} dicts."""
    path = path or DATA_FILE
    workbook = _open(path)
    try:
        if name not in workbook.sheetnames:
            raise DataError(f"Sheet '{name}' is missing from {path.name} (found: {', '.join(workbook.sheetnames)}). {FIX}")
        rows = workbook[name].iter_rows(values_only=True)
        headers = next(rows, None)
        if not headers or headers[0] is None:
            raise DataError(f"Sheet '{name}' has no header row. {FIX}")
        records = [dict(zip(headers, map(_plain, row))) for row in rows if any(cell is not None for cell in row)]
    finally:
        workbook.close()
    return records


def _require_column(name: str, rows: list[dict], column: str) -> None:
    if rows and column not in rows[0]:
        raise DataError(f"Sheet '{name}' has no column '{column}' (has: {', '.join(map(str, rows[0]))}). {FIX}")


def find_rows(name: str, path: Path | None = None, **filters) -> list[dict]:
    """Rows where every column equals its filter value, e.g. find_rows('slots', doctor_id='doc_rao')."""
    rows = load_sheet(name, path)
    for column in filters:
        _require_column(name, rows, column)
    return [row for row in rows if all(str(row[col]) == str(want) for col, want in filters.items())]


def get_row(name: str, key_column: str, key, path: Path | None = None) -> dict | None:
    """The first row whose key_column equals key, or None."""
    matches = find_rows(name, path, **{key_column: key})
    return matches[0] if matches else None
