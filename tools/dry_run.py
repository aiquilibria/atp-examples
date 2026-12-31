"""
Dry run of the examples: both run end to end in one process, with no network and no
Exchange account, against a stand-in Exchange in memory.

atp-python 0.2.1 ships no fake Exchange for tests, so this file carries a minimal
one: it implements only the Exchange endpoints the examples use (spec v0.2.1 §12.1)
and the commit checks that catch a wrong wire form (§11.5): a version 4 task id equal
to the sketch's, one commit per Task, the recomputed ``dependencies_hash`` and
``proof_hash``, the closed dependency members, and a classification under ontology
v0.2.0 or v0.2.1. It does not countersign. It is a smoke test, not an Exchange.

    uv run python tools/dry_run.py
"""

import asyncio
import json
import os
import secrets
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))

EXCHANGE = "http://exchange.dry-run"
AGENT = "http://agent.dry-run"
ONTOLOGIES = (
    "https://agenttrustprotocol.org/ontology/v0.2.0",
    "https://agenttrustprotocol.org/ontology/v0.2.1",
)


def now() -> str:
    from atp.core import canonical_timestamp

    return canonical_timestamp(datetime.now(UTC))


class StandInExchange:
    def __init__(self) -> None:
        self.systems: dict[str, dict[str, Any]] = {}
        self.commits: dict[tuple[str, str], dict[str, Any]] = {}
        self.assessments: list[dict[str, Any]] = []
        self.refused: list[str] = []

    def refuse(self, status: int, message: str) -> httpx.Response:
        self.refused.append(message)
        return httpx.Response(status, json={"error": message})

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return self.refuse(401, "API key required")
        parts = request.url.path.removeprefix("/api/v1").strip("/").split("/")
        body = json.loads(request.content) if request.content else {}
        if request.method == "POST" and parts == ["register"]:
            return self.register(body)
        if request.method == "POST" and parts == ["commit"]:
            return self.commit(body)
        if request.method == "POST" and parts == ["assess"]:
            self.assessments.append(body)
            return httpx.Response(
                201, json={"assessment_id": str(uuid.uuid4()), "recorded_at": now()}
            )
        if request.method == "GET" and parts[0] == "systems" and len(parts) == 2:
            system = self.systems.get(parts[1])
            return httpx.Response(200, json=system) if system else self.refuse(404, "no system")
        if request.method == "GET" and parts[0] == "systems" and parts[2:3] == ["tasks"]:
            commit = self.commits.get((parts[1], parts[3]))
            return httpx.Response(200, json=commit) if commit else self.refuse(404, "no commit")
        return self.refuse(404, f"not served: {request.method} {request.url.path}")

    def register(self, body: dict[str, Any]) -> httpx.Response:
        system_id = secrets.token_hex(32)
        for existing in self.systems.values():
            if existing["name"] == body["name"]:
                system_id = existing["system_id"]
        self.systems[system_id] = {
            "system_id": system_id,
            "type": body["type"],
            "name": body["name"],
            "url": body.get("url"),
            "proof_ttl_seconds": body.get("proof_ttl_seconds"),
            "created_at": now(),
        }
        return httpx.Response(
            201,
            json={
                "system_uri": f"{EXCHANGE}/systems/{system_id}",
                "system_id": system_id,
                "registered_at": now(),
                "status": "active",
                "capabilities_registered": len(body.get("capabilities") or []),
                "url": body.get("url"),
                "proof_ttl_seconds": body.get("proof_ttl_seconds"),
            },
        )

    def commit(self, body: dict[str, Any]) -> httpx.Response:
        from atp.core import compute_dependencies_hash, compute_proof_hash, is_valid_task_id

        system_id, task_id, sketch = body["system_id"], body["task_id"], body["proof"]
        meta, crypto = sketch["atp_metadata"], sketch["cryptography"]
        if system_id not in self.systems:
            return self.refuse(403, "unknown system")
        if not is_valid_task_id(task_id) or meta["task_id"] != task_id:
            return self.refuse(400, "task_id must be a v4 UUID equal to the sketch's")
        if (system_id, task_id) in self.commits:
            return self.refuse(409, "already committed")
        for dep in sketch["dependencies"]:
            if set(dep) - {"system_uri", "task_id", "evaluations"}:
                return self.refuse(400, "dependency members are a closed set (§8.4)")
        if compute_dependencies_hash(sketch["dependencies"]) != crypto["dependencies_hash"]:
            return self.refuse(400, "dependencies_hash does not match")
        system_uri = f"{EXCHANGE}/systems/{system_id}"
        expected = compute_proof_hash(
            system_uri,
            task_id,
            crypto["invocation_hash"],
            crypto["outcome_hash"],
            crypto["dependencies_hash"],
            sketch["timestamp"],
        )
        if meta["system_uri"] != system_uri or body["proof_hash"] != expected:
            return self.refuse(400, "proof_hash does not match")
        ontology = (meta.get("classification") or {}).get("ontology") or {}
        if ontology.get("ontology_uri") not in ONTOLOGIES:
            return self.refuse(400, "classification missing or under an unknown ontology")
        created = now()
        record = {
            "id": str(uuid.uuid4()),
            "system_id": system_id,
            "task_id": task_id,
            "proof_sketch": sketch,
            "status": "confirmed",
            "cataloged_at": created,
            "created_at": created,
        }
        self.commits[(system_id, task_id)] = record
        return httpx.Response(
            201,
            json={
                "commit_id": record["id"],
                "system_id": system_id,
                "task_id": task_id,
                "status": "confirmed",
                "cataloged_at": created,
                "created_at": created,
                "message": "committed (dry run)",
            },
        )


class Router(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        handler = self.handlers.get(request.url.host)
        if handler is None:
            return httpx.Response(502, json={"error": f"no route to {request.url.host}"})
        response = await handler(request)
        await response.aread()
        return httpx.Response(
            response.status_code, headers=response.headers, content=response.content
        )


async def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="atp-dry-run-"))
    os.environ.update(
        ATP_API_KEY="dry-run-key",
        ATP_EXCHANGE_URL=EXCHANGE,
        AGENT_URL=f"{AGENT}/",
        ATP_CONSOLE_URL="http://console.dry-run",
    )
    router, exchange = Router(), StandInExchange()
    router.handlers["exchange.dry-run"] = exchange
    original = httpx.AsyncClient.__init__

    def init(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        kwargs["transport"] = router
        original(self, *args, **kwargs)

    httpx.AsyncClient.__init__ = init  # type: ignore[method-assign]

    import simple_atp_agent
    import verifying_agent
    from atp.core import ATPConfig

    agent_config = ATPConfig(proof_ttl_seconds=3600, proof_db_path=str(workdir / "agent.db"))
    app = simple_atp_agent.create_app(agent_config)
    asgi = httpx.ASGITransport(app=app)
    router.handlers["agent.dry-run"] = asgi.handle_async_request

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(base_url=AGENT) as http:
            failed = await http.post("/query", json={"question": " "})
            assert failed.status_code == 422, failed.text
            assert failed.json()["outcome"]["status"] == "error"
        verifier_config = ATPConfig(
            proof_ttl_seconds=3600, proof_db_path=str(workdir / "verifier.db")
        )
        ok = await verifying_agent.run(verifier_config, target_url=AGENT)

    assert ok, "the verifying agent did not verify the target's Task"
    assert len(exchange.commits) == 3, exchange.commits.keys()  # failed, answered, verifier
    dimensions = sorted(a["dimension"] for a in exchange.assessments)
    assert dimensions == ["integrity", "quality"], dimensions
    assert not exchange.refused, exchange.refused
    print(f"\ndry run passed: {len(exchange.commits)} commits, assessments {dimensions}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
