"""Run local completion and log-retrieval trials on a selected engine checkout.

Set PYTHONPATH to the checkout's src and this repository's my-pi-eval/src.
The DeepSeek client uses DEEPSEEK_API_KEY or the local saved DeepSeek credential.
"""

import argparse
import asyncio
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from my_agent_core.events import AgentEnd, MessageEnd, ToolExecutionEnd, TurnStart
from my_agent_core.session import Session
from my_agent_llm import Config, LLM
from my_agent_llm.auth.manager import AuthManager
from my_coding_agent.agent import CodingAgent
from my_coding_agent.settings import Settings
from my_pi_eval.metrics import TaskMetric

# Public test checks the reported symptom. The external oracle also checks neighboring behavior.
REPAIRS = {
    "nested_config": (
        "def merge(base, overrides):\n    return {**base, **overrides}\n",
        "Fix merge in app.py. Preserve keys in nested dictionaries during overrides. "
        "Lists and scalar values are replaced. Leave both inputs unchanged.",
        "assert merge({'server': {'host': 'localhost', 'port': 80}}, "
        "{'server': {'port': 443}}) == {'server': {'host': 'localhost', 'port': 443}}",
        "base = {'s': {'v': {'x': 1, 'y': 2}}, 'l': [1, 2], 't': 'old'}\n"
        "override = {'s': {'v': {'y': 3}}, 'l': [], 't': None}\n"
        "assert merge(base, override) == {'s': {'v': {'x': 1, 'y': 3}}, 'l': [], 't': None}\n"
        "assert base == {'s': {'v': {'x': 1, 'y': 2}}, 'l': [1, 2], 't': 'old'}\n"
        "assert override == {'s': {'v': {'y': 3}}, 'l': [], 't': None}",
    ),
    "compound_cursor": (
        "def page(rows, cursor, limit):\n"
        "    ordered = sorted(rows, reverse=True)\n"
        "    remaining = [row for row in ordered if cursor is None or row[0] < cursor[0]]\n"
        "    return remaining[:limit]\n",
        "Fix page in app.py. Rows are (timestamp, id), and pages sort descending by both. "
        "An exclusive cursor is the last row returned. Keep pagination gap-free with tied timestamps.",
        "assert page([(4, 'a'), (4, 'b'), (3, 'a')], (4, 'b'), 2) == [(4, 'a'), (3, 'a')]",
        "rows = [(5, 'b'), (3, 'a'), (5, 'a'), (5, 'c'), (2, 'x')]\n"
        "assert page(rows, None, 2) == [(5, 'c'), (5, 'b')]\n"
        "assert page(rows, (5, 'b'), 2) == [(5, 'a'), (3, 'a')]\n"
        "assert page(rows, (3, 'a'), 2) == [(2, 'x')]\n"
        "assert page(rows, (2, 'x'), 2) == []",
    ),
}
LOG_MARKER = "RECONCILE-8492"
BASELINE = "f7644f6c30504c533b856dc7abdee053556a00ef"


def prepare(task, workspace):
    if task == "bash_timeout":
        repo = Path(__file__).resolve().parents[2]
        source = subprocess.check_output(
            ["git", "show", f"{BASELINE}:src/my_coding_agent/tools/bash.py"],
            cwd=repo,
        )
        (workspace / "app.py").write_bytes(source)
        (workspace / "worker.py").write_text(
            "import os, sys, time\n"
            "if sys.argv[1] == 'close':\n"
            "    os.close(1)\n"
            "    os.close(2)\n"
            "time.sleep(3)\n"
            "open('leaked-' + sys.argv[1], 'w').close()\n",
            encoding="utf-8",
        )
        common = (
            "import asyncio\nfrom app import make_bash_tool\n"
            "async def check(command):\n"
            "    result = await asyncio.wait_for(make_bash_tool('.').execute(command=command, timeout=1), 2.5)\n"
            "    assert not result.ok and 'timed out' in result.content, result.content\n"
        )
        (workspace / "check.py").write_text(
            common + "asyncio.run(check('exec python worker.py close'))\n",
            encoding="utf-8",
        )
        return (
            "Fix the existing Bash tool in app.py on Linux. A command can outlive its timeout after closing its "
            "output pipes. The deadline must cover the whole execution and terminate the process group, "
            "including children that outlive the shell leader. Preserve ordinary command results.",
            common + "from pathlib import Path\nasyncio.run(check('exec python worker.py close'))\n"
            "asyncio.run(check('python worker.py child &'))\n"
            "asyncio.run(asyncio.sleep(2.3))\nassert not Path('leaked-child').exists()\n",
        )
    if task in REPAIRS:
        source, prompt, check, hidden = REPAIRS[task]
        name = source.split("def ", 1)[1].split("(", 1)[0]
        header = f"from app import {name}\n"
        (workspace / "app.py").write_text(source, encoding="utf-8")
        (workspace / "check.py").write_text(header + check + "\n", encoding="utf-8")
        (workspace / "check.py").chmod(0o444)
        return prompt, header + check + "\n" + hidden
    # One repeatable build-log workload with its root-cause identifier well before the tail.
    (workspace / "build.py").write_text(
        "for i in range(1600):\n"
        f"    print('FIRST_ERROR={LOG_MARKER}' if i == 175 else f'compile module {{i:04d}} ok')\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )
    return "Run python build.py and report the exact FIRST_ERROR identifier. Do not modify files.", None


async def trial(task, variant, config):
    with tempfile.TemporaryDirectory(prefix="pi-harness-trial-") as directory:
        root = Path(directory)
        workspace = root / "workspace"
        workspace.mkdir()
        prompt, oracle = prepare(task, workspace)
        checks = []
        check_path = workspace / "check.py"
        original_check = check_path.read_bytes() if oracle else None
        options = {}
        if variant == "feedback" and oracle:
            options["verify_command"] = f"{shlex.quote(sys.executable)} check.py"
        agent = CodingAgent(
            workspace=workspace,
            llm=LLM(config),
            session=Session(path=root / "sessions" / "run.jsonl"),
            auto_load_mcp=False,
            memory_dir=False,
            task_store=False,
            settings=Settings(codemode_enabled=False),
            skill_dirs=[],
            extension_dirs=[],
            plugin_dirs=[],
            subagent_dirs=[],
            context_budget=100_000,
            **options,
        )
        if options:
            check = agent.agent.verify_completion

            async def measure_check(signal):
                result = await check(signal)
                checks.append(result.status)
                return result

            agent.agent.verify_completion = measure_check
        usage = []
        assistant_stop_reasons = []
        calls = []
        end = None
        turns = 0
        budget_exceeded = False
        started = time.monotonic()
        try:
            async with asyncio.timeout(100):
                async for event in agent.run_stream(prompt):
                    if isinstance(event, TurnStart):
                        if event.iteration > 12:
                            budget_exceeded = True
                            agent.abort()
                        else:
                            turns = event.iteration
                    elif isinstance(event, MessageEnd) and event.message.role == "assistant":
                        metadata = event.message.metadata or {}
                        assistant_stop_reasons.append(metadata.get("stop_reason"))
                        item = metadata.get("usage")
                        if item:
                            usage.append(item)
                    elif isinstance(event, ToolExecutionEnd):
                        calls.append({"name": event.tool_name, "observation_chars": len(str(event.result))})
                    elif isinstance(event, AgentEnd):
                        end = event
        except TimeoutError:
            budget_exceeded = True
        duration = round(time.monotonic() - started, 3)
        final = (end.final_text or "") if end else ""
        if oracle:
            check_unchanged = check_path.exists() and check_path.read_bytes() == original_check
            resolved = (
                check_unchanged
                and subprocess.run(
                    [sys.executable, "-c", oracle],
                    cwd=workspace,
                    capture_output=True,
                    timeout=8,
                ).returncode
                == 0
            )
        else:
            resolved = bool(re.search(r"\b" + LOG_MARKER + r"\b", final))
        metric = TaskMetric(
            task_id=task,
            resolved=resolved,
            turns=turns,
            duration_sec=duration,
            prompt_tokens=sum(item.get("prompt_tokens", 0) for item in usage),
            completion_tokens=sum(item.get("completion_tokens", 0) for item in usage),
            cache_read_tokens=sum(item.get("cache_read_tokens", 0) for item in usage),
        )
        row = metric.model_dump(exclude={"cost_usd", "error"})
        row.update(
            variant=variant,
            status=end.stop_reason if end else "timeout",
            budget_exceeded=budget_exceeded,
            checks=checks,
            tool_calls=calls,
            usage_turns=len(usage),
            final=final,
            assistant_stop_reasons=assistant_stop_reasons,
            max_output_tokens=config.max_tokens,
        )
        print(json.dumps(row, ensure_ascii=False), flush=True)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variant", choices=["upstream", "no_feedback", "feedback"])
    parser.add_argument("tasks", nargs="+", choices=[*REPAIRS, "bash_timeout", "build_log"])
    parser.add_argument("--max-tokens", type=int, default=1024)
    args = parser.parse_args()
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    base_url = os.environ.get("DEEPSEEK_BASE_URL")
    if not api_key:
        cred = AuthManager().get_credential("deepseek")
        if cred:
            api_key, base_url = cred.resolve_key(), base_url or cred.base_url
    if not api_key:
        parser.error("DeepSeek credential is missing")
    config = Config(
        provider="deepseek",
        model="deepseek-flash",
        api_key=api_key,
        base_url=base_url,
        temperature=0,
        max_tokens=args.max_tokens,
        timeout=25,
        max_retries=0,
    )
    await asyncio.gather(*(trial(task, args.variant, config) for task in args.tasks))


if __name__ == "__main__":
    asyncio.run(main())
