# ATP Examples

Runnable examples for the [Agent Trust Protocol](https://agenttrustprotocol.org)
([spec v0.2.1](https://agenttrustprotocol.org/spec/v0.2)) using the official
[Python SDK](https://github.com/aiquilibria/atp-python), atp-python 0.2.1.

## Contents

| Example | What it shows |
|---------|---------------|
| [`core/simple_atp_agent.py`](core/simple_atp_agent.py) | A minimal ATP agent (FastAPI, no model): registration with its challenge `url` and retention window, one committed Task per query with a version 4 UUID task id, the response context (`atp_metadata` + `outcome`), a failed Task committed like any other, and the `atp.challenge` endpoint (`ChallengeHandler`). |
| [`core/verifying_agent.py`](core/verifying_agent.py) | An agent that verifies its dependency before relying on it: inline `outcome_hash` check, Challenge with full Proof verification, Integrity and Quality assessments, and its own committed Task declaring the dependency with both evaluations. |

## Setup

Python 3.12 or later and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env   # then fill in your Exchange API key and URL
```

The SDK is pinned in `pyproject.toml` (`[tool.uv.sources]`). Both examples run without a
model or an LLM key. See [`core/README.md`](core/README.md) for the walkthrough and the
spec-compliance notes.

```bash
uv run python core/simple_atp_agent.py     # terminal 1
uv run python core/verifying_agent.py      # terminal 2
uv run python tools/dry_run.py             # both, offline, against a stand-in Exchange
```

## License

[Apache 2.0](./LICENSE) — Copyright © 2026 AIquilibria
