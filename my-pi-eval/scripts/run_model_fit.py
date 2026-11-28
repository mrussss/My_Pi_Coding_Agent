"""Isolate tool instructions, schema, evidence and task completion in live DeepSeek trials."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import tempfile
import time

import httpx

from my_agent_core.tools import tool
from my_agent_llm import Config
from my_agent_llm.auth.manager import AuthManager
from my_coding_agent.prompt import build_default_coding_prompt
from run_aci import run_trial
from run_context_economics import AccountedLLM, HOST, balance, policy
from run_public_regressions import isolate_shell

FLASK = "pallets__flask-5063"
ORDINARY = "pallets__flask-4992"
PYTEST = "pytest-dev__pytest-11148"
PYLINT = "pylint-dev__pylint-7080"
UXARRAY = "UXARRAY__uxarray-1117"
LABELS = {
    "find_symbol": "Find an exact Python definition or retrieve its body",
    "find_referencing_symbols": "Find code references to a specific definition",
    "get_symbols_overview": "List the definitions in a Python file",
}
RULE = (
    "For a known Python name, use find_symbol to locate its definition or retrieve its body. "
    "For cross-file uses of a known definition, use find_referencing_symbols with its file. "
    "Use grep for literal text, error messages, comments, and other non-symbol searches."
)
STRATEGY = (
    "\n\nWhen you have a plausible location, name the remaining uncertainty before another search. "
    "Prefer a targeted check that distinguishes candidate behaviors. "
    "Before finishing, compare your patch and checks with the issue's observable behavior "
    "and the existing variants you discovered in the code."
)
APPGROUP_TASK = (
    "Trace the actual references to the class AppGroup defined in src/flask/cli.py in this checkout. "
    "Report the production subclass, the production object that instantiates AppGroup outside cli.py, "
    "and the test that passes it as a Click group class. Give the exact owner and relative file for each "
    "as a JSON object with keys subclass, constructor, and test. Format each value as path:symbol."
)
APPGROUP_TARGETS = {
    "subclass": ("src/flask/cli.py:FlaskGroup",),
    "constructor": ("src/flask/scaffold.py:Scaffold.__init__", "src/flask/scaffold.py:Scaffold.cli"),
    "test": ("tests/test_cli.py:test_appgroup_app_context", "tests/test_cli.py:test_appgroup_app_context.cli"),
}
SUITES = {
    "adoption": (
        ((FLASK, "references"), (UXARRAY, "issue"), (ORDINARY, "issue")),
        ("baseline", "raw", "system", "compact"),
        "localize",
    ),
    "evidence": (((FLASK, "references"),), ("lexical-seed", "semantic-seed"), "localize"),
    "repair": (
        ((FLASK, "issue"), (PYTEST, "issue"), (ORDINARY, "issue")),
        ("baseline", "compact", "strategy"),
        "repair",
    ),
    "thinking": (((FLASK, "references"),), ("thinking-drop", "thinking-replay"), "localize"),
    "grep": (((PYTEST, "issue"), (PYLINT, "issue")), ("baseline", "grep-contract"), "localize"),
}


def compact_tools(tools):
    remotes = {item.name: item for item in tools}

    @tool(name="find_symbol", description=LABELS["find_symbol"])
    async def find_symbol(name_path_pattern: str, relative_path: str = "", include_body: bool = False):
        return await remotes["find_symbol"].execute(
            dict(
                name_path_pattern=name_path_pattern,
                relative_path=relative_path,
                include_body=include_body,
            )
        )

    @tool(name="find_referencing_symbols", description=LABELS["find_referencing_symbols"])
    async def find_referencing_symbols(name_path: str, relative_path: str):
        return await remotes["find_referencing_symbols"].execute(dict(name_path=name_path, relative_path=relative_path))

    @tool(name="get_symbols_overview", description=LABELS["get_symbols_overview"])
    async def get_symbols_overview(relative_path: str):
        return await remotes["get_symbols_overview"].execute(dict(relative_path=relative_path))

    return [find_symbol, find_referencing_symbols, get_symbols_overview]


class Study:
    def __init__(self, arm, scenario):
        self.arm = arm
        self.scenario = scenario
        self.uses_serena = arm in {"raw", "system", "compact", "semantic-seed"}
        self.http = []
        self.seed = None

    def llm(self, config):
        llm = AccountedLLM(config)
        if self.arm.startswith("thinking-"):
            llm.thinking = True
            completion = llm.create_completion

            async def enable_thinking(**kwargs):
                kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
                kwargs["reasoning_effort"] = "high"
                return await completion(**kwargs)

            llm.create_completion = enable_thinking
            if self.arm == "thinking-drop":
                # Reproduce the previous provider wire behavior in this diagnostic only.
                provider = llm._provider
                provider._tool_messages = lambda messages, _tools, _options: provider._convert_messages(messages)
        llm.client._client.event_hooks["request"].append(self.audit_request)
        return llm

    async def audit_request(self, request):
        # Capture the provider's HTTP JSON after SDK serialization. Persist no headers or raw messages.
        data = json.loads(request.content)
        system = next((message["content"] for message in data["messages"] if message["role"] == "system"), "")
        tools = data.get("tools") or []
        entry = dict(
            model=data["model"],
            thinking=data.get("thinking"),
            temperature=data.get("temperature"),
            max_tokens=data.get("max_tokens"),
            tool_choice=data.get("tool_choice"),
            names=[item["function"]["name"] for item in tools],
            tool_list=re.findall(r"^- ([a-z_]+):", system.partition("<tools>")[2].partition("</tools>")[0], re.M),
            system_bytes=len(system.encode()),
            project_context=[Path(p).name for p in re.findall(r'<project_instructions path="([^"]+)"', system)],
            sdk_schema_bytes=len(json.dumps(tools, ensure_ascii=False, separators=(",", ":")).encode()),
        )
        if not self.http:
            entry["external_schemas"] = [item for item in tools if item["function"]["name"] in LABELS]
        if self.arm.startswith("thinking-"):
            entry["reasoning_effort"] = data.get("reasoning_effort")
            entry["replayed_reasoning_messages"] = sum(
                bool(message.get("reasoning_content")) for message in data["messages"] if message["role"] == "assistant"
            )
        self.http.append(entry)

    async def configure(self, agent, tools, prompt):
        if self.scenario == "references":
            prompt = APPGROUP_TASK
        if self.arm.endswith("-seed"):
            started = time.monotonic()
            if self.arm == "semantic-seed":
                query = next(item for item in tools if item.name == "find_referencing_symbols")
                args = {"name_path": "AppGroup", "relative_path": "src/flask/cli.py"}
            else:
                query = agent.agent.registry.get("grep")
                args = {"pattern": r"\bAppGroup\b", "glob": "*.py", "regex": True, "case_sensitive": True, "context": 1}
            result = await query.execute(args)
            if not result.ok:
                raise RuntimeError(f"Evidence query failed: {result.error}")
            observation = result.serialize()
            self.seed = dict(
                tool=query.name, args=args, seconds=round(time.monotonic() - started, 3), result=observation
            )
            prompt += (
                "\n\nA source query for AppGroup returned this evidence. Check the checkout as needed.\n" + observation
            )
            tools = []
        rules = ""
        visible = self.arm in {"system", "compact"}
        if self.arm == "compact":
            tools = compact_tools(tools)
        if visible:
            for item in tools:
                item.prompt_snippet = LABELS[item.name]
            rules = "\n\n" + RULE
        if self.arm == "strategy":
            rules = STRATEGY
        if self.arm == "grep-contract":
            grep = agent.agent.registry.get("grep")
            grep.description += " The pattern is literal by default. For alternation (a|b), set regex=true."
        native = agent.agent.registry.list()
        # Preserve the common experiment prefix and checkout README. Exclude host-level instructions for all arms.
        system_message = agent.agent.messages[0]
        system_message.content = (
            system_message.text_content.split("\n", 1)[0]
            + "\n"
            + build_default_coding_prompt(agent.workspace, tools=native + (tools if visible else []))
            + rules
        )
        return tools, prompt

    def measurements(self, answer):
        row = dict(scenario=self.scenario, http=self.http, seed=self.seed)
        if self.scenario == "references":
            row["reference_role_score"] = reference_score(answer)
            row["reference_roles"] = APPGROUP_TARGETS
            row.update(
                predictions=None, reference_files=None, reference_symbols=None, file_scores=None, symbol_scores=None
            )
        return row


def reference_score(answer):
    try:
        found = json.loads(re.search(r"\{[^{}]+\}", answer)[0])
    except (TypeError, ValueError):
        return 0
    return sum(found.get(key) in values for key, values in APPGROUP_TARGETS.items())


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("serena", type=Path)
    parser.add_argument("suite", choices=SUITES)
    args = parser.parse_args()
    corpus, server = args.corpus.resolve(), args.serena.absolute()
    cases = json.loads((corpus / "cases.json").read_text())
    selected, arms, phase = SUITES[args.suite]
    credential = AuthManager().get_credential("deepseek")
    key = os.environ.pop("DEEPSEEK_API_KEY", None) or (credential.resolve_key() if credential else None)
    if not key:
        parser.error("DeepSeek API key is required.")
    config = Config(
        provider="deepseek",
        model="deepseek-flash",
        api_key=key,
        base_url=HOST,
        temperature=0,
        max_tokens=6144,
        timeout=90,
        max_retries=0,
    )
    os.environ.pop("PYTHONPATH", None)
    async with httpx.AsyncClient(base_url=HOST, headers={"Authorization": f"Bearer {key}"}, timeout=20) as billing:
        start = await balance(billing)
        try:
            with tempfile.TemporaryDirectory(prefix="pi-fit-bin-") as directory, policy("upstream"):
                isolate_shell(Path(directory), corpus / "task-env", read_only=phase == "localize")
                run_id = str(time.time_ns())
                for i, (task, scenario) in enumerate(selected):
                    for arm in arms[i:] + arms[:i]:
                        await run_trial(
                            corpus, cases[task], config, arm, phase, server, run_id, experiment=Study(arm, scenario)
                        )
        finally:
            end = await balance(billing, require_funds=False)
            print(
                json.dumps(
                    {
                        "suite": args.suite,
                        "account_delta": {k: str(start[k] - end[k]) for k in start.keys() & end.keys()},
                    }
                )
            )


if __name__ == "__main__":
    asyncio.run(main())
