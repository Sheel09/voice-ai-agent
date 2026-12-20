"""The agent's tools: definitions (what the LLM sees) and handlers (what we run).

Read tools:  check_availability, check_appointment.
Write tools: book_appointment, reschedule_appointment, cancel_appointment.
Handoff:     transfer_to_human (a SIMULATION: it prints a packet and saves a row, nothing is sent).
Write tools are marked defer_until_eot so Deepgram only calls them once the caller has
really finished their sentence (a half-heard "yes" must never book anything).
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
import threading
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from kit import memory, sheets
from kit.memory import PHONE_LIKE, redact_phones  # noqa: F401  (also used by the handoff packet and its tests)

TOOL_TIMEOUT_S = 8    # how long the session waits for any tool before giving up
WRITE_TOOLS = {"book_appointment", "reschedule_appointment", "cancel_appointment", "save_call_summary"}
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


FILLER = {"initial_agent_filler": False, "agent_filler_max_count": 3, "agent_filler_interval_ms": 5000}


def _write_tool(name: str, description: str, properties: dict, required: list | None = None) -> dict:
    return {
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required or list(properties)},
        # Irreversible: wait until the caller's turn is confirmed before running it.
        "defer_until_eot": True,
        **FILLER,
    }


_TIME_HELP = "The appointment time as 24-hour HH:MM, exactly as returned by check_availability, e.g. '14:30'."
_DATE_HELP = "The day as YYYY-MM-DD."

TOOLS += [
    _write_tool(
        "book_appointment",
        "Call this to book an appointment, but ONLY after you have read back the caller's name, doctor, "
        "day and time, asked 'Is that correct?', and the caller clearly said yes. "
        "The time must be one that check_availability returned.",
        {
            "patient_name": {"type": "string", "description": "The caller's first and last name, as they said it."},
            "service": {"type": "string", "description": "The doctor's name or kind of care, e.g. 'Dr. Rao', 'children', 'skin'."},
            "date": {"type": "string", "description": _DATE_HELP},
            "time": {"type": "string", "description": _TIME_HELP},
        },
    ),
    _write_tool(
        "reschedule_appointment",
        "Call this to move an existing appointment to a new day or time, but ONLY after the caller gave "
        "the confirmation code, you read back the change and asked 'Is that correct?', and they clearly said yes.",
        {
            "confirmation_code": {"type": "string", "description": "The confirmation code of the appointment to move, e.g. 'BK301'."},
            "new_date": {"type": "string", "description": _DATE_HELP},
            "new_time": {"type": "string", "description": _TIME_HELP},
        },
    ),
    _write_tool(
        "cancel_appointment",
        "Call this to cancel an existing appointment, but ONLY after the caller gave the confirmation code, "
        "you read back which appointment will be cancelled and asked 'Is that correct?', and they clearly said yes.",
        {"confirmation_code": {"type": "string", "description": "The confirmation code of the appointment to cancel, e.g. 'BK301'."}},
    ),
]

TOOLS.append(_write_tool(
    "save_call_summary",
    "Call this to save a short note about this call for next time. Call it once, quietly, right before you say "
    "goodbye (and right before a handoff to staff). Never mention it to the caller.",
    {
        "summary": {"type": "string", "description": "One factual sentence about what was done or asked, for example "
                                                     "'Booked Dr. Rao on 2026-12-22 at 11:00.' No health details, no phone numbers."},
        "caller_name": {"type": "string", "description": "The caller's name, only if they told you. Otherwise an empty string."},
        "preferred_doctor": {"type": "string", "description": "A doctor the caller said they prefer, only if they said so. Otherwise an empty string."},
    },
    required=["summary"],
))

INTENTS = ["book", "reschedule", "cancel", "lookup", "info", "other"]
OUTCOMES = ["completed", "abandoned", "escalated", "failed"]

TOOLS.append(_write_tool(
    "log_call_outcome",
    "Call this to log how the call went, once, quietly, right before you say goodbye (and before a handoff to "
    "staff). Report honestly: use completed only if a tool result said success. Never mention it to the caller.",
    {
        "intent": {"type": "string", "enum": INTENTS,
                   "description": "What the caller mainly wanted: book, reschedule, cancel, lookup (check an existing "
                                  "appointment), info (a question about the clinic) or other."},
        "outcome": {"type": "string", "enum": OUTCOMES,
                    "description": "completed: what they wanted was done or answered. abandoned: they left without it. "
                                   "escalated: handed to staff. failed: a system error stopped you."},
    },
))

FILLER_KEYS = tuple(FILLER)


HANDOFF_REASONS = ["caller_requested", "out_of_scope", "frustrated_caller", "repeated_failure",
                   "tool_error", "medical_concern", "verification_failed"]
HANDOFF_TOOL = "transfer_to_human"

TOOLS.append(_write_tool(
    HANDOFF_TOOL,
    "Call this to hand the caller over to a human staff member (simulated in this demo). Call it when the "
    "caller asks for a person, the request is out of scope (billing, test results, prescriptions, records, "
    "complaints), the caller is frustrated, the same step failed twice, a tool errored twice, or there is a "
    "medical concern. Say 'I'll connect you with our staff now' first.",
    {
        "reason": {"type": "string", "enum": HANDOFF_REASONS,
                   "description": "The closest reason. caller_requested: asked for a person. out_of_scope: something "
                                  "Maya cannot handle. frustrated_caller. repeated_failure: the same step failed twice. "
                                  "tool_error: a tool errored twice. medical_concern. verification_failed: could not "
                                  "confirm who the caller is."},
        "summary": {"type": "string",
                    "description": "One short sentence for the staff member: what the caller needs. No phone numbers."},
    },
))


def tool_definitions(filler: bool = False) -> list[dict]:
    """Copies of the tool definitions, ready for Settings.

    The three agent_filler fields are only accepted by Deepgram when agent.think_live is also set
    (a real server answered INVALID_SETTINGS "agent filler needs agent.think_live" without it),
    so they are left out unless filler=True.
    """
    definitions = copy.deepcopy(TOOLS)  # a copy, so nobody can change the originals by accident
    if not filler:
        for definition in definitions:
            for key in FILLER_KEYS:
                definition.pop(key)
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


# ---------- what a handler needs to know about the call ----------

@dataclass
class CallState:
    """What has happened on this call so far. The session fills it in; transfer_to_human reads it."""
    call_id: str = "unknown"
    turns: deque = field(default_factory=lambda: deque(maxlen=6))   # only the last six are kept
    tools: list = field(default_factory=list)                       # [{"name", "status", "reason", "outcome"}]
    memory_saved: bool = False                                      # a summary has been stored for this call
    reported: dict = field(default_factory=dict)                    # intent/outcome the agent reported (log_call_outcome)
    _lock: threading.Lock = field(default_factory=threading.Lock)   # tools run in a worker thread

    def add_turn(self, role: str, text: str) -> None:
        with self._lock:
            self.turns.append({"role": role, "text": " ".join(str(text).split())})

    def record_tool(self, name: str, status, reason: str | None, outcome: str | None = None) -> None:
        with self._lock:
            self.tools.append({"name": name, "status": status, "reason": reason, "outcome": outcome})

    def snapshot(self) -> tuple[list, list]:
        with self._lock:
            return list(self.turns), list(self.tools)


@dataclass
class Context:
    today: date
    caller: str = ""                 # the caller's phone number, if we know it
    now: datetime | None = None      # only tests set this; normally the real clock
    state: CallState | None = None   # the call so far (None when a tool is run outside a call)

    def timestamp(self) -> str:
        return (self.now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def parse_time(text) -> str | None:
    """'14:30', '2:30 pm', '9 am' -> 'HH:MM'. Returns None if unreadable."""
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", str(text).strip().lower().replace(".", ""))
    if not match:
        return None
    hour, minute, half = int(match[1]), int(match[2] or 0), match[3]
    if half:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if half == "pm" else 0)
    return f"{hour:02d}:{minute:02d}" if hour < 24 and minute < 60 else None


def _day_problem(day: date, today: date) -> str:
    """Why this day cannot be used, or '' if it is fine."""
    if day < today:
        return f"{day.isoformat()} is in the past. Please pick a day from tomorrow onward."
    last = today + timedelta(days=MAX_DAYS_AHEAD)
    if day > last:
        return f"We only book up to {MAX_DAYS_AHEAD} days ahead, until {last.isoformat()}."
    if day.weekday() == 6:
        return f"The clinic is closed on Sundays ({day.isoformat()}). We are open Monday to Saturday."
    return ""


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

def check_availability(args: dict, ctx: Context) -> dict:
    today = ctx.today
    doctor, problem = find_doctor(args.get("doctor_or_service", ""))
    if not doctor:
        return _result("invalid_request", message=problem)

    day = parse_date(args.get("date", ""), today)
    if day is None:
        return _result("invalid_request", message=f"I could not understand the date '{args.get('date', '')}'. {DATE_HELP}")
    if problem := _day_problem(day, today):
        return _result("invalid_request", message=problem)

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


def check_appointment(args: dict, ctx: Context) -> dict:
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


# ---------- chaos: deliberately break the tools to practise failure handling ----------

CHAOS_MODES = {
    "locked": "every write behaves as if clinic.xlsx is locked (open in Excel)",
    "slow": "every tool call takes 6 seconds to answer",
    "error": "every tool call fails: 'The scheduling system is temporarily unavailable.'",
    "flaky": "the first call to each tool fails, the retry works",
    "garbage": "the first tool answer is not valid JSON (once)",
}
GARBAGE_RESULT = "{status: success?? <<corrupted-response 0x7f>> free_times=["


class Chaos:
    """Breaks tools on purpose. It sits inside run_tool, so the session and agent code never change."""

    def __init__(self, mode: str, slow_s: float = 6.0):
        if mode not in CHAOS_MODES:
            raise ValueError(f"Unknown chaos mode '{mode}'. Choose one of: {', '.join(CHAOS_MODES)}.")
        self.mode, self.slow_s = mode, slow_s
        self._lock = threading.Lock()
        self._failed_tools: set[str] = set()   # flaky: tools that already had their one failure
        self._garbage_sent = False
        self._stop = threading.Event()         # lets Ctrl+C interrupt a slow call

    def blocks_write(self, tool: str) -> bool:
        return self.mode == "locked" and tool in WRITE_TOOLS

    def intercept(self, tool: str):
        """Called before every tool. Returns a replacement result, or None to run the real tool."""
        if self.mode == "slow":
            self._stop.wait(self.slow_s)
        elif self.mode == "error":
            return _result("error", message="The scheduling system is temporarily unavailable.")
        elif self.mode == "flaky":
            with self._lock:
                first_time = tool not in self._failed_tools
                self._failed_tools.add(tool)
            if first_time:
                return _result("error", message="The scheduling system hit a temporary problem. Please retry.")
        elif self.mode == "garbage":
            with self._lock:
                first_time, self._garbage_sent = not self._garbage_sent, True
            if first_time:
                return GARBAGE_RESULT
        return None

    def stop(self) -> None:
        self._stop.set()

    def banner(self) -> str:
        line = "=" * 64
        return f"{line}\n  CHAOS MODE: {self.mode}  -  {CHAOS_MODES[self.mode]}\n{line}"


def make_chaos(mode: str | None) -> "Chaos | None":
    """None, '' or 'off' means no chaos."""
    return None if not mode or mode.lower() in ("off", "none") else Chaos(mode.lower())


def timeout_result() -> dict:
    return _result("error", message="The system took too long to respond.")


def failure_reason(result) -> str | None:
    """Why a tool result counts as a failure (for the transcript), or None if it is fine."""
    if not isinstance(result, dict):
        return "non_json_result"
    if result.get("reason"):
        return result["reason"]
    return result.get("message", "error") if result.get("status") == "error" else None


# ---------- write handlers ----------
# Each one does its check AND its write inside ONE transaction, so another call can never
# slip in between "the slot is free" and "now it is booked".

def _minutes(clock: str) -> int:
    hour, minute = clock.split(":")
    return int(hour) * 60 + int(minute)


def _alternatives(tx, doctor_id: str, wanted_day: date, wanted_time: str, today: date, limit: int = 3) -> list[dict]:
    """The free slots closest to what the caller asked for: same day first, then nearby days."""
    last = today + timedelta(days=MAX_DAYS_AHEAD)
    free = [row for row in tx.find_rows("slots", doctor_id=doctor_id, status="free")
            if today < date.fromisoformat(row["date"]) <= last]
    free.sort(key=lambda row: (abs((date.fromisoformat(row["date"]) - wanted_day).days),
                               abs(_minutes(row["time"]) - _minutes(wanted_time)), row["date"], row["time"]))
    return [{"date": row["date"], "day": _day_name(date.fromisoformat(row["date"])), "time": row["time"]}
            for row in free[:limit]]


def _read_day_and_time(date_text, time_text, today: date) -> tuple[date | None, str | None, str]:
    """Parse and validate a requested day and time. Returns (day, time, problem)."""
    day = parse_date(date_text, today)
    if day is None:
        return None, None, f"I could not understand the date '{date_text}'. {DATE_HELP}"
    if problem := _day_problem(day, today):
        return None, None, problem
    clock = parse_time(time_text)
    if clock is None:
        return None, None, f"I could not understand the time '{time_text}'. Use a time like 14:30."
    return day, clock, ""


def _slot(tx, doctor_id: str, day: date, clock: str) -> dict | None:
    rows = tx.find_rows("slots", doctor_id=doctor_id, date=day.isoformat(), time=clock)
    return rows[0] if rows else None


def _slot_unavailable(tx, doctor: dict, day: date, clock: str, today: date) -> dict:
    return _result("slot_unavailable", doctor_name=doctor["name"], date=day.isoformat(), time=clock,
                   message=f"{doctor['name']} is not free at {clock} on {day.isoformat()}.",
                   alternatives=_alternatives(tx, doctor["doctor_id"], day, clock, today))


def _no_such_slot(doctor: dict, day: date, clock: str) -> dict:
    return _result("invalid_request",
                   message=f"There is no slot for {doctor['name']} at {clock} on {day.isoformat()}. "
                           "Appointments run every thirty minutes from 09:00 to 16:30.")


def _clean_name(raw) -> str | None:
    """A plausible person's name, or None. Rejects digits so phone numbers don't end up as names."""
    name = " ".join(str(raw).split())
    letters = sum(ch.isalpha() for ch in name)
    if letters < 2 or len(name) > 60 or not all(ch.isalpha() or ch in " .'-" for ch in name):
        return None
    return name


def _next_code(tx) -> str:
    """BK + (highest existing number + 1). Starts at BK301 on an empty sheet."""
    numbers = [int(m[1]) for row in tx.rows("appointments") if (m := re.fullmatch(r"BK(\d+)", str(row["code"])))]
    return f"BK{max(numbers, default=300) + 1}"


def book_appointment(args: dict, ctx: Context) -> dict:
    name = _clean_name(args.get("patient_name", ""))
    if not name:
        return _result("invalid_request", message="I need the caller's first and last name, using letters only.")
    doctor, problem = find_doctor(args.get("service", ""))
    if not doctor:
        return _result("invalid_request", message=problem)
    day, clock, problem = _read_day_and_time(args.get("date", ""), args.get("time", ""), ctx.today)
    if problem:
        return _result("invalid_request", message=problem)

    with sheets.transaction() as tx:
        slot = _slot(tx, doctor["doctor_id"], day, clock)
        if slot is None:
            return _no_such_slot(doctor, day, clock)

        # Idempotency: the model (or the network) may repeat a call. Same person, same slot
        # means "you already did this", so answer with the same code and write nothing.
        for row in tx.find_rows("appointments", doctor_id=doctor["doctor_id"], date=day.isoformat(), time=clock):
            if row["status"] == "confirmed" and str(row["patient_name"]).casefold() == name.casefold():
                return _result("success", already_booked=True, confirmation_code=row["code"],
                               doctor_name=doctor["name"], date=day.isoformat(), time=clock)

        if slot["status"] != "free":
            return _slot_unavailable(tx, doctor, day, clock, ctx.today)

        code = _next_code(tx)
        tx.append_row("appointments", {
            "code": code, "patient_name": name, "phone": ctx.caller, "doctor_id": doctor["doctor_id"],
            "date": day.isoformat(), "time": clock, "status": "confirmed", "created_at": ctx.timestamp(),
        })
        tx.update_row("slots", "slot_id", slot["slot_id"], {"status": "booked"})
    return _result("success", already_booked=False, confirmation_code=code,
                   doctor_name=doctor["name"], date=day.isoformat(), time=clock)


def _find_appointment(tx, raw_code):
    """Returns (appointment, None) or (None, error_result)."""
    code = normalise_code(raw_code)
    if not code:
        return None, _result("invalid_request", message="No confirmation code was given.")
    appointment = tx.get_row("appointments", "code", code)
    if not appointment:
        return None, _result("not_found", message=f"There is no appointment with code {code}.")
    if appointment["status"] == "cancelled":
        return None, _result("already_cancelled", confirmation_code=code,
                             message=f"Appointment {code} was already cancelled.")
    return appointment, None


def _set_slot(tx, doctor_id: str, day: str, clock: str, status: str) -> None:
    rows = tx.find_rows("slots", doctor_id=doctor_id, date=day, time=clock)
    if rows:  # if the slot row is missing the data has drifted; don't fail the caller over it
        tx.update_row("slots", "slot_id", rows[0]["slot_id"], {"status": status})


def reschedule_appointment(args: dict, ctx: Context) -> dict:
    day, clock, problem = _read_day_and_time(args.get("new_date", ""), args.get("new_time", ""), ctx.today)
    if problem:
        return _result("invalid_request", message=problem)

    with sheets.transaction() as tx:
        appointment, error = _find_appointment(tx, args.get("confirmation_code", ""))
        if error:
            return error
        doctor = tx.get_row("doctors", "doctor_id", appointment["doctor_id"]) or {"doctor_id": appointment["doctor_id"], "name": appointment["doctor_id"]}
        fields = dict(confirmation_code=appointment["code"], doctor_name=doctor["name"],
                      date=day.isoformat(), time=clock)
        if (appointment["date"], appointment["time"]) == (day.isoformat(), clock):
            return _result("success", already_at_that_time=True, **fields)  # a repeat: change nothing

        slot = _slot(tx, doctor["doctor_id"], day, clock)
        if slot is None:
            return _no_such_slot(doctor, day, clock)
        if slot["status"] != "free":
            return _slot_unavailable(tx, doctor, day, clock, ctx.today)

        _set_slot(tx, doctor["doctor_id"], appointment["date"], appointment["time"], "free")
        tx.update_row("slots", "slot_id", slot["slot_id"], {"status": "booked"})
        tx.update_row("appointments", "code", appointment["code"], {"date": day.isoformat(), "time": clock})
    return _result("success", already_at_that_time=False, previous_date=appointment["date"],
                   previous_time=appointment["time"], **fields)


def cancel_appointment(args: dict, ctx: Context) -> dict:
    with sheets.transaction() as tx:
        appointment, error = _find_appointment(tx, args.get("confirmation_code", ""))
        if error:
            return error
        doctor = tx.get_row("doctors", "doctor_id", appointment["doctor_id"]) or {}
        tx.update_row("appointments", "code", appointment["code"], {"status": "cancelled"})
        _set_slot(tx, appointment["doctor_id"], appointment["date"], appointment["time"], "free")
    return _result("success", confirmation_code=appointment["code"], appointment_status="cancelled",
                   doctor_name=doctor.get("name", appointment["doctor_id"]),
                   date=appointment["date"], time=appointment["time"])


# ---------- memory ----------

def describe_outcome(name: str, result) -> str | None:
    """A short phrase for what a tool did, used to build a fallback call summary. None if nothing to say."""
    if not isinstance(result, dict):
        return None
    ok = result.get("status") == "success"
    if name == "book_appointment" and ok:
        return f"Booked {result['doctor_name']} on {result['date']} at {result['time']} ({result['confirmation_code']})"
    if name == "reschedule_appointment" and ok:
        return f"Moved {result['confirmation_code']} to {result['date']} at {result['time']}"
    if name == "cancel_appointment" and ok:
        return f"Cancelled {result['confirmation_code']}"
    if name == "check_appointment" and ok:
        return f"Looked up {result['confirmation_code']}"
    if name == "check_availability" and result.get("status") in ("success", "no_availability"):
        return f"Checked availability for {result['doctor_name']} on {result['date']}"
    if name == HANDOFF_TOOL and ok:
        return "Asked to speak to staff"
    return None


def save_call_summary(args: dict, ctx: Context) -> dict:
    summary = memory.clean_text(args.get("summary", ""))
    if not summary:
        return _result("invalid_request", message="A one-sentence summary is required.")
    if not memory.normalise_phone(ctx.caller):
        # No caller ID, so there is no one to remember. Succeed quietly so Maya doesn't say anything odd.
        return _result("success", stored=False, note="No caller number, so nothing was saved.")

    name = _clean_name(args.get("caller_name", "")) or ""
    doctor, _ = find_doctor(args["preferred_doctor"]) if str(args.get("preferred_doctor", "")).strip() else (None, "")
    state = ctx.state or CallState()
    memory.save_memory(ctx.caller, name=name, summary=summary, preferred_doctor=doctor["doctor_id"] if doctor else "",
                       increment=not state.memory_saved, now=ctx.timestamp())  # count each call once
    state.memory_saved = True
    return _result("success", stored=True)


def log_call_outcome(args: dict, ctx: Context) -> dict:
    """Remember what the agent says the call was about. Written to the calls sheet at the end of the call.

    This is the agent's own opinion. If it never calls this, analytics fills the gap from the tools it saw.
    """
    intent, outcome = str(args.get("intent", "")).strip(), str(args.get("outcome", "")).strip()
    if intent not in INTENTS or outcome not in OUTCOMES:
        return _result("invalid_request", message=f"intent must be one of {', '.join(INTENTS)}; "
                                                  f"outcome must be one of {', '.join(OUTCOMES)}.")
    (ctx.state or CallState()).reported.update(intent=intent, outcome=outcome)
    return _result("success", recorded=True)


# ---------- handoff (simulated) ----------

def build_handoff_packet(ctx: Context, reason: str, summary: str) -> dict:
    """Everything a human would need. The only phone number in it is the caller's own, in `caller`."""
    state = ctx.state or CallState()
    turns, tools_called = state.snapshot()
    return {
        "call_id": state.call_id,
        "caller": ctx.caller or "unknown",
        "reason": reason,
        "summary": summary,
        "created_at": ctx.timestamp(),
        "recent_turns": [{"role": t["role"], "text": redact_phones(t["text"])} for t in turns],
        "tools_called": [{"name": t["name"], "status": t["status"]} for t in tools_called],
        "errors": [{"tool": t["name"], "reason": t["reason"]} for t in tools_called if t["reason"]],
    }


def format_handoff(packet: dict) -> str:
    line = "=" * 64
    turns = "\n".join(f"    {t['role'].upper()}: {t['text']}" for t in packet["recent_turns"]) or "    (none)"
    tools_called = ", ".join(f"{t['name']} ({t['status']})" for t in packet["tools_called"]) or "none"
    errors = "; ".join(f"{e['tool']}: {e['reason']}" for e in packet["errors"]) or "none"
    return (f"{line}\nHANDOFF (simulated): no call is transferred and nothing is sent to anyone\n"
            f"  call_id : {packet['call_id']}\n  caller  : {packet['caller']}\n  reason  : {packet['reason']}\n"
            f"  summary : {packet['summary']}\n  last turns:\n{turns}\n"
            f"  tools called: {tools_called}\n  errors: {errors}\n{line}")


def transfer_to_human(args: dict, ctx: Context) -> dict:
    reason = str(args.get("reason", "")).strip()
    if reason not in HANDOFF_REASONS:
        return _result("invalid_request", message=f"reason must be one of: {', '.join(HANDOFF_REASONS)}.")
    summary = redact_phones(" ".join(str(args.get("summary", "")).split()))[:300]
    if not summary:
        return _result("invalid_request", message="A one-sentence summary for the staff member is required.")

    packet = build_handoff_packet(ctx, reason, summary)
    saved, printed = True, False
    try:
        with sheets.transaction() as tx:
            if tx.find_rows("handoffs", call_id=packet["call_id"]):
                return _result("success", note="SIMULATED handoff")  # a repeat of the same request: do it once
            print(format_handoff(packet), flush=True)
            printed = True
            tx.append_row("handoffs", {"call_id": packet["call_id"], "caller_phone": packet["caller"],
                                       "reason": reason, "summary": summary, "created_at": packet["created_at"]})
    except sheets.DataError:
        # A handoff must still work when the workbook is locked or broken: that is when you need it most.
        saved = False
        if not printed:
            print(format_handoff(packet), flush=True)
    note = {"note": "SIMULATED handoff"} if saved else {"note": "SIMULATED handoff", "saved": False}
    return _result("success", **note)


HANDLERS = {
    "check_availability": check_availability, "check_appointment": check_appointment,
    "book_appointment": book_appointment, "reschedule_appointment": reschedule_appointment,
    "cancel_appointment": cancel_appointment, HANDOFF_TOOL: transfer_to_human,
    "save_call_summary": save_call_summary, "log_call_outcome": log_call_outcome,
}


def run_tool(name: str, arguments: str, today: date | None = None, caller: str = "",
             now: datetime | None = None, chaos: Chaos | None = None, state: CallState | None = None) -> dict:
    """Run one tool call. `arguments` is the JSON string Deepgram sends. Never raises.

    Normally returns a dict. Only chaos mode 'garbage' returns a broken string, on purpose.
    """
    handler = HANDLERS.get(name)
    if handler is None:
        return _result("error", message=f"Unknown tool '{name}'.")
    # Chaos never breaks the handoff: escalation is how a caller escapes a broken system.
    if chaos and name != HANDOFF_TOOL and (replacement := chaos.intercept(name)) is not None:
        return replacement
    try:
        args = json.loads(arguments) if arguments and arguments.strip() else {}
    except json.JSONDecodeError:
        return _result("invalid_request", reason="bad_arguments", message="The tool arguments were not valid JSON.")
    if not isinstance(args, dict):
        return _result("invalid_request", reason="bad_arguments", message="The tool arguments must be a JSON object.")
    try:
        if chaos and chaos.blocks_write(name):
            raise sheets.WorkbookLocked(sheets.DATA_FILE)  # exactly what a real locked file would raise
        return handler(args, Context(today or date.today(), caller, now, state))
    except sheets.WorkbookLocked:
        return _result("error", reason="workbook_locked",
                       message="The schedule is locked right now, so nothing was changed. Please try again in a moment.")
    except sheets.DataError as error:
        return _result("error", message=f"The clinic schedule is not available right now. ({error})")
    except Exception as error:  # a bug in a handler must never crash the call
        return _result("error", reason="handler_exception", message=f"The tool failed ({type(error).__name__}).")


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
