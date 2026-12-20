"""The agent's tools: definitions (what the LLM sees) and handlers (what we run).

Phase 2 has two READ tools: check_availability and check_appointment.
Every result is a dict with a "status" key and "simulation": True, so Maya
(and you, reading the transcript) can always tell this is a demo.

Dates the caller may say, parsed by parse_date() against today's date:
  2026-12-21 (or 2026/12/21)      today, tomorrow, day after tomorrow
  Monday, next Friday, this Sat   21 December, 21st December 2026, December 21, Dec 21
  the 21st                        (a past day or month rolls forward to the next one)
"""
import copy
import json
import re
from datetime import date, timedelta

from kit import sheets

MAX_DAYS_AHEAD = 14   # the workbook only holds the next fourteen days
MAX_TIMES = 5         # how many free times we return

# ---------- tool definitions (sent to Deepgram in Settings) ----------

TOOLS = [
    {
        "name": "check_availability",
        "description": (
            "Call this to look up free appointment times for one doctor on one day. "
            "Call it every time the caller asks about availability or wants to book, BEFORE you "
            "mention any time, and again whenever they change the doctor or the day. "
            "Do not guess times."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "doctor_or_service": {
                    "type": "string",
                    "description": "The doctor's name or kind of care the caller asked for, "
                                   "e.g. 'Dr. Rao', 'Mehta', 'general', 'children', 'skin'.",
                },
                "date": {
                    "type": "string",
                    "description": "The day to check. Prefer YYYY-MM-DD, computed from today's date in "
                                   "your instructions. A day name like 'Monday' or the word 'tomorrow' also works.",
                },
            },
            "required": ["doctor_or_service", "date"],
        },
        "initial_agent_filler": False,
        "agent_filler_max_count": 3,
        "agent_filler_interval_ms": 5000,
    },
    {
        "name": "check_appointment",
        "description": (
            "Call this to look up an existing appointment from its confirmation code. "
            "Call it as soon as the caller gives a code such as BK301, or asks whether "
            "their appointment is confirmed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "confirmation_code": {
                    "type": "string",
                    "description": "The confirmation code exactly as the caller said it, e.g. 'BK301'.",
                },
            },
            "required": ["confirmation_code"],
        },
        "initial_agent_filler": False,
        "agent_filler_max_count": 3,
        "agent_filler_interval_ms": 5000,
    },
]


def tool_definitions() -> list[dict]:
    """Copies of the tool definitions. The agent_filler_* fields are dropped: Deepgram only accepts them
    together with agent.think_live (a real server answered INVALID_SETTINGS), so the demo leaves them out."""
    definitions = copy.deepcopy(TOOLS)
    for definition in definitions:
        for key in ("initial_agent_filler", "agent_filler_max_count", "agent_filler_interval_ms"):
            definition.pop(key, None)
    return definitions


# ---------- doctors ----------

# Words callers use for each doctor, besides the names and specialties in the workbook.
SYNONYMS = {
    "doc_rao": ["general", "gp", "family", "general practitioner"],
    "doc_mehta": ["children", "child", "kids", "kid", "paediatrics", "pediatrics", "paediatrician", "pediatrician"],
    "doc_iyer": ["skin", "dermatology", "dermatologist", "rash"],
}


def _words(text: str) -> str:
    return " ".join(re.findall(r"[a-z]+", str(text).lower()))


def find_doctor(text: str) -> tuple[dict | None, str]:
    """Match what the caller said to ONE doctor row. Returns (doctor, '') or (None, reason)."""
    doctors = sheets.load_sheet("doctors")
    said = f" {_words(text)} "
    matched = []
    for doctor in doctors:
        names = _words(doctor["name"]).split()
        aliases = [n for n in names if n != "dr"] + [_words(doctor["specialty"])] + SYNONYMS.get(doctor["doctor_id"], [])
        if any(f" {alias} " in said for alias in aliases if alias):
            matched.append(doctor)
    if len(matched) == 1:
        return matched[0], ""
    options = ", ".join(f"{d['name']} ({d['specialty']})" for d in doctors)
    if matched:
        return None, f"That matches more than one doctor. Please pick one of: {options}."
    return None, f"I don't know a doctor or service called '{text}'. We have: {options}."


# ---------- dates ----------

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july",
          "august", "september", "october", "november", "december"]
DATE_HELP = "Use a date like 2026-12-21, a day name like Monday, or 'tomorrow'."


def _month_number(word: str) -> int | None:
    for number, month in enumerate(MONTHS, start=1):
        if word == month or (len(word) >= 3 and month.startswith(word)):
            return number
    return None


def _build(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None  # e.g. 31 February


def _roll_forward(month: int, day: int, today: date) -> date | None:
    """A date with no year means the next time it happens (this year, else next year)."""
    result = _build(today.year, month, day)
    if result and result < today:
        result = _build(today.year + 1, month, day)
    return result


def parse_date(text: str, today: date) -> date | None:
    """Turn what the caller said into a date, or None if we cannot read it."""
    t = " ".join(str(text).lower().replace(",", " ").split())
    t = re.sub(r"\b(on|the|of|this|next|coming)\b", " ", t)
    t = " ".join(t.split())

    if re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", t):
        year, month, day = map(int, re.split(r"[-/]", t))
        return _build(year, month, day)
    offsets = {"today": 0, "tomorrow": 1, "day after tomorrow": 2}
    if t in offsets:
        return today + timedelta(days=offsets[t])
    for number, name in enumerate(WEEKDAYS):
        if t in (name, name[:3]):
            # "Monday" always means the NEXT Monday, never today.
            return today + timedelta(days=(number - today.weekday() - 1) % 7 + 1)

    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", t)
    match = re.fullmatch(r"(\d{1,2}) ([a-z]+)(?: (\d{4}))?", t) or \
        re.fullmatch(r"([a-z]+) (\d{1,2})(?: (\d{4}))?", t)
    if match:
        first, second, year = match.groups()
        day, month = (int(first), _month_number(second)) if first.isdigit() else (int(second), _month_number(first))
        if month:
            return _build(int(year), month, day) if year else _roll_forward(month, day, today)
    if re.fullmatch(r"\d{1,2}", t):  # "the 21st"
        day = int(t)
        for months_ahead in (0, 1):
            month = (today.month - 1 + months_ahead) % 12 + 1
            result = _build(today.year + (today.month - 1 + months_ahead) // 12, month, day)
            if result and result >= today:
                return result
    return None


# ---------- results ----------

def _result(status: str, **fields) -> dict:
    return {"status": status, "simulation": True, **fields}


def _day_name(day: date) -> str:
    return day.strftime("%A")


def _free_times(doctor_id: str, day: str) -> list[str]:
    rows = sheets.find_rows("slots", doctor_id=doctor_id, date=day, status="free")
    return sorted(row["time"] for row in rows)


def _next_free_day(doctor_id: str, after: date, today: date) -> date | None:
    last = today + timedelta(days=MAX_DAYS_AHEAD)
    day = after + timedelta(days=1)
    while day <= last:
        if _free_times(doctor_id, day.isoformat()):
            return day
        day += timedelta(days=1)
    return None


# ---------- handlers ----------

def check_availability(args: dict, today: date) -> dict:
    doctor, problem = find_doctor(args.get("doctor_or_service", ""))
    if not doctor:
        return _result("invalid_request", message=problem)

    day = parse_date(args.get("date", ""), today)
    if day is None:
        return _result("invalid_request", message=f"I could not understand the date '{args.get('date', '')}'. {DATE_HELP}")
    if day < today:
        return _result("invalid_request", message=f"{day.isoformat()} is in the past. Please pick a day from tomorrow onward.")
    if day > today + timedelta(days=MAX_DAYS_AHEAD):
        return _result("invalid_request", message=f"We only book up to {MAX_DAYS_AHEAD} days ahead, "
                                                  f"until {(today + timedelta(days=MAX_DAYS_AHEAD)).isoformat()}.")
    if day.weekday() == 6:
        return _result("invalid_request", message=f"The clinic is closed on Sundays ({day.isoformat()}). We are open Monday to Saturday.")

    times = _free_times(doctor["doctor_id"], day.isoformat())
    if not times:
        following = _next_free_day(doctor["doctor_id"], day, today)
        return _result("no_availability", doctor_name=doctor["name"], date=day.isoformat(), day=_day_name(day),
                       next_available_date=following.isoformat() if following else None,
                       next_available_day=_day_name(following) if following else None,
                       message=f"{doctor['name']} has no free times on {day.isoformat()}.")
    return _result("success", doctor_name=doctor["name"], date=day.isoformat(), day=_day_name(day),
                   free_times=times[:MAX_TIMES])


def normalise_code(code) -> str:
    """'bk-301', ' BK 301 ' and 'Bk301' all become 'BK301'."""
    return re.sub(r"[^A-Za-z0-9]", "", str(code)).upper()


def check_appointment(args: dict, today: date) -> dict:
    code = normalise_code(args.get("confirmation_code", ""))
    if not code:
        return _result("invalid_request", message="No confirmation code was given.")
    appointment = sheets.get_row("appointments", "code", code)
    if not appointment:
        return _result("not_found", message=f"There is no appointment with code {code}.")
    doctor = sheets.get_row("doctors", "doctor_id", appointment["doctor_id"]) or {}
    # Deliberately NOT returning the phone number or last name: the agent never needs to say them.
    return _result("success", confirmation_code=code,
                   patient_first_name=str(appointment["patient_name"]).split()[0],
                   doctor_name=doctor.get("name", appointment["doctor_id"]),
                   date=appointment["date"], time=appointment["time"],
                   appointment_status=appointment["status"])


HANDLERS = {"check_availability": check_availability, "check_appointment": check_appointment}


def run_tool(name: str, arguments: str, today: date | None = None) -> dict:
    """Run one tool call. `arguments` is the JSON string Deepgram sends. Never raises."""
    handler = HANDLERS.get(name)
    if handler is None:
        return _result("error", message=f"Unknown tool '{name}'.")
    try:
        args = json.loads(arguments) if arguments and arguments.strip() else {}
    except json.JSONDecodeError:
        return _result("error", message="The tool arguments were not valid JSON.")
    if not isinstance(args, dict):
        return _result("error", message="The tool arguments must be a JSON object.")
    try:
        return handler(args, today or date.today())
    except sheets.DataError as error:
        return _result("error", message=f"The clinic schedule is not available right now. ({error})")
    except Exception as error:  # a bug in a handler must never crash the call
        return _result("error", message=f"The tool failed ({type(error).__name__}).")


def data_warning(today: date | None = None) -> str:
    """A hint to show at start-up if the workbook is missing or its dates have run out."""
    today = today or date.today()
    try:
        days = {row["date"] for row in sheets.load_sheet("slots")}
    except sheets.DataError as error:
        return str(error)
    if not any(day > today.isoformat() for day in days):
        return "The schedule in clinic.xlsx is out of date. Run:  python make_data.py --yes"
    return ""
