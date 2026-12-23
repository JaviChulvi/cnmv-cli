"""Opt-in checks of the installed CLI against the official CNMV website."""

import hashlib
import json
import math
import os
import subprocess
import time
from datetime import UTC, datetime
from unittest.mock import Mock, call

import pytest

SMOKE_TIMEOUT = 16 * 60
RETRY_DELAYS = (60, 180)


@pytest.fixture
def cli_process(monkeypatch):
    now = [0.0]
    process = Mock()
    sleep = Mock(side_effect=lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(subprocess, "run", process)
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", sleep)
    return process, sleep, now


@pytest.mark.parametrize("recovery_attempt", [2, 3, None])
def test_run_cli_retries_transient_failure(
    cli_process, capsys, tmp_path, recovery_attempt
) -> None:
    process, sleep, now = cli_process
    failure = subprocess.CompletedProcess(
        ["cnmv"],
        1,
        "",
        "Error: CNMV request failed: [retryable] ReadTimeout at https://www.cnmv.es/",
    )
    success = subprocess.CompletedProcess(["cnmv"], 0, "result", "")
    summary = tmp_path / "summary.md"
    if recovery_attempt == 2:
        process.side_effect = [failure, success]
        expected_sleeps = [call(60)]
        expected_timeouts = [360, 300]
    else:
        process.side_effect = [
            failure,
            failure,
            success if recovery_attempt else failure,
        ]
        expected_sleeps = [call(60), call(180)]
        expected_timeouts = [360, 300, 120]

    if recovery_attempt is not None:
        assert (
            run_cli(
                "filing",
                "list",
                deadline=360,
                timeout=360,
                summary_path=str(summary),
            )
            == "result"
        )
    else:
        with pytest.raises(pytest.fail.Exception, match="attempt 3/3.*ReadTimeout"):
            run_cli(
                "filing",
                "list",
                deadline=360,
                timeout=360,
                summary_path=str(summary),
            )
    assert sleep.call_args_list == expected_sleeps
    assert [c.kwargs["timeout"] for c in process.call_args_list] == expected_timeouts
    assert now[0] == sum(c.args[0] for c in expected_sleeps)
    out = capsys.readouterr().out
    assert "Attempt 1/3 finished in 0.0s, exit=1" in out
    assert "Retrying in 60s:" in out
    if recovery_attempt != 2:
        assert "Retrying in 180s:" in out
    summary_text = summary.read_text(encoding="utf-8")
    if recovery_attempt is not None:
        assert (
            f"| cnmv filing list | {recovery_attempt}/3 | 0.0s | "
            "exit 0 (recovered after retry) |" in summary_text
        )
    else:
        assert "recovered after retry" not in summary_text


@pytest.mark.parametrize(
    "error",
    [
        "Error: CNMV request failed: HTTPStatusError at https://www.cnmv.es/: 404",
        "Error: CNMV page is missing the table",
        "Error: unsupported content type",
        "Error: CNMV request failed: redirect has no Location",
    ],
)
def test_run_cli_does_not_retry_permanent_errors(cli_process, error) -> None:
    process, sleep, _ = cli_process
    process.return_value = subprocess.CompletedProcess(["cnmv"], 1, "", error)
    with pytest.raises(pytest.fail.Exception, match="attempt 1/3 failed"):
        run_cli("filing", "list", deadline=60)
    process.assert_called_once()
    sleep.assert_not_called()


def test_run_cli_reports_subprocess_timeout_without_retry(cli_process) -> None:
    process, sleep, _ = cli_process
    process.side_effect = subprocess.TimeoutExpired(
        ["cnmv"], 30, b"partial", b"diagnostic"
    )
    with pytest.raises(
        pytest.fail.Exception, match="TimeoutExpired.*limit=30.0s.*partial.*diagnostic"
    ):
        run_cli("filing", "compare", deadline=30, timeout=900)
    process.assert_called_once()
    sleep.assert_not_called()


def test_run_cli_shares_deadline_between_commands(cli_process) -> None:
    process, _, now = cli_process

    def complete(*args, **kwargs):
        now[0] += 5
        return subprocess.CompletedProcess(args[0], 0, "result", "")

    process.side_effect = complete
    run_cli("filing", "list", deadline=10)
    run_cli("filing", "download", deadline=10, timeout=360)
    with pytest.raises(pytest.fail.Exception, match="deadline exhausted"):
        run_cli("filing", "compare", deadline=10, timeout=900)
    assert [call.kwargs["timeout"] for call in process.call_args_list] == [10, 5]


@pytest.mark.parametrize(
    ("deadline", "expected_calls", "expected_sleeps"),
    [(60, 1, []), (240, 2, [call(60)])],
)
def test_run_cli_does_not_sleep_past_deadline(
    cli_process, deadline, expected_calls, expected_sleeps
) -> None:
    process, sleep, _ = cli_process
    process.return_value = subprocess.CompletedProcess(
        ["cnmv"], 1, "", "Error: CNMV request failed: [retryable] ReadTimeout"
    )
    with pytest.raises(pytest.fail.Exception, match="deadline leaves no time to retry"):
        run_cli("filing", "list", deadline=deadline)
    assert process.call_count == expected_calls
    assert sleep.call_args_list == expected_sleeps


def write_summary(path: str | None, text: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as summary:
            print(text, file=summary)


def run_cli(
    *arguments: str,
    deadline: float,
    timeout: int = 120,
    summary_path: str | None = None,
) -> str:
    command = ["cnmv", *arguments]
    stage = " ".join(command[:3])
    attempts = len(RETRY_DELAYS) + 1
    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        remaining = deadline - started
        if remaining <= 0:
            write_summary(
                summary_path, f"| {stage} | — | — | Not started: deadline exhausted |"
            )
            pytest.fail(f"Live CNMV deadline exhausted before {' '.join(command)}")
        attempt_timeout = min(timeout, remaining)
        print(
            f"Running {' '.join(command)} (attempt {attempt}/{attempts}, "
            f"timeout={attempt_timeout:.1f}s)",
            flush=True,
        )
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=attempt_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            write_summary(
                summary_path,
                f"| {stage} | {attempt}/{attempts} | {time.monotonic() - started:.1f}s "
                "| TimeoutExpired |",
            )
            pytest.fail(
                f"{' '.join(command)} attempt {attempt}/{attempts}: TimeoutExpired after "
                f"{time.monotonic() - started:.1f}s (limit={attempt_timeout:.1f}s); "
                f"stdout={exc.stdout!r}; stderr={exc.stderr!r}"
            )
        elapsed = time.monotonic() - started
        print(
            f"Attempt {attempt}/{attempts} finished in {elapsed:.1f}s, "
            f"exit={result.returncode}",
            flush=True,
        )
        outcome = f"exit {result.returncode}"
        if result.returncode == 0 and attempt > 1:
            outcome += " (recovered after retry)"
        write_summary(
            summary_path,
            f"| {stage} | {attempt}/{attempts} | {elapsed:.1f}s | {outcome} |",
        )
        if result.returncode == 0:
            return result.stdout
        error = result.stderr or result.stdout
        if attempt < attempts and result.stderr.startswith(
            "Error: CNMV request failed: [retryable] "
        ):
            delay = RETRY_DELAYS[attempt - 1]
            if deadline - time.monotonic() <= delay:
                pytest.fail(f"Live CNMV deadline leaves no time to retry: {error}")
            print(f"Retrying in {delay}s: {error}", flush=True)
            time.sleep(delay)
            continue
        pytest.fail(
            f"{' '.join(command)} attempt {attempt}/{attempts} failed after "
            f"{elapsed:.1f}s: {error}"
        )


@pytest.mark.skipif(
    os.environ.get("CNMV_LIVE_TESTS") != "1",
    reason="set CNMV_LIVE_TESTS=1 to contact the real CNMV website",
)
def test_live_list_download_and_compare(tmp_path) -> None:
    deadline = time.monotonic() + SMOKE_TIMEOUT
    summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    write_summary(
        summary_path,
        "### Live CNMV command attempts\n\n"
        f"Retry delays: {', '.join(f'{delay}s' for delay in RETRY_DELAYS)}; "
        f"shared smoke budget: {SMOKE_TIMEOUT // 60} minutes.\n\n"
        "| Command | Attempt | Duration | Process result |\n"
        "| --- | --- | --- | --- |",
    )
    filings = [
        json.loads(line)
        for line in run_cli(
            "filing",
            "list",
            "--nif",
            "A08001851",
            deadline=deadline,
            summary_path=summary_path,
        ).splitlines()
    ]
    assert filings, "CNMV returned no filings for the smoke-test issuer"
    for filing in filings:
        assert {
            "registration_number",
            "period_end",
            "publication_date",
            "auditor",
            "documents",
            "audit_flags",
        } <= filing.keys()
        flags = filing["audit_flags"]
        assert isinstance(flags["has_salvedades"], bool)
        assert isinstance(flags["has_emphasis"], bool)
        assert flags["auditor_changed"] is None or isinstance(
            flags["auditor_changed"], bool
        )

    latest_two = [
        json.loads(line)
        for line in run_cli(
            "filing",
            "list",
            "--nif",
            "A08001851",
            "--latest",
            "2",
            "--role",
            "consolidated_xhtml",
            deadline=deadline,
            summary_path=summary_path,
        ).splitlines()
    ]
    assert len(latest_two) == 2
    assert (
        datetime.strptime(latest_two[0]["period_end"], "%d/%m/%Y").replace(tzinfo=UTC)
        >= datetime.strptime(latest_two[1]["period_end"], "%d/%m/%Y").replace(
            tzinfo=UTC
        )
    )
    for filing in latest_two:
        assert any(doc["role"] == "consolidated_xhtml" for doc in filing["documents"])

    selected = []
    periods = set()
    for filing in sorted(
        filings,
        key=lambda item: (
            datetime.strptime(item["period_end"], "%d/%m/%Y").replace(tzinfo=UTC),
            datetime.strptime(item["publication_date"], "%d/%m/%Y").replace(tzinfo=UTC),
        ),
        reverse=True,
    ):
        if filing["period_end"] in periods:
            continue
        for document in filing["documents"]:
            if document["role"] == "consolidated_xhtml":
                selected.append(
                    {
                        "registration_number": filing["registration_number"],
                        "period_end": filing["period_end"],
                        **document,
                    }
                )
                periods.add(filing["period_end"])
                break
        if len(selected) == 2:
            break
    assert len(selected) == 2, (
        "CNMV did not expose two distinct consolidated XHTML periods"
    )
    newer, older = selected
    print(json.dumps({"older": older, "newer": newer}), flush=True)

    cache_dir = tmp_path / "cache"
    output = tmp_path / "downloads" / "newer.xhtml"
    downloaded = json.loads(
        run_cli(
            "filing",
            "download",
            "--url",
            newer["url"],
            "--output",
            str(output),
            "--cache",
            "auto",
            "--cache-dir",
            str(cache_dir),
            timeout=360,
            deadline=deadline,
            summary_path=summary_path,
        )
    )
    content = output.read_bytes()
    assert downloaded["byte_count"] == len(content) > 0
    assert downloaded["sha256"] == hashlib.sha256(content).hexdigest()
    assert downloaded["output_path"] == str(output)
    assert downloaded["content_type"].split(";", 1)[0].lower() in {
        "application/xhtml+xml",
        "text/html",
    }

    cached_output = tmp_path / "downloads" / "newer-cached.xhtml"
    cached_download = json.loads(
        run_cli(
            "filing",
            "download",
            "--url",
            newer["url"],
            "--output",
            str(cached_output),
            "--cache",
            "only",
            "--cache-dir",
            str(cache_dir),
            timeout=60,
            deadline=deadline,
            summary_path=summary_path,
        )
    )
    assert cached_download["sha256"] == downloaded["sha256"]
    assert cached_download["byte_count"] == downloaded["byte_count"]
    assert cached_download["final_url"] == downloaded["final_url"]
    assert cached_output.read_bytes() == content

    database = tmp_path / "delta-db"
    comparison = json.loads(
        run_cli(
            "filing",
            "compare",
            "--older-url",
            older["url"],
            "--newer-url",
            newer["url"],
            "--database",
            str(database),
            "--cache",
            "auto",
            "--cache-dir",
            str(cache_dir),
            timeout=900,
            deadline=deadline,
            summary_path=summary_path,
        )
    )
    for label in ("older", "newer"):
        provenance = comparison[label]
        assert provenance["url"]
        assert len(provenance["sha256"]) == 64
        int(provenance["sha256"], 16)
        assert provenance["byte_count"] > 0
    assert comparison["newer"] == {
        "url": downloaded["final_url"],
        "sha256": downloaded["sha256"],
        "byte_count": downloaded["byte_count"],
    }
    assert isinstance(comparison["change_count"], int)
    assert comparison["change_count"] >= len(comparison["changes"])
    assert len(comparison["changes"]) <= 100
    for change in comparison["changes"]:
        assert change["new_text"]
        assert change["closest_old_text"]
        assert math.isfinite(change["distance"])
    assert (database / "delta.sqlite3").is_file(), (
        "Comparison did not persist delta.sqlite3"
    )
    write_summary(summary_path, "\nAll live validations passed.")
    print(
        json.dumps(
            {
                "older": comparison["older"],
                "newer": comparison["newer"],
                "change_count": comparison["change_count"],
            }
        ),
        flush=True,
    )
