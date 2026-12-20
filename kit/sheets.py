"""The only module that touches Excel. Everything else asks for rows (plain dicts).

Reading never changes the file. Writing goes through transaction(): it loads the
workbook, lets you make several changes, then saves them ALL AT ONCE by writing a
temporary file and swapping it in. A crash half-way therefore leaves the original
untouched. Each call re-opens the file, so edits you make in Excel show up on the
next question (fine for a demo; a real system would use a database).
"""
import os
import tempfile
import threading
from contextlib import contextmanager
from datetime import date, datetime, time
from pathlib import Path

from openpyxl import load_workbook

from kit.settings import PROJECT_ROOT

DATA_FILE = PROJECT_ROOT / "data" / "clinic.xlsx"
FIX = "Run:  python make_data.py"


class DataError(RuntimeError):
    """The clinic workbook is missing or does not look right. The message says how to fix it."""


class WorkbookLocked(DataError):
    """The file cannot be written, usually because it is open in Excel (common on Windows)."""
    code = "workbook_locked"

    def __init__(self, path: Path):
        super().__init__(f"{path.name} is locked or read-only. Close it in Excel (or any other program) and try again.")


# One lock for the whole process: two tool calls can never write at the same moment.
_WRITE_LOCK = threading.Lock()


def _open(path: Path):
    if not path.exists():
        raise DataError(f"{path.name} was not found. {FIX}")
    try:
        return load_workbook(path, read_only=True, data_only=True)
    except PermissionError as error:
        raise WorkbookLocked(path) from error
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


def headers(name: str, path: Path | None = None) -> list[str]:
    """The column names of one sheet (works even when the sheet has no rows yet)."""
    path = path or DATA_FILE
    workbook = _open(path)
    try:
        if name not in workbook.sheetnames:
            raise DataError(f"Sheet '{name}' is missing from {path.name} (found: {', '.join(workbook.sheetnames)}). {FIX}")
        first = next(workbook[name].iter_rows(max_row=1, values_only=True), ())
    finally:
        workbook.close()
    return [str(cell) for cell in first if cell is not None]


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


# ---------- writing ----------

class Transaction:
    """A workbook held in memory. Changes only reach the disk when the `with` block ends cleanly."""

    def __init__(self, workbook, path: Path):
        self._workbook = workbook
        self._path = path
        self.changed = False  # a block that only looked at data must not rewrite the file

    def _sheet(self, name: str):
        if name not in self._workbook.sheetnames:
            raise DataError(f"Sheet '{name}' is missing from {self._path.name}. {FIX}")
        return self._workbook[name]

    @staticmethod
    def _headers(sheet) -> list:
        return [cell.value for cell in sheet[1]]

    def _indexed_rows(self, name: str):
        """Yield (excel_row_number, {column: value}) for every non-empty row."""
        sheet = self._sheet(name)
        headers = self._headers(sheet)
        for number, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
            if any(cell is not None for cell in row):
                yield number, dict(zip(headers, map(_plain, row)))

    def rows(self, name: str) -> list[dict]:
        return [record for _, record in self._indexed_rows(name)]

    def find_rows(self, name: str, **filters) -> list[dict]:
        rows = self.rows(name)
        for column in filters:
            _require_column(name, rows, column)
        return [row for row in rows if all(str(row[col]) == str(want) for col, want in filters.items())]

    def get_row(self, name: str, key_column: str, key) -> dict | None:
        matches = self.find_rows(name, **{key_column: key})
        return matches[0] if matches else None

    def append_row(self, name: str, values: dict) -> None:
        sheet = self._sheet(name)
        headers = self._headers(sheet)
        unknown = set(values) - set(headers)
        if unknown:  # a typo here would silently lose data, so fail loudly instead
            raise DataError(f"Sheet '{name}' has no column(s) {sorted(unknown)} (has: {headers}).")
        sheet.append([values.get(header) for header in headers])
        self.changed = True

    def update_row(self, name: str, key_column: str, key, fields: dict) -> None:
        sheet = self._sheet(name)
        headers = self._headers(sheet)
        unknown = (set(fields) | {key_column}) - set(headers)
        if unknown:
            raise DataError(f"Sheet '{name}' has no column(s) {sorted(unknown)} (has: {headers}).")
        for number, record in self._indexed_rows(name):
            if str(record[key_column]) == str(key):
                for column, value in fields.items():
                    sheet.cell(row=number, column=headers.index(column) + 1, value=value)
                self.changed = True
                return
        raise DataError(f"Sheet '{name}' has no row where {key_column} = {key}.")


def _save_atomically(workbook, path: Path) -> None:
    """Write to a temp file in the SAME folder, then swap it in with one rename."""
    handle, temp_name = tempfile.mkstemp(prefix=".clinic-", suffix=".tmp", dir=path.parent)
    os.close(handle)
    try:
        workbook.save(temp_name)
        os.replace(temp_name, path)  # atomic: readers see the old file or the new one, never half
    finally:
        if os.path.exists(temp_name):  # only true if something failed before the swap
            os.remove(temp_name)


@contextmanager
def transaction(path: Path | None = None):
    """Make changes safely:  with sheets.transaction() as tx: tx.append_row(...); tx.update_row(...)

    The lock is held for the whole block, so "check the slot is free" and "book it" cannot be
    interleaved with another call. If the block raises, nothing is saved.
    """
    path = path or DATA_FILE
    with _WRITE_LOCK:
        if not path.exists():
            raise DataError(f"{path.name} was not found. {FIX}")
        try:
            workbook = load_workbook(path)  # full mode (not read-only) so styles survive the save
        except PermissionError as error:
            raise WorkbookLocked(path) from error
        except Exception as error:
            raise DataError(f"{path.name} could not be opened ({type(error).__name__}). {FIX}") from error
        try:
            tx = Transaction(workbook, path)
            yield tx
            if tx.changed:
                try:
                    _save_atomically(workbook, path)
                except PermissionError as error:
                    raise WorkbookLocked(path) from error
        finally:
            workbook.close()


def append_row(sheet: str, values: dict, path: Path | None = None) -> None:
    with transaction(path) as tx:
        tx.append_row(sheet, values)


def update_row(sheet: str, key_column: str, key, fields: dict, path: Path | None = None) -> None:
    with transaction(path) as tx:
        tx.update_row(sheet, key_column, key, fields)
