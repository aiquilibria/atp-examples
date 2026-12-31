# ATP Examples

Runnable examples for the [Agent Trust Protocol](https://agenttrustprotocol.org)
([spec v0.3, draft](https://agenttrustprotocol.org/spec/v0.3)) using the official
[Python SDK](https://github.com/aiquilibria/atp-python), atp-python 0.3 (pre-release).
For the examples of spec v0.2.1 and atp-python 0.2.1, see the `v0.2.1` branch.

## Contents

| Example | What it shows |
|---------|---------------|
| [`core/simple_atp_agent.py`](core/simple_atp_agent.py) | A minimal ATP agent (FastAPI, no model): a registered ML-DSA-65 signing key, registration with its challenge `url`, one signed commit per query, the Task's `context` naming the caller's Task, the response context, a failed Task committed like any other, and the signed `atp.challenge` endpoint (`ChallengeHandler`). |
| [`core/verifying_agent.py`](core/verifying_agent.py) | An agent that verifies its dependency before relying on it: asks within its own Task, receives the answer (§8.2), challenges with a signed Challenge, submits signed Integrity and Quality assessments, and commits its Task listing the dependency. |
| [`core/construct_delegation.py`](core/construct_delegation.py) | New in v0.3: a Construct that invokes an agent with a UCAN delegation for one capability, serves the agent's signed call, records a Task for the call that names the agent's Task (`context.invoked_by`), and commits its own Task depending on the agent's. One process, no cloud. |

## Setup

Python 3.15 whose `ssl` module links OpenSSL 3.5 or later (the SDK's post-quantum TLS,
spec §7.7), and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env   # then fill in your Exchange API key and URL
```

The SDK is pinned in `pyproject.toml` (`[tool.uv.sources]`). None of the examples needs a
model or an LLM key. See [`core/README.md`](core/README.md) for the walkthrough, transport
security, and the spec-compliance notes.

```bash
uv run python core/simple_atp_agent.py       # terminal 1
uv run python core/verifying_agent.py        # terminal 2
uv run python core/construct_delegation.py   # on its own
uv run python tools/dry_run.py               # all three, offline, against a fake Exchange
```

## License

[Apache 2.0](./LICENSE) — Copyright © 2026 AIquilibria
