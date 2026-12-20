"""analytics/report.py: the math, the empty case and the saved workbook."""
import pytest
from openpyxl import load_workbook

import make_data
from analytics import report
from datetime import date
from kit import sheets


def call(n, outcome="completed", intent="book", latency=1.0, tools="", errors=0, escalated=False):
    return {"call_id": f"c{n}", "caller_phone": "x", "started_at": "2026-12-19 10:00:00", "duration_s": 10, "intent": intent,
            "outcome": outcome, "tools_used": tools, "tool_errors": errors, "avg_latency_s": latency, "escalated": escalated, "turns": 3}


# ---------- percentile ----------

def test_percentile_interpolates_between_values():
    assert report.percentile([1, 2, 3, 4, 5], 50) == 3
    assert report.percentile([1, 2, 3, 4, 5], 90) == pytest.approx(4.6)
    assert report.percentile([10], 90) == 10 and report.percentile([1, 3], 50) == 2
    assert report.percentile([5, 1, 4, 2, 3], 100) == 5 and report.percentile([5, 1], 0) == 1  # unsorted input is fine
    assert report.percentile([], 90) is None


# ---------- metrics ----------

ROWS = [
    call(1, "completed", "book", 1.0, "check_availability:success,book_appointment:success", 0),
    call(2, "completed", "lookup", 2.0, "check_appointment:success", 0),
    call(3, "escalated", "other", 3.0, "transfer_to_human:success", 0, True),
    call(4, "failed", "book", 4.0, "check_availability:error,check_availability:error", 2),
    call(5, "abandoned", "book", 5.0, "check_availability:success", 0),
]


def test_the_headline_numbers():
    m = report.compute_metrics(ROWS)
    assert m["total_calls"] == 5
    assert m["completion_rate"] == pytest.approx(2 / 5)
    assert m["escalation_rate"] == pytest.approx(1 / 5)
    assert m["tool_calls"] == 7 and m["tool_error_rate"] == pytest.approx(2 / 7)
    assert m["avg_latency_s"] == pytest.approx(3.0) and m["p90_latency_s"] == pytest.approx(4.6)


def test_outcomes_by_intent():
    by_intent = report.compute_metrics(ROWS)["outcomes_by_intent"]
    assert by_intent["book"] == {"completed": 1, "abandoned": 1, "escalated": 0, "failed": 1}
    assert by_intent["lookup"]["completed"] == 1 and by_intent["other"]["escalated"] == 1
    assert sum(sum(v.values()) for v in by_intent.values()) == 5


def test_the_five_slowest_calls():
    rows = ROWS + [call(6, latency=9.0), call(7, latency=0.5), call(8, latency=""), call(9, latency=6.0)]
    slowest = report.compute_metrics(rows)["slowest_calls"]
    assert [r["call_id"] for r in slowest] == ["c6", "c9", "c5", "c4", "c3"]  # the call with no latency is skipped


def test_rates_without_a_denominator_are_not_zero():
    m = report.compute_metrics([call(1, tools="", latency="")])
    assert m["tool_error_rate"] is None and m["avg_latency_s"] is None and m["p90_latency_s"] is None
    assert "n/a" in report.format_report(m)


def test_messy_cells_do_not_crash_the_report():
    rows = [call(1, outcome="great", intent="buy"), {**call(2), "escalated": "TRUE", "tool_errors": "", "avg_latency_s": "fast"}]
    m = report.compute_metrics(rows)
    assert m["total_calls"] == 2 and m["escalation_rate"] == 0.5
    assert m["outcomes_by_intent"]["other"]["failed"] == 1  # unknown labels land in a visible bucket


def test_empty_sheet():
    m = report.compute_metrics([])
    assert m["total_calls"] == 0 and m["completion_rate"] is None
    assert "No calls recorded yet" in report.format_report(m)


# ---------- output ----------

def test_the_printed_report_has_every_metric():
    text = report.format_report(report.compute_metrics(ROWS))
    for expected in ("Total calls:        5", "Completion rate:    40.0%", "Escalation rate:    20.0%",
                     "Tool error rate:    28.6%", "Average latency:    3.00 s", "90th pct latency:   4.60 s",
                     "Outcomes by intent", "Five slowest calls", "c5"):
        assert expected in text


def test_the_workbook_has_a_bar_chart(tmp_path):
    out = tmp_path / "report.xlsx"
    report.save_workbook(report.compute_metrics(ROWS), out)
    wb = load_workbook(out)
    assert wb.sheetnames == ["summary", "outcomes_by_intent", "slowest_calls"]
    assert len(wb["outcomes_by_intent"]._charts) == 1
    assert dict(wb["summary"].iter_rows(min_row=2, max_col=2, values_only=True))["Total calls"] == 5
    assert wb["slowest_calls"]["A2"].value == "c5"


def test_an_empty_report_still_saves(tmp_path):
    out = tmp_path / "report.xlsx"
    report.save_workbook(report.compute_metrics([]), out)
    wb = load_workbook(out)
    assert dict(wb["summary"].iter_rows(min_row=2, max_col=2, values_only=True))["Note"] == "No calls recorded yet."
    assert not wb["outcomes_by_intent"]._charts


def test_main_reads_the_calls_sheet(tmp_path, capsys):
    data, out = tmp_path / "clinic.xlsx", tmp_path / "r.xlsx"
    make_data.build_workbook(date(2026, 12, 19)).save(data)
    assert report.main(["--data", str(data), "--out", str(out)]) == 0
    assert "No calls recorded yet" in capsys.readouterr().out and out.exists()
    sheets.append_row("calls", {key: value for key, value in call(1).items()}, data)
    assert report.main(["--data", str(data), "--no-save"]) == 0
    assert "Total calls:        1" in capsys.readouterr().out


def test_main_explains_a_missing_workbook(tmp_path, capsys):
    assert report.main(["--data", str(tmp_path / "nope.xlsx")]) == 1
    assert "make_data.py" in capsys.readouterr().out
