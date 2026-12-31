# Core examples: walkthrough and ATP v0.2.1 compliance

`simple_atp_agent.py` and `verifying_agent.py` run against an ATP Exchange that implements
[spec v0.2.1](https://agenttrustprotocol.org/spec/v0.2), with atp-python 0.2.1. Neither needs a
model or an LLM key: the agent body is a deterministic stand-in.

Section numbers below refer to the v0.2.1 specification.

## Run them

```bash
uv sync
cp .env.example .env          # ATP_API_KEY and ATP_EXCHANGE_URL
```

| Variable | Default | Used by |
|---|---|---|
| `ATP_API_KEY` | (required) | both: the API key from the Exchange console |
| `ATP_EXCHANGE_URL` | `http://localhost:8080` | both |
| `ATP_CONSOLE_URL` | `http://localhost:3000` | both: the links printed at the end |
| `ATP_PROOF_DB_PATH` | `.atp/<example>.db` | the local Proof store of each example |
| `AGENT_PORT`, `AGENT_URL` | `8100`, `http://localhost:8100/` | `simple_atp_agent.py`: where it listens, and the challenge `url` it registers |
| `TARGET_AGENT_URL` | `http://localhost:8100` | `verifying_agent.py`: the agent it asks |

**Terminal 1: the agent**

```bash
uv run python core/simple_atp_agent.py
# registered simple-atp-agent: <exchange>/systems/<system id>
# challenge endpoint (registered url): http://localhost:8100/
```

Ask it something, and ask it something that fails:

```bash
curl -s -X POST http://localhost:8100/query -H "Content-Type: application/json" \
  -d '{"question": "What is 2+2?"}'
# {"task_id": "<uuid v4>", "answer": "4",
#  "atp_metadata": {"responder_system_uri": "...", "responder_task_id": "<uuid v4>"},
#  "outcome": {"result": {"response": "4", "actions": []}, "status": "success", "error": null}}

curl -s -X POST http://localhost:8100/query -H "Content-Type: application/json" \
  -d '{"question": " "}'
# HTTP 422: the failed Task is committed too; its outcome is
# {"status": "error", "error": {"code": "ValueError", "message": "the question is empty"}}
```

An anonymous Challenge is refused before any lookup:

```bash
curl -s -X POST http://localhost:8100/ -H "Content-Type: application/json" \
  -d '{"jsonrpc": "2.0", "method": "atp.challenge", "params": {"task_id": "<uuid>"}, "id": 1}'
# {"jsonrpc": "2.0", "error": {"code": -32003, "message": "Challenge denied",
#  "data": {"reason": "challenger identity missing"}}, "id": 1}
```

**Terminal 2: the verifying agent**

```bash
uv run python core/verifying_agent.py
# registered verifying-agent: <exchange>/systems/<system id>
# target answered '4' in task <target task id>
# inline outcome check: verified (Outcome matches the committed Proof Sketch)
# challenge: verified (✅ Verified and confirmed)
#
# Tasks:
#   target    <task id>  http://localhost:3000/tasks/<system id>/<task id>
#   verifier  <task id>  http://localhost:3000/tasks/<system id>/<task id>
# verifier task committed: True
# result: integrity verified, quality passed
```

Stop the agent with Ctrl-C; it prints every Task it committed, with its console link. A
v0.2.1 console lists commits at `/commits`; the per-Task page `/tasks/<system>/<task>` is
the newer console's.

**Offline:** `uv run python tools/dry_run.py` runs both examples in one process against an
in-memory stand-in Exchange (no network, no account). It is what CI runs.

## Compliance notes

Requirements for an Agent (§4.4) and what each example does about them.

### MUST

| Requirement | Where | Status |
|---|---|---|
| Register before executing Tasks; `system_uri` in every Proof (§4.5) | both, at start (`register_system`) | Met |
| Task ids are random version 4 UUIDs, generated before execution (§10) | `atp_task` (`new_task_id`); the SDK refuses any other id at commit (§11.5) | Met |
| Store the full Proof locally; never send it to the Exchange (§5.1) | `SQLiteProofStore`, one database per example | Met |
| Retain each Proof at least for the registered `proof_ttl_seconds` (§5.1) | both register 3600 s and keep 3600 s; the SDK refuses a registered window longer than local retention | Met |
| Commit the Proof Sketch before responding (§8.1) | `atp_task` commits when the block exits, before the handler returns | Met |
| A failed Task is recorded, hashed, and committed like any other (§5.1) | agent: an empty question; verifier: a Challenge that fails (`task.set_error`) | Met |
| Classification in every Proof (§6.1) | agent: `question-answering` under ontology v0.2.1; verifier: the SDK default, `unclassified` (§6.2) | Met |
| Return `task_id` in the response (§4.2, §4.4) | agent: `task_id` and `atp_metadata.responder_task_id` | Met |
| Verify a dependency's integrity before using its result; record the evaluation in the dependency entry (§8.2, §8.3) | verifier: inline `outcome_hash` check, then a Challenge checking all three hashes (§9.2); both evaluations in its dependency entry | Met |
| Submit Quality and Compliance assessments with `POST /assess` (§9.3) | verifier: Quality submitted with `report_assessment`, `assessor_task_id` its own Task | Met |
| Validate each challenger against the Exchange before answering (§10, §12.2) | agent: `ChallengeHandler` resolves the challenger's `system_id` at the Exchange; denials `-32003`/`-32004`/`-32005` | Met |
| Tell an expired Proof (`-32002`) from one that never existed (`-32001`) (§12.2) | `ChallengeHandler` (store tombstones, else the Task's commit) | Met |
| Return each Proof exactly as recorded (§12.2) | `ChallengeHandler` serves the stored record (`get_record`), never re-serialized | Met |
| Respond to Challenges (§4.4, §12.2) | agent: yes. The verifier exits when done, so its own Task cannot be challenged afterwards; a verifier that keeps running mounts `ChallengeHandler` at a registered `url` as the agent does | Agent met; verifier not, by design of a one-shot script |
| Serve the challenge endpoint over TLS (§12.2) | the examples listen on plain HTTP on the loopback address for local use; put TLS in front in a deployment | Not met locally |

### SHOULD

| Requirement | Status |
|---|---|
| Declare capabilities at registration (§4.5) | Agent: yes. Verifier: none (its Tasks are `unclassified`) |
| Register the challenge `url` (§4.5) | Agent: yes. Verifier: no (see above) |
| Include the response context: `atp_metadata` and the `outcome` as recorded (§7.3) | Agent: yes, on success and on failure |
| Submit Integrity assessments after a Challenge (§9.3) | Verifier: yes; `ATPClient.challenge` submits `verified` or `compromised` with the verifier's `assessor_task_id` |
| Record Quality or Compliance alongside Integrity, or scope the assessment to integrity (§8.3) | Verifier: Quality (a rubric: the answer to "What is 2+2?" is "4") |
| Rate-limit the challenge endpoint (§10, §13.2) | Not demonstrated |
| Requester identity in requests (`atp_metadata` request context, §7.2, MAY) | Not demonstrated |

## What changed from the v0.2.0 examples

- **Proof wire form (§5.1).** A Challenge returns the full Proof of §5.1 exactly as stored
  (`atp_metadata`, `invocation`, `outcome`, `dependencies`, `cryptography`, `timestamp`,
  `storage`); the agent serves it with `ChallengeHandler` instead of re-serializing a
  `StoredProof`, and the verifier reads the answer from `proof.outcome`.
- **Classification.** Ontology URI v0.2.1. A Task without a classification is recorded as
  `unclassified` (the SDK's default); the agent classifies its Tasks explicitly.
- **Failed Tasks (§5.1)** are committed; the agent answers with the failure's response context.
- **Task ids** are version 4 UUIDs, checked by the SDK at commit (§10, §11.5).
- **Quality** is submitted to the Exchange as well as recorded in the dependency (§9.3).
- **Challenges** use the v0.2.1 challenger identity (`atp_exchange_url`, `system_id`,
  `system_type`, `system_name`) and the error codes `-32001` to `-32005` (§12.2).
