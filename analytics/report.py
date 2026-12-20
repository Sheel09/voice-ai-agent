"""Read the `calls` sheet and report on it.

  python -m analytics.report              print the report and save data/analytics_report.xlsx
  python -m analytics.report --no-save    print only

The numbers are explained in docs/analytics.md. Outcomes and intents may be the agent's own opinion.
"""
import argparse
import math
import sys
from pathlib import Path

if __package__ in (None, ""):  # also allow:  python analytics/report.py
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from kit import sheets
from kit.analytics import INTENTS, OUTCOMES
from kit.settings import PROJECT_ROOT

REPORT_FILE = PROJECT_ROOT / "data" / "analytics_report.xlsx"


# ---------- the math ----------

def percentile(values: list[float], p: float) -> float | None:
    """Percentile with linear interpolation between the two nearest values (like numpy's default)."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * p / 100
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _number(value) -> float | None:
    try:
        return float(value) if value not in ("", None) else None
    except (TypeError, ValueError):
        return None


def _flag(value) -> bool:
    return str(value).strip().lower() in ("true", "yes", "1")


def _tool_count(row: dict) -> int:
    return len([t for t in str(row.get("tools_used") or "").split(",") if t.strip()])


def _rate(part: float, whole: float) -> float | None:
    return part / whole if whole else None


def compute_metrics(rows: list[dict]) -> dict:
    """Every metric in docs/analytics.md. A rate with nothing to divide by is None, not zero."""
    total = len(rows)
    tool_calls = sum(_tool_count(r) for r in rows)
    tool_errors = sum(int(_number(r.get("tool_errors")) or 0) for r in rows)
    latencies = [x for x in (_number(r.get("avg_latency_s")) for r in rows) if x is not None]
    by_intent = {intent: {outcome: 0 for outcome in OUTCOMES} for intent in INTENTS}
    for r in rows:  # unknown labels (a hand-edited sheet) are counted under the nearest known bucket
        intent = r.get("intent") if r.get("intent") in INTENTS else "other"
        outcome = r.get("outcome") if r.get("outcome") in OUTCOMES else "failed"
        by_intent[intent][outcome] += 1
    slowest = sorted((r for r in rows if _number(r.get("avg_latency_s")) is not None),
                     key=lambda r: _number(r["avg_latency_s"]), reverse=True)[:5]
    return {
        "total_calls": total,
        "completion_rate": _rate(sum(r.get("outcome") == "completed" for r in rows), total),
        "escalation_rate": _rate(sum(_flag(r.get("escalated")) for r in rows), total),
        "tool_calls": tool_calls,
        "tool_error_rate": _rate(tool_errors, tool_calls),
        "avg_latency_s": sum(latencies) / len(latencies) if latencies else None,
        "p90_latency_s": percentile(latencies, 90),
        "outcomes_by_intent": by_intent,
        "slowest_calls": slowest,
    }


# ---------- output ----------

def _pct(value) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _sec(value) -> str:
    return "n/a" if value is None else f"{value:.2f} s"


def format_report(m: dict) -> str:
    if not m["total_calls"]:
        return "No calls recorded yet. Make a call (python agent.py --text) and run this again."
    lines = [
        f"Total calls:        {m['total_calls']}",
        f"Completion rate:    {_pct(m['completion_rate'])}",
        f"Escalation rate:    {_pct(m['escalation_rate'])}",
        f"Tool error rate:    {_pct(m['tool_error_rate'])}  ({m['tool_calls']} tool calls)",
        f"Average latency:    {_sec(m['avg_latency_s'])}",
        f"90th pct latency:   {_sec(m['p90_latency_s'])}",
        "", "Outcomes by intent:", f"  {'intent':<12}" + "".join(f"{o:>11}" for o in OUTCOMES),
    ]
    for intent, counts in m["outcomes_by_intent"].items():
        if any(counts.values()):
            lines.append(f"  {intent:<12}" + "".join(f"{counts[o]:>11}" for o in OUTCOMES))
    lines += ["", "Five slowest calls (average latency):"]
    lines += [f"  {r['avg_latency_s']!s:>7} s  {r['call_id']}  {r.get('intent')}/{r.get('outcome')}" for r in m["slowest_calls"]] \
        or ["  (no latency data yet)"]
    return "\n".join(lines)


def save_workbook(m: dict, path: Path = REPORT_FILE) -> None:
    wb = Workbook()
    summary = wb.active
    summary.title = "summary"
    summary.append(["metric", "value"])
    for label, value in [("Total calls", m["total_calls"]), ("Completion rate", _pct(m["completion_rate"])),
                         ("Escalation rate", _pct(m["escalation_rate"])), ("Tool error rate", _pct(m["tool_error_rate"])),
                         ("Average latency", _sec(m["avg_latency_s"])), ("90th percentile latency", _sec(m["p90_latency_s"]))]:
        summary.append([label, value])

    matrix = wb.create_sheet("outcomes_by_intent")
    matrix.append(["intent", *OUTCOMES])
    for intent, counts in m["outcomes_by_intent"].items():
        matrix.append([intent, *(counts[o] for o in OUTCOMES)])
    if m["total_calls"]:
        chart = BarChart()
        chart.type, chart.grouping, chart.overlap = "col", "stacked", 100
        chart.title, chart.y_axis.title, chart.x_axis.title = "Call outcomes by intent", "calls", "intent"
        chart.add_data(Reference(matrix, min_col=2, max_col=1 + len(OUTCOMES), min_row=1, max_row=matrix.max_row), titles_from_data=True)
        chart.set_categories(Reference(matrix, min_col=1, min_row=2, max_row=matrix.max_row))
        chart.height, chart.width = 8, 16
        matrix.add_chart(chart, "H2")

    slow = wb.create_sheet("slowest_calls")
    slow.append(["call_id", "started_at", "avg_latency_s", "intent", "outcome"])
    for r in m["slowest_calls"]:
        slow.append([r["call_id"], r.get("started_at"), _number(r["avg_latency_s"]), r.get("intent"), r.get("outcome")])
    if not m["total_calls"]:
        summary.append(["Note", "No calls recorded yet."])
    for ws in wb:
        for cell in ws[1]:
            cell.font = Font(bold=True)
        for column in ws.columns:
            ws.column_dimensions[get_column_letter(column[0].column)].width = min(
                max(len(str(c.value)) for c in column if c.value is not None) + 3, 40)
    wb.save(path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Report on the calls sheet.")
    parser.add_argument("--data", type=Path, help="the clinic workbook (default: data/clinic.xlsx)")
    parser.add_argument("--out", type=Path, default=REPORT_FILE, help="where to save the report workbook")
    parser.add_argument("--no-save", action="store_true", help="print only")
    args = parser.parse_args(argv)
    try:
        metrics = compute_metrics(sheets.load_sheet("calls", args.data))
    except sheets.DataError as error:
        print(error)
        return 1
    print(format_report(metrics))
    if not args.no_save:
        try:
            save_workbook(metrics, args.out)
            print(f"\nSaved {args.out}")
        except PermissionError:
            print(f"\nCould not save {args.out}: close it in Excel and run this again.")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
