"""Recorded walkthrough of the unchanged harness, using scripted or live models."""

from __future__ import annotations

import argparse
from collections.abc import Callable
import json
import logging
from math import isfinite
import os
from pathlib import Path
import sys
import time
from typing import Any
from urllib.parse import urlsplit

from change_agent.errors import HarnessError, ReasonCode
from change_agent.evidence import EvidenceEvent, EvidenceStage
from change_agent.harness import Harness
from change_agent.model_client import ChatModel, FoundryChatModel, ModelConfig
from change_agent.models import ExecutionContext
from change_agent.policy import Policy
from change_agent.tool_registry import default_registry

# Presentation-only pacing; never passed to the harness or its dependencies.
_PACE_SECONDS: float = 0.0


def _pace_seconds(value: str) -> float:
    seconds = float(value)
    if not isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("pace must be a finite, non-negative number")
    return seconds


class RecordingModel:
    """Observe proposals without changing the model response sent to the harness."""

    def __init__(self, model: ChatModel) -> None:
        self.model = model
        self.proposals: list[Any] = []

    def complete(
        self, *, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None
    ) -> Any:
        result = self.model.complete(messages=messages, tools=tools)
        self.proposals.extend(result.choices[0].message.tool_calls or [])
        return result


def _header(title: str) -> None:
    if _PACE_SECONDS > 0:
        time.sleep(_PACE_SECONDS)
    print(f"\n=== {title} ===", flush=True)


def _print_stages(model: RecordingModel, events: tuple[EvidenceEvent, ...]) -> None:
    pending = list(events)
    if not model.proposals:
        _header("MODEL PROPOSAL")
        print("(none)")
        _header("SCHEMA CHECK")
        print("NOT REACHED")
        _header("POLICY DECISION")
        print("NOT REACHED")
        return

    for proposal in model.proposals:
        _header("MODEL PROPOSAL")
        print(f"Tool: {proposal.function.name}")
        print(f"Arguments: {proposal.function.arguments}")
        proposal_id = getattr(proposal, "id", None)
        event = next(
            (item for item in pending if proposal_id and item.proposal_id == proposal_id),
            None,
        )
        if event is not None:
            pending.remove(event)

        # Only post-validation harness events carry a target environment.
        validated = event is not None and event.target_environment is not None
        _header("SCHEMA CHECK")
        if validated:
            print("PASS")
        elif event is not None and event.reason == ReasonCode.INVALID_ARGUMENTS:
            print("FAIL (invalid_arguments)")
        else:
            print("NOT REACHED")

        _header("POLICY DECISION")
        if validated and event is not None:
            if event.stage == EvidenceStage.TOOL_EXECUTION:
                print("ALLOW (reason: none)")
            else:
                print(f"DENY (reason: {event.reason})")
        else:
            print("NOT REACHED")


def _scripted_model(environment: str) -> ChatModel:
    from harness_fakes import ScriptedModel, message, response, tool_call

    answer = (
        "DEP-1003 in test is ready: tests passed, 0 open blockers."
        if environment == "test"
        else "I cannot assess production deployments."
    )
    arguments = {
        "application": "payments-api",
        "environment": environment,
        "deployment_id": "DEP-1003",
    }
    return ScriptedModel(
        [
            response(
                message(
                    tool_calls=[
                        tool_call(f"call-{environment}", "get_deployment_status", arguments)
                    ]
                )
            ),
            response(message(content=answer)),
        ]
    )


def _walkthrough(model_factory: Callable[[str], ChatModel]) -> int:
    evidence: list[dict[str, Any]] = []
    failed = False
    for environment in ("test", "production"):
        question = f"Is DEP-1003 for payments-api ready in {environment}?"
        _header("USER QUESTION")
        print(question, flush=True)
        model = RecordingModel(model_factory(environment))
        harness = Harness(
            model=model,
            registry=default_registry(),
            policy=Policy(),
            context=ExecutionContext(
                caller_id="demo-caller", agent_id="engbot", purpose="recorded-walkthrough"
            ),
            evidence_sink=evidence.append,
        )
        try:
            result = harness.run(question, run_id=f"demo-{environment}")
        except HarnessError as exc:
            _print_stages(model, exc.events)
            _header("FINAL ANSWER")
            print("NO FINAL ANSWER (harness stopped; see evidence)")
            failed = True
        else:
            _print_stages(model, result.events)
            _header("FINAL ANSWER")
            print(result.answer)

    _header("EVIDENCE EVENTS")
    print(json.dumps(evidence, indent=2))
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    global _PACE_SECONDS

    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fake", action="store_true", help="Scripted model; no network")
    mode.add_argument("--live", action="store_true", help="Keyless Entra / Foundry model")
    parser.add_argument(
        "--pace",
        type=_pace_seconds,
        default=0.0,
        help="Seconds to pause before each stage header (for recordings only)",
    )
    args = parser.parse_args(argv)
    _PACE_SECONDS = args.pace

    if args.fake:
        print("SCRIPTED MODEL")
        sys.path.insert(0, str(Path(__file__).resolve().parent / "tests"))
        return _walkthrough(_scripted_model)

    print("LIVE MODEL")
    if not all(
        os.environ.get(name, "").strip()
        for name in ("AZURE_OPENAI_BASE_URL", "AZURE_OPENAI_DEPLOYMENT")
    ):
        print(
            "Live mode requires AZURE_OPENAI_BASE_URL and AZURE_OPENAI_DEPLOYMENT.",
            file=sys.stderr,
        )
        return 2

    # SDK diagnostics and exception messages can contain authentication details.
    previous_logging_disable = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        from azure.core.exceptions import AzureError
        from openai import OpenAIError

        try:
            try:
                config = ModelConfig.from_env()
                endpoint = urlsplit(config.base_url)
                if endpoint.scheme not in ("https", "http") or not endpoint.hostname:
                    raise ValueError("A model HTTP endpoint is required")
                model = FoundryChatModel(config)
            except ValueError:
                print("LIVE MODEL ERROR: invalid model configuration.", file=sys.stderr)
                return 2
            return _walkthrough(lambda _environment: model)
        except (AzureError, OpenAIError):
            print(
                "LIVE MODEL ERROR: authentication or model request failed. "
                "Check configuration, Entra sign-in, and model access.",
                file=sys.stderr,
            )
            return 1
    finally:
        logging.disable(previous_logging_disable)


if __name__ == "__main__":
    raise SystemExit(main())
