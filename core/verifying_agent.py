"""
Verifying ATP agent (ATP spec v0.2.1, atp-python 0.2.1)

An agent that relies on another agent's answer only after verifying it, and records
what it verified in its own committed Task. No model is involved.

Steps:
    1. Register with the Exchange (a Challenger must be a registered system, §10).
    2. Ask the target agent (``simple_atp_agent.py``) a question and read its answer,
       its ``task_id``, and its response context (spec §7.3).
    3. Inside its own Task (``atp_task``):
       a. inline check (§8.2 step 4): the received ``outcome`` hashes to the
          ``outcome_hash`` committed for the target's Task;
       b. Challenge (§8.3, §12.2): the target returns its full Proof, and the SDK
          checks all three hashes against the committed Proof Sketch (§9.2) and
          submits the Integrity assessment (§9.3, SHOULD);
       c. a Quality evaluation of the answer against a rubric, submitted to the
          Exchange (``POST /assess``, MUST for Quality, §9.3);
       d. the dependency on the target's Task, with both evaluations, in its own
          Proof (§8.2 step 6, §8.3 step 6, §8.4).
       If the target cannot be challenged, the verifier's Task is recorded as failed
       and still committed (§5.1).
    4. Print the Task ids and where to see them.

Run, with ``simple_atp_agent.py`` running in another terminal:

    uv run python core/verifying_agent.py
"""

import asyncio
import os
import sys
from datetime import UTC, datetime
from typing import Any

import httpx
from atp.core import (
    AssessmentDimension,
    ATPClient,
    ATPConfig,
    Dependency,
    DependencyEvaluation,
    SQLiteProofStore,
    atp_task,
)
from atp.core.exceptions import ATPError
from dotenv import load_dotenv

load_dotenv()

TARGET_AGENT_URL = os.getenv("TARGET_AGENT_URL", "http://localhost:8100")
VERIFIER_NAME = os.getenv("VERIFIER_NAME", "verifying-agent")
CONSOLE_URL = os.getenv("ATP_CONSOLE_URL", "http://localhost:3000").rstrip("/")
QUESTION = "What is 2+2?"
EXPECTED = "4"


def make_config() -> ATPConfig:
    """ATP_API_KEY and ATP_EXCHANGE_URL come from the environment (or .env)."""
    return ATPConfig(
        proof_ttl_seconds=3600,
        proof_db_path=os.getenv("ATP_PROOF_DB_PATH", ".atp/verifying_agent.db"),
    )


def system_id_of(system_uri: str) -> str:
    return system_uri.rstrip("/").rsplit("/", 1)[-1]


async def ask(agent_url: str, question: str) -> dict[str, Any]:
    """Query the target agent; its answer carries task_id and the response context."""
    async with httpx.AsyncClient(timeout=30.0) as http:
        response = await http.post(f"{agent_url.rstrip('/')}/query", json={"question": question})
        response.raise_for_status()
        answer: dict[str, Any] = response.json()
    if not answer.get("task_id"):
        raise ValueError("the answer carries no task_id: not an ATP-compliant agent (§8.2)")
    return answer


async def run(config: ATPConfig | None = None, target_url: str = TARGET_AGENT_URL) -> bool:
    config = config or make_config()
    client = ATPClient(config=config)
    store = SQLiteProofStore(config=config)
    try:
        # 1. Register. A verifier that keeps running should also register its url and
        #    mount ChallengeHandler, as simple_atp_agent.py does, so its own Tasks can be
        #    challenged; this one exits when it is done.
        registration = await client.register_system(name=VERIFIER_NAME, system_type="agent")
        print(f"registered {VERIFIER_NAME}: {registration.system_uri}")

        # 2. Ask the target agent.
        answer = await ask(target_url, QUESTION)
        target_task_id = answer["task_id"]
        target_uri = answer["atp_metadata"]["responder_system_uri"]
        target_system_id = system_id_of(target_uri)
        print(f"target answered {answer.get('answer')!r} in task {target_task_id}")

        verified = False
        integrity = "unverified"
        quality = "unevaluated"
        async with atp_task(
            client, store, query=f"Verify the answer of {target_uri} to {QUESTION!r}"
        ) as task:
            # 3a. Inline check of the received outcome (§8.2 step 4).
            inline_ok, inline_message, _ = await client.verify_response_context(answer)
            print(
                f"inline outcome check: {'verified' if inline_ok else 'FAILED'} ({inline_message})"
            )

            # 3b. Challenge: full Proof, all three hashes (§9.2); Integrity is submitted.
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
                integrity = "verified" if verified else "compromised"
                now = datetime.now(UTC)

                # 3c. Quality against a rubric; submitted to the Exchange (§9.3 MUST).
                received = proof.outcome.get("result", {}).get("response")
                quality = "passed" if verified and str(received).strip() == EXPECTED else "failed"
                await client.report_assessment(
                    assessed_system_id=target_system_id,
                    assessed_task_id=target_task_id,
                    dimension=AssessmentDimension.QUALITY,
                    assessment=quality,
                    assessed_at=now,
                    assessor_task_id=task.atp_task_id,
                )

                # 3d. The dependency, with every evaluation, in this Task's Proof.
                task.add_dependent_proof(
                    Dependency(
                        system_uri=target_uri,
                        task_id=target_task_id,
                        evaluations=[
                            DependencyEvaluation(
                                evaluation_type="integrity",
                                evaluation_result=integrity,
                                evaluated_at=now,
                            ),
                            DependencyEvaluation(
                                evaluation_type="quality",
                                evaluation_result=quality,
                                evaluated_at=now,
                            ),
                        ],
                    )
                )
                task.set_response(f"integrity {integrity}, quality {quality}")
    finally:
        await store.stop()
        await client.close()

    # 4. Where to see them.
    print("\nTasks:")
    print(f"  target    {target_task_id}  {CONSOLE_URL}/tasks/{target_system_id}/{target_task_id}")
    print(
        f"  verifier  {task.atp_task_id}  "
        f"{CONSOLE_URL}/tasks/{registration.system_id}/{task.atp_task_id}"
    )
    print(f"(a v0.2.1 console lists them at {CONSOLE_URL}/commits)")
    print(f"verifier task committed: {task.outcome is not None}")
    print(f"result: integrity {integrity}, quality {quality}")
    return verified and quality == "passed"


def main() -> None:
    sys.exit(0 if asyncio.run(run()) else 1)


if __name__ == "__main__":
    main()
