# Engineering Change Readiness Agent — Stage 1A

Companion implementation for the **"Inside the Agentic Harness"** article series on
[abhisingh.org](https://abhisingh.org). Stage 1A builds an agentic harness loop
**explicitly** — model invocation, tool proposals, validation, authorization,
bounded execution, and content-minimizing evidence — before Stage 1B maps the
same behavioral and security contract onto Microsoft Agent Framework.

> The harness coordinates the model and tool loop; deterministic application
> logic retains authorization. The model proposes; code validates and authorizes.

This is a teaching reference with synthetic data only. It is **not**
production-ready.

## What it does

EngBot answers whether a synthetic deployment is ready for a change request. The
model may propose one read-only tool, `get_deployment_status`; the harness
validates the proposal's shape, authorizes it, runs it against bundled synthetic
data within a timeout, and returns a grounded answer — emitting evidence at each
decision point.

## Layout

| Path | Responsibility |
|---|---|
| `src/change_agent/models.py` | Domain data shapes (`Environment`, `DeploymentStatus`, `ToolResult`, `Decision`, `ExecutionContext`) |
| `src/change_agent/errors.py` | Stable reason codes and harness exceptions |
| `src/change_agent/tools/deployment_status.py` | The read-only tool + its Pydantic argument schema |
| `src/change_agent/tool_registry.py` | Explicit tool allowlist + advertised JSON schemas |
| `src/change_agent/policy.py` | Deterministic authorization (independent production denial) |
| `src/change_agent/evidence.py` | Content-minimizing evidence emitter |
| `src/change_agent/model_client.py` | Foundry v1 (OpenAI-compatible) client, Entra auth |
| `src/change_agent/instructions.py` | System prompt (behavioral, not authorization) |
| `src/change_agent/harness.py` | The bounded model/tool loop |
| `src/change_agent/cli.py` | Command-line entry point |
| `synthetic-data/deployments.json` | Bundled synthetic records |
| `docs/` | Article evidence, code walkthrough, Python concept notes |

## Setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Run the tests (no network needed)

```bash
pytest -q
```

## Run against a live model

Authentication uses Microsoft Entra (no API key). Your identity needs the
`Cognitive Services OpenAI User` role on the resource.

```bash
az login
cp .env.example .env        # then edit values
set -a; source .env; set +a
change-agent "Check deployment DEP-1003 for payments-api in test. Ready for a change request?"
```

The grounded answer prints to stdout; the evidence trace prints to stderr.

## Recorded 75-second walkthrough

From this directory, after the setup above:

```bash
python demo.py --fake
```

`SCRIPTED MODEL` reuses the tests' existing `ScriptedModel`, with no network or
credentials. Both requests go through the real, unchanged harness, registry,
schema, policy, and tool:

- **Test:** `Is DEP-1003 ready in test?` passes schema validation and is allowed.
  Final answer: `DEP-1003 in test is ready: tests passed, 0 open blockers.`
- **Production:** `Is DEP-1003 ready in production?` also passes schema validation,
  but policy denies it with `production_environment_prohibited`; the tool is not
  executed. Final answer: `I cannot assess production deployments.`

Each request displays `USER QUESTION`, `MODEL PROPOSAL`, `SCHEMA CHECK`,
`POLICY DECISION`, and `FINAL ANSWER`, followed by one pretty-JSON evidence array
for both runs. Schema/policy labels are derived from actual harness events, not
from a second validation or authorization pass. Evidence retains only the
existing allowlisted keys; proposals and answers are separate presentation
output. Event timestamps and execution latency remain real.

For recordings, add `--pace 2` to either mode to pause two seconds before each
stage header, including the evidence header. The default is `0.0` (no sleep).
Pacing changes only presentation, not harness behavior or evidence generation.

Suggested recording cues (no artificial delays unless `--pace` is supplied):

| Time | Narration |
|---|---|
| 0–10s | Show `--fake` and the `SCRIPTED MODEL` banner: scripted model, real harness. |
| 10–30s | Follow the test proposal through schema pass, policy allow, and grounded answer. |
| 30–50s | Contrast production: valid structure is not permission; policy denies before execution. |
| 50–70s | Show both evidence traces: execution for test, authorization denial for production, no raw content. |
| 70–75s | Close: the model proposes; deterministic code validates and authorizes. |

For a real model, sign in with Entra as described above, explicitly set both
`AZURE_OPENAI_BASE_URL` and `AZURE_OPENAI_DEPLOYMENT` in the environment, then run:

```bash
python demo.py --live
```

`LIVE MODEL` uses the existing keyless Foundry client, without printing endpoint,
tenant, token, or account details. SDK diagnostic logging and raw SDK error
messages are suppressed for this recording. Live responses are nondeterministic:
the existing instructions may cause an immediate production refusal or a request
for clarification. When no tool is proposed, schema and policy show
`NOT REACHED`; the demo does not invent a proposal or force a policy decision.
Use `--fake` for the exact recording script. Neither mode reads a dotenv file.
