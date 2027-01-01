"""
Dry run of the examples: all three run end to end in one process, with no network and
no Exchange account, against the in-process fake Exchange of atp-python's own tests
(``FakeExchange`` in ``tests/construct/_world.py``: registration with keys and
key_proof, signed commits with the recomputed proof_hash, dependencies_hash, context and
context_hash, one commit per Task, signed assessments, DID documents and key history).

The fake Exchange is not part of the installed package, so it is read from the SDK
repository at the commit or tag pinned in pyproject.toml (``git show <pin>:...``):

    uv run python tools/dry_run.py                     # fetches it with git
    ATP_SDK_WORLD=path/to/_world.py uv run python tools/dry_run.py
    ATP_PYTHON_REPO=~/src/atp-python uv run python tools/dry_run.py  # a local clone
"""

import asyncio
import importlib.util
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "core"))
WORLD = "tests/construct/_world.py"


def sdk_pin() -> tuple[str, str]:
    """The SDK repository and the commit or tag pyproject.toml pins."""
    source = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["sources"]
    pin = source["atp-python"]
    return os.getenv("ATP_PYTHON_REPO", pin["git"]), pin.get("rev") or pin["tag"]


def load_world(workdir: Path) -> Any:
    path = os.getenv("ATP_SDK_WORLD")
    if not path:
        repo, ref = sdk_pin()
        clone = workdir / "atp-python"
        subprocess.run(
            ["git", "clone", "-q", "--filter=blob:none", "--no-checkout", repo, str(clone)],
            check=True,
        )
        world = subprocess.run(
            ["git", "-C", str(clone), "show", f"{ref}:{WORLD}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        path = str(workdir / "_world.py")
        Path(path).write_text(world)
    spec = importlib.util.spec_from_file_location("atp_sdk_world", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def main() -> int:
    workdir = Path(tempfile.mkdtemp(prefix="atp-dry-run-"))
    world = load_world(workdir)
    exchange = world.FakeExchange()
    router = world.Router()
    router.mount("exchange.test", exchange)
    original = httpx.AsyncClient.__init__

    def init(self: httpx.AsyncClient, *args: Any, **kwargs: Any) -> None:
        kwargs["transport"] = router
        original(self, *args, **kwargs)

    httpx.AsyncClient.__init__ = init  # type: ignore[method-assign]
    os.environ.update(
        ATP_API_KEY="dry-run-key",
        ATP_EXCHANGE_URL=world.EXCHANGE,
        ATP_CONSOLE_URL="http://console.test",
        AGENT_URL="https://agent.test/",
        VERIFIER_URL="https://verifier.test/",
        CONSTRUCT_URL="https://construct.test/",
        ATP_DATA_DIR=str(workdir / "construct_delegation"),
        ATP_KEY_PATH=str(workdir / "keys" / "key.jwk"),
    )

    import construct_delegation
    import simple_atp_agent
    import verifying_agent
    from atp.core import ATPConfig, SigningKey

    def config(name: str) -> ATPConfig:
        return ATPConfig(
            signing_key=SigningKey.generate(kid="k1"),
            proof_ttl_seconds=3600,
            proof_db_path=str(workdir / f"{name}.db"),
        )

    # 1. The simple agent, and 2. the verifying agent against it.
    app = simple_atp_agent.create_app(config("agent"))
    router.mount_asgi("agent.test", app)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(base_url="https://agent.test") as http:
            failed = await http.post("/query", json={"question": " "})
            assert failed.status_code == 422, failed.text
            assert failed.json()["outcome"]["status"] == "error"
        verified = await verifying_agent.run(
            config("verifier"), target_url="https://agent.test", listen=False
        )
    assert verified, "the verifying agent did not verify the agent's Task"

    # 3. The Construct, its agent, and the call it serves.
    def mount(construct_app: Any, agent_app: Any) -> None:
        router.mount_asgi("construct.test", construct_app)
        router.mount_asgi("agent.test", agent_app)

    delegated = await construct_delegation.run("Remember the dry run", mount=mount)
    assert delegated, "the Construct's Task tree is not the one the example claims"

    rejected = [r for r in exchange.rejected if r != "already committed"]
    assert not rejected, rejected
    dimensions = sorted(a["dimension"] for a in exchange.assessments)
    print(f"\ndry run passed: {len(exchange.commits)} commits, assessments {dimensions}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
