"""Trace parsing, metric consistency, and policy isolation tests."""

from collections import Counter
from datetime import datetime

import pytest

from app.services.broker import Broker
from app.trace_replay import csv_report_rows, render_markdown_summary, replay


def test_replay_reports_consistent_metrics_and_preserves_invalid_rows(tmp_path, monkeypatch):
    trace = tmp_path / "trace.csv"
    trace.write_text(
        "submitted_at,team,gpus,estimated_minutes,actual_minutes,priority,outcome\n"
        "2025-03-03T02:00:00Z,vision,1,5,3,normal,succeeded\n"
        "2025-03-03T01:00:00Z,vision,1,5,2,high,succeeded\n"
        "2025-03-03T01:00:00Z,vision,1,5,2,high,succeeded\n"
        "2025-03-03T04:00:00Z,speech,1,5,2,normal,failed\n"
        "2025-03-03T05:00:00Z,speech,1,5,3,low,cancelled\n"
        "2025-03-03T03:00:00Z,speech,16,5,2,normal,failed\n",
        encoding="utf-8",
    )
    original_submit = Broker.submit
    submit_requests = []

    def track_submit(self, **kwargs):
        submit_requests.append(kwargs)
        return original_submit(self, **kwargs)

    monkeypatch.setattr(Broker, "submit", track_submit)
    result = replay(trace, seed=17)
    assert len(submit_requests) == 15
    assert all(
        "actual_minutes" not in request and "outcome" not in request for request in submit_requests
    )

    assert result["total_input_records"] == 6
    assert result["total_valid_jobs"] == 5
    assert result["total_invalid_records"] == 1
    assert "excluded from all policy queues" in result["invalid_records_treatment"]
    assert result["invalid_records"][0]["line"] == 7
    policy_names = ("baseline", "improved_priority_round_robin", "fifo")
    input_multisets = []
    for name in policy_names:
        policy = result["policies"][name]
        overall = policy["overall"]
        assert overall["total_jobs"] == 5
        assert overall["total_invalid_records"] == 1
        assert overall["succeeded_jobs"] == 3
        assert overall["failed_jobs"] == 1
        assert overall["cancelled_jobs"] == 1
        assert overall["jobs_without_start"] == 0
        assert overall["total_idle_cost"] > 0
        assert 0 <= overall["average_node_utilization"] <= 1
        assert overall["maximum_concurrent_nodes"] <= 10

        vision = policy["teams"]["vision"]
        assert vision["submitted_jobs"] == 3
        assert vision["succeeded_jobs"] == 3
        assert vision["failed_jobs"] == 0
        assert vision["cancelled_jobs"] == 0
        assert vision["gpu_hours"] == pytest.approx(7 / 60, abs=5e-7)
        speech = policy["teams"]["speech"]
        assert speech["submitted_jobs"] == 2
        assert speech["failed_jobs"] == 1
        assert speech["cancelled_jobs"] == 1
        assert speech["gpu_hours"] == pytest.approx(5 / 60, abs=5e-7)
        assert speech["infrastructure_cost"] > 0
        assert sum(team["idle_cost"] for team in policy["teams"].values()) == pytest.approx(
            overall["total_idle_cost"], abs=1e-6
        )

        rows = result["job_results"][name]
        assert len(rows) == 5
        input_multisets.append(
            Counter(
                (
                    row["submitted_at"],
                    row["team"],
                    row["gpus"],
                    row["estimated_minutes"],
                    row["actual_minutes"],
                    row["priority"],
                    row["trace_outcome"],
                )
                for row in rows
            )
        )
        failed = next(row for row in rows if row["trace_outcome"] == "failed")
        cancelled = next(row for row in rows if row["trace_outcome"] == "cancelled")
        for row in (failed, cancelled):
            assert row["waiting_minutes"] != ""
            runtime = (
                datetime.fromisoformat(row["completed_at"])
                - datetime.fromisoformat(row["started_at"])
            ).total_seconds() / 60
            assert runtime == row["actual_minutes"]
        speech_waits = [row["waiting_minutes"] for row in rows if row["team"] == "speech"]
        assert speech["average_wait_minutes"] == round(sum(speech_waits) / len(speech_waits), 3)

    assert input_multisets[0] == input_multisets[1] == input_multisets[2]
    csv_rows = list(csv_report_rows(result))
    assert sum(row["row_type"] == "overall" for row in csv_rows) == 3
    assert sum(row["row_type"] == "team" for row in csv_rows) == 6
    assert sum(row["row_type"] == "job" for row in csv_rows) == 15
    invalid_csv = next(row for row in csv_rows if row["row_type"] == "invalid")
    assert invalid_csv["input_line"] == 7
    assert "unsupported GPU requirement: 16" in invalid_csv["errors"]
    markdown = render_markdown_summary(result)
    assert "Average node utilization" in markdown
    assert "excluded from submitted jobs" in markdown
    assert "| speech | 2 | 0 | 1 | 1 |" in markdown
