"""Replay Flask regressions with whole-suite and change-aware local verification."""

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

from my_agent_core.loop import CancellationToken
from my_agent_core.tools import ToolResult, tool
from my_coding_agent.tools.bash import make_bash_tool
from my_coding_agent.verification import command_verifier
from run_public_regressions import git, isolate_shell, setup

TASKS = ("pallets__flask-4992", "pallets__flask-5063")
PYTEST_TASK = "pytest-dev__pytest-11148"
PYTEST_SUITE = (
    "testing/test_pathlib.py",
    "testing/test_collection.py",
    "testing/test_mark.py",
)
COMMAND = "python -m pytest -vv --tb=line -W ignore::DeprecationWarning -W ignore::ResourceWarning"
TESTMON = " -p testmon.pytest_testmon --testmon --testmon-singleprocess"
SUMMARY = re.compile(r"(\d+) (passed|failed|skipped|xfailed|xpassed|deselected|errors?)\b")
FAILURE = re.compile(r"^FAILED (\S+)")
LIVE_FAILURE = re.compile(r"^(?:tests|testing)/\S+ (?:FAILED|ERROR)\s+\[")
SAVINGS = re.compile(r"this run: (\d+)/(\d+) \(\d+%\) tests")


def preview_scope(workspace, database):
    """Select only when the last full seed exists and tracked edits are confined to Python source."""
    if not (workspace / database).is_file():
        return "unseeded"
    entries = git(workspace, "status", "--porcelain=v1", "-z", "--untracked-files=all").stdout
    for raw in entries.split(b"\0"):
        if not raw:
            continue
        entry = os.fsdecode(raw)
        if entry[:2] not in {" M", "M ", "MM"} or not entry[3:].startswith("src/") or not entry.endswith(".py"):
            return "outside_existing_python"
    return "covered_python"


def command(arm, workspace, suite, fixed):
    targets = " " + shlex.join(suite)
    if arm == "full":
        return COMMAND + targets, "full"
    if arm == "fixed":
        return COMMAND + " " + shlex.join(fixed), "fixed"
    database = ".testmon-raw" if arm == "raw" else ".testmon-guarded"
    scope = preview_scope(workspace, database) if arm == "guarded" else "unrestricted"
    options = " --testmon-noselect" if scope != "covered_python" and arm == "guarded" else ""
    return f"TESTMON_DATAFILE={database} " + COMMAND + TESTMON + options + targets, scope


def measure(workspace, arm, suite, fixed):
    started = time.monotonic()
    check, scope = command(arm, workspace, suite, fixed)
    # Use the same offline launcher as the prior coding tasks.
    with subprocess.Popen(
        ["timeout", "65", "bash", "-c", check],
        cwd=workspace,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    ) as process:
        output = []
        first = None
        for text in process.stdout:
            output.append(text)
            if first is None and LIVE_FAILURE.search(text):
                first = round(time.monotonic() - started, 6)
        status = process.wait()
    summary = next((line.strip() for line in reversed(output) if SUMMARY.search(line) and line.startswith("=")), "")
    if not summary and arm in {"raw", "guarded"} and status == 0:
        summary = next((line.strip() for line in output if "no tests ran" in line), "")
    counts = {kind: int(number) for number, kind in SUMMARY.findall(summary)}
    failures = sorted(match[1] for line in output if (match := FAILURE.search(line)))
    saved = next((match.groups() for line in output if (match := SAVINGS.search(line))), None)
    if status not in (0, 1) or not summary or (status == 1 and not failures):
        raise RuntimeError(f"{arm} could not produce a valid result ({status}):\n{''.join(output)[-5000:]}")
    return dict(
        arm=arm,
        command=check,
        scope=scope,
        exit_code=status,
        failures=failures,
        counts=counts,
        wall_sec=round(time.monotonic() - started, 6),
        first_failure_sec=first,
        saved_tests=[int(number) for number in saved] if saved else None,
        summary=summary,
    )


def make_preview_tool(workspace, bash, suite):
    @tool(
        name="preview_tests",
        description="Run a change-aware local test preview. The host still performs the final full regression check.",
    )
    async def preview_tests(signal: CancellationToken | None = None):
        check, scope = command("guarded", workspace, suite, ())
        result = await bash.execute({"command": check, "timeout": 60}, signal=signal)
        detail = f"Local test preview ({scope}).\n{result.content}"
        return ToolResult(
            ok=result.ok,
            data=detail if result.ok else None,
            error=None if result.ok else detail,
            meta={**result.meta, "preview_scope": scope},
        )

    return preview_tests


def restore_source(workspace, patch, *, reverse):
    git(workspace, "apply", *(("-R",) if reverse else ()), "-", patch=patch)


def run_case(corpus, row):
    task = row["instance_id"]
    patch = row["patch"].encode()
    suite = PYTEST_SUITE if task == PYTEST_TASK else ("tests",)
    # Select issue-aware fixed files so the comparison is stronger than a generic smoke test.
    fixed = PYTEST_SUITE[:1] if task == PYTEST_TASK else ("tests/test_cli.py", "tests/test_config.py")
    with tempfile.TemporaryDirectory(prefix="pi-incverify-") as root:
        root = Path(root)
        workspace = root / "work"
        if task == PYTEST_TASK:
            setup(corpus, task, workspace)
        else:
            (source,) = (corpus / task).iterdir()
            shutil.copytree(source, workspace)
        git(workspace, "init", "-q")
        git(workspace, "apply", "-", patch=row["test_patch"].encode())
        restore_source(workspace, patch, reverse=False)
        git(workspace, "add", "-f", ".")
        git(workspace, "-c", "user.name=Eval", "-c", "user.email=eval@example.invalid", "commit", "-qm", "Known green")
        with (workspace / ".git/info/exclude").open("a") as stream:
            stream.write("\n.testmon-raw*\n.testmon-guarded*\n")
        fixture = workspace / "tests/static/config.toml"
        original = fixture.read_bytes() if fixture.exists() else None
        stages = ["seed", "regression", "repeat_failure", "repair"]
        if original:
            stages += ["test_data_change", "restore_data"]
        stages.append("unchanged")
        arms = ("full", "fixed", "raw", "guarded")
        for index, stage in enumerate(stages):
            if stage in {"regression", "repair"}:
                restore_source(workspace, patch, reverse=stage == "regression")
            if stage == "test_data_change":
                fixture.write_bytes(original.replace(b'TEST_KEY="foo"', b'TEST_KEY="unexpected"'))
            if stage == "restore_data":
                fixture.write_bytes(original)
            checks = [measure(workspace, arm, suite, fixed) for arm in arms[index % 4 :] + arms[: index % 4]]
            oracle = next(check["failures"] for check in checks if check["arm"] == "full")
            expected = stage in {"regression", "repeat_failure", "test_data_change"}
            if bool(oracle) != expected:
                raise RuntimeError(f"Unexpected independent full-suite result for {task}/{stage}: {oracle}")
            for check in checks:
                check["missed_failures"] = sorted(set(oracle) - set(check["failures"]))
                print(json.dumps(dict(task=task, stage=stage, **check)), flush=True)
        bash = make_bash_tool(workspace, results_dir=root / "session/logs")
        preview = make_preview_tool(workspace, bash, suite)
        verify = command_verifier(bash, COMMAND + " " + shlex.join(suite))
        restore_source(workspace, patch, reverse=True)
        failed = asyncio.run(verify(None))
        preview_failed = asyncio.run(preview.execute({}))
        restore_source(workspace, patch, reverse=False)
        passed = asyncio.run(verify(None))
        preview_passed = asyncio.run(preview.execute({}))
        assert failed.status == "verification_failed" and passed.status == "verified"
        assert not preview_failed.ok and preview_passed.ok
        print(
            json.dumps(
                dict(
                    task=task,
                    stage="gate",
                    failing=failed.status,
                    repaired=passed.status,
                    preview_failing=preview_failed.meta.get("exit_code"),
                    preview_repaired=preview_passed.ok,
                    failure_evidence=failed.evidence.replace(str(root), "<trial>"),
                )
            ),
            flush=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("task_env", type=Path, help="Offline Python environment including pytest-testmon")
    parser.add_argument("--task", action="append", choices=TASKS + (PYTEST_TASK,))
    args = parser.parse_args()
    corpus = args.corpus.resolve()
    rows = json.loads((corpus / "cases.json").read_text())
    os.environ.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory(prefix="pi-incverify-bin-") as directory:
        isolate_shell(Path(directory), args.task_env.resolve())
        for task in args.task or TASKS:
            run_case(corpus, rows[task])


if __name__ == "__main__":
    main()
