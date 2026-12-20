"""Create data/clinic.xlsx: the fictional database for Riverside Family Clinic.

Everything here is made up. Names, phone numbers and appointments are fictional,
and nothing in this workbook is a real booking.

Run:  python make_data.py          (add --yes to overwrite without asking)

The data is deterministic: run it twice on the same day and you get the same file.
Dates are relative to "today" so the demo never goes stale.
"""
import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

DATA_FILE = Path(__file__).parent / "data" / "clinic.xlsx"

# Sheet name -> header row. Other modules (sheets.py, selftest.py) rely on these names.
SHEETS = {
    "doctors": ["doctor_id", "name", "specialty"],
    "slots": ["slot_id", "doctor_id", "date", "time", "status"],
    "appointments": ["code", "patient_name", "phone", "doctor_id", "date", "time", "status", "created_at"],
    "customers": ["phone", "name", "last_summary", "preferred_doctor", "call_count", "last_call_at"],
    "calls": ["call_id", "caller_phone", "started_at", "duration_s", "intent", "outcome",
              "tools_used", "tool_errors", "avg_latency_s", "escalated", "turns"],
    "handoffs": ["call_id", "caller_phone", "reason", "summary", "created_at"],
}

DOCTORS = [
    ("doc_rao", "Dr. Anita Rao", "General Medicine"),
    ("doc_mehta", "Dr. Kabir Mehta", "Paediatrics"),
    ("doc_iyer", "Dr. Sana Iyer", "Dermatology"),
]

DAYS_AHEAD = 14
# 09:00, 09:30 ... 16:30 -> 16 slots a day
SLOT_TIMES = [f"{h:02d}:{m:02d}" for h in range(9, 17) for m in (0, 30)]


# ---------- dates ----------

def clinic_days(today: date) -> list[date]:
    """The next 14 days after today, skipping Sundays (the clinic is closed)."""
    days = [today + timedelta(days=n) for n in range(1, DAYS_AHEAD + 1)]
    return [d for d in days if d.weekday() != 6]


def next_clinic_day(day: date) -> date:
    """`day` itself, or the next Monday if it falls on a Sunday."""
    return day + timedelta(days=1) if day.weekday() == 6 else day


# ---------- slots ----------

def is_booked_by_rule(day_no: int, doctor_no: int, slot_no: int) -> bool:
    """A fixed pattern (not random) that books exactly 1 slot in 4."""
    return (day_no * 3 + doctor_no * 2 + slot_no) % 4 == 0


def build_slots(today: date) -> list[list]:
    rows = []
    for day_no, day in enumerate(clinic_days(today)):
        for doctor_no, (doctor_id, _, _) in enumerate(DOCTORS):
            for slot_no, time in enumerate(SLOT_TIMES):
                booked = is_booked_by_rule(day_no, doctor_no, slot_no)
                # Demo edge case: Dr. Rao's 10:00 is ALWAYS taken, so users
                # can watch the agent handle "that slot is gone, here are others".
                if doctor_id == "doc_rao" and time == "10:00":
                    booked = True
                rows.append([None, doctor_id, day.isoformat(), time, "booked" if booked else "free"])
    for number, row in enumerate(rows, start=1):
        row[0] = f"S{number:04d}"
    return rows


# ---------- seed rows ----------

def build_appointments(today: date) -> list[list]:
    """Two fictional bookings. If 'tomorrow' is a Sunday we use Monday instead."""
    created = f"{today.isoformat()} 09:00:00"
    first = next_clinic_day(today + timedelta(days=1))
    second = next_clinic_day(today + timedelta(days=2))
    return [
        ["BK301", "Aarav Shah", "9000000001", "doc_rao", first.isoformat(), "11:00", "confirmed", created],
        ["BK302", "Meera Nair", "9000000002", "doc_iyer", second.isoformat(), "14:00", "confirmed", created],
    ]


def build_customers(today: date) -> list[list]:
    def ago(days: int) -> str:
        return f"{(today - timedelta(days=days)).isoformat()} 10:30:00"

    return [
        ["9000000001", "Aarav Shah", "Booked a general check-up with Dr. Rao.", "doc_rao", 2, ago(3)],
        ["9000000002", "Meera Nair", "Asked about a skin rash; booked Dr. Iyer.", "doc_iyer", 1, ago(2)],
        ["9000000003", "Rohan Patel", "Asked about clinic hours for his son's vaccination.", "doc_mehta", 1, ago(5)],
    ]


def mark_booked(slots: list[list], appointments: list[list]) -> None:
    """Every confirmed seed appointment must occupy its slot."""
    taken = {(a[3], a[4], a[5]) for a in appointments if a[6] == "confirmed"}
    for slot in slots:
        if (slot[1], slot[2], slot[3]) in taken:
            slot[4] = "booked"


# ---------- workbook ----------

def build_workbook(today: date) -> Workbook:
    appointments = build_appointments(today)
    slots = build_slots(today)
    mark_booked(slots, appointments)

    contents = {
        "doctors": [list(d) for d in DOCTORS],
        "slots": slots,
        "appointments": appointments,
        "customers": build_customers(today),
        "calls": [],
        "handoffs": [],
    }
    wb = Workbook()
    wb.remove(wb.active)  # drop the default empty sheet
    for name, headers in SHEETS.items():
        ws = wb.create_sheet(name)
        ws.append(headers)
        for row in contents[name]:
            ws.append(row)
        style_sheet(ws)
    return wb


def style_sheet(ws) -> None:
    """Bold + frozen header row, and column widths that fit the content."""
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "A2"
    for column in ws.columns:
        longest = max(len(str(cell.value)) for cell in column if cell.value is not None)
        ws.column_dimensions[get_column_letter(column[0].column)].width = min(longest + 3, 60)


# ---------- overwrite safety ----------

def count_user_data(path: Path) -> dict[str, int]:
    """Rows that came from real use of the agent (calls, handoffs, extra bookings)."""
    try:
        wb = load_workbook(path, read_only=True)
    except Exception:
        return {}  # unreadable file: nothing worth protecting
    found = {}
    for sheet, seeded in (("calls", 0), ("handoffs", 0), ("appointments", 2)):
        if sheet in wb.sheetnames:
            extra = wb[sheet].max_row - 1 - seeded  # minus header row
            if extra > 0:
                found[sheet] = extra
    wb.close()
    return found


def confirm_overwrite(path: Path, auto_yes: bool) -> bool:
    extra = count_user_data(path)
    if not extra or auto_yes:
        return True
    summary = ", ".join(f"{n} extra rows in '{sheet}'" for sheet, n in extra.items())
    print(f"{path.name} already holds data from earlier runs ({summary}).")
    if not sys.stdin.isatty():
        print("Not overwriting. Re-run with --yes if you really want a fresh file.")
        return False
    return input("Overwrite and lose that data? [y/N] ").strip().lower() == "y"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Create the fictional clinic workbook.")
    parser.add_argument("--yes", action="store_true", help="overwrite without asking")
    args = parser.parse_args(argv)

    if DATA_FILE.exists() and not confirm_overwrite(DATA_FILE, args.yes):
        print("Kept the existing file.")
        return 1
    DATA_FILE.parent.mkdir(exist_ok=True)
    build_workbook(date.today()).save(DATA_FILE)
    print(f"Created {DATA_FILE.relative_to(Path(__file__).parent)} (fictional data only).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
