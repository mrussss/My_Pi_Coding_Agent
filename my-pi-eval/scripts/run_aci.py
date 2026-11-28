"""Paired SWE-bench Lite localization and repair using native Pi tools and optional Serena MCP."""

import argparse
import ast
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time

import httpx

from my_agent_core.events import AgentEnd, ToolExecutionEnd, ToolExecutionStart, TurnStart
from my_agent_core.hooks import HookResult
from my_agent_core.session import Session
from my_agent_llm import Config
from my_agent_llm.auth.manager import AuthManager
from my_coding_agent.agent import CodingAgent
from my_coding_agent.mcp import MCPClientManager, MCPServerConfig
from my_coding_agent.settings import Settings
from run_context_economics import AccountedLLM, HOST, balance, policy
from run_public_regressions import (
    CASES,
    TURN_LIMIT,
    WALL_LIMIT,
    capture_source,
    git,
    isolate_shell,
    judge,
    public_command,
    restrict_file_tools,
    setup,
)

SYMBOL_TOOLS = ("find_symbol", "find_referencing_symbols", "get_symbols_overview")
LOCAL_TASKS = (*CASES, "psf__requests-1963", "pydata__xarray-3364", "pylint-dev__pylint-7080")
MULTI_FILE_TASKS = ("UXARRAY__uxarray-1117", "huggingface__transformers-22496")
GUIDANCE = (
    "\nFor a named function or class, try find_symbol with include_body=true and a narrow relative_path when known. "
    "Use find_referencing_symbols when the definition is known and callers matter. "
    "Use text search when you only have error text or a keyword."
)
PROMPT = (
    "\n\nLocate the existing code you would edit. Explore the local checkout offline without changing it. "
    "Return only a JSON array of up to five ranked objects with keys path and symbol. "
    "Use repo-relative file paths and dot-qualified Python class/method names. "
    "Use an empty symbol for a module-level edit. Include one entry per distinct edit location."
)


def reference_targets(workspace, patch):
    """Map changed old lines to the innermost existing Python class or function."""
    files = set()
    symbols = set()
    path, line, spans = None, 0, []

    def collect(nodes, prefix=""):
        for node in nodes:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = prefix + node.name
                yield (min([node.lineno, *(d.lineno for d in node.decorator_list)]), node.end_lineno, name)
                yield from collect(ast.iter_child_nodes(node), name + ".")
            else:
                yield from collect(ast.iter_child_nodes(node), prefix)

    for text in patch.splitlines():
        if text.startswith("diff --git "):
            path = None
        elif text.startswith("--- "):
            path = text[6:] if text.startswith("--- a/") else None
            spans = []
            if path is not None:
                files.add(path)
                if path.endswith(".py"):
                    spans = list(collect(ast.iter_child_nodes(ast.parse((workspace / path).read_text()))))
        elif match := re.match(r"^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@", text):
            line = int(match[1])
        elif path and text.startswith(("-", "+", " ")):
            if text[0] in "-+" and not text.startswith("+++ "):
                containing = [
                    (end - start, name)
                    for start, end, name in spans
                    if start <= line <= end and (text[0] == "-" or start < line)
                ]
                if containing:
                    symbols.add((path, min(containing)[1]))
            if text[0] != "+":
                line += 1
    return files, symbols


def rank_scores(ranked, targets):
    positions = [i for i, item in enumerate(ranked, 1) if item in targets]
    return (
        {
            "recall_at_1": sum(i <= 1 for i in positions) / len(targets),
            "recall_at_5": len(positions) / len(targets),
            "precision_at_5": len(positions) / 5,
            "mrr_at_5": 1 / min(positions) if positions else 0.0,
        }
        if targets
        else None
    )


def score(text, files, symbols):
    try:
        fenced = re.search(r"```(?:json)?\s*(\[.*?\])\s*```", text, re.DOTALL)
        entries = json.loads(fenced[1] if fenced else text)
        if not isinstance(entries, list):
            raise ValueError("Expected an array")
        predictions = []
        for item in entries[:5]:
            path = str(item["path"]).removeprefix("./")
            symbol = str(item["symbol"]).replace("/", ".")
            # Accept module-qualified and public package-qualified names tied to this file.
            module = path.removeprefix("src/").removesuffix(".py").replace("/", ".")
            for prefix in (module, module.split(".")[0]):
                shortened = symbol.removeprefix(prefix + ".")
                if (path, shortened) in symbols:
                    symbol = shortened
                    break
            predictions.append((path, symbol))
        predictions = list(dict.fromkeys(predictions))
    except (ValueError, TypeError, KeyError):
        predictions = []
    paths = list(dict.fromkeys(path for path, _ in predictions))
    return dict(
        predictions=predictions,
        reference_files=sorted(files),
        reference_symbols=sorted(symbols),
        file_scores=rank_scores(paths, files),
        symbol_scores=rank_scores(predictions, symbols),
    )


@asynccontextmanager
async def serena_tools(server, workspace, scratch):
    """Keep the MCP server and Pyright inside a separate offline workspace mount."""
    scratch.mkdir()
    config = scratch / "serena_config.yml"
    node = Path(shutil.which("node")).resolve()
    interpreter = server.parent / "python"
    python = interpreter.resolve().parent.parent
    alias = interpreter.readlink().parent.parent if interpreter.is_symlink() else python
    # Paths are mounted at their original locations for venv shebangs and editable installs.
    config.write_text(
        json.dumps(
            {
                "projects": [],
                "ls_specific_settings": {"python": {"ls_path": str(server.parent / "pyright-langserver")}},
                "fixed_tools": list(SYMBOL_TOOLS),
                "enable_web_dashboard": False,
            }
        )
    )
    declared = workspace / ".serena"
    declared.mkdir()
    (declared / "project.yml").write_text("languages: [python]\nread_only: true\n")
    arguments = [
        "--unshare-all",
        "--die-with-parent",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/bin",
        "/bin",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(scratch),
        str(scratch),
        "--ro-bind",
        str(workspace),
        str(workspace),
        "--bind",
        str(declared),
        str(declared),
    ]
    for path in (server.parents[2], python, node.parent):
        arguments += ["--ro-bind", str(path), str(path)]
    if alias.is_absolute() and alias != python:
        arguments += ["--ro-bind", str(python), str(alias)]
    arguments += [
        "--setenv",
        "HOME",
        str(scratch),
        "--setenv",
        "SERENA_HOME",
        str(scratch),
        "--setenv",
        "PATH",
        f"{server.parent}:{node.parent}:/usr/bin:/bin",
        "--setenv",
        "PYRIGHT_PYTHON_IGNORE_WARNINGS",
        "1",
        "--chdir",
        str(workspace),
        "--",
        str(server),
        "start-mcp-server",
        "--project",
        str(workspace),
        "--context",
        "agent",
        "--mode",
        "benchmark",
        "--agent-interface",
        "tools",
        "--enable-web-dashboard",
        "false",
        "--log-level",
        "ERROR",
    ]
    manager = MCPClientManager()
    try:
        start = time.monotonic()
        async with asyncio.timeout(45):
            tools = await manager.connect_server(MCPServerConfig("serena", "/usr/bin/bwrap", arguments))
        lookup = {tool.name: tool for tool in tools}
        if not set(SYMBOL_TOOLS) <= lookup.keys():
            raise RuntimeError(f"Serena tool discovery returned {sorted(lookup)}")
        yield [lookup[name] for name in SYMBOL_TOOLS], round(time.monotonic() - start, 3)
    finally:
        await manager.close_all()


@asynccontextmanager
async def baseline_tools():
    yield [], 0.0


async def run_trial(corpus, row, config, arm, phase, server, run_id, *, experiment=None):
    task = row["instance_id"]
    with tempfile.TemporaryDirectory(prefix="pi-aci-case-") as directory:
        root = Path(directory)
        workspace = root / "work"
        repair = phase == "repair"
        if repair:
            setup(corpus, task, workspace)
        else:
            (archive,) = (corpus / task).iterdir()
            shutil.copytree(archive, workspace)
        git(workspace, "init", "-q")
        if repair:
            git(workspace, "add", "-f", "--", ".")
            git(
                workspace,
                "-c",
                "user.name=Evaluation",
                "-c",
                "user.email=eval@example.invalid",
                "commit",
                "-qm",
                "Seed",
            )
        session_dir = root / "session"
        restrict = restrict_file_tools(workspace, session_dir)

        def permission(call):
            if not repair and call.tool_name in ("edit", "write"):
                return HookResult(block=True, reason="Localization uses a read-only checkout.")
            if call.tool_name in SYMBOL_TOOLS:
                path = workspace / str(call.args.get("relative_path") or ".")
                if not path.resolve().is_relative_to(workspace):
                    return HookResult(block=True, reason="Use a project-relative path.")
            return restrict(call)

        llm = experiment.llm(config) if experiment else AccountedLLM(config)
        agent = CodingAgent(
            workspace=workspace,
            llm=llm,
            session=Session(path=session_dir / "run.jsonl"),
            auto_load_mcp=False,
            permission_gate=permission,
            memory_dir=False,
            task_store=False,
            settings=Settings(codemode_enabled=False),
            context_budget=1_000_000,
            skill_dirs=[],
            extension_dirs=[],
            plugin_dirs=[],
            subagent_dirs=[],
        )
        if not repair:
            # The baseline shell stays available inside the existing offline sandbox.
            for name in ("edit", "write"):
                agent.agent.registry.unregister(name)
        agent.agent.messages[0].content = (
            f"Evaluation {run_id} {phase} {task}.\n" + agent.agent.messages[0].text_content
        )
        prompt = row["problem_statement"] + (
            "\n\nFix the issue in this offline checkout. First run the public check, then make a focused fix. "
            "Run it again before finishing. Preserve behavior outside the requested change.\n" + public_command(task)
            if repair
            else PROMPT
        )
        calls = {}
        status, answer = "timeout", ""
        provider_requests_before_edit = None
        uses_serena = experiment.uses_serena if experiment else arm != "baseline"
        tools_context = serena_tools(server, workspace, root / "serena-state") if uses_serena else baseline_tools()
        if arm == "serena-guided":
            prompt += GUIDANCE
        try:
            async with tools_context as (tools, startup):
                if experiment:
                    tools, prompt = await experiment.configure(agent, tools, prompt)
                for tool in tools:
                    agent.agent.registry.register(tool)
                schemas = agent.agent.registry.get_schemas()
                schema_bytes = len(json.dumps(schemas, ensure_ascii=False, separators=(",", ":")).encode())
                started = time.monotonic()
                try:
                    async with asyncio.timeout(WALL_LIMIT if repair else 105):
                        async for event in agent.run_stream(prompt):
                            elapsed = round(time.monotonic() - started, 3)
                            if isinstance(event, TurnStart) and event.iteration > (TURN_LIMIT if repair else 10):
                                agent.abort()
                            elif isinstance(event, ToolExecutionStart):
                                calls[event.tool_call_id] = dict(
                                    tool=event.tool_name,
                                    args=event.args,
                                    started=elapsed,
                                    request=len(llm.requests),
                                )
                                if provider_requests_before_edit is None and event.tool_name in ("edit", "write"):
                                    provider_requests_before_edit = len(llm.requests)
                            elif isinstance(event, ToolExecutionEnd):
                                calls[event.tool_call_id].update(
                                    finished=elapsed,
                                    error=event.is_error,
                                    bytes=len(event.result.encode()),
                                    result=event.result[:24000],
                                )
                            elif isinstance(event, AgentEnd):
                                status, answer = event.stop_reason, event.final_text or ""
                except TimeoutError:
                    pass
                elapsed = round(time.monotonic() - started, 3)
        finally:
            await llm.client.close()
        if repair:
            metrics = dict(oracle=judge(corpus, row, root / "judge", capture_source(workspace)))
        else:
            # Gold and the pristine source used for scoring stay outside the agent workspace.
            files, symbols = reference_targets(archive, row["patch"])
            if "edit_functions" in row:
                symbols = {tuple(location.split(":", 1)) for location in row["edit_functions"]}
            metrics = score(answer, files, symbols)
        result = dict(
            task=task,
            arm=arm,
            phase=phase,
            status=status,
            answer=answer,
            requests=llm.requests,
            calls=list(calls.values()),
            startup_sec=startup,
            session_sec=elapsed,
            schema_bytes=schema_bytes,
            first_edit_request=provider_requests_before_edit,
            **metrics,
        )
        if experiment:
            result.update(experiment.measurements(answer))
        print(
            json.dumps(result, ensure_ascii=False).replace(str(root), "<trial>").replace(str(Path.home()), "<home>"),
            flush=True,
        )
        if any(request.get("http_status") == 402 for request in llm.requests):
            raise SystemExit("DeepSeek reported insufficient balance.")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("serena", type=Path, help="Serena checkout's .venv/bin/serena executable")
    parser.add_argument("--phase", choices=("localize", "repair"), default="localize")
    parser.add_argument("--task", action="append", choices=LOCAL_TASKS + MULTI_FILE_TASKS)
    parser.add_argument(
        "--guided", action="store_true", help="compare baseline with Serena and one tool-selection prompt"
    )
    args = parser.parse_args()
    corpus = args.corpus.resolve()
    server = args.serena.absolute()
    if not shutil.which("node"):
        parser.error("Node.js is required on PATH for Pyright.")
    if not server.is_file() or not server.with_name("pyright-langserver").is_file():
        parser.error("Install Serena and Pyright in the same virtual environment.")
    rows = json.loads((corpus / "cases.json").read_text())
    tasks = args.task or (list(CASES) if args.phase == "repair" else LOCAL_TASKS)
    if args.phase == "repair" and set(tasks) - CASES.keys():
        parser.error("Repair requires one of the three existing regression oracles.")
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
    run_id = str(time.time_ns())
    async with httpx.AsyncClient(base_url=HOST, headers={"Authorization": f"Bearer {key}"}, timeout=20) as billing:
        start = await balance(billing)
        try:
            serena_arm = "serena-guided" if args.guided else "serena"
            with tempfile.TemporaryDirectory(prefix="pi-aci-bin-") as directory, policy("upstream"):
                isolate_shell(Path(directory), corpus / "task-env", read_only=args.phase == "localize")
                for index, task in enumerate(tasks):
                    arms = ("baseline", serena_arm) if not index % 2 else (serena_arm, "baseline")
                    for arm in arms:
                        await run_trial(corpus, rows[task], config, arm, args.phase, server, run_id)
        finally:
            end = await balance(billing, require_funds=False)
            print(
                json.dumps(
                    {
                        "phase": args.phase,
                        "account_delta": {k: str(start[k] - end[k]) for k in start.keys() & end.keys()},
                    }
                )
            )


if __name__ == "__main__":
    asyncio.run(main())
