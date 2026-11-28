"""Choose a bounded Grep contract patch from real traces, then evaluate the frozen patch."""

import argparse
import asyncio
from collections import defaultdict
from contextlib import redirect_stdout
from dataclasses import asdict
from decimal import Decimal
import inspect
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time

import httpx

from my_agent_llm import Config
from my_agent_llm.auth.manager import AuthManager
from my_coding_agent.tools.grep import make_grep_tool
from my_coding_agent.tools.grep_recovery import GrepRecovery, RECOVERY_MARKER, grep_with_recovery
from run_aci import reference_targets, run_trial
from run_context_economics import AccountedLLM, HOST, balance, policy
from run_public_regressions import isolate_shell
from run_trace_evolution import policy_id, print_row
from summarize_context_economics import totals

RESULTS = Path(__file__).resolve().parents[1] / "results"
FIT = "model_fit.jsonl"
TRACE = "trace_evolution.jsonl"
TRAIN = {FIT: ("pytest-dev__pytest-11148", "pylint-dev__pylint-7080")}
VALIDATION = {TRACE: ("pydata__xarray-4493", "pylint-dev__pylint-7114")}
RETROSPECTIVE = {
    "trace_evolution_confirmation.jsonl": ("astropy__astropy-12907",),
    "aci.jsonl": ("huggingface__transformers-22496",),
}
LIVE = ("astropy__astropy-14365", "django__django-12908", "scikit-learn__scikit-learn-13142", "sympy__sympy-11897")
REPEATS = 2
COST_CAP = Decimal("1.15")
PROMPT_ONLY = "Grep is literal by default. For alternation pass regex=true or search the terms individually."


def historical_calls(sources):
    seen = set()
    for artifact, tasks in sources.items():
        for row in map(json.loads, (RESULTS / artifact).open()):
            task = row.get("task")
            if row.get("arm") != "baseline" or task not in tasks:
                continue
            for call in row["calls"]:
                if call["tool"] != "grep" or not call.get("result", "").startswith("No matches found"):
                    continue
                args = call["args"].copy()
                if "|" not in args.get("pattern", "") or args.get("regex") or args.get("literal") is not None:
                    continue
                if "path" in args:
                    args["path"] = args["path"].removeprefix("<trial>/work/")
                key = task, json.dumps(args, sort_keys=True)
                if key not in seen:
                    seen.add(key)
                    yield dict(artifact=artifact, task=task, request=call["request"], args=args)


def matches(text):
    return {line for line in text.splitlines() if re.match(r"^\S+?[:-]\d+: ", line)}


async def replay(corpus, cases, sources, candidate=None):
    rows = []
    for call in historical_calls(sources):
        (source,) = (corpus / call["task"]).iterdir()
        native = make_grep_tool(source)
        args = call["args"]
        literal = (await native.execute(args)).content
        explicit = (await native.execute({**args, "regex": True})).content
        adapted = (await grep_with_recovery(native, candidate).execute(args)).content if candidate else literal
        recovered = matches(adapted) - matches(literal)
        patch_files = reference_targets(source, cases[call["task"]]["patch"])[0]
        paths = {re.split(r"[:-]\d+: ", line, 1)[0] for line in recovered}
        rows.append(
            {
                **call,
                "literal_empty": literal.startswith("No matches found"),
                "explicit_matches": len(matches(explicit)),
                "recovered_matches": len(recovered),
                "outside_explicit_matches": sorted(recovered - matches(explicit)),
                "reference_file_observed": bool(paths & patch_files),
                "observation_bytes": len(adapted.encode()),
            }
        )
    if not rows:
        raise ValueError("No eligible historical calls found")
    return rows


def parse_candidates(response):
    items = json.loads(response)["candidates"]
    if not isinstance(items, list) or len(items) != 3:
        raise ValueError("Expected exactly three candidates")
    candidates = []
    for item in items:
        if not isinstance(item, dict) or set(item) != {"action", "pattern", "limit"}:
            raise ValueError("Unsupported patch")
        candidates.append(GrepRecovery(**item))
    if len(set(candidates)) != 3 or {p.action for p in candidates} != {"diagnose", "recover"}:
        raise ValueError("Candidates must cover both approaches and be distinct")
    return candidates


async def generate(training, config):
    evidence = [{key: row[key] for key in ("args", "literal_empty", "explicit_matches")} for row in training]
    generator = AccountedLLM(config)
    previous_error = ""
    try:
        for _ in range(2):
            response = await generator.record_completion(
                model=config.model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "Diagnose a coding agent's Grep failures, then propose exactly three distinct bounded "
                            "harness patches. Return a JSON object with keys diagnosis (one sentence) and candidates "
                            "(array). Each candidate has action diagnose or recover, pattern names or phrases or "
                            "grouped, and limit 4, 8, 12 or 20. Include both actions. Every arm preserves explicit "
                            "modes and literal hits. Diagnose appends a mode hint after a literal miss. Recover reruns "
                            "OR of escaped terms after a literal miss and labels results as alternatives. Names allows "
                            "identifier-like terms; phrases allows short phrases; grouped also allows shared prefix "
                            "with a group, e.g. def (a|b). Choose with trace evidence and cost trade-offs. No code "
                            "or additional fields in each candidate. " + previous_error
                        ),
                    },
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "training_calls": evidence,
                                "native_tool_source": inspect.getsource(make_grep_tool),
                            }
                        ),
                    },
                ],
                temperature=0,
                max_tokens=900,
                response_format={"type": "json_object"},
                extra_body={"thinking": {"type": "disabled"}},
            )
            raw = response.choices[0].message.content
            print_row({"kind": "generation", "output": raw, "request": generator.requests[-1]})
            try:
                return parse_candidates(raw)
            except (KeyError, TypeError, ValueError) as exc:
                previous_error = f"Previous candidate batch was rejected: {exc}."
        raise ValueError(previous_error)
    finally:
        await generator.client.close()


async def controls(candidate):
    with tempfile.TemporaryDirectory() as temp:
        p = Path(temp)
        (p / "sample.txt").write_text("red | blue\ncat\ndog\nleft|right\ndef names\ndef items\n")
        native = make_grep_tool(p)
        adapted = grep_with_recovery(native, candidate)
        unchanged = [
            {"pattern": "left|right"},
            {"pattern": "cat|dog", "literal": True},
            {"pattern": "cat|dog", "regex": False},
            {"pattern": "cat|dog", "regex": True},
            {"pattern": "cat.*|dog"},
            {"pattern": "[cat]|dog"},
            {"pattern": "missing|nothing"},
            {"pattern": "cat|dog", "path": "missing"},
            {"pattern": "cat|dog", "glob": "*.py"},
        ]
        paired = []
        for args in unchanged:
            before = (await native.execute(args)).content
            after = (await adapted.execute(args)).content
            same_lines = matches(before) == matches(after)
            paired.append(dict(args=args, same_evidence=same_lines, identical=before == after))
        return paired


async def successful_calls(corpus, candidate):
    """Replay archived positive observations as a separate contract check."""
    seen = set()
    rows = []
    for artifact, tasks in {**VALIDATION, **RETROSPECTIVE}.items():
        for row in map(json.loads, (RESULTS / artifact).open()):
            if row.get("arm") != "baseline" or row.get("task") not in tasks:
                continue
            task = row["task"]
            (source,) = (corpus / task).iterdir()
            native = make_grep_tool(source)
            for call in row["calls"]:
                if call["tool"] != "grep" or not matches(call.get("result", "")):
                    continue
                args = call["args"].copy()
                if "path" in args:
                    args["path"] = args["path"].removeprefix("<trial>/work/")
                key = task, json.dumps(args, sort_keys=True)
                if key in seen:
                    continue
                seen.add(key)
                before = (await native.execute(args)).content
                if not matches(before):
                    continue
                after = (await grep_with_recovery(native, candidate).execute(args)).content
                rows.append(dict(task=task, artifact=artifact, args=args, unchanged=before == after))
    return rows


class LiveContract:
    uses_serena = False

    def __init__(self, arm, candidate):
        self.arm = arm
        self.candidate = candidate

    def llm(self, config):
        return AccountedLLM(config)

    async def configure(self, agent, tools, prompt):
        # Same tool-focused diagnostic, scoring and shell access in every arm.
        prompt += "\n\nUse the built-in Grep tool for your initial code search."
        if self.arm == "prompt":
            prompt += "\n" + PROMPT_ONLY
        if self.arm == "frozen":
            grep = agent.agent.registry.get("grep")
            tools = [grep_with_recovery(grep, self.candidate)]
        return tools, prompt

    def measurements(self, answer):
        return {}


class ContinuedSearch(LiveContract):
    def __init__(self, arm, candidate, call):
        super().__init__(arm, candidate)
        self.call = call
        self.observation_on_wire = None

    def llm(self, config):
        llm = super().llm(config)

        async def audit_first_request(request):
            if self.observation_on_wire is None:
                messages = json.loads(request.content)["messages"]
                self.observation_on_wire = any(
                    message["role"] == "tool"
                    and message.get("tool_call_id") == "prefetched_grep"
                    and message.get("content") == self.first_observation["result"]
                    for message in messages
                )

        llm.client._client.event_hooks["request"].append(audit_first_request)
        return llm

    async def configure(self, agent, tools, prompt):
        args = self.call["args"]
        native = agent.agent.registry.get("grep")
        grep = grep_with_recovery(native, self.candidate) if self.arm == "frozen" else native
        started = time.monotonic()
        observation = (await grep.execute(args)).serialize()
        self.first_observation = {
            "args": args,
            "seconds": round(time.monotonic() - started, 6),
            "result": observation,
        }
        # Host replays the same real historical invocation before the first model request.
        # The cohort deliberately includes a failed invocation and does not estimate adoption.
        agent.session.add_message("user", "Collect initial source evidence for the code localization task.")
        call = {"id": "prefetched_grep", "name": "grep", "args": args}
        agent.session.add_message("assistant", "", tool_calls=[call])
        agent.session.add_message("tool", observation, tool_name="grep", tool_call_id=call["id"])
        return ([grep] if self.arm == "frozen" else []), prompt

    def measurements(self, answer):
        return {"initial_grep": self.first_observation, "initial_grep_on_wire": self.observation_on_wire}


async def continue_search(corpus, config, cases, freeze):
    candidate = GrepRecovery(**freeze["patch"])
    if freeze["id"] != policy_id(asdict(candidate)):
        raise ValueError("Frozen patch does not match the recorded id")
    first = {}
    for call in historical_calls(RETROSPECTIVE):
        first.setdefault(call["task"], call)
    for repeat in range(REPEATS):
        run_id = str(time.time_ns())
        for index, (task, call) in enumerate(first.items()):
            arms = ("baseline", "frozen") if (index + repeat) % 2 == 0 else ("frozen", "baseline")
            for arm in arms:
                trace = io.StringIO()
                with redirect_stdout(trace):
                    await run_trial(
                        corpus,
                        cases[task],
                        config,
                        arm,
                        "localize",
                        None,
                        run_id,
                        experiment=ContinuedSearch(arm, candidate, call),
                    )
                print_row(
                    {"kind": "continuation", "repeat": repeat, "patch_id": freeze["id"], **json.loads(trace.getvalue())}
                )


async def live(corpus, config, cases, candidate):
    scores = defaultdict(dict)
    requests = defaultdict(list)
    recovered = defaultdict(set)
    arms = ("baseline", "prompt", "frozen")
    for repeat in range(REPEATS):
        run_id = str(time.time_ns())
        for index, task in enumerate(LIVE):
            rotation = (index + repeat) % len(arms)
            for arm in arms[rotation:] + arms[:rotation]:
                trace = io.StringIO()
                with redirect_stdout(trace):
                    await run_trial(
                        corpus,
                        cases[task],
                        config,
                        arm,
                        "localize",
                        None,
                        run_id,
                        experiment=LiveContract(arm, candidate),
                    )
                row = json.loads(trace.getvalue())
                scores[arm][(task, repeat)] = (row.get("symbol_scores") or {}).get("recall_at_5", 0)
                requests[arm].extend(row["requests"])
                if any(RECOVERY_MARKER in call.get("result", "") for call in row["calls"]):
                    recovered[arm].add(task)
                print_row({"kind": "live", "repeat": repeat, **row})
    comparisons = {}
    for arm in arms:
        costs = totals(requests[arm])
        regressions = [
            task
            for task in LIVE
            if sum(scores[arm][task, rep] for rep in range(REPEATS))
            < sum(scores["baseline"][task, rep] for rep in range(REPEATS))
        ]
        comparisons[arm] = dict(
            recall_at_5=sum(scores[arm].values()) / len(scores[arm]),
            complete=sum(s == 1 for s in scores[arm].values()),
            trials=len(scores[arm]),
            worse_tasks=regressions,
            repos_with_recovery=sorted(recovered[arm]),
            usage=costs,
        )
    base, new = comparisons["baseline"], comparisons["frozen"]
    approved = (
        not new["worse_tasks"]
        and len(new["repos_with_recovery"]) >= 2
        and Decimal(new["usage"]["total_cny_from_reported_usage"])
        <= COST_CAP * Decimal(base["usage"]["total_cny_from_reported_usage"])
        and not new["usage"]["requests_without_usage"]
        and not base["usage"]["requests_without_usage"]
    )
    print_row({"kind": "live_comparison", "arms": comparisons, "approved": approved})
    return approved


async def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument(
        "--continue-frozen", type=Path, help="Replay held-out failed queries and continue with the model"
    )
    args = parser.parse_args()
    corpus = args.corpus.resolve()
    cases = json.loads((corpus / "cases.json").read_text())
    tasks = [
        task for sources in (TRAIN, VALIDATION, RETROSPECTIVE) for group in sources.values() for task in group
    ] + list(LIVE)
    assert len(tasks) == len(set(tasks))
    for task in tasks:
        (archive,) = (corpus / task).iterdir()
        if task in LIVE and not reference_targets(archive, cases[task]["patch"])[1]:
            parser.error(f"{task} has no reference symbol")
    key = os.environ.pop("DEEPSEEK_API_KEY", None)
    if not key:
        credential = AuthManager().get_credential("deepseek")
        key = credential.resolve_key() if credential else None
    if not key:
        parser.error("DeepSeek API key is required")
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
    print_row(
        {
            "kind": "design",
            "train": TRAIN,
            "validation": VALIDATION,
            "retrospective": RETROSPECTIVE,
            "live": LIVE,
            "repeats": REPEATS,
            "cost_cap": str(COST_CAP),
            "commits": {t: cases[t]["base_commit"] for t in tasks},
        }
    )
    os.environ.pop("PYTHONPATH", None)
    async with httpx.AsyncClient(base_url=HOST, headers={"Authorization": f"Bearer {key}"}, timeout=20) as billing:
        start = await balance(billing)
        try:
            if args.continue_frozen:
                (freeze,) = (
                    row
                    for row in map(json.loads, args.continue_frozen.open())
                    if row.get("kind") == "freeze" and row.get("admitted_to_live")
                )
                with tempfile.TemporaryDirectory(prefix="pi-contract-bin-") as directory, policy("upstream"):
                    isolate_shell(Path(directory), corpus / "task-env", read_only=True)
                    await continue_search(corpus, config, cases, freeze)
                return
            training = await replay(corpus, cases, TRAIN)
            print_row({"kind": "training", "rows": training})
            candidates = await generate(training, config)
            accepted = []
            for candidate in candidates:
                checks = await controls(candidate)
                rows = await replay(corpus, cases, VALIDATION, candidate)
                score = sum(row["reference_file_observed"] for row in rows)
                valid = all(c["same_evidence"] for c in checks) and not any(r["outside_explicit_matches"] for r in rows)
                print_row(
                    {
                        "kind": "validation",
                        "candidate": asdict(candidate),
                        "rows": rows,
                        "controls": checks,
                        "reference_file_hits": score,
                        "eligible": valid and score > 0,
                    }
                )
                if valid and score:
                    accepted.append((score, -sum(r["observation_bytes"] for r in rows), candidate))
            if not accepted:
                print_row({"kind": "freeze", "admitted_to_live": False})
                return
            candidate = max(accepted, key=lambda item: item[:2])[2]
            print_row(
                {
                    "kind": "freeze",
                    "admitted_to_live": True,
                    "patch": asdict(candidate),
                    "id": policy_id(asdict(candidate)),
                }
            )
            independent = await replay(corpus, cases, RETROSPECTIVE, candidate)
            ok = any(r["reference_file_observed"] for r in independent) and not any(
                r["outside_explicit_matches"] for r in independent
            )
            print_row({"kind": "retrospective", "rows": independent, "eligible": ok})
            preserved = await successful_calls(corpus, candidate)
            print_row({"kind": "successful_replay", "rows": preserved})
            ok = ok and bool(preserved) and all(row["unchanged"] for row in preserved)
            with tempfile.TemporaryDirectory(prefix="pi-contract-bin-") as directory, policy("upstream"):
                isolate_shell(Path(directory), corpus / "task-env", read_only=True)
                live_approved = await live(corpus, config, cases, candidate)
            print_row({"kind": "release", "approved": ok and live_approved, "id": policy_id(asdict(candidate))})
        finally:
            end = await balance(billing, require_funds=False)
            print_row(
                {"kind": "account_delta", "currencies": {k: str(start[k] - end[k]) for k in start.keys() & end.keys()}}
            )


if __name__ == "__main__":
    asyncio.run(run())
