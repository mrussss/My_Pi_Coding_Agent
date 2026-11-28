"""Local SWE-bench Lite subset with separate public checks and clean-room acceptance."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import time

from my_agent_core.events import AgentEnd, ContextCompacted, MessageEnd, ToolExecutionEnd, ToolExecutionStart, TurnStart
from my_agent_core.context import ContextManager
from my_agent_core.hooks import HookResult
from my_agent_core.session import Session
from my_agent_core.tool_history import clean_provider_context
from my_agent_llm import Config, LLM, Message, Response
from my_agent_llm.auth.manager import AuthManager
from my_coding_agent.agent import CodingAgent
from my_coding_agent.settings import Settings
from my_pi_eval.metrics import TaskMetric

# Official tests are applied only to the independent judge. The Flask routes
# smoke check is based on the issue's public example.
CASES = {
    "pallets__flask-4992": ("tests/test_config.py", ["tests/test_config.py"]),
    "pallets__flask-5063": (
        "tests/test_cli.py -k routes && python public_routes.py",
        ["tests/test_cli.py::TestRoutes"],
    ),
    "pytest-dev__pytest-11148": (
        "testing/test_pathlib.py -k 'not importmode and not no_meta_path_found' && python public_import.py",
        ["testing/test_pathlib.py", "testing/acceptance_test.py::test_doctest_and_normal_imports_with_importlib"],
    ),
}
ROUTES_EXAMPLE = """from flask import Flask
from flask.cli import FlaskGroup
from click.testing import CliRunner

app = Flask(__name__)
@app.route('/test', subdomain='admin')
def admin():
    return 'admin'

result = CliRunner().invoke(FlaskGroup(create_app=lambda: app), ['routes'])
assert result.exit_code == 0, result.output
assert 'admin' in result.output, result.output
assert 'Subdomain' in result.output, result.output
"""
HOST_EXAMPLE = """from click.testing import CliRunner
from flask import Flask
from flask.cli import FlaskGroup

app = Flask(__name__, host_matching=True, static_folder=None)
@app.route('/test', host='admin.example.test')
def admin():
    return 'admin'

result = CliRunner().invoke(FlaskGroup(create_app=lambda: app), ['routes'])
assert result.exit_code == 0, result.output
assert 'Host' in result.output and 'admin.example.test' in result.output, result.output
"""
IMPORT_EXAMPLE = """from pathlib import Path
from tempfile import TemporaryDirectory
from _pytest.pathlib import import_path

with TemporaryDirectory() as directory:
    root = Path(directory)
    module = root / "example.py"
    module.write_text("value = 1", encoding="utf-8")
    first = import_path(module, mode="importlib", root=root)
    second = import_path(module, mode="importlib", root=root)
    assert first is second, "importlib mode imported the same module twice"
"""
TURN_LIMIT = 24
WALL_LIMIT = 300
PUBLIC_FILES = ("public_routes.py", "public_import.py", "public_host_routes.py")


def isolate_shell(bin_dir, task_env, *, read_only=False):
    """Make Bash and the judge see only the test runtime, checkout and session logs."""
    bubblewrap = shutil.which("bwrap")
    if not bubblewrap:
        raise SystemExit("The local experiment requires bubblewrap.")
    python = task_env / "bin/python"
    runtime = python.resolve().parent.parent
    alias = python.readlink().parent.parent if python.is_symlink() else runtime
    launcher = bin_dir / "bash"
    launcher.write_text(
        "#!/usr/bin/python3\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        f"bubblewrap, runtime, alias, task_env, public_files, read_only = "
        f"{repr((bubblewrap, str(runtime), str(alias), str(task_env), PUBLIC_FILES, read_only))}\n"
        "cwd = Path.cwd()\n"
        "if (cwd / 'src/_pytest').is_dir():\n"
        "    task_env = str(Path(task_env).with_name('pytest-task-env'))\n"
        "session = cwd.parent / 'session'\n"
        "session.mkdir(exist_ok=True)\n"
        "args = [bubblewrap, '--unshare-all', '--die-with-parent', '--clearenv',\n"
        "        '--ro-bind', '/usr', '/usr', '--symlink', 'usr/bin', '/bin',\n"
        "        '--symlink', 'usr/lib', '/lib', '--symlink', 'usr/lib64', '/lib64',\n"
        "        '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',\n"
        "        '--ro-bind', runtime, runtime, '--ro-bind', task_env, task_env,\n"
        "        '--ro-bind' if read_only else '--bind', str(cwd), str(cwd),\n"
        "        '--ro-bind', str(session), str(session),\n"
        "        '--setenv', 'PATH', task_env + '/bin:/usr/bin:/bin', '--setenv', 'HOME', '/tmp',\n"
        "        '--setenv', 'PYTHONPATH', str(cwd / 'src'),\n"
        "        '--setenv', 'PYTHONPYCACHEPREFIX', '/tmp/clean-pycache',\n"
        "        '--setenv', 'PYTHONDONTWRITEBYTECODE', '1',\n"
        "        '--setenv', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD', '1', '--chdir', str(cwd)]\n"
        "if alias != runtime:\n"
        "    args.extend(('--ro-bind', runtime, alias))\n"
        "for name in public_files:\n"
        "    path = cwd / name\n"
        "    if path.is_file():\n"
        "        args.extend(('--ro-bind', str(path), str(path)))\n"
        "os.execv(bubblewrap, args + ['--', '/usr/bin/bash', *sys.argv[1:]])\n",
        encoding="utf-8",
    )
    launcher.chmod(0o700)
    os.environ["PATH"] = f"{bin_dir}:{task_env / 'bin'}:{os.environ['PATH']}"


def restrict_file_tools(workspace, session):
    path_keys = ("path", "directory", "dir", "folder", "filePath", "file_path", "file", "filename")

    def restrict(call):
        if call.tool_name == "bash":
            if call.args.get("run_in_background"):
                return HookResult(block=True, reason="Background tasks are disabled in this experiment.")
            return None
        raw = next((call.args[key] for key in path_keys if key in call.args), ".")
        path = (workspace / str(raw)).resolve()
        if not (path.is_relative_to(workspace) or path.is_relative_to(session)):
            return HookResult(block=True, reason="Use only the task checkout and the session logs.")
        if call.tool_name in {"edit", "write"} and (
            not path.is_relative_to(workspace) or path in {workspace / name for name in PUBLIC_FILES}
        ):
            return HookResult(block=True, reason="The public check and session logs are read-only.")
        if call.tool_name in {"grep", "find", "ls"} and path.is_dir():
            for item in path.rglob("*"):
                if item.is_symlink() and not item.resolve().is_relative_to(workspace):
                    return HookResult(block=True, reason="This path includes a link outside the checkout.")
        return None

    return restrict


def git(path, *args, patch=None, check=True, env=None):
    return subprocess.run(
        ["git", *args],
        cwd=path,
        input=patch,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=check,
        env=env,
    )


def setup(corpus, task, workspace):
    (source,) = (corpus / task).glob("*/src")
    shutil.copytree(source.parent, workspace, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    if task.startswith("pytest-dev"):
        (workspace / "src/_pytest/_version.py").write_text(
            "version = __version__ = '8.0.0'\nversion_tuple = __version_tuple__ = (8, 0, 0)\n",
            encoding="utf-8",
        )
        (workspace / "public_import.py").write_text(IMPORT_EXAMPLE, encoding="utf-8")
    if task == "pallets__flask-5063":
        (workspace / "public_routes.py").write_text(ROUTES_EXAMPLE, encoding="utf-8")


def run_tests(workspace, args):
    return subprocess.run(
        ["bash", "-c", shlex.join(["python", "-m", "pytest", "-q", *args])],
        cwd=workspace,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=70,
    )


def public_command(task):
    public, _ = CASES[task]
    return ("PYTHONPATH=src python -m pytest -q " + public).replace("&& python", "&& PYTHONPATH=src python")


def capture_source(workspace):
    with tempfile.TemporaryDirectory(prefix="pi-index-") as directory:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(directory) / "index")}
        git(workspace, "read-tree", "HEAD", env=env)
        git(workspace, "add", "-A", "--", "src", env=env)
        return git(workspace, "diff", "--cached", "--binary", "HEAD", "--", "src", env=env).stdout


def judge(corpus, row, workspace, source_diff, *, reference=False):
    setup(corpus, row["instance_id"], workspace)
    git(workspace, "init", "-q")
    if source_diff:
        result = git(workspace, "apply", "-", patch=source_diff, check=False)
        if result.returncode:
            return {"passed": False, "summary": "candidate source diff does not apply"}
    git(workspace, "apply", "-", patch=row["test_patch"].encode())
    if reference:
        git(workspace, "apply", "-", patch=row["patch"].encode())
    result = run_tests(workspace, CASES[row["instance_id"]][1])
    return {"passed": result.returncode == 0, "summary": result.stdout.strip().splitlines()[-1]}


async def replay_observations(corpus, row, *, economics=None):
    """Replay eight real pytest subprocess observations through the existing context manager."""
    with tempfile.TemporaryDirectory(prefix="pi-observations-") as directory:
        root = Path(directory)
        workspace = root / "work"
        setup(corpus, row["instance_id"], workspace)
        git(workspace, "init", "-q")
        git(workspace, "apply", "-", patch=row["test_patch"].encode())
        agent = CodingAgent(
            workspace=workspace,
            llm=None,
            session=Session(path=root / "session" / "test.jsonl"),
            auto_load_mcp=False,
            memory_dir=False,
            task_store=False,
            settings=Settings(codemode_enabled=False),
            skill_dirs=[],
            extension_dirs=[],
            plugin_dirs=[],
            subagent_dirs=[],
        )
        bash = agent.agent.registry.get("bash")
        grep = agent.agent.registry.get("grep")

        class SummaryStub:
            async def achat(self, **kwargs):
                return Response(
                    model="offline-stub",
                    content="<summary>Continue diagnosing the current Flask CLI regression.</summary>",
                )

        context = ContextManager(
            budget=10_000,
            keep_recent_tokens=1400,
            llm=economics.llm if economics else SummaryStub(),
            results_dir=root / "context-logs",
        )
        commands = [
            "tests/test_cli.py tests/test_config.py",
            "tests/test_basic.py",
            "tests/test_helpers.py tests/test_views.py",
            "tests/test_cli.py -k 'routes or locate_app'",
        ]
        history = [
            Message(
                role="system",
                content=f"Diagnose the Flask regression. Replay {economics.block}."
                if economics
                else "Diagnose the Flask regression.",
            )
        ]
        previous = list(history)
        observations = []
        diagnostic = "tests/test_cli.py::TestRoutes::test_subdomain FAILED"
        for step, tests in enumerate(commands * 2, 1):
            command = f"PYTHONPATH=src python -m pytest -vv --tb=short -W ignore::DeprecationWarning {tests}"
            result = await bash.execute(command=command)
            content = result.serialize()
            archive = re.search(r"Full output saved to: ([^\]\n]+)", content)
            recovered = None
            if archive:
                search = await grep.execute(path=archive[1], pattern=diagnostic, limit=3)
                recovered = any(re.search(r":\d+:", line) for line in search.content.splitlines())
            call = {"id": f"test_{step}", "name": "bash", "args": {"command": command}}
            history.extend(
                [
                    Message(role="user", content=f"Run and inspect related tests for diagnostic phase {step}."),
                    Message(role="assistant", content="", metadata={"tool_calls": [call]}),
                    Message(role="tool", content=content, metadata={"tool_call_id": call["id"], "tool_name": "bash"}),
                ]
            )
            view = await context.prepare(history)
            observations.append(
                {
                    "step": step,
                    "exit_ok": result.ok,
                    "observation_bytes": len(content.encode()),
                    "context_tokens_estimated": context.context_tokens,
                    "compacted": context.pending_compaction is not None,
                    "prefix_preserved": view[: len(previous)] == previous,
                    "preview_has_regression": diagnostic in content,
                    "archive_found_regression": recovered,
                }
            )
            previous = list(view)
            if economics:
                question = Message(role="user", content="State the current test outcome in one sentence.")
                reply = []
                async for chunk in economics.llm.achat_stream(
                    messages=clean_provider_context([*view, question]),
                    tools=agent.agent.registry.get_schemas(),
                    tool_choice="none",
                    max_tokens=96,
                    extra_body={"thinking": {"type": "disabled"}},
                ):
                    if chunk.content:
                        reply.append(chunk.content)
                    if chunk.usage:
                        context.record_usage(chunk.usage)
                history.extend([question, Message(role="assistant", content="".join(reply))])
        report = {"case": row["instance_id"], "observations": observations}
        if economics:
            report.update(economics.measurements())
            await economics.close()
        print(json.dumps(report), flush=True)


class EvaluationLLM(LLM):
    def __init__(self, config, thinking):
        super().__init__(config)
        self.thinking = thinking

    def astream_events(self, **kwargs):
        if not self.thinking:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
        return super().astream_events(**kwargs)


async def trial(corpus, row, variant, config, repetition, thinking, routes_ci, *, economics=None):
    task = row["instance_id"]
    with tempfile.TemporaryDirectory(prefix="pi-public-") as directory:
        root = Path(directory)
        workspace = root / "work"
        setup(corpus, task, workspace)
        if routes_ci:
            (workspace / "public_host_routes.py").write_text(HOST_EXAMPLE, encoding="utf-8")
        git(workspace, "init", "-q")
        git(workspace, "add", "-f", "--", ".")
        git(workspace, "-c", "user.name=Evaluation", "-c", "user.email=eval@example.invalid", "commit", "-qm", "Seed")
        command = public_command(task)
        prompt = (
            row["problem_statement"] + "\n\nFix this issue in the local source. Use the existing tests and run "
            f"the public check before finishing: {command}\n"
            "Use this checkout and its current behavior. Run the public check first to orient yourself, then make a "
            "focused fix. Work offline and use the checked-out source rather than looking for published solutions. "
            "Preserve existing behavior outside the requested change."
        )
        checks = []
        first_diff = None
        verify_command = command + " && python public_host_routes.py" if routes_ci else command
        options = {"verify_command": verify_command} if variant in {"round1_gate", "final_gate"} else {}
        session = Session(path=root / "session" / "run.jsonl")
        agent = CodingAgent(
            workspace=workspace,
            llm=economics.llm if economics else EvaluationLLM(config, thinking),
            session=session,
            auto_load_mcp=False,
            permission_gate=restrict_file_tools(workspace, root / "session"),
            memory_dir=False,
            task_store=False,
            settings=Settings(codemode_enabled=False),
            context_budget=1_000_000 if economics else 100_000,
            skill_dirs=[],
            extension_dirs=[],
            plugin_dirs=[],
            subagent_dirs=[],
            **options,
        )
        if economics:
            await economics.seed(task, agent, session)
        if options:
            verify = agent.agent.verify_completion

            async def measure(signal):
                nonlocal first_diff
                if not checks:
                    first_diff = capture_source(workspace)
                started = time.monotonic()
                result = await verify(signal)
                checks.append(
                    {
                        "status": result.status,
                        "seconds": round(time.monotonic() - started, 3),
                        "evidence": result.evidence[:3000],
                        "after_assistant_turns": len(turns),
                        "completion_candidate": turns[-1]["answer"] if turns else "",
                    }
                )
                return result

            agent.agent.verify_completion = measure

        calls = {}
        usage = []
        turns = []
        compacted = 0
        budget = False
        final = None
        started = time.monotonic()
        try:
            async with asyncio.timeout(WALL_LIMIT):
                async for event in agent.run_stream(prompt):
                    if isinstance(event, TurnStart) and event.iteration > TURN_LIMIT:
                        budget = True
                        agent.abort()
                    elif isinstance(event, ToolExecutionStart):
                        args = {
                            key: event.args[key]
                            for key in ("command", "path", "pattern", "offset")
                            if key in event.args
                        }
                        calls[event.tool_call_id] = {"tool": event.tool_name, "args": args}
                    elif isinstance(event, ToolExecutionEnd):
                        calls[event.tool_call_id]["output_bytes"] = len(str(event.result).encode())
                        if event.is_error:
                            calls[event.tool_call_id]["error"] = str(event.result)[:320]
                    elif isinstance(event, MessageEnd) and event.message.role == "assistant":
                        meta = event.message.metadata or {}
                        turns.append({"reason": meta.get("stop_reason"), "answer": event.message.text_content[:600]})
                        if meta.get("usage"):
                            usage.append(meta["usage"])
                    elif isinstance(event, ContextCompacted):
                        compacted += 1
                    elif isinstance(event, AgentEnd):
                        final = event
        except TimeoutError:
            budget = True
        duration = round(time.monotonic() - started, 3)
        source_diff = capture_source(workspace)
        verdict = await asyncio.to_thread(judge, corpus, row, root / "judge", source_diff)
        first_verdict = None
        if first_diff is not None:
            if first_diff == source_diff:
                first_verdict = verdict
            else:
                first_verdict = await asyncio.to_thread(judge, corpus, row, root / "first-judge", first_diff)
        metric = TaskMetric(
            task_id=task,
            resolved=verdict["passed"],
            duration_sec=duration,
            turns=min(len(turns), TURN_LIMIT),
            prompt_tokens=sum(u.get("prompt_tokens", 0) for u in usage),
            completion_tokens=sum(u.get("completion_tokens", 0) for u in usage),
            cache_read_tokens=sum(u.get("cache_read_tokens", 0) for u in usage),
        ).model_dump(exclude={"cost_usd", "error"})
        metric.update(
            variant=variant,
            repetition=repetition,
            status=final.stop_reason if final else "timeout",
            checks=checks,
            first_oracle=first_verdict,
            thinking=thinking,
            routes_ci=routes_ci,
            oracle=verdict,
            tools=list(calls.values()),
            assistant_turns=turns,
            compactions=compacted,
            budget_exceeded=budget,
            source_diff_bytes=len(source_diff),
        )
        if economics:
            metric.update(economics.measurements())
            await economics.close()
        output = json.dumps(metric, ensure_ascii=False)
        print(re.sub(r"/tmp/pi-public-[\w-]+", "<trial>", output).replace(str(Path.home()), "<home>"), flush=True)
        if final and final.stop_reason == "error" and "insufficient balance" in (final.final_text or "").lower():
            raise SystemExit("DeepSeek reported insufficient balance. Stopping before the next trial.")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path, help="directory containing cases.json and extracted source archives")
    parser.add_argument(
        "variant", choices=["preflight", "observations", "upstream", "round1_gate", "final_gate", "final"]
    )
    parser.add_argument("tasks", nargs="+", choices=list(CASES))
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--no-thinking", action="store_true")
    parser.add_argument(
        "--routes-ci", action="store_true", help="add a host-matching check to the final Flask routes contract"
    )
    args = parser.parse_args()
    if args.routes_ci and set(args.tasks) != {"pallets__flask-5063"}:
        parser.error("--routes-ci applies only to the Flask routes task")
    corpus = args.corpus.resolve()
    rows = json.loads((corpus / "cases.json").read_text())
    # Keep engine import paths out of shell commands running the task's own Python.
    os.environ.pop("PYTHONPATH", None)
    sandbox = tempfile.TemporaryDirectory(prefix="pi-eval-bin-")
    isolate_shell(Path(sandbox.name), corpus / "task-env")
    if args.variant == "observations":
        await replay_observations(corpus, rows["pallets__flask-5063"])
        return
    if args.variant == "preflight":
        for task in args.tasks:
            with tempfile.TemporaryDirectory(prefix="pi-preflight-") as directory:
                root = Path(directory)
                before = judge(corpus, rows[task], root / "seed", b"")
                fixed = judge(corpus, rows[task], root / "reference", b"", reference=True)
                public = []
                for name in ("seed", "reference"):
                    path = root / f"public-{name}"
                    setup(corpus, task, path)
                    if name == "reference":
                        git(path, "init", "-q")
                        git(path, "apply", "-", patch=rows[task]["patch"].encode())
                    command = f"test ! -r {shlex.quote(str(corpus / 'cases.json'))} && {public_command(task)}"
                    check = subprocess.run(["bash", "-c", command], cwd=path, capture_output=True, text=True)
                    public.append(check.returncode)
                print(
                    json.dumps({"task": task, "seed": before, "reference": fixed, "public_exit_codes": public}),
                    flush=True,
                )
                assert not before["passed"] and fixed["passed"]
                assert public[1] == 0
        return
    key = os.environ.pop("DEEPSEEK_API_KEY", None)
    base_url = os.environ.get("DEEPSEEK_BASE_URL")
    if not key:
        credential = AuthManager().get_credential("deepseek")
        if credential:
            key, base_url = credential.resolve_key(), base_url or credential.base_url
    if not key:
        parser.error("DeepSeek credentials are required")
    config = Config(
        provider="deepseek",
        model="deepseek-flash",
        api_key=key,
        base_url=base_url,
        temperature=0,
        max_tokens=6144,
        timeout=90,
        max_retries=0,
    )
    for repetition in range(1, args.repeat + 1):
        for task in args.tasks:
            await trial(corpus, rows[task], args.variant, config, repetition, not args.no_thinking, args.routes_ci)


if __name__ == "__main__":
    asyncio.run(main())
