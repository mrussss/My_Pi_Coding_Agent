"""Compare the historical observation policies on one engine and account for each DeepSeek request."""

import argparse
import ast
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import httpx

from my_agent_core import context
from my_agent_llm import Config
from my_agent_llm.auth.manager import AuthManager
from my_coding_agent.tools import bash
from run_public_regressions import EvaluationLLM, isolate_shell, replay_observations, trial

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM = "f7644f6c30504c533b856dc7abdee053556a00ef"
ROUND1 = "017b7cf2434577ce97ed7c22856807b04b62c334"
HOST = "https://api.deepseek.com"
CI = {
    "pallets__flask-5063": (
        "python -m pytest -vv --tb=short -W ignore::DeprecationWarning "
        "tests/test_cli.py tests/test_config.py tests/test_basic.py",
        "python public_routes.py",
    ),
    "pytest-dev__pytest-11148": (
        "python -m pytest -vv --tb=short testing/test_pathlib.py testing/test_mark.py",
        "python public_import.py",
    ),
}


def historical_node(commit, path, match):
    code = subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=ROOT, text=True)
    return next(node for node in ast.parse(code).body if match(node))


@contextmanager
def policy(name):
    original_observe = bash._observe_output
    original_summary = context.SUMMARIZATION_PROMPT_TEMPLATE
    try:
        if name != "diagnostics":
            node = historical_node(
                UPSTREAM,
                "src/my_agent_core/context.py",
                lambda n: (
                    isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "SUMMARIZATION_PROMPT_TEMPLATE" for t in n.targets)
                ),
            )
            context.SUMMARIZATION_PROMPT_TEMPLATE = ast.literal_eval(node.value)
        if name == "upstream":

            def upstream(output, results_dir):
                preview, log = original_observe(output, None)
                if log:
                    results_dir.mkdir(parents=True, exist_ok=True)
                    destination = results_dir / Path(log).name
                    shutil.move(log, destination)
                    return preview.replace(log, str(destination), 1), str(destination)
                return preview, None

            bash._observe_output = upstream
        elif name == "tail":
            node = historical_node(
                ROUND1,
                "src/my_coding_agent/tools/bash.py",
                lambda n: isinstance(n, ast.FunctionDef) and n.name == "_observe_output",
            )
            namespace = dict(vars(bash))
            exec(compile(ast.Module(body=[node], type_ignores=[]), "<round1-bash>", "exec"), namespace)
            tail = namespace[node.name]

            def round1(output, results_dir):
                return tail(output, results_dir), None

            bash._observe_output = round1
        yield
    finally:
        bash._observe_output = original_observe
        context.SUMMARIZATION_PROMPT_TEMPLATE = original_summary


class UsageStream:
    def __init__(self, stream, row):
        self.stream = stream
        self.row = row

    async def __aiter__(self):
        async for chunk in self.stream:
            if chunk.usage is not None:
                self.row["usage"] = chunk.usage.model_dump(exclude_none=True)
            yield chunk

    async def close(self):
        await self.stream.close()


class AccountedLLM(EvaluationLLM):
    def __init__(self, config):
        super().__init__(config, False)
        self.requests = []
        self.client = self._provider.async_client
        resource = self.client.chat.completions
        self.create_completion = resource.create
        resource.create = self.record_completion

    async def record_completion(self, **kwargs):
        if any(previous.get("http_status") == 402 for previous in self.requests):
            raise RuntimeError("DeepSeek reported insufficient balance. Stopping.")
        stream = kwargs.get("stream", False)
        row = {
            "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": "agent" if stream else "summary",
            "usage": None,
        }
        self.requests.append(row)
        if stream:
            kwargs["stream_options"] = {"include_usage": True}
        try:
            response = await self.create_completion(**kwargs)
        except Exception as exc:
            row["error_type"] = type(exc).__name__
            row["http_status"] = getattr(exc, "status_code", None)
            raise
        if stream:
            return UsageStream(response, row)
        if response.usage:
            row["usage"] = response.usage.model_dump(exclude_none=True)
        return response

    async def achat(self, *args, **kwargs):
        kwargs.setdefault("extra_body", {"thinking": {"type": "disabled"}})
        return await super().achat(*args, **kwargs)


class Economics:
    def __init__(self, name, config, block):
        self.name = name
        self.llm = AccountedLLM(config)
        self.block = block
        self.seed_obs = []

    async def seed(self, task, agent, session):
        # A stable block identifier gives arms the same prefix within each block.
        # Placing it first separates unrelated tasks and repetitions at the cache.
        agent.agent.messages[0].content = f"CI session {self.block}-{task}.\n" + agent.agent.messages[0].text_content
        for index, command in enumerate(CI.get(task, ()), 1):
            result = await agent.agent.registry.get("bash").execute(command=command)
            observation = result.serialize()
            self.seed_obs.append({"command": command, "bytes": len(observation.encode()), "ok": result.ok})
            call = {"id": f"seed{index}", "name": "bash", "args": {"command": command}}
            session.add_message("user", "Collect the current CI output for later diagnosis.")
            session.add_message("assistant", "", tool_calls=[call])
            session.add_message("tool", observation, tool_name="bash", tool_call_id=call["id"])

    def measurements(self):
        return {"context_policy": self.name, "seed_observations": self.seed_obs, "requests": self.llm.requests}

    async def close(self):
        await self.llm.client.close()


async def balance(client, *, require_funds=True):
    response = await client.get("/user/balance")
    response.raise_for_status()
    result = response.json()
    if require_funds and not result["is_available"]:
        raise SystemExit("DeepSeek reported insufficient balance. Stopping.")
    return {x["currency"]: Decimal(x["total_balance"]) for x in result["balance_infos"]}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--block-offset", type=int, default=0)
    parser.add_argument("--task", action="append")
    parser.add_argument("--replay", action="store_true", help="controlled 10k-context replay with real API usage")
    args = parser.parse_args()
    corpus = args.corpus.resolve()
    rows = json.loads((corpus / "cases.json").read_text())
    tasks = args.task or ["pallets__flask-5063", "pytest-dev__pytest-11148", "pallets__flask-4992"]
    policies = ("upstream", "tail", "diagnostics")
    credential = AuthManager().get_credential("deepseek")
    key = os.environ.pop("DEEPSEEK_API_KEY", None) or (credential.resolve_key() if credential else None)
    if not key:
        parser.error("DeepSeek API key is required.")
    endpoint = os.environ.get("DEEPSEEK_BASE_URL") or getattr(credential, "base_url", None) or HOST
    address = urlsplit(endpoint)
    if address.scheme != "https" or address.hostname != "api.deepseek.com":
        parser.error("This accounting run requires the configured official DeepSeek channel.")
    config = Config(
        provider="deepseek",
        model="deepseek-flash",
        api_key=key,
        base_url=endpoint,
        temperature=0,
        max_tokens=6144,
        timeout=90,
        max_retries=0,
    )
    os.environ.pop("PYTHONPATH", None)
    run_id = str(time.time_ns())
    async with httpx.AsyncClient(base_url=HOST, headers={"Authorization": f"Bearer {key}"}, timeout=20) as billing:
        start = await balance(billing)
        with tempfile.TemporaryDirectory(prefix="pi-econ-bin-") as directory:
            isolate_shell(Path(directory), corpus / "task-env")
            try:
                if args.replay:
                    for name in policies:
                        economics = Economics(name, config, run_id)
                        with policy(name):
                            await replay_observations(corpus, rows["pallets__flask-5063"], economics=economics)
                        if any(request.get("http_status") == 402 for request in economics.llm.requests):
                            raise SystemExit("DeepSeek reported insufficient balance. Stopping.")
                    return
                for block in range(args.block_offset, args.block_offset + args.repeat):
                    for i, task in enumerate(tasks):
                        rotation = (block + i) % len(policies)
                        for name in policies[rotation:] + policies[:rotation]:
                            economics = Economics(name, config, f"{run_id}-{block + 1}")
                            with policy(name):
                                await trial(
                                    corpus, rows[task], "final", config, block + 1, False, False, economics=economics
                                )
                            if any(request.get("http_status") == 402 for request in economics.llm.requests):
                                raise SystemExit("DeepSeek reported insufficient balance. Stopping.")
            finally:
                end = await balance(billing, require_funds=False)
                print(
                    json.dumps(
                        {"account_balance_delta": {k: str(start[k] - end[k]) for k in start.keys() & end.keys()}}
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    asyncio.run(main())
