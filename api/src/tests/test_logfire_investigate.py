"""Offline checks for the Logfire workflow's diagnostic output."""

import importlib.util
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

SCRIPT = Path(__file__).resolve().parents[3] / ".github/logfire-investigate/investigate.py"
spec = importlib.util.spec_from_file_location("investigate", SCRIPT)
job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(job)

NOTE = "sample note\nperson@example.invalid +1-202-555-0142"
SESSION = "cse_" + "A" * 24
ROW = {
    "service_name": "fastapi",
    "exception_type": "httpx.ReadTimeout",
    "exception_message": NOTE,
    "span_name": NOTE,
    "message": NOTE,
    "fingerprint": "b" * 64,
    "trace_id": "a" * 32,
    "span_id": "c" * 16,
    "start_timestamp": "2026-07-01T19:00:00.123456Z",
}


@pytest.fixture
def workflow(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    for key in ("LOGFIRE_GHA_TOKEN", "CC_ROUTINE_TOKEN", "CC_ROUTINE_ID"):
        monkeypatch.setenv(key, "stub")
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    monkeypatch.setattr(job, "HISTORY_FILE", tmp_path / "history")
    monkeypatch.setattr(job, "IGNORE_FILE", tmp_path / "ignored")
    monkeypatch.setattr(job.time, "sleep", Mock())
    get = Mock()
    get.return_value.status_code = 200
    # Include non-exception log records with span and message fallback labels.
    get.return_value.json.return_value = {
        "rows": [
            ROW,
            dict(ROW, exception_type=None, fingerprint=None, span_id="d" * 16),
            dict(ROW, exception_type=None, fingerprint=None, span_id="e" * 16, span_name=None),
        ]
    }
    post = Mock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = {
        "claude_code_session_id": SESSION,
        "claude_code_session_url": NOTE,
    }
    monkeypatch.setattr(job.requests, "get", get)
    monkeypatch.setattr(job.requests, "post", post)
    return get, post


def assert_clean(output: str):
    for sentinel in ("sample note", "person@example.invalid", "555-0142"):
        assert sentinel not in output


@pytest.mark.parametrize("dry_run", [True, False])
def test_diagnostic_metadata_only(workflow, monkeypatch, tmp_path, capsys, dry_run):
    get, post = workflow
    if dry_run:
        monkeypatch.setenv("DRY_RUN", "true")
    assert job.main() == 0
    assert get.call_count == len(job.SOURCES)
    assert "exception_message" not in get.call_args.kwargs["params"]["sql"]
    out, err = capsys.readouterr()
    assert_clean(out + err)
    assert "Groups to report: 3  total hits: 3" in out
    if dry_run:
        post.assert_not_called()
        assert (tmp_path / "output").read_text() == "fired=0\n"
        payload = out
    else:
        post.assert_called_once()
        payload = post.call_args.kwargs["json"]["text"]
        assert_clean(payload)
        for name in ("summary", "history", "output"):
            content = (tmp_path / name).read_text()
            assert_clean(content)
            assert SESSION in content
        assert f"https://claude.ai/code/{SESSION}" in out
    assert "httpx.ReadTimeout in fastapi" in payload
    assert payload.count("error-level record in fastapi") == 2
    for key in ("trace_id", "fingerprint", "start_timestamp"):
        assert ROW[key] in payload


def test_unrecognized_fields_do_not_escape_local_grouping():
    groups = job.group_rows([dict.fromkeys(ROW, NOTE)])
    assert job.is_ignored(groups[0], ["sample note"])
    text = job.build_payload(groups, 28)
    assert_clean(text)
    assert "error-level record in unknown-service" in text
    assert "(none captured)" in text


def test_session_links():
    response = Mock()
    old_id = "session_" + "b" * 24
    url = "https://claude.ai/code/" + old_id
    response.json.return_value = {"claude_code_session_url": url}
    assert job.session_details(response) == (old_id, url)
    response.json.return_value = {"claude_code_session_id": SESSION + "\n" + NOTE}
    assert job.session_details(response) == ("", "")


@pytest.mark.parametrize("stage", ["query", "fire", "network"])
def test_errors_have_no_upstream_text(workflow, capsys, stage):
    get, post = workflow
    if stage == "query":
        failed = Mock(status_code=400, text=NOTE)
        failed.raise_for_status.side_effect = requests.HTTPError(NOTE)
        get.side_effect = [requests.Timeout(NOTE), Mock(status_code=503, text=NOTE), failed]
    elif stage == "fire":
        post.return_value.status_code = 429
        post.return_value.text = NOTE
    else:
        post.side_effect = requests.ConnectionError(NOTE)
    assert job.main() == 1
    out, err = capsys.readouterr()
    assert "ERROR:" in out
    assert_clean(out + err)
