"""Per-call analytics: collect facts during the call, write ONE row to the `calls` sheet at the end.

What we measure comes from things we can observe (tool results, latency reports, timestamps).
What the agent *says* about the call (log_call_outcome) is kept too, but it is self-reported and can be
wrong, so see docs/analytics.md. The rules for filling in a missing intent or outcome are in observe().
"""
from datetime import datetime
from statistics import mean

from kit import sheets
from kit.memory import normalise_phone

INTENTS = ["book", "reschedule", "cancel", "lookup", "info", "other"]
OUTCOMES = ["completed", "abandoned", "escalated", "failed"]

WRITE_INTENT = {"book_appointment": "book", "reschedule_appointment": "reschedule", "cancel_appointment": "cancel"}
# Reading availability is treated as the start of a booking; looking up a code is a lookup.
READ_INTENT = {"check_availability": "book", "check_appointment": "lookup"}
HANDOFF_TOOL = "transfer_to_human"


class CallAnalytics:
    """Collects the facts that are not already in CallState: timing, latency reports and the turn count."""

    def __init__(self, caller: str = ""):
        self.caller = normalise_phone(caller)
        self.started: datetime | None = None
        self.latency: dict[str, list[float]] = {}  # every LatencyReport field, by name
        self.turns = 0                              # caller turns

    def start(self, now: datetime | None = None) -> None:
        """Called on Welcome: the call has really begun."""
        if self.started is None:
            self.started = now or datetime.now()

    def add_latency(self, report: dict) -> None:
        # Deepgram sends one field per LatencyReport message (stt_latency, tts_latency, total_latency ...)
        for key, value in report.items():
            if key.endswith("latency") and isinstance(value, (int, float)):
                self.latency.setdefault(key, []).append(float(value))

    def add_caller_turn(self) -> None:
        self.turns += 1

    def finish(self, state, now: datetime | None = None) -> dict | None:
        """The row for the calls sheet, or None if the call never started (connection failed)."""
        if self.started is None:
            return None
        ended = now or datetime.now()
        observed_intent, observed_outcome = observe(state.tools, self.turns)
        reported = state.reported
        totals = self.latency.get("total_latency", [])
        return {
            "call_id": state.call_id,
            "caller_phone": self.caller or "unknown",
            "started_at": self.started.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_s": round((ended - self.started).total_seconds(), 1),
            "intent": reported.get("intent") or observed_intent,
            "outcome": reported.get("outcome") or observed_outcome,
            "tools_used": ",".join(f"{t['name']}:{t['status']}" for t in state.tools),
            "tool_errors": sum(1 for t in state.tools if t["reason"]),
            "avg_latency_s": round(mean(totals), 3) if totals else "",
            "escalated": handed_off(state.tools),
            "turns": self.turns,
        }


def handed_off(tools: list[dict]) -> bool:
    return any(t["name"] == HANDOFF_TOOL and t["status"] == "success" for t in tools)


def observe(tools: list[dict], turns: int) -> tuple[str, str]:
    """Work out (intent, outcome) from what the tools actually did. Used when the agent did not report them.

    Intent: the intent of the LAST booking, change, cancel, lookup or availability call.
            No such call: 'other' if the call was handed to staff, else 'info'.
    Outcome, first rule that matches:
      1. escalated  - a handoff to staff succeeded
      2. completed  - a book, reschedule or cancel call succeeded
      3. failed     - any tool failed (error, unreadable answer, bad arguments)
      4. completed  - a look-up of a confirmation code succeeded
      5. completed  - no tool was needed and the caller said something (an information call)
      6. abandoned  - everything else: they only checked availability, a request was refused, or nobody spoke
    """
    real = [t for t in tools if t["name"] in WRITE_INTENT or t["name"] in READ_INTENT or t["name"] == HANDOFF_TOOL]
    intent = "other" if handed_off(tools) else "info"
    for tool in real:
        intent = WRITE_INTENT.get(tool["name"]) or READ_INTENT.get(tool["name"]) or intent

    if handed_off(tools):
        return intent, "escalated"
    if any(t["name"] in WRITE_INTENT and t["status"] == "success" for t in tools):
        return intent, "completed"
    if any(t["reason"] for t in tools):
        return intent, "failed"
    if any(t["name"] == "check_appointment" and t["status"] == "success" for t in tools):
        return intent, "completed"
    if not real:
        return intent, "completed" if turns else "abandoned"
    return intent, "abandoned"


def disagreement(row: dict, state) -> str | None:
    """Describe where the agent's self-reported intent/outcome differs from what we observed, if it does."""
    if not (state.reported.get("intent") or state.reported.get("outcome")):
        return None
    intent, outcome = observe(state.tools, row["turns"])
    notes = []
    if state.reported.get("intent") and state.reported["intent"] != intent:
        notes.append(f"intent: agent said {state.reported['intent']}, tools suggest {intent}")
    if state.reported.get("outcome") and state.reported["outcome"] != outcome:
        notes.append(f"outcome: agent said {state.reported['outcome']}, tools suggest {outcome}")
    return "; ".join(notes) or None


def save_call_row(row: dict, path=None) -> bool:
    """Append the row to the calls sheet. Columns the sheet does not have (an older workbook) are skipped.

    Returns False if this call_id is already there (so a repeat never creates a second row).
    """
    columns = sheets.headers("calls", path)
    with sheets.transaction(path) as tx:
        if tx.find_rows("calls", call_id=row["call_id"]):
            return False
        tx.append_row("calls", {key: value for key, value in row.items() if key in columns})
    return True
