"""
Simple ATP agent (ATP spec v0.2.1, atp-python 0.2.1)

A minimal ATP-compliant agent served with FastAPI. It needs no model: the agent body
is a deterministic stand-in (``answer_question``); replace it with your own logic.

What it shows:
    1. Registration with an ATP Exchange: name, type, capabilities, the challenge
       ``url``, and the Proof retention window (spec §4.5).
    2. One Task per query with ``atp_task``: a version 4 UUID task id, the full Proof
       stored locally, its Proof Sketch committed to the Exchange before the answer
       is returned (spec §5.1, §8.1, §10).
    3. The ATP response context: ``atp_metadata`` and the ``outcome`` exactly as
       recorded, so the caller can check ``outcome_hash`` (spec §7.3, §8.2).
    4. A failed Task recorded and committed like any other (spec §5.1): an empty
       question raises inside ``atp_task``; the error outcome is committed.
    5. The ``atp.challenge`` JSON-RPC endpoint with the SDK's ``ChallengeHandler``:
       the challenger is resolved at the Exchange before any lookup, and the Proof is
       returned exactly as recorded (spec §10, §12.2).

Run (see core/README.md for the whole walkthrough):

    export ATP_API_KEY=...                       # from the Exchange console
    export ATP_EXCHANGE_URL=http://localhost:8080
    uv run python core/simple_atp_agent.py

    curl -s -X POST http://localhost:8100/query \\
        -H "Content-Type: application/json" -d '{"question": "What is 2+2?"}'

Stop it with Ctrl-C: it prints the Task ids it committed and where to see them.
"""

import os
from contextlib import asynccontextmanager
from typing import Any

from atp.core import (
    ONTOLOGY_URI,
    ONTOLOGY_VERSION,
    ATPClient,
    ATPConfig,
    Capability,
    ChallengeHandler,
    Ontology,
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
# The registered url: where this agent answers Challenges (spec §4.5, §12.2).
AGENT_URL = os.getenv("AGENT_URL", f"http://localhost:{AGENT_PORT}/")
# The console of the Exchange, for the links printed at the end.
CONSOLE_URL = os.getenv("ATP_CONSOLE_URL", "http://localhost:3000").rstrip("/")
# Local Proof retention: a system MUST keep each Proof at least for the
# proof_ttl_seconds it registers (spec §5.1); the SDK registers this value.
PROOF_TTL_SECONDS = 3600


def make_config() -> ATPConfig:
    """ATP_API_KEY and ATP_EXCHANGE_URL come from the environment (or .env)."""
    return ATPConfig(
        proof_ttl_seconds=PROOF_TTL_SECONDS,
        # Each example keeps its own Proof database (ATP_PROOF_DB_PATH overrides).
        proof_db_path=os.getenv("ATP_PROOF_DB_PATH", ".atp/simple_atp_agent.db"),
    )


# ===================================================================
# Task classification (spec §6, ontology v0.2.1)
#
# Optional: without it, every Task is recorded as `unclassified` (the SDK's
# default since 0.2.1). An explicit classification lets the Exchange build
# per-class reputation and discovery. The ontology block carries ontology_uri
# and at least one of occupation, work_activities, or capabilities (§6.1).
# ===================================================================
CLASSIFICATION = Capability(
    description="General question answering (deterministic demo)",
    ontology=Ontology(
        ontology_version=ONTOLOGY_VERSION,  # "0.2.1"
        ontology_uri=ONTOLOGY_URI,  # https://agenttrustprotocol.org/ontology/v0.2.1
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


def create_app(config: ATPConfig | None = None) -> FastAPI:
    config = config or make_config()
    client = ATPClient(config=config)
    store = SQLiteProofStore(config=config)
    challenges = ChallengeHandler(store, client)
    state: dict[str, Any] = {"system_id": None, "tasks": []}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Registration is idempotent (same name and API key): safe on every start.
        registration = await client.register_system(
            name=AGENT_NAME,
            system_type="agent",
            capabilities=[CLASSIFICATION.model_dump(mode="json", exclude_none=True)],
            url=AGENT_URL,
            proof_ttl_seconds=PROOF_TTL_SECONDS,
        )
        state["system_id"] = registration.system_id
        print(f"registered {AGENT_NAME}: {registration.system_uri}", flush=True)
        print(f"challenge endpoint (registered url): {AGENT_URL}", flush=True)
        yield
        print_summary(state)
        await store.stop()
        await client.close()

    app = FastAPI(title="Simple ATP agent (ATP v0.2.1)", lifespan=lifespan)
    app.state.atp = state

    @app.post("/query")
    async def query(request: QueryRequest):
        task = None
        try:
            # The Proof is built, stored, and its sketch committed when the block exits,
            # before this handler returns (spec §8.1).
            async with atp_task(
                client, store, query=request.question, classification=CLASSIFICATION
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
        # task_id for the requester, and the response context of spec §7.3.
        return {"task_id": task.atp_task_id, "answer": task.response, **task.response_context()}

    @app.post("/")
    async def challenge(request: Request):
        """``atp.challenge`` (JSON-RPC 2.0, spec §12.2) at the registered url."""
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
        print(f"  {task_id} ({status})  {CONSOLE_URL}/tasks/{system_id}/{task_id}")
    print(f"(a v0.2.1 console lists them at {CONSOLE_URL}/commits)", flush=True)


def main() -> None:
    import uvicorn

    # Bound to the loopback address; widen deliberately for a deployment, and serve
    # the challenge endpoint over TLS there (spec §12.2).
    uvicorn.run(create_app(), host=AGENT_HOST, port=AGENT_PORT, log_level="warning")


if __name__ == "__main__":
    main()
