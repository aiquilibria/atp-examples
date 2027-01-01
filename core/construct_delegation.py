"""
A Construct that delegates one capability to an agent (ATP spec v0.3 draft, atp-python 0.3)

The smallest runnable form of what v0.3 introduces (spec §4.3, §7.6, §8.5, §9.5), all on
this computer and in one process, with no model:

    principal ──request──▶ Construct ──request + UCAN delegation for /notes──▶ agent
                              ▲                                                  │
                              └──────── signed MCP tools/call on /mcp/notes ─────┘

1. The Construct (``atp.construct.Construct``) attaches one server, ``/notes``, with one
   tool, ``add_note`` (an in-memory stand-in for a real service).
2. For one request of its principal it opens its Task ``R`` and invokes the agent with a
   UCAN delegation for ``/notes``, narrowed to the tool ``add_note`` (``Grant``).
3. The agent verifies the delegation on receipt (§9.4), opens its Task ``A`` (its
   context names ``R``: ``invoked_by``), and calls ``add_note`` at the Construct's MCP
   endpoint with a signed ``tools/call`` under that delegation (§7.5).
4. The Construct serves the call while ``R`` is open, records it as a Task ``U`` whose
   context names ``A`` (``invoked_by``) and commits ``U`` before it answers (§8.5).
5. The agent receives the answer (§8.2), lists ``U`` among ``A``'s dependencies, commits
   ``A``, and answers with its response context (§7.3).
6. The Construct verifies the answer and commits ``R``, listing ``A`` as its dependency;
   it checks that ``A`` lists ``U`` (the omission check, §9.5).

Run (any ATP v0.3 Exchange; a local development one over http on this computer):

    export ATP_API_KEY=...                       # from the Exchange console
    export ATP_EXCHANGE_URL=http://localhost:8080
    uv run python core/construct_delegation.py

It prints the Tasks R, A, and U and their console links, then exits.
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from atp.construct import (
    AgentTarget,
    Construct,
    ConstructApp,
    ForwardContext,
    Forwarded,
    Grant,
    Route,
    asgi,
)
from atp.construct.local import FileObjectStore, SQLiteKeyValueStore
from atp.core import (
    ATPClient,
    ATPConfig,
    ChallengeHandler,
    ExchangeResolver,
    RequestVerifier,
    SigningKey,
    SQLiteProofStore,
    atp_task,
)
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response

load_dotenv()

HOST = "127.0.0.1"
CONSTRUCT_PORT = int(os.getenv("CONSTRUCT_PORT", "8110"))
AGENT_PORT = int(os.getenv("AGENT_PORT", "8111"))
CONSTRUCT_URL = os.getenv("CONSTRUCT_URL", f"http://localhost:{CONSTRUCT_PORT}/")
AGENT_URL = os.getenv("AGENT_URL", f"http://localhost:{AGENT_PORT}/")
CONSTRUCT_NAME = os.getenv("CONSTRUCT_NAME", "notes-construct")
AGENT_NAME = os.getenv("AGENT_NAME", "notes-agent")
CONSOLE_URL = os.getenv("ATP_CONSOLE_URL", "http://localhost:3000").rstrip("/")
DATA = Path(os.getenv("ATP_DATA_DIR", ".atp/construct_delegation"))
PROOF_TTL_SECONDS = 3600
SERVER = "/notes"  # the attached server's command
TOOL = "add_note"  # its one tool


def load_signing_key(path: Path) -> SigningKey:
    """A system's ML-DSA-65 key in ``path``, created on first run with mode 0600.
    Keep it: the registration of the system is bound to it."""
    if path.exists():
        return SigningKey.from_jwk(json.loads(path.read_text()))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = SigningKey.generate(kid="k1")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(key.to_jwk(private=True), f)
    return key


# ===================================================================
# The attached server: one tool, in memory (a stand-in for a real service)
# ===================================================================


class NotesServer:
    """A single-tool server for the Construct's route ``/notes`` (a ``Forwarder``)."""

    def __init__(self) -> None:
        self.notes: list[str] = []

    def single_tool(self, cmd: str) -> str:
        return TOOL

    async def forward(self, ctx: ForwardContext) -> Forwarded:
        text = str(ctx.args.get("text", ""))
        self.notes.append(text)
        return Forwarded(
            {"content": [{"type": "text", "text": f"noted #{len(self.notes)}: {text}"}]}
        )


# ===================================================================
# The Construct
# ===================================================================


def make_construct(api_key: str | None, exchange_url: str | None) -> Construct:
    key = load_signing_key(DATA / "keys" / f"{CONSTRUCT_NAME}.jwk")
    client = ATPClient(
        ATPConfig(
            api_key=api_key,
            exchange_url=exchange_url,
            signing_key=key,
            proof_ttl_seconds=PROOF_TTL_SECONDS,
        )
    )
    return Construct(
        client=client,
        signer=key,
        kv=SQLiteKeyValueStore(DATA / "construct.db"),
        objects=FileObjectStore(DATA / "construct-proofs"),
        routes=[Route(SERVER, NotesServer(), description="Add a note")],
    )


# ===================================================================
# The agent (an ATP agent: registered, signs its calls)
# ===================================================================


def make_agent(api_key: str | None, exchange_url: str | None) -> tuple[ATPClient, FastAPI]:
    config = ATPConfig(
        api_key=api_key,
        exchange_url=exchange_url,
        signing_key=load_signing_key(DATA / "keys" / f"{AGENT_NAME}.jwk"),
        proof_ttl_seconds=PROOF_TTL_SECONDS,
        proof_db_path=str(DATA / "agent-proofs.db"),
    )
    client = ATPClient(config)
    store = SQLiteProofStore(config)
    challenges = ChallengeHandler(store, client)
    app = FastAPI(title="Notes agent")

    @app.post("/")
    async def handle(request: Request):
        body = json.loads(await request.body())
        if body.get("jsonrpc") == "2.0":  # a Challenge (§12.2)
            answer = await challenges.handle(body)
            return Response(status_code=204) if answer is None else answer

        # The delegations travel in the ATP-Proofs header (§7.5); verify each on receipt
        # (§9.4): signed by the Construct, to this agent, valid now.
        assert client.did, "the agent is registered before it is called"
        verifier = RequestVerifier(ExchangeResolver(client), client.did)
        received = [p for p in request.headers.get("ATP-Proofs", "").split(",") if p]
        delegations = [(await verifier.verify_delegations([p]))[0] for p in received]
        notes = next(d for d in delegations if d.cmd == SERVER)

        # A's context names R (request=: the request context's caller_task_id).
        async with atp_task(client, store, query=body["query"], request=body) as task:
            # A signed MCP tools/call under the delegation (§7.5): cmd the server's,
            # args {"name", "arguments"}, caller_task_id A.
            params = task.sign_mcp_tools_call(
                aud=notes.iss,
                cmd=SERVER,
                name=TOOL,
                arguments={"text": body["query"]},
                chain=[notes],
            )
            async with httpx.AsyncClient(timeout=30.0) as http:
                reply = await http.post(
                    f"{CONSTRUCT_URL.rstrip('/')}/mcp{SERVER}",
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
                )
            reply.raise_for_status()
            # §8.2: U's commit read, outcome and context checked, U listed in A.
            check = await task.receive_answer(reply.json())
            if not check.verified:
                print(f"agent: the call's answer did not verify: {check.message}")
            content = reply.json()["result"]["content"]
            task.set_response(f"Done ({content[0]['text']})")
        return {"text": task.response, **task.response_context()}

    return client, app


# ===================================================================
# The principal's request
# ===================================================================


async def serve(app: Any, port: int) -> tuple[uvicorn.Server, asyncio.Task[Any]]:
    server = uvicorn.Server(uvicorn.Config(app, host=HOST, port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    return server, task


async def run(request_text: str, mount: Any = None) -> bool:
    """One request of the principal. ``mount(construct_app, agent_app)``, when given,
    serves the two apps in another way than on local ports (tools/dry_run.py)."""
    api_key = os.getenv("ATP_API_KEY")
    exchange_url = os.getenv("ATP_EXCHANGE_URL", "http://localhost:8080")
    construct = make_construct(api_key, exchange_url)
    agent_client, agent_app = make_agent(api_key, exchange_url)

    # Register both (idempotent): keys and key_proof, and the REQUIRED url (§4.5).
    c_reg = await construct.start(CONSTRUCT_NAME, url=CONSTRUCT_URL)
    a_reg = await agent_client.register_system(AGENT_NAME, "agent", url=AGENT_URL)
    print(f"construct {CONSTRUCT_NAME}: {c_reg.system_uri}")
    print(f"agent     {AGENT_NAME}: {a_reg.system_uri}")

    construct_app = asgi(ConstructApp(construct))
    servers = []
    if mount is not None:
        mount(construct_app, agent_app)
    else:
        servers = [await serve(construct_app, CONSTRUCT_PORT), await serve(agent_app, AGENT_PORT)]
    try:
        closed = await construct.run_task(
            AgentTarget(did=agent_client.did, url=AGENT_URL),
            {"query": request_text},
            [Grant(SERVER, pol=[["==", ".name", TOOL]])],  # one capability: add_note
            deadline=datetime.now(UTC) + timedelta(minutes=5),
        )
        await construct.drain()
    finally:
        for server, task in servers:
            server.should_exit = True
            await task
        await construct.close()
        await agent_client.close()

    agent_listed = [d.task_id for d in closed.dependencies]
    print(f"\nagent answered: {closed.response.get('text') if closed.response else None}")
    print(f"R's dependencies: {agent_listed} (integrity of A: {closed.integrity})")
    print(f"omission check: checked {closed.omissions.checked}, omitted {closed.omissions.omitted}")
    print(f"R committed: {not closed.commit_pending}")
    print("\nTasks:")
    rows = [("R", c_reg.system_id, closed.task_id), ("A", a_reg.system_id, closed.agent_task_id)]
    rows += [("U", c_reg.system_id, u) for u in closed.calls]
    for label, system_id, task_id in rows:
        print(f"  {label}  {task_id}  {CONSOLE_URL}/tasks/{system_id}/{task_id}")
    return (
        closed.agent_task_id in agent_listed
        and closed.integrity == "verified"
        and len(closed.calls) == 1
        and not closed.omissions.omitted
        and not closed.commit_pending
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else None)
    parser.add_argument("request", nargs="?", default="Remember to renew the TLS certificate")
    args = parser.parse_args()
    sys.exit(0 if asyncio.run(run(args.request)) else 1)


if __name__ == "__main__":
    main()
