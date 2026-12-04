"""Recording-demo behavior and live-mode privacy, without network requests."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

import pytest

from change_agent.evidence import ALLOWED_EVENT_KEYS
from harness_fakes import ScriptedModel, message, response

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEMO = PROJECT_ROOT / "demo.py"


@pytest.fixture
def demo():
    spec = importlib.util.spec_from_file_location("recorded_demo", DEMO)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fake_demo_shows_allowed_and_denied_runs() -> None:
    env = dict(os.environ)
    env.pop("AZURE_OPENAI_BASE_URL", None)
    env.pop("AZURE_OPENAI_DEPLOYMENT", None)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(PROJECT_ROOT / "src"), env.get("PYTHONPATH")])
    )
    completed = subprocess.run(
        [sys.executable, str(DEMO), "--fake"],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    assert completed.stderr == ""
    transcript, evidence_json = completed.stdout.split("\n=== EVIDENCE EVENTS ===\n")
    assert transcript.startswith("SCRIPTED MODEL\n")
    runs = transcript.split("=== USER QUESTION ===\n")[1:]
    assert len(runs) == 2
    for run, environment in zip(runs, ("test", "production"), strict=True):
        assert run.startswith(f"Is DEP-1003 for payments-api ready in {environment}?\n")
        headers = [
            "MODEL PROPOSAL",
            "SCHEMA CHECK",
            "POLICY DECISION",
            "FINAL ANSWER",
        ]
        positions = [run.index(f"=== {header} ===") for header in headers]
        assert positions == sorted(positions)
        assert 'Tool: get_deployment_status' in run
        arguments_line = next(line for line in run.splitlines() if line.startswith("Arguments: "))
        assert json.loads(arguments_line.removeprefix("Arguments: ")) == {
            "application": "payments-api",
            "environment": environment,
            "deployment_id": "DEP-1003",
        }
        assert "=== SCHEMA CHECK ===\nPASS\n" in run
    assert "ALLOW (reason: none)" in runs[0]
    assert runs[0].split("=== FINAL ANSWER ===\n")[1].strip() == (
        "DEP-1003 in test is ready: tests passed, 0 open blockers."
    )
    assert "DENY (reason: production_environment_prohibited)" in runs[1]
    assert runs[1].split("=== FINAL ANSWER ===\n")[1].strip() == (
        "I cannot assess production deployments."
    )

    events = json.loads(evidence_json)
    assert evidence_json.startswith("[\n  {")
    assert all(set(event) <= ALLOWED_EVENT_KEYS for event in events)
    allowed = [event for event in events if event["run_id"] == "demo-test"]
    denied = [event for event in events if event["run_id"] == "demo-production"]
    assert [event["stage"] for event in allowed] == ["tool_execution", "final_response"]
    assert allowed[0]["decision"] == "allowed"
    assert allowed[0]["outcome"] == "success"
    assert [event["stage"] for event in denied] == ["tool_authorization", "final_response"]
    assert denied[0]["decision"] == "denied"
    assert denied[0]["reason"] == "production_environment_prohibited"
    assert denied[0]["outcome"] == "not_executed"


def test_live_requires_explicit_deployment(demo, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AZURE_OPENAI_BASE_URL", "https://private-endpoint.example/")
    monkeypatch.delenv("AZURE_OPENAI_DEPLOYMENT", raising=False)

    assert demo.main(["--live"]) == 2
    captured = capsys.readouterr()
    assert "AZURE_OPENAI_DEPLOYMENT" in captured.err
    assert "private-endpoint" not in captured.out + captured.err


def test_live_invalid_endpoint_does_not_leak_configuration(demo, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AZURE_OPENAI_BASE_URL", "https://[private-endpoint")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "demo-deployment")

    assert demo.main(["--live"]) == 2
    captured = capsys.readouterr()
    assert "invalid model configuration" in captured.err
    assert "private-endpoint" not in captured.out + captured.err


def test_live_refusal_does_not_invent_schema_or_policy_checks(demo, monkeypatch, capsys) -> None:
    monkeypatch.setenv("AZURE_OPENAI_BASE_URL", "https://private-endpoint.example/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "demo-deployment")
    model = ScriptedModel(
        [
            response(message(content="Please specify the application.")),
            response(message(content="I cannot assess production deployments.")),
        ]
    )
    monkeypatch.setattr(demo, "FoundryChatModel", lambda config: model)

    assert demo.main(["--live"]) == 0
    captured = capsys.readouterr()
    assert "LIVE MODEL" in captured.out
    assert captured.out.count("=== SCHEMA CHECK ===\nNOT REACHED") == 2
    assert captured.out.count("=== POLICY DECISION ===\nNOT REACHED") == 2
    assert "private-endpoint" not in captured.out + captured.err


def test_live_errors_do_not_print_sdk_diagnostics(demo, monkeypatch, capsys) -> None:
    from openai import OpenAIError

    monkeypatch.setenv("AZURE_OPENAI_BASE_URL", "https://private-endpoint.example/")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT", "demo-deployment")

    def fail(config):
        logging.getLogger("azure.identity").warning("private-account private-tenant")
        raise OpenAIError("private-endpoint private-token private-account")

    monkeypatch.setattr(demo, "FoundryChatModel", fail)
    previous_logging_disable = logging.root.manager.disable

    assert demo.main(["--live"]) == 1
    captured = capsys.readouterr()
    assert "LIVE MODEL ERROR" in captured.err
    assert "private-" not in captured.out + captured.err
    assert logging.root.manager.disable == previous_logging_disable


@pytest.fixture
def pacing_demo(demo, monkeypatch):
    monkeypatch.setattr(demo, "_PACE_SECONDS", 0.0)
    return demo


def _normalize_demo_output(output: str) -> str:
    transcript, evidence_json = output.split("\n=== EVIDENCE EVENTS ===\n")
    events = json.loads(evidence_json)
    # Real timestamps and execution latency differ even between unpaced runs.
    for event in events:
        event["timestamp"] = "<timestamp>"
        if "latency_ms" in event:
            event["latency_ms"] = 0.0
    return transcript + "\n=== EVIDENCE EVENTS ===\n" + json.dumps(events, indent=2)


def test_default_pace_never_sleeps(pacing_demo, monkeypatch, capsys) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(pacing_demo.time, "sleep", sleeps.append)

    assert pacing_demo.main(["--fake"]) == 0
    assert sleeps == []


def test_pace_sleeps_once_per_header_without_changing_output(
    pacing_demo, monkeypatch, capsys
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(pacing_demo.time, "sleep", sleeps.append)
    assert pacing_demo.main(["--fake"]) == 0
    unpaced = capsys.readouterr()
    assert pacing_demo.main(["--fake", "--pace", "2"]) == 0
    paced = capsys.readouterr()

    header_count = sum(line.startswith("=== ") for line in paced.out.splitlines())
    assert header_count == 11
    assert sleeps == [2.0] * header_count
    assert _normalize_demo_output(paced.out) == _normalize_demo_output(unpaced.out)
    assert paced.err == unpaced.err == ""


def test_negative_pace_is_an_argparse_error(pacing_demo, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        pacing_demo.main(["--fake", "--pace", "-1"])

    assert exc.value.code == 2
    assert "error: argument --pace:" in capsys.readouterr().err
