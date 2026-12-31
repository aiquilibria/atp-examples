"""
Verifying ATP agent (ATP spec v0.3 draft, atp-python 0.3)

An agent that relies on another agent's answer only after verifying it, and records
what it verified in its own committed Task. No model is involved.

Steps:
    1. Register with a signing key and the REQUIRED challenge ``url`` (spec §4.5),
       and serve ``atp.challenge`` there while it runs (``--serve`` keeps it up).
    2. Inside its own Task ``V`` (``atp_task``):
       a. ask the target agent (``simple_atp_agent.py``) with the request context of
          ``V`` (``caller_task_id``, §7.2): the agent's Task names ``V`` in its context
          (``invoked_by``, §5.1);
       b. receive the answer (§8.2, ``receive_answer``): read the commit of the Task it
          names, check the outcome against ``outcome_hash`` and the commitment's context
          against ``V``, and list the Task among ``V``'s dependencies with its Integrity
          evaluation;
       c. Challenge (§8.3, §12.2): a signed UCAN invocation; the target returns its full
          Proof and the SDK checks every hash against the Proof Sketch (§9.2) and
          submits a signed Integrity assessment (§9.3);
       d. a Quality evaluation of the answer against a rubric, submitted as a signed
          assessment and recorded in the dependency entry.
       If the target cannot be challenged, ``V`` is recorded as failed and still
       committed (§5.1).
    3. Print the Task ids and where to see them.

Run, with ``simple_atp_agent.py`` running in another terminal:

    uv run python core/verifying_agent.py
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from atp.core import (
    ATPClient,
    ATPConfig,
    ChallengeHandler,
    DependencyEvaluation,
    SigningKey,
    SQLiteProofStore,
    atp_task,
)
from atp.core.exceptions import ATPError
from atp.core.models import AssessmentDimension
from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response

load_dotenv()

TARGET_AGENT_URL = os.getenv("TARGET_AGENT_URL", "http://localhost:8100")
VERIFIER_NAME = os.getenv("VERIFIER_NAME", "verifying-agent")
VERIFIER_HOST = os.getenv("VERIFIER_HOST", "127.0.0.1")
VERIFIER_PORT = int(os.getenv("VERIFIER_PORT", "8101"))
VERIFIER_URL = os.getenv("VERIFIER_URL", f"http://localhost:{VERIFIER_PORT}/")
CONSOLE_URL = os.getenv("ATP_CONSOLE_URL", "http://localhost:3000").rstrip("/")
KEY_PATH = Path(os.getenv("ATP_KEY_PATH", f".atp/keys/{VERIFIER_NAME}.jwk"))
QUESTION = "What is 2+2?"
EXPECTED = "4"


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
        proof_ttl_seconds=3600,
        proof_db_path=os.getenv("ATP_PROOF_DB_PATH", f".atp/{VERIFIER_NAME}.db"),
    )


def system_id_of(system_uri: str) -> str:
    return system_uri.rstrip("/").rsplit("/", 1)[-1]


def challenge_app(handler: ChallengeHandler) -> FastAPI:
    """The verifier's own challenge endpoint, at its registered url (§4.5, §12.2)."""
    app = FastAPI(title="Verifying agent: challenge endpoint")

    @app.post("/")
    async def challenge(request: Request):
        response = await handler.handle(await request.body())
        return Response(status_code=204) if response is None else response

    return app


async def run(
    config: ATPConfig | None = None,
    target_url: str = TARGET_AGENT_URL,
    serve: bool = False,
    listen: bool = True,
) -> bool:
    config = config or make_config()
    client = ATPClient(config=config)
    store = SQLiteProofStore(config=config)
    server: uvicorn.Server | None = None
    serving: asyncio.Task[Any] | None = None
    integrity, quality = "unverified", "unevaluated"
    try:
        # 1. Register (keys and key_proof from config.signing_key), then answer
        #    Challenges at the registered url while running.
        registration = await client.register_system(
            name=VERIFIER_NAME, system_type="agent", url=VERIFIER_URL
        )
        print(f"registered {VERIFIER_NAME}: {registration.system_uri}")
        if listen:
            app = challenge_app(ChallengeHandler(store, client))
            server = uvicorn.Server(
                uvicorn.Config(app, host=VERIFIER_HOST, port=VERIFIER_PORT, log_level="warning")
            )
            serving = asyncio.create_task(server.serve())

        async with atp_task(
            client, store, query=f"Verify the answer of {target_url} to {QUESTION!r}"
        ) as task:
            # 2a. Ask within V: the request context names V (caller_task_id, §7.2).
            async with httpx.AsyncClient(timeout=30.0) as http:
                reply = await http.post(
                    f"{target_url.rstrip('/')}/query",
                    json={"question": QUESTION, **task.request_context()},
                )
            reply.raise_for_status()
            answer: dict[str, Any] = reply.json()
            target_task_id = answer["atp_metadata"]["responder_task_id"]
            target_uri = answer["atp_metadata"]["responder_system_uri"]
            target_system_id = system_id_of(target_uri)
            print(f"target answered {answer.get('answer')!r} in task {target_task_id}")

            # 2b. Receive the answer (§8.2): commit read, outcome and context checked,
            #     the Task listed among V's dependencies with its Integrity evaluation.
            check = await task.receive_answer(answer)
            print(f"answer received: {'verified' if check.verified else 'NOT verified'}")
            print(f"  ({check.message})")

            # 2c. Challenge: signed, full Proof, every hash (§9.2); Integrity submitted.
            try:
                proof, verified, message = await client.challenge(
                    agent_url=target_url,
                    task_id=target_task_id,
                    assessor_task_id=task.atp_task_id,
                    target_system_id=target_system_id,
                )
            except ATPError as e:
                # Recorded as a failed Task and committed all the same (§5.1).
                task.set_error("challenge_failed", str(e))
                print(f"challenge failed: {e}")
            else:
                print(f"challenge: {'verified' if verified else 'FAILED'} ({message})")
                integrity = "verified" if verified and check.verified else "compromised"

                # 2d. Quality against a rubric: a signed assessment (§9.3), and an
                #     evaluation in the dependency entry receive_answer listed.
                received = (proof.outcome.get("result") or {}).get("response")
                passed = verified and str(received).strip() == EXPECTED
                quality = "passed" if passed else "failed"
                now = datetime.now(UTC)
                await client.report_assessment(
                    assessed_system_id=target_system_id,
                    assessed_task_id=target_task_id,
                    dimension=AssessmentDimension.QUALITY,
                    assessment=quality,
                    assessed_at=now,
                    assessor_task_id=task.atp_task_id,
                )
                if check.dependency is not None:
                    check.dependency.evaluations.append(
                        DependencyEvaluation(
                            evaluation_type="quality", evaluation_result=quality, evaluated_at=now
                        )
                    )
                task.set_response(f"integrity {integrity}, quality {quality}")

        # 3. Where to see them.
        print("\nTasks:")
        print(
            f"  target    {target_task_id}  {CONSOLE_URL}/tasks/{target_system_id}/{target_task_id}"
        )
        print(
            f"  verifier  {task.atp_task_id}  "
            f"{CONSOLE_URL}/tasks/{registration.system_id}/{task.atp_task_id}"
        )
        print(f"verifier task committed: {task.outcome is not None}")
        print(f"result: integrity {integrity}, quality {quality}")
        if serve and serving is not None:
            print(f"serving Challenges at {VERIFIER_URL} (Ctrl-C to stop)")
            await serving
        return integrity == "verified" and quality == "passed"
    finally:
        if server is not None:
            server.should_exit = True
        if serving is not None:
            await serving
        await store.stop()
        await client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Verifying ATP agent (spec v0.3)")
    parser.add_argument(
        "--serve", action="store_true", help="keep answering Challenges after the run"
    )
    args = parser.parse_args()
    sys.exit(0 if asyncio.run(run(serve=args.serve)) else 1)


if __name__ == "__main__":
    main()
