# Core examples: walkthrough and ATP v0.3 compliance

`simple_atp_agent.py`, `verifying_agent.py`, and `construct_delegation.py` run against an
ATP Exchange that implements the [v0.3 draft](https://agenttrustprotocol.org/spec/v0.3),
with atp-python 0.3 (pre-release). None needs a model or an LLM key: the agent bodies are
deterministic stand-ins. Section numbers refer to the v0.3 draft; the
[migration page](https://agenttrustprotocol.org/migrating-v0.2-to-v0.3) lists what
changed from v0.2.1.

## Run them

```bash
uv sync
cp .env.example .env          # ATP_API_KEY and ATP_EXCHANGE_URL
```

| Variable | Default | Used by |
|---|---|---|
| `ATP_API_KEY` | (required) | all: the API key from the Exchange console |
| `ATP_EXCHANGE_URL` | `http://localhost:8080` | all |
| `ATP_CONSOLE_URL` | `http://localhost:3000` | all: the links printed at the end |
| `ATP_SIGNING_KEY`, `ATP_KEY_PATH` | `.atp/keys/<name>.jwk` | the agent and the verifier: the system's private key (a JOSE AKP JWK), created on first run with mode 0600 |
| `ATP_PROOF_DB_PATH` | `.atp/<name>.db` | the local Proof store |
| `AGENT_PORT`, `AGENT_URL` | `8100`, `http://localhost:8100/` | `simple_atp_agent.py`: where it listens, and the challenge `url` it registers |
| `TARGET_AGENT_URL` | `http://localhost:8100` | `verifying_agent.py`: the agent it asks |
| `VERIFIER_PORT`, `VERIFIER_URL` | `8101`, `http://localhost:8101/` | `verifying_agent.py`: its own challenge endpoint |
| `CONSTRUCT_PORT`, `AGENT_PORT`, `CONSTRUCT_URL`, `AGENT_URL` | `8110`, `8111`, and the matching `http://localhost:…/` | `construct_delegation.py` |
| `ATP_DATA_DIR` | `.atp/construct_delegation` | `construct_delegation.py`: keys, the Construct's store, the agent's Proofs |

**Keep the key files.** A system's first registration binds it to the key it registers
(`keys` and `key_proof`, §4.5); commits are verified against the registered keys, which
change only through `POST /systems/{id}/keys` (§4.6). With a new key file under an existing
name, the registration still answers with the same system, but every commit is refused
(`system_signature does not verify`).

### The agent and the verifier

```bash
uv run python core/simple_atp_agent.py                      # terminal 1
# registered simple-atp-agent: <exchange>/systems/<system id>
# DID: did:web:<exchange host>:systems:<system id>
# challenge endpoint (registered url): http://localhost:8100/

curl -s -X POST http://localhost:8100/query -H "Content-Type: application/json" \
  -d '{"question": "What is 2+2?"}'
# {"task_id": "<uuid v4>", "answer": "4",
#  "atp_metadata": {"responder_system_uri": "...", "responder_task_id": "<uuid v4>"},
#  "outcome": {"result": {"response": "4", "actions": []}, "status": "success", "error": null}}

curl -s -X POST http://localhost:8100/query -H "Content-Type: application/json" \
  -d '{"question": " "}'
# HTTP 422; the failed Task is committed with
# {"status": "error", "error": {"code": "ValueError", "message": "the question is empty"}}

uv run python core/verifying_agent.py                        # terminal 2
# registered verifying-agent: <exchange>/systems/<system id>
# target answered '4' in task <A>
# answer received: verified
#   (The context names the caller's Task)
# challenge: verified (✅ Verified and confirmed)
#
# Tasks:
#   target    <A>  http://localhost:3000/tasks/<agent system id>/<A>
#   verifier  <V>  http://localhost:3000/tasks/<verifier system id>/<V>
# verifier task committed: True
# result: integrity verified, quality passed
```

The agent's Task `A` names `V` in its context (`invoked_by`), and `V` lists `A` among its
dependencies with its Integrity and Quality evaluations. An unsigned Challenge is refused
before any lookup:

```bash
curl -s -X POST http://localhost:8100/ -H "Content-Type: application/json" -d '{"jsonrpc": "2.0",
  "method": "atp.challenge", "params": {"task_id": "<A>"}, "id": 1}'
# {"jsonrpc": "2.0", "error": {"code": -32003, "message": "Challenge denied",
#  "data": {"reason": "unsigned challenge (§7.5)"}}, "id": 1}
```

`verifying_agent.py --serve` keeps answering Challenges for `V` after the run; without it,
its challenge endpoint is up only while it runs.

### The Construct

```bash
uv run python core/construct_delegation.py ["the request"]
# construct notes-construct: <exchange>/systems/<construct id>
# agent     notes-agent: <exchange>/systems/<agent id>
#
# agent answered: Done (noted #1: Remember to renew the TLS certificate)
# R's dependencies: ['<A>'] (integrity of A: verified)
# omission check: checked ['<A>'], omitted {}
# R committed: True
#
# Tasks:
#   R  <R>  http://localhost:3000/tasks/<construct id>/<R>
#   A  <A>  http://localhost:3000/tasks/<agent id>/<A>
#   U  <U>  http://localhost:3000/tasks/<construct id>/<U>
```

The tree the Exchange records: `R` (the Construct's Task for its principal's request,
context `{}`) depends on `A`; `A` (the agent's Task, context `invoked_by` `R`) depends on
`U`; `U` (the Construct's Task for the call, classified `tool-use`, context `invoked_by`
`A`) has no dependency. Every commit carries its system's signature.

### Offline

`uv run python tools/dry_run.py` runs all three in one process against the fake Exchange of
atp-python's own tests (`tests/construct/_world.py`, read with git from the SDK at the pinned
commit or tag; `ATP_SDK_WORLD=<path>` uses a local copy). No network beyond that fetch, no
account. It is what CI runs.

## Transport security (§7.7)

ATP v0.3 transport is TLS 1.3 with the X25519MLKEM768 key exchange, for every connection:
to the Exchange, Challenges, and requests between systems. The SDK needs Python 3.15 with
an `ssl` module that links OpenSSL 3.5 or later
(`python -c "import ssl; print(ssl.OPENSSL_VERSION)"`); for `https` URLs it offers only the
ML-KEM groups and never falls back.

- **Local development.** The SDK tolerates plain `http` to this computer's loopback address
  (`localhost`, `127.0.0.1`), which is how these examples run against a development
  Exchange (`ATP_EXCHANGE_URL=http://localhost:8080`) and serve their own endpoints. Plain
  `http` to any other host is logged as not ATP transport.
- **Production.** `ATP_EXCHANGE_URL` is the Exchange's `https` URL, and every registered
  `url` is `https`, served with TLS 1.3 and ML-KEM. The examples' servers listen on plain
  HTTP on the loopback address: put them behind a terminator that refuses handshakes
  without ML-KEM, or serve them with the SDK's `atp.core.tls_server` (`serve_asgi`,
  `strict_server_context`), which refuses a ClientHello without ML-KEM with the
  `insufficient_security` alert.

## Compliance notes

### Every system (`simple_atp_agent.py`, `verifying_agent.py`, both systems of `construct_delegation.py`)

| Requirement | How |
|---|---|
| A post-quantum signing key whose private key stays with the system; registration with `keys` and `key_proof` (§4.5, §4.6) | ML-DSA-65 `SigningKey`, kept in a 0600 file; `register_system` sends the public key and the proof |
| The challenge `url` at registration (REQUIRED, §4.5) | every system registers one |
| Signed commits: `system_signature` over `"atp-commit\|" + proof_hash` (§11.6) | the SDK signs every commit with the registered key |
| `spec_version` 0.3.0, `classification_hash` and `context_hash` in `cryptography`, the v0.3 `proof_hash` (§5.1, §5.5) | the SDK's Proofs; the agent classifies its Tasks under ontology v0.3.0, the Construct's calls are `tool-use`, the other Tasks `unclassified` (the default) |
| `atp_metadata.context`: `{}`, or `invoked_by` naming the Task within which the request was made (§5.1) | `atp_task(request=…)` records the caller (`requester_system_uri`, `caller_task_id`) and names it; the verifier's Task and `R` have `{}` |
| `caller_task_id` on every request made within a Task (§7.2) | the verifier's request (`task.request_context()`), the agent's signed call (`sign_mcp_tools_call`), the Construct's request to its agent |
| Receive an answer (§8.2): read the commit of the Task it names, check the outcome and the context, list it with its Integrity evaluation | `task.receive_answer` in the verifier and in the Construct's agent; the Construct's `close_task` for `A` |
| Signed Challenges (UCAN invocation in `params.atp_invocation`), verified before any lookup, challenger from `iss` (§7.5, §10, §12.2) | `ATPClient.challenge` signs; `ChallengeHandler` (and `ConstructApp` for the Construct) verifies, `-32003` for an unsigned one |
| Signed assessments (§9.3) | the verifier's Integrity (submitted by `challenge`) and Quality (`report_assessment`) |
| A failed Task is committed like any other (§5.1) | the agent (empty question); the verifier (a Challenge that fails) |
| TLS 1.3 with X25519MLKEM768 (§7.7) | the SDK for `https`; the examples' own endpoints are plain HTTP on the loopback address (see above): not met as run locally |

### The Construct and its agent (§4.3, §7.6, §8.5, §9.4, §9.5)

| Requirement | How |
|---|---|
| One Task `R` per request of the principal, committed once the agent's answer is verified, listing the agent's Task | `Construct.run_task`; `R` lists `A` with Integrity `verified` |
| Access to an attached server by UCAN delegation, narrowed (§7.6) | `Grant("/notes", pol=[["==", ".name", "add_note"]])`: one delegation for one tool |
| The agent verifies each delegation chain on receipt (§9.4) | `RequestVerifier.verify_delegations` |
| Calls are signed requests in the MCP binding: `cmd` the server's, `args` `{"name", "arguments"}` (§7.5) | `ATPTaskContext.sign_mcp_tools_call` |
| The Construct serves the server only while `R` is open, records each call as a Task whose context names the caller's Task, with no dependency on its own Task, and commits it before returning the response (§8.5) | `ConstructApp`/`Construct.serve`: `U` names `A` |
| The agent lists the Tasks the Construct recorded for its calls (§8.5), and the Construct checks that it does (§9.5) | `A` lists `U` (`receive_answer`); `closed.omissions` reports `A` checked, nothing omitted |
| The Construct classifies the Tasks for calls `tool-use` (§6.2, ontology v0.3.0) | the runtime's default; `R` stays `unclassified` |
| A Construct that signs delegations stores its Proofs and answers Challenges as a Toolbox does (§4.3) | `ObjectProofStore` over `FileObjectStore`; `ConstructApp` answers `atp.challenge` |

Not demonstrated: streamed answers (§7.8), token access for agents that are not
ATP-compliant, the Proof archive, key rotation (§4.6), retention restarted by evidence
(§5.1, §9.5), and retries over the silence period of a Challenge (§12.2; the SDK's
`challenge` does them).

## What changed from the v0.2.1 examples

- **Keys and signatures.** Each system has an ML-DSA-65 key; registration carries `keys`
  and `key_proof`; commits, Challenges, and assessments are signed. An Exchange that
  implements v0.3 refuses a registration without keys and a commit without
  `system_signature`, so the v0.2.1 examples do not run against it.
- **`url` is REQUIRED** at registration, the verifier's included: it serves its own
  challenge endpoint while it runs.
- **Context.** The verifier asks within its Task (`caller_task_id`); the agent's Task names
  it (`context.invoked_by`), and the verifier receives the answer with `receive_answer`,
  which checks the context too.
- **Ontology v0.3.0** for the agent's classification (v0.2.0 and v0.2.1 remain accepted).
- **New example:** `construct_delegation.py`.
- **Python 3.15** and post-quantum TLS (§7.7).
