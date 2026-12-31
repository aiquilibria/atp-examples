"""
Simple ATP agent (ATP spec v0.3 draft, atp-python 0.3)

A minimal ATP-compliant agent served with FastAPI. It needs no model: the agent body
is a deterministic stand-in (``answer_question``); replace it with your own logic.

What it shows:
    1. A registered ML-DSA-65 signing key (spec §4.5, §4.6): generated on first run,
       kept in ``.atp/keys/`` (mode 0600) or given as ``ATP_SIGNING_KEY``. The
       registration carries the public key and a ``key_proof``; every commit carries
       the system's signature (§11.6).
    2. Registration with the REQUIRED challenge ``url`` and the retention window (§4.5).
    3. One Task per query with ``atp_task``: a version 4 UUID task id, the full Proof
       stored locally, its Proof Sketch committed before the answer is returned (§8.1).
       The Task's ``atp_metadata.context`` names the caller's Task (``invoked_by``)
       when the request carries a request context (``caller_task_id``), else ``{}``
       (§5.1).
    4. The ATP response context: ``atp_metadata`` and the ``outcome`` exactly as
       recorded (§7.3).
    5. A failed Task recorded and committed like any other (§5.1).
    6. The ``atp.challenge`` endpoint with ``ChallengeHandler``: a Challenge is a signed
       UCAN invocation, verified before any lookup; the challenger is taken from its
       ``iss`` (§7.5, §10, §12.2).

Run (see core/README.md for the whole walkthrough):

    export ATP_API_KEY=...                       # from the Exchange console
    export ATP_EXCHANGE_URL=http://localhost:8080
    uv run python core/simple_atp_agent.py

    curl -s -X POST http://localhost:8100/query \\
        -H "Content-Type: application/json" -d '{"question": "What is 2+2?"}'

Stop it with Ctrl-C: it prints the Task ids it committed and where to see them.
"""

import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from atp.core import (
    ONTOLOGY_URI_0_3_0,
    ATPClient,
    ATPConfig,
    Capability,
    ChallengeHandler,
    Ontology,
    SigningKey,
    SQLiteProofStore,
    atp_task,
)
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

load_dotenv()

# ===================================================================
# Configuration
# ===================================================================

AGENT_NAME = os.getenv("AGENT_NAME", "simple-atp-agent")
AGENT_HOST = os.getenv("AGENT_HOST", "127.0.0.1")
AGENT_PORT = int(os.getenv("AGENT_PORT", "8100"))
# The registered url: where this agent answers Challenges (REQUIRED, spec §4.5).
AGENT_URL = os.getenv("AGENT_URL", f"http://localhost:{AGENT_PORT}/")
# The console of the Exchange, for the links printed at the end.
CONSOLE_URL = os.getenv("ATP_CONSOLE_URL", "http://localhost:3000").rstrip("/")
# Local Proof retention: at least the registered proof_ttl_seconds (spec §5.1).
PROOF_TTL_SECONDS = 3600
KEY_PATH = Path(os.getenv("ATP_KEY_PATH", f".atp/keys/{AGENT_NAME}.jwk"))


def load_signing_key(path: Path) -> SigningKey:
    """The system's ML-DSA-65 key: ATP_SIGNING_KEY (a private JWK), else ``path``,
    created on first run with mode 0600. Keep it: the registration is bound to it."""
    if os.getenv("ATP_SIGNING_KEY"):
        return SigningKey.from_jwk(json.loads(os.environ["ATP_SIGNING_KEY"]))
    if path.exists():
        return SigningKey.from_jwk(json.loads(path.read_text()))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = SigningKey.generate(kid="k1")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(key.to_jwk(private=True), f)
    return key


def make_config() -> ATPConfig:
    """ATP_API_KEY and ATP_EXCHANGE_URL come from the environment (or .env)."""
    return ATPConfig(
        signing_key=load_signing_key(KEY_PATH),
        proof_ttl_seconds=PROOF_TTL_SECONDS,
        # Each example keeps its own Proof database (ATP_PROOF_DB_PATH overrides).
        proof_db_path=os.getenv("ATP_PROOF_DB_PATH", f".atp/{AGENT_NAME}.db"),
    )


# ===================================================================
# Task classification (spec §6)
#
# Optional: without it, every Task is recorded as `unclassified` (ontology
# v0.2.1), the SDK's default. Ontology URIs v0.2.0, v0.2.1, and v0.3.0 are
# accepted; under v0.3 the classification is covered by classification_hash.
# ===================================================================
CLASSIFICATION = Capability(
    description="General question answering (deterministic demo)",
    ontology=Ontology(
        ontology_version="0.3.0",
        ontology_uri=ONTOLOGY_URI_0_3_0,  # https://agenttrustprotocol.org/ontology/v0.3.0
        capabilities=["question-answering"],
    ),
)

# ===================================================================
# The agent body (no model)
# ===================================================================


def answer_question(question: str) -> str:
    """A deterministic stand-in for a model call."""
    if not question.strip():
        raise ValueError("the question is empty")
    text = question.lower()
    if "2+2" in text or "2 + 2" in text:
        return "4"
    if "capital" in text and "france" in text:
        return "Paris"
    return f"I received your question: {question!r}. This is a demo answer."


# ===================================================================
# The ATP agent
# ===================================================================


class QueryRequest(BaseModel):
    question: str
    # The ATP request context of a caller that asks within its own Task (§7.2):
    # requester_system_uri and caller_task_id.
    atp_metadata: dict[str, Any] | None = None


def create_app(config: ATPConfig | None = None) -> FastAPI:
    config = config or make_config()
    client = ATPClient(config=config)
    store = SQLiteProofStore(config=config)
    challenges = ChallengeHandler(store, client)
    state: dict[str, Any] = {"system_id": None, "tasks": []}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Idempotent: safe on every start. The first registration of a name binds the
        # key (keys + key_proof); keep the key file for later starts.
        registration = await client.register_system(
            name=AGENT_NAME,
            system_type="agent",
            capabilities=[CLASSIFICATION.model_dump(mode="json", exclude_none=True)],
            url=AGENT_URL,
            proof_ttl_seconds=PROOF_TTL_SECONDS,
        )
        state["system_id"] = registration.system_id
        print(f"registered {AGENT_NAME}: {registration.system_uri}", flush=True)
        print(f"DID: {client.did}", flush=True)
        print(f"challenge endpoint (registered url): {AGENT_URL}", flush=True)
        yield
        print_summary(state)
        await store.stop()
        await client.close()

    app = FastAPI(title="Simple ATP agent (ATP v0.3)", lifespan=lifespan)
    app.state.atp = state

    @app.post("/query")
    async def query(request: QueryRequest):
        body = request.model_dump(exclude_none=True)
        task = None
        try:
            # request=: the Task records who asked within which Task, and its context
            # names that Task (invoked_by), or is {} for a request with no context.
            async with atp_task(
                client,
                store,
                query=request.question,
                classification=CLASSIFICATION,
                request=body,
            ) as task:
                task.set_response(answer_question(task.query))
        except ValueError as e:
            # A failed Task is committed like any other (spec §5.1); the SDK attaches
            # its response context (§7.3) to the exception once it is committed.
            context = getattr(e, "atp_response_context", None) or {}
            assert task is not None
            if context:
                state["tasks"].append((task.atp_task_id, "error"))
                print(f"task {task.atp_task_id} committed (failed: {e})", flush=True)
            return JSONResponse(
                status_code=422,
                content={"task_id": task.atp_task_id, "error": str(e), **context},
            )
        state["tasks"].append((task.atp_task_id, "success"))
        print(f"task {task.atp_task_id} committed", flush=True)
        return {"task_id": task.atp_task_id, "answer": task.response, **task.response_context()}

    @app.post("/")
    async def challenge(request: Request):
        """``atp.challenge`` (JSON-RPC 2.0, signed, spec §12.2) at the registered url."""
        response = await challenges.handle(await request.body())
        if response is None:  # a JSON-RPC notification gets no response
            return Response(status_code=204)
        return response

    @app.get("/health")
    async def health():
        return {"status": "ok", "agent": AGENT_NAME, "system_id": state["system_id"]}

    return app


def print_summary(state: dict[str, Any]) -> None:
    system_id = state["system_id"]
    print(f"\n{AGENT_NAME} committed {len(state['tasks'])} Task(s) as system {system_id}:")
    for task_id, status in state["tasks"]:
        print(f"  {task_id} ({status})  {CONSOLE_URL}/tasks/{system_id}/{task_id}", flush=True)


def main() -> None:
    import uvicorn

    # Plain HTTP on the loopback address is for local development only: ATP v0.3
    # transport is TLS 1.3 with X25519MLKEM768 (spec §7.7). See core/README.md.
    uvicorn.run(create_app(), host=AGENT_HOST, port=AGENT_PORT, log_level="warning")


if __name__ == "__main__":
    main()
