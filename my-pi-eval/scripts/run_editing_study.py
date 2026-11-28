"""Compare native edit and single-file unified diff with a clean-room SWE-bench Lite judge."""

import argparse
import asyncio
from collections import Counter
import difflib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from my_agent_core.tools import ToolResult, tool
from my_agent_llm import Config
from my_agent_llm.auth.manager import AuthManager
from my_coding_agent.prompt import build_default_coding_prompt
from my_coding_agent.tools.edit import make_edit_tool
from run_aci import run_trial
from run_context_economics import AccountedLLM, HOST, policy
from run_public_regressions import capture_source, git, isolate_shell, judge, setup

TARGETS = {
    "pallets__flask-4992": "src/flask/config.py",
    "pytest-dev__pytest-11148": "src/_pytest/pathlib.py",
    "pallets__flask-5063": "src/flask/cli.py",
}
TRACE_FILES = ("model_fit.jsonl", "aci.jsonl")
REPO = Path(__file__).resolve().parents[2]
HUNK_HEADER = re.compile(r"@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@[^\n]*\n")


def parse_hunks(hunks):
    groups = []
    for line in hunks.splitlines(keepends=True):
        if HUNK_HEADER.fullmatch(line):
            groups.append([])
        elif not groups or line[0] not in " +-":
            raise ValueError("Supply standard unified @@ hunks without file headers.")
        else:
            groups[-1].append(line)
    return groups


def guarded_patch(workspace, path, hunks, target_path):
    """Apply to a disposable copy with Git, then publish only the verified target postimage."""
    if path != target_path:
        return ToolResult(ok=False, error=f"Use the specified source file {target_path}.")
    target = workspace / path
    original = target.read_bytes()
    hunks = hunks.strip("\n") + "\n"
    try:
        groups = parse_hunks(hunks)
    except ValueError as error:
        return ToolResult(ok=False, error=str(error))
    source = b"\n" + original
    for group in groups:
        before = "".join(line[1:] for line in group if line[0] in " -").encode()
        needle = b"\n" + before
        start = source.find(needle)
        if not before or start < 0 or source.find(needle, start + 1) >= 0:
            return ToolResult(ok=False, error="Hunk preimage must match exactly once. Re-read or add unique context.")
    data = f"--- a/{path}\n+++ b/{path}\n{hunks}".encode()
    with tempfile.TemporaryDirectory(prefix="pi-edit-stage-") as directory:
        stage = Path(directory)
        staged = stage / path
        staged.parent.mkdir(parents=True)
        staged.write_bytes(original)
        checked = git(
            stage,
            "-c",
            "apply.ignoreWhitespace=no",
            "apply",
            "--recount",
            "--check",
            "-",
            patch=data,
            check=False,
        )
        if checked.returncode:
            return ToolResult(ok=False, error=checked.stderr.decode(errors="replace").strip())
        applied = git(stage, "-c", "apply.ignoreWhitespace=no", "apply", "--recount", "-", patch=data, check=False)
        if applied.returncode or not staged.is_file():
            return ToolResult(ok=False, error="Git could not apply the patch to the existing file.")
        new_bytes = staged.read_bytes()
    if target.read_bytes() != original:
        return ToolResult(ok=False, error="Source changed while applying patch. Read the current file.")
    if new_bytes == original:
        return ToolResult(ok=False, error="The patch does not change the source.")
    target.write_bytes(new_bytes)
    return ToolResult(ok=True, data=f"Successfully applied {len(groups)} hunk(s) to {path}.\n{hunks}")


def patch_tool(workspace, path):
    @tool(
        name="edit",
        description="Apply unified-diff hunks to an existing source file.",
        prompt_snippet="Edit an existing source file using standard unified-diff hunks",
        prompt_guidelines=[
            "Use repository-relative path and hunks starting with @@ -old_start,old_count +new_start,new_count @@.",
            "Prefix context lines with a space, removals with '-' and insertions with '+'. Omit file headers.",
            "Use enough context that the original lines occur exactly once. Read the source if a hunk is rejected.",
        ],
    )
    async def edit(path: str, hunks: str):
        return guarded_patch(workspace, path, hunks, target_path)

    target_path = path
    return edit


class EditingStudy:
    uses_serena = False

    def __init__(self, task, arm):
        self.path = TARGETS[task]
        self.arm = arm

    def llm(self, config):
        return AccountedLLM(config)

    async def configure(self, agent, _tools, prompt):
        registry = agent.agent.registry
        for item in registry.list():
            if item.name not in {"read", "edit"}:
                registry.unregister(item.name)
        if self.arm == "guarded-diff":
            registry.register(patch_tool(agent.workspace, self.path))
        prefix = agent.agent.messages[0].text_content.splitlines()[0]
        agent.agent.messages[0].content = (
            prefix + "\n" + build_default_coding_prompt(agent.workspace, tools=registry.list())
        )
        issue = prompt.partition("\n\nFix the issue in this offline checkout.")[0]
        return [], (
            issue + f"\n\nThe source location has been selected for this editing trial: {self.path}. "
            "Read this file, apply the focused correction with the edit tool, then summarize the change. "
            "The benchmark will run acceptance checks separately."
        )

    def measurements(self, _answer):
        return {"target": self.path}


def history():
    for filename in TRACE_FILES:
        for row in map(json.loads, (REPO / "my-pi-eval/results" / filename).open()):
            if "oracle" in row and "arm" in row:
                yield filename, row


async def replay(corpus):
    edits = Counter()
    rejected_tasks = 0
    for filename, row in history():
        source_calls = [c for c in row["calls"] if c["tool"] == "edit"]
        edits.update(
            "success" if c.get("result", "").startswith("Successfully applied") else "other" for c in source_calls
        )
        rejected_tasks += not row["oracle"]["passed"]
        target = TARGETS[row["task"]]
        first = next(c for c in source_calls if c["args"]["path"].removeprefix("<trial>/work/") == target)
        (base,) = (corpus / row["task"]).iterdir()
        original = (base / target).read_text(encoding="utf-8")
        modified = original
        for item in first["args"]["edits"]:
            if modified.count(item["oldText"]) != 1:
                break
            modified = modified.replace(item["oldText"], item["newText"], 1)
        else:
            diff = list(difflib.unified_diff(original.splitlines(keepends=True), modified.splitlines(keepends=True)))
            hunks = "".join(diff[2:])
            if not hunks:
                continue
            lead = first["args"]["edits"][0]["oldText"]
            for variant, before, goal in (
                ("original", original, modified),
                ("offset", "# unrelated header\n" + original, "# unrelated header\n" + modified),
                ("duplicate", original + "\n" + original, None),
                ("repeated_fragment", original + "\n# repeated fragment\n" + lead + "\n", None),
                ("stale", original.replace(lead, "# changed elsewhere", 1), None),
            ):
                for arm in ("exact", "guarded-diff"):
                    with tempfile.TemporaryDirectory() as directory:
                        scratch = Path(directory)
                        file = scratch / target
                        file.parent.mkdir(parents=True)
                        file.write_text(before, encoding="utf-8")
                        result = (
                            await make_edit_tool(scratch).execute(path=target, edits=first["args"]["edits"])
                            if arm == "exact"
                            else guarded_patch(scratch, target, hunks, target)
                        )
                        after = file.read_text(encoding="utf-8")
                        applied = str(result).startswith("Successfully applied") if arm == "exact" else result.ok
                        print(
                            json.dumps(
                                dict(
                                    phase="replay",
                                    artifact=filename,
                                    task=row["task"],
                                    historical_arm=row["arm"],
                                    historical_request=first["request"],
                                    arm=arm,
                                    variant=variant,
                                    applied=applied,
                                    exact_postimage=after
                                    == (
                                        goal
                                        if goal is not None
                                        else modified + "\n# repeated fragment\n" + lead + "\n"
                                        if variant == "repeated_fragment" and applied
                                        else before
                                    ),
                                    argument_bytes=len(json.dumps(first["args"], ensure_ascii=False).encode())
                                    if arm == "exact"
                                    else len(json.dumps({"path": target, "hunks": hunks}, ensure_ascii=False).encode()),
                                    rejection=str(result).splitlines()[0] if not applied else None,
                                ),
                                ensure_ascii=False,
                            )
                        )
    print(json.dumps(dict(phase="historical", edit_calls=dict(edits), repair_oracle_failures=rejected_tasks)))


async def live(corpus):
    rows = json.loads((corpus / "cases.json").read_text())
    credential = AuthManager().get_credential("deepseek")
    key = os.environ.pop("DEEPSEEK_API_KEY", None) or (credential.resolve_key() if credential else None)
    if not key:
        raise SystemExit("DeepSeek API key is required.")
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
    with tempfile.TemporaryDirectory(prefix="pi-edit-bin-") as directory, policy("upstream"):
        isolate_shell(Path(directory), corpus / "task-env")
        run_id = str(time.time_ns())
        for i, task in enumerate(TARGETS):
            arms = ("exact", "guarded-diff") if i % 2 == 0 else ("guarded-diff", "exact")
            for arm in arms:
                await run_trial(
                    corpus, rows[task], config, arm, "repair", None, run_id, experiment=EditingStudy(task, arm)
                )


async def diagnose(corpus):
    """Separate delimiter/position failures from the semantics of applied code."""
    rows = json.loads((corpus / "cases.json").read_text())
    trials = REPO / "my-pi-eval/results/editing_live.jsonl"
    with tempfile.TemporaryDirectory(prefix="pi-edit-diagnose-bin-") as directory:
        isolate_shell(Path(directory), corpus / "task-env")
        for trial in map(json.loads, trials.open()):
            task = trial["task"]
            path = TARGETS[task]
            if task == "pallets__flask-5063" and trial["arm"] == "exact":
                with tempfile.TemporaryDirectory(prefix="pi-edit-no-effect-") as case:
                    workspace = Path(case) / "work"
                    setup(corpus, task, workspace)
                    edit = make_edit_tool(workspace)
                    outcomes = {"no_change": [], "changed": [], "rejected": []}
                    for call in trial["calls"]:
                        if call["tool"] != "edit":
                            continue
                        before = (workspace / path).read_bytes()
                        result = await edit.execute(path=path, edits=call["args"]["edits"])
                        changed = (workspace / path).read_bytes() != before
                        if result.content.startswith("No changes made"):
                            assert not changed
                            outcome = "no_change"
                        elif result.content.startswith("Successfully applied"):
                            assert changed
                            outcome = "changed"
                        else:
                            assert result.content.startswith("Error:") and not changed
                            outcome = "rejected"
                        outcomes[outcome].append(call["request"])
                    print(json.dumps({"phase": "no_effect_replay", "task": task, "requests_by_status": outcomes}))
            patches = {}
            for call in trial["calls"]:
                if call["tool"] == "edit" and call["error"]:
                    raw = call["args"].get("hunks", "").rstrip("\n")
                    if raw.endswith("\n*** End Patch"):
                        patches.setdefault(raw, []).append(call["request"])
            for raw, requests in patches.items():
                cleaned = raw.removesuffix("\n*** End Patch") + "\n"
                groups = parse_hunks(cleaned)
                with tempfile.TemporaryDirectory(prefix="pi-edit-diagnose-") as case:
                    case = Path(case)
                    workspace = case / "work"
                    setup(corpus, task, workspace)
                    git(workspace, "init", "-q")
                    git(workspace, "add", "--", ".")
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
                    git_result = guarded_patch(workspace, path, cleaned, path)
                    # Old/new text is unchanged. Only the delimiter and positional metadata are discarded.
                    blocks = [
                        {
                            "oldText": "".join(line[1:] for line in group if line[0] in " -"),
                            "newText": "".join(line[1:] for line in group if line[0] in " +"),
                        }
                        for group in groups
                    ]
                    accepted = git_result.ok
                    if not accepted:
                        anchored = await make_edit_tool(workspace).execute(path=path, edits=blocks)
                        accepted = str(anchored).startswith("Successfully applied")
                    oracle = judge(corpus, rows[task], case / "judge", capture_source(workspace)) if accepted else None
                    print(
                        json.dumps(
                            dict(
                                phase="diagnose",
                                task=task,
                                requests=requests,
                                git_after_delimiter_removal=git_result.ok,
                                git_error=git_result.error,
                                exact_hunk_preimage_applied=accepted,
                                oracle=oracle,
                            )
                        )
                    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    phases = {"replay": replay, "live": live, "diagnose": diagnose}
    parser.add_argument("phase", choices=phases)
    args = parser.parse_args()
    asyncio.run(phases[args.phase](args.corpus.resolve()))
