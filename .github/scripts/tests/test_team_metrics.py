# Tests for a standalone script, collected by .github/scripts/pytest.ini.
# ruff: noqa: INP001
"""Unit tests for .github/scripts/team_metrics.py (issue L3)."""

from datetime import UTC, datetime
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import zipfile

import pytest
import team_metrics as tm

NOW = datetime(2026, 11, 19, tzinfo=UTC)


def make_run(
    run_id: int,
    event: str,
    conclusion: str | None,
    *,
    attempt: int = 1,
    branch: str = "main",
    commit: str = "2026-11-01T10:00:00Z",
    status: str = "completed",
) -> tm.Json:
    """Build a run as fetch() returns it."""
    return {
        "id": run_id,
        "event": event,
        "status": status,
        "conclusion": conclusion,
        "run_attempt": attempt,
        "head_branch": branch,
        "created_at": commit,
        "commit_time": commit,
    }


def make_job(
    name: str,
    conclusion: str | None,
    created: str | None,
    started: str | None,
    completed: str | None,
    *,
    status: str = "completed",
) -> tm.Json:
    """Build a job as fetch() returns it."""
    return {
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "created_at": created,
        "started_at": started,
        "completed_at": completed,
    }


def deploy(conclusion: str, completed: str) -> tm.Json:
    """Build a deploy job that finished at the given time."""
    return make_job(
        "Deploy / Deploy to staging and smoke test",
        conclusion,
        "2026-11-01T09:00:00Z",
        "2026-11-01T09:01:00Z",
        completed,
    )


def ai_record(job: str, data: Any, run_id: int = 1) -> tm.Json:
    """Build an ai-<job>.json record as fetch() returns it."""
    return {"name": f"ai-{job}", "run_id": run_id, "job": job, "data": data}


@pytest.mark.parametrize(
    ("values", "pct", "expected"),
    [
        pytest.param([], 50, None, id="no samples"),
        pytest.param([5.0], 95, 5.0, id="one sample"),
        pytest.param([4.0, 1.0, 3.0, 2.0], 50, 2.0, id="median, unsorted input"),
        pytest.param([1.0, 2.0, 3.0, 4.0], 95, 4.0, id="p95 of four"),
        pytest.param([float(n) for n in range(1, 101)], 95, 95.0, id="p95 of 100"),
    ],
)
def test_percentile(values: list[float], pct: float, expected: float | None) -> None:
    """Nearest-rank percentile, None when there are no samples."""
    assert tm.percentile(values, pct) == expected


def test_describe() -> None:
    """Describe returns count, p50, p95 and mean, or None values when empty."""
    assert tm.describe([]) == {
        "samples": 0,
        "p50_s": None,
        "p95_s": None,
        "mean_s": None,
    }
    assert tm.describe([10.0, 20.0, 30.0]) == {
        "samples": 3,
        "p50_s": 20.0,
        "p95_s": 30.0,
        "mean_s": 20.0,
    }


@pytest.mark.parametrize(
    ("job_name", "stage"),
    [
        pytest.param("Build / Lint and build", "build", id="reusable stage"),
        pytest.param("AI advisory / Stage results", "ai-advisory", id="two words"),
        pytest.param("Package", "package", id="skipped job without step name"),
        pytest.param(
            "Deploy / Deploy to staging and smoke test", "deploy", id="deploy"
        ),
    ],
)
def test_stage_of(job_name: str, stage: str) -> None:
    """A job's stage is the part of its name before ' / '."""
    assert tm.stage_of(job_name) == stage


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param(None, "2026-11-01T10:00:00Z", id="no start"),
        pytest.param("2026-11-01T10:00:00Z", None, id="no end"),
    ],
)
def test_seconds_between_missing(start: str | None, end: str | None) -> None:
    """A missing timestamp gives None instead of an error."""
    assert tm.seconds_between(start, end) is None


def test_run_metrics_success_rate_leaves_out_manual_and_cancelled_runs() -> None:
    """The headline rate uses push and PR runs, and ignores cancelled runs."""
    runs = [
        make_run(1, "push", "success"),
        make_run(2, "push", "failure"),
        make_run(3, "pull_request", "success"),
        make_run(4, "pull_request", "cancelled"),
        make_run(5, "workflow_dispatch", "failure"),
    ]
    result = tm.run_metrics(runs)
    assert result["success_rate"] == round(2 / 3, 3)
    assert result["success_rate_by_event"] == {
        "push": 0.5,
        "pull_request": 1.0,
        "workflow_dispatch": 0.0,
    }
    assert result["by_event"]["pull_request"] == {"success": 1, "cancelled": 1}


def test_run_metrics_reruns_and_unfinished_runs() -> None:
    """Reruns come from run_attempt; waiting runs count as not finished."""
    runs = [
        make_run(1, "push", "success", attempt=3),
        make_run(2, "push", "success", attempt=2),
        make_run(3, "push", None, status="waiting"),
    ]
    result = tm.run_metrics(runs)
    assert result["reruns"] == {"runs_rerun": 2, "extra_attempts": 3}
    assert (result["total"], result["completed"], result["not_finished"]) == (3, 2, 1)


def test_stage_metrics() -> None:
    """Durations, queue time and approval wait each count the right jobs."""
    jobs = {
        1: [
            make_job(
                "Build / Lint and build",
                "success",
                "2026-11-01T10:00:00Z",
                "2026-11-01T10:00:05Z",
                "2026-11-01T10:00:25Z",
            ),
            make_job(
                "Test / Targeted tests",
                "cancelled",
                "2026-11-01T10:00:00Z",
                "2026-11-01T10:00:09Z",
                "2026-11-01T10:00:30Z",
            ),
            make_job("Package", "skipped", "2026-11-01T10:01:00Z", None, None),
            deploy("success", "2026-11-01T09:03:00Z"),
            make_job(
                "Security / Scans",
                None,
                "2026-11-01T10:00:00Z",
                "2026-11-01T10:00:02Z",
                None,
                status="in_progress",
            ),
        ]
    }
    result = tm.stage_metrics(jobs)
    assert list(result["stages"]) == ["build", "test", "package", "deploy"]
    assert result["stages"]["build"]["duration"]["p50_s"] == 20.0
    # Cancelled and skipped jobs get no duration.
    assert result["stages"]["test"]["duration"]["samples"] == 0
    assert result["stages"]["package"]["outcomes"] == {"skipped": 1}
    # Queue time: only build's 5 s. Deploy's 60 s is the approval wait.
    assert result["queue_time"]["samples"] == 1
    assert result["queue_time"]["p50_s"] == 5.0
    assert result["approval_wait"]["p50_s"] == 60.0


def test_deploy_attempts_counts_push_runs_on_main_only() -> None:
    """Tag pushes, manual runs and skipped deploys are not deploy attempts."""
    runs = [
        make_run(1, "push", "success"),
        make_run(2, "push", "failure", branch="v0.0.1-team"),
        make_run(3, "workflow_dispatch", "failure"),
        make_run(4, "push", "success"),
    ]
    jobs = {
        1: [deploy("success", "2026-11-01T11:00:00Z")],
        2: [deploy("failure", "2026-11-01T12:00:00Z")],
        3: [deploy("failure", "2026-11-01T13:00:00Z")],
        4: [make_job("Deploy", "skipped", None, None, None)],
    }
    attempts = tm.deploy_attempts(runs, jobs)
    assert attempts == [
        {
            "succeeded": True,
            "finished": "2026-11-01T11:00:00Z",
            "commit_time": "2026-11-01T10:00:00Z",
        }
    ]


def test_dora_without_deploys() -> None:
    """No deploy attempts give zero counts and None rates, not an error."""
    result = tm.dora_metrics([], days=30)
    assert result["deployments"] == 0
    assert result["deployment_frequency_per_day"] == 0.0
    assert result["change_failure_rate"] is None
    assert result["time_to_restore"]["mean_s"] is None
    assert result["unresolved_failures"] == 0


def test_dora_failure_rate_time_to_restore_and_lead_time() -> None:
    """Restore time runs from the first failure to the next success."""
    attempts = [
        {
            "succeeded": True,
            "finished": "2026-11-01T10:30:00Z",
            "commit_time": "2026-11-01T10:00:00Z",
        },
        {
            "succeeded": False,
            "finished": "2026-11-02T10:00:00Z",
            "commit_time": "2026-11-02T09:00:00Z",
        },
        {
            "succeeded": False,
            "finished": "2026-11-02T12:00:00Z",
            "commit_time": "2026-11-02T11:00:00Z",
        },
        {
            "succeeded": True,
            "finished": "2026-11-02T16:00:00Z",
            "commit_time": "2026-11-02T15:00:00Z",
        },
    ]
    result = tm.dora_metrics(attempts, days=2)
    assert result["deploy_attempts"] == 4
    assert result["deployments"] == 2
    assert result["deployment_frequency_per_day"] == 1.0
    assert result["change_failure_rate"] == 0.5
    assert result["time_to_restore"]["samples"] == 1
    assert result["time_to_restore"]["mean_s"] == 6 * 3600.0
    assert result["lead_time"]["samples"] == 2
    assert result["lead_time"]["p95_s"] == 3600.0
    assert result["unresolved_failures"] == 0


def test_dora_unresolved_failure() -> None:
    """A failure with no later success is unresolved and has no restore time."""
    attempts = [
        {
            "succeeded": True,
            "finished": "2026-11-01T10:30:00Z",
            "commit_time": "2026-11-01T10:00:00Z",
        },
        {
            "succeeded": False,
            "finished": "2026-11-02T10:00:00Z",
            "commit_time": "2026-11-02T09:00:00Z",
        },
    ]
    result = tm.dora_metrics(attempts, days=30)
    assert result["unresolved_failures"] == 1
    assert result["time_to_restore"]["samples"] == 0


@pytest.mark.parametrize(
    ("tokens", "expected"),
    [
        pytest.param(120, 120, id="int"),
        pytest.param(12.7, 12, id="float"),
        pytest.param(None, 0, id="null"),
        pytest.param(True, 0, id="bool is not a count"),
        pytest.param({"total_tokens": 80, "prompt_tokens": 50}, 80, id="total"),
        pytest.param({"prompt_tokens": 50, "completion_tokens": 30}, 80, id="parts"),
        pytest.param("lots", 0, id="text"),
    ],
)
def test_token_count(tokens: Any, expected: int) -> None:
    """Token counts are read from a number or a usage object."""
    assert tm.token_count(tokens) == expected


def test_ai_metrics() -> None:
    """Tokens, reporting runs, statuses and latency are summed per AI job."""
    records = [
        ai_record("test-gaps", {"tokens": 120, "latency_ms": 400, "status": "valid"}),
        ai_record(
            "test-gaps",
            {
                "tokens": {"prompt_tokens": 50, "completion_tokens": 30},
                "latency_ms": 600,
                "status": "invalid",
            },
        ),
        ai_record(
            "release-notes", {"tokens": None, "latency_ms": 543, "status": "invalid"}
        ),
    ]
    result = tm.ai_metrics(records, completed_runs=4)
    assert result["jobs"]["test-gaps"] == {
        "runs": 2,
        "tokens": 200,
        "runs_reporting_tokens": 2,
        "latency_ms_total": 1000.0,
        "latency_ms_avg": 500.0,
        "statuses": {"valid": 1, "invalid": 1},
    }
    assert result["jobs"]["release-notes"]["runs_reporting_tokens"] == 0
    assert result["total_tokens"] == 200
    assert result["tokens_per_pipeline_run"] == 50.0


def test_ai_metrics_without_completed_runs() -> None:
    """Tokens per run is None rather than a division by zero."""
    assert tm.ai_metrics([], completed_runs=0)["tokens_per_pipeline_run"] is None


def test_ai_metrics_counts_records_that_are_not_objects() -> None:
    """A list, a number or unreadable JSON is counted and skipped, not a crash."""
    records = [
        ai_record("test-gaps", ["not", "an", "object"]),
        ai_record("test-gaps", 42),
        ai_record("test-gaps", None),
        ai_record("test-gaps", {"tokens": 10, "latency_ms": 100, "status": "valid"}),
    ]
    result = tm.ai_metrics(records, completed_runs=1)
    assert result["jobs"]["test-gaps"]["runs"] == 1
    assert result["unreadable_records"] == 3
    assert result["total_tokens"] == 10


@pytest.mark.parametrize(
    ("data", "tests"),
    [
        pytest.param({"tests": ["a", "b"]}, 2, id="object with tests"),
        pytest.param(["a"], 1, id="plain list"),
        pytest.param({"tests": "a"}, 0, id="tests not a list"),
        pytest.param({}, 0, id="empty object"),
    ],
)
def test_flaky_metrics(data: Any, tests: int) -> None:
    """Flaky tests are counted from either file shape B4 may write."""
    result = tm.flaky_metrics([{"name": "flaky", "run_id": 7, "data": data}])
    assert result == {"tests": tests, "runs_with_flaky": 1 if tests else 0}


def test_compute_with_zero_runs() -> None:
    """Acceptance criterion: zero runs give a complete file, not a crash."""
    result = tm.compute([], {}, [], days=30, now=NOW)
    assert result["window"] == {
        "days": 30,
        "since": "2026-10-20",
        "until": "2026-11-19",
    }
    assert result["runs"]["total"] == 0
    assert result["runs"]["success_rate"] is None
    assert result["stages"] == {}
    assert result["queue_time"]["p50_s"] is None
    assert result["dora"]["change_failure_rate"] is None
    assert result["ai"] == {
        "jobs": {},
        "unreadable_records": 0,
        "total_tokens": 0,
        "tokens_per_pipeline_run": None,
    }
    assert result["flaky"] == {"tests": 0, "runs_with_flaky": 0}
    json.dumps(result)


def test_compute_splits_artifact_records() -> None:
    """ai-* records feed the AI metrics; flaky* records feed the flaky count."""
    records = [
        ai_record("test-gaps", {"tokens": 5, "status": "valid"}),
        {"name": "flaky-3", "run_id": 3, "job": "flaky-3", "data": ["t1"]},
    ]
    result = tm.compute([make_run(1, "push", "success")], {}, records, 30, NOW)
    assert result["ai"]["total_tokens"] == 5
    assert result["flaky"]["tests"] == 1


def test_render_summary_without_runs() -> None:
    """The summary says plainly that there was nothing to measure."""
    summary = tm.render_summary(tm.compute([], {}, [], days=30, now=NOW))
    assert "No `team-pipeline` runs in this window" in summary


def test_render_summary_without_ai_artifacts() -> None:
    """Runs without AI artifacts say so instead of showing an empty table."""
    summary = tm.render_summary(
        tm.compute([make_run(1, "push", "success")], {}, [], days=30, now=NOW)
    )
    assert "No `ai-*.json` artifacts in this window." in summary


def test_render_summary_with_runs() -> None:
    """The summary shows the success rate, the stages and the AI output status."""
    runs = [make_run(1, "push", "success"), make_run(2, "push", "failure")]
    jobs = {1: [deploy("success", "2026-11-01T11:00:00Z")]}
    records = [
        ai_record("release-notes", {"tokens": None, "status": "invalid"}),
        ai_record("release-notes", None),
    ]
    summary = tm.render_summary(tm.compute(runs, jobs, records, days=30, now=NOW))
    assert "| Success rate, push + PR | 50% |" in summary
    assert "| deploy | 1 | 0 | 0 |" in summary
    assert "| release-notes | 1 | invalid: 1 | 0 (0) |" in summary
    assert "1 `ai-*.json` file(s) were unreadable" in summary


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        pytest.param(None, "–", id="missing"),
        pytest.param(42.4, "42 s", id="seconds"),
        pytest.param(150.0, "2.5 min", id="minutes"),
        pytest.param(5400.0, "1.5 h", id="hours"),
    ],
)
def test_fmt_seconds(seconds: float | None, text: str) -> None:
    """Durations are shown in the largest sensible unit."""
    assert tm.fmt_seconds(seconds) == text


@pytest.mark.parametrize(
    ("rate", "text"),
    [pytest.param(None, "–", id="missing"), pytest.param(0.837, "84%", id="rate")],
)
def test_fmt_rate(rate: float | None, text: str) -> None:
    """Rates are shown as whole percentages."""
    assert tm.fmt_rate(rate) == text


def make_zip(files: dict[str, str]) -> bytes:
    """Build an artifact zip holding the given files."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, content in files.items():
            bundle.writestr(name, content)
    return buffer.getvalue()


def test_fetch_reads_runs_jobs_and_artifacts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fetch keeps artifacts from runs in the window and reads their JSON files."""
    calls: list[str] = []

    def fake_gh_json_lines(path: str, jq: str) -> list[tm.Json]:
        calls.append(path)
        if "/workflows/" in path:
            return [make_run(11, "push", "success")]
        if path.endswith("/jobs?per_page=100"):
            return [deploy("success", "2026-11-01T11:00:00Z")]
        return [
            {"id": 101, "name": "ai-test-gaps-abc", "run_id": 11},
            {"id": 102, "name": "ai-test-gaps-old", "run_id": 99},
        ]

    zips = {
        101: make_zip(
            {
                "ai-test-gaps.json": json.dumps({"tokens": 7, "status": "valid"}),
                "ai-test-gaps.md": "# notes",
            }
        )
    }

    def fake_run(args: list[str], **kwargs: Any) -> SimpleNamespace:
        artifact_id = int(args[-1].split("/")[-2])
        return SimpleNamespace(stdout=zips[artifact_id])

    monkeypatch.setattr(tm, "gh_json_lines", fake_gh_json_lines)
    monkeypatch.setattr(tm.subprocess, "run", fake_run)
    runs, jobs, records = tm.fetch("owner/repo", 30, NOW)

    assert "created=%3E%3D2026-10-20" in calls[0]
    assert [run["id"] for run in runs] == [11]
    assert list(jobs) == [11]
    # Artifact 102 belongs to a run outside the window; the .md file is skipped.
    assert records == [
        {
            "name": "ai-test-gaps-abc",
            "run_id": 11,
            "job": "test-gaps",
            "data": {"tokens": 7, "status": "valid"},
        }
    ]


def test_fetch_keeps_unreadable_json_as_empty_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed ai-*.json file becomes a record with no data, not a crash."""

    def fake_gh_json_lines(path: str, jq: str) -> list[tm.Json]:
        if "/workflows/" in path:
            return [make_run(11, "push", "success")]
        if path.endswith("/jobs?per_page=100"):
            return []
        return [{"id": 101, "name": "ai-test-gaps-abc", "run_id": 11}]

    archive = make_zip(
        {
            "ai-broken.json": "{not json",
            "ai-test-gaps.json": json.dumps({"tokens": 3, "status": "valid"}),
        }
    )
    monkeypatch.setattr(tm, "gh_json_lines", fake_gh_json_lines)
    monkeypatch.setattr(
        tm.subprocess, "run", lambda args, **kwargs: SimpleNamespace(stdout=archive)
    )
    _, _, records = tm.fetch("owner/repo", 30, NOW)
    assert [(record["job"], record["data"]) for record in records] == [
        ("broken", None),
        ("test-gaps", {"tokens": 3, "status": "valid"}),
    ]


def test_main_writes_metrics_and_appends_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The command writes metrics.json and appends to an existing summary."""
    monkeypatch.setattr(tm, "fetch", lambda repo, days, now: ([], {}, []))
    output, summary = tmp_path / "metrics.json", tmp_path / "summary.md"
    summary.write_text("earlier step\n")
    monkeypatch.setattr(
        "sys.argv",
        [
            "team_metrics.py",
            "--repo",
            "owner/repo",
            "--days",
            "7",
            "--output",
            str(output),
            "--summary",
            str(summary),
        ],
    )
    tm.main()
    assert json.loads(output.read_text())["window"]["days"] == 7
    assert summary.read_text().startswith("earlier step\n## Team pipeline metrics")


@pytest.mark.parametrize("days", ["0", "401", "-3"])
def test_main_rejects_days_out_of_range(
    monkeypatch: pytest.MonkeyPatch, days: str
) -> None:
    """--days outside 1-400 stops with a usage error."""
    monkeypatch.setattr(
        "sys.argv", ["team_metrics.py", "--repo", "o/r", "--days", days]
    )
    with pytest.raises(SystemExit):
        tm.main()


def test_main_requires_a_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without --repo or GITHUB_REPOSITORY the command stops with a usage error."""
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.setattr("sys.argv", ["team_metrics.py"])
    with pytest.raises(SystemExit):
        tm.main()
