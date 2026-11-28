"""Generate offline localization policies from failure traces and gate them on public tasks."""

import argparse
import asyncio
from contextlib import redirect_stdout
from decimal import Decimal
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time

import httpx

from my_agent_core.hooks import BeforeModelCallHook, HookResult, ToolResultHook
from my_agent_llm import Config
from my_agent_llm.auth.manager import AuthManager
from run_aci import reference_targets, run_trial
from run_context_economics import AccountedLLM, HOST, balance, policy
from run_public_regressions import isolate_shell
from summarize_context_economics import totals

ROOT = Path(__file__).resolve().parents[1]
TRAIN = ("pytest-dev__pytest-11148", "pylint-dev__pylint-7080")
VALIDATION = ("pylint-dev__pylint-5859", "pytest-dev__pytest-11143", "UXARRAY__uxarray-1117", "pallets__flask-4992")
HOLDOUT = ("django__django-12983", "pydata__xarray-4493", "pylint-dev__pylint-7114")
CONFIRMATION = ("astropy__astropy-12907", "scikit-learn__scikit-learn-10297", "sympy__sympy-11400")
CONFIRMATION_ROWS = (0, 184, 223)
HUMAN = {
    "start": "Use regex mode for alternation in grep. Read evidence near a definition, then submit the requested ranking as soon as it is supported.",
}
MATCHED_HUMAN = {
    **HUMAN,
    "empty_search": (
        "Check whether grep interpreted the pattern as literal text. Retry a shorter literal term or enable regex "
        "for alternation before treating the result as evidence of absence."
    ),
    "last_request": (
        "The request budget is exhausted after this response. Provide the best ranked file and symbol pairs "
        "supported by evidence now instead of making another tool call."
    ),
}
SLOTS = ("start", "empty_search", "last_request")
MODEL_LIMIT = 10


def collect_evidence(path):
    evidence = []
    for row in map(json.loads, path.read_text().splitlines()):
        if row.get("suite") != "grep" or row.get("arm") != "baseline" or row.get("task") not in TRAIN:
            continue
        calls = row["calls"]
        evidence.append(
            {
                "training_task": row["task"],
                "ended": row["status"],
                "requests": len(row["requests"]),
                "has_ranked_answer": bool(row.get("predictions")),
                "calls": [
                    {
                        "request": call["request"],
                        "tool": call["tool"],
                        "empty": call.get("result", "").startswith(("No matches found", "No files matching")),
                        "alternation_without_regex": (
                            call["tool"] == "grep"
                            and "|" in call["args"].get("pattern", "")
                            and not call["args"].get("regex")
                        ),
                        "observation_bytes": call.get("bytes", 0),
                    }
                    for call in calls
                ],
            }
        )
    if {row["training_task"] for row in evidence} != set(TRAIN):
        raise ValueError("Training trace bundle does not cover both registered training tasks")
    return evidence


def parse_candidates(raw):
    decoded = json.loads(raw)
    proposals = decoded.get("candidates") if isinstance(decoded, dict) else None
    if not isinstance(proposals, list) or len(proposals) != 2:
        raise ValueError("Expected two policy candidates")
    for rules in proposals:
        if not isinstance(rules, dict) or not rules or not set(rules) <= set(SLOTS):
            raise ValueError("Unknown policy slot")
        for rule in rules.values():
            if not isinstance(rule, str) or not re.fullmatch(r"[A-Za-z ,.;:?!'()-]{20,300}", rule):
                raise ValueError("Only short plain-language legal slot values can be evaluated")
    if proposals[0] == proposals[1]:
        raise ValueError("Policy generator returned duplicate candidates")
    return proposals


async def generate(evidence, config):
    llm = AccountedLLM(config)
    messages = [
        {
            "role": "system",
            "content": (
                "Design narrowly scoped search policies for a read-only coding localization agent. "
                "You receive anonymized tool behavior and outcomes. You never receive target code or gold locations. "
                "Return one JSON object with a candidates key containing a list of exactly two distinct policy objects. Each policy uses one or more "
                "of these keys: start, empty_search, last_request. A start rule is active for the entire task; "
                "an empty_search rule is appended to the first grep no-match result; a last_request rule is appended "
                "before the final model request. Use one short plain English instruction per value, 20 to 300 characters. "
                "Use only letters, spaces and ordinary punctuation. No code, digits, task IDs, repository-specific "
                "advice, test setup instructions, security behavior, or manipulation of grading. "
                "The correct final response is a ranked list of candidate file and symbol pairs, and incomplete lists "
                "are acceptable when evidence is limited. Use the observed behavior to justify two different interventions."
            ),
        },
        {
            "role": "user",
            "content": json.dumps([{k: v for k, v in r.items() if k != "training_task"} for r in evidence]),
        },
    ]
    try:
        answer = await llm.record_completion(
            model=config.model,
            messages=messages,
            temperature=0,
            max_tokens=600,
            response_format={"type": "json_object"},
            extra_body={"thinking": {"type": "disabled"}},
        )
        raw = answer.choices[0].message.content
        print_row({"kind": "generation", "evidence": evidence, "output": raw, "requests": llm.requests})
        return parse_candidates(raw)
    finally:
        await llm.client.close()


class LocalizationPolicy:
    uses_serena = False

    def __init__(self, rules):
        self.rules = rules
        self.interventions = []

    def llm(self, config):
        return AccountedLLM(config)

    async def configure(self, agent, tools, prompt):
        if "start" in self.rules:
            prompt += "\n\nLocalization guidance: " + self.rules["start"]
            self.interventions.append("start")
        if "empty_search" in self.rules:
            agent.agent.hooks.register(ToolResultHook, self.on_search_result)
        if "last_request" in self.rules:
            agent.agent.hooks.register(BeforeModelCallHook, self.on_model_request)
        return tools, prompt

    def on_search_result(self, event):
        if event.tool_name == "grep" and not event.is_error and event.result.startswith("No matches found"):
            if "empty_search" not in self.interventions:
                self.interventions.append("empty_search")
                return HookResult(
                    updated_result=event.result + "\nLocalization guidance: " + self.rules["empty_search"]
                )

    def on_model_request(self, event):
        if event.iteration == MODEL_LIMIT:
            self.interventions.append("last_request")
            # Extend the task rather than mutating the persisted message or adding a fake result.
            messages = list(event.messages)
            index = next(i for i in range(len(messages) - 1, -1, -1) if messages[i].role == "user")
            user = messages[index]
            messages[index] = user.model_copy(
                update={"content": user.text_content + "\n\nLocalization guidance: " + self.rules["last_request"]}
            )
            return HookResult(updated_messages=messages)

    def measurements(self, answer):
        return {"interventions": self.interventions}


def print_row(row):
    print(json.dumps(row, ensure_ascii=False), flush=True)


def policy_id(rules):
    return sha256(json.dumps(rules, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def approved_policy(path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    (generation,) = (row for row in rows if row.get("kind") == "generation")
    (decision,) = (row for row in rows if row.get("kind") == "decision")
    (selection,) = (row for row in rows if row.get("kind") == "selection")
    candidates = dict(zip(("generated_a", "generated_b"), parse_candidates(generation["output"]), strict=True))
    name = decision["policy"]
    if not decision["promoted"] or name != selection["policy"] or candidates[name] != selection["rules"]:
        raise ValueError("Expected one unchanged promoted policy from the original experiment")
    trials = [
        row for row in rows if row.get("kind") == "trial" and row.get("split") == "holdout" and row.get("arm") == name
    ]
    if (
        len(trials) != len(HOLDOUT)
        or {row["task"] for row in trials} != set(HOLDOUT)
        or any(row["policy_id"] != policy_id(candidates[name]) for row in trials)
    ):
        raise ValueError("The promoted policy does not match the holdout trials")
    return name, candidates[name]


async def evaluate(split, tasks, arms, cases, corpus, config, run_id):
    rows = {arm: {} for arm in arms}
    for i, task in enumerate(tasks):
        order = list(arms)
        i %= len(order)
        for arm in order[i:] + order[:i]:
            capture = io.StringIO()
            with redirect_stdout(capture):
                await run_trial(
                    corpus, cases[task], config, arm, "localize", None, run_id, experiment=LocalizationPolicy(arms[arm])
                )
            row = json.loads(capture.getvalue())
            rows[arm][task] = row
            print_row({"kind": "trial", "split": split, "policy_id": policy_id(arms[arm]), **row})
    return rows


def usage(rows):
    # Trial windows are kept on the same billing band. ISO timestamps allow post hoc repricing.
    return totals([request for row in rows.values() for request in row["requests"]])


def is_pass(row):
    # Count complete coverage of pre-existing reference symbols, not exact patch equivalence.
    return (row["symbol_scores"] or {}).get("recall_at_5") == 1


def compare(split, rows):
    baseline = rows["baseline"]
    comparisons = {}
    for arm, samples in rows.items():
        fixes = [task for task, row in samples.items() if not is_pass(baseline[task]) and is_pass(row)]
        regressions = [task for task, row in samples.items() if is_pass(baseline[task]) and not is_pass(row)]
        arm_usage = usage(samples)
        passes = sum(is_pass(row) for row in samples.values())
        cost = Decimal(arm_usage["total_cny_from_reported_usage"])
        comparisons[arm] = {
            "passes": passes,
            "tasks": len(samples),
            "fixes": fixes,
            "regressions": regressions,
            "passed_gate": bool(
                fixes
                and not regressions
                and cost <= Decimal(usage(baseline)["total_cny_from_reported_usage"]) * Decimal("1.25")
            ),
            "mean_symbol_recall_at_5": sum(row["symbol_scores"]["recall_at_5"] for row in samples.values())
            / len(samples),
            "cost_per_pass": str(cost / passes) if passes else None,
            "usage": arm_usage,
        }
    print_row({"kind": "comparison", "split": split, "arms": comparisons})
    return comparisons


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--training-traces", type=Path, default=ROOT / "results/model_fit.jsonl")
    parser.add_argument("--reuse-generation", type=Path, help="Reuse the accepted generation response from a JSONL run")
    parser.add_argument("--matched-human", action="store_true", help="Run only the supplemental human comparator")
    parser.add_argument(
        "--confirm-frozen", type=Path, help="Compare the original admitted policy on three new repositories"
    )
    args = parser.parse_args()
    if args.confirm_frozen and (args.matched_human or args.reuse_generation):
        parser.error("Choose either the frozen confirmation or an original experiment mode")
    corpus = args.corpus.resolve()
    cases = json.loads((corpus / "cases.json").read_text())
    assert not set(TRAIN) & set(VALIDATION + HOLDOUT)
    assert not set(VALIDATION) & set(HOLDOUT)
    evaluated = CONFIRMATION if args.confirm_frozen else (*VALIDATION, *HOLDOUT)
    assert not set(CONFIRMATION) & set(TRAIN + VALIDATION + HOLDOUT)
    for task in evaluated:
        if task not in cases or not (corpus / task).is_dir() or len(list((corpus / task).iterdir())) != 1:
            parser.error(f"Missing clean source snapshot for {task}")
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
    evidence = collect_evidence(args.training_traces)
    print_row(
        {
            "kind": "design",
            "train": TRAIN,
            "validation": VALIDATION,
            "holdout": HOLDOUT,
            "human": HUMAN,
            "max_requests": MODEL_LIMIT,
            "model": config.model,
            "cost_gate_ratio": "1.25",
            "rates_cny_per_million": [1, 0.02, 4],
            "commits": {task: cases[task]["base_commit"] for task in evaluated},
        }
    )
    async with httpx.AsyncClient(base_url=HOST, headers={"Authorization": f"Bearer {key}"}, timeout=20) as billing:
        start = await balance(billing)
        try:
            if args.confirm_frozen:
                name, frozen = approved_policy(args.confirm_frozen)
                for task in CONFIRMATION:
                    (source,) = (corpus / task).iterdir()
                    if not reference_targets(source, cases[task]["patch"])[1]:
                        raise ValueError(f"{task} has no supported reference symbol")
                print_row(
                    {
                        "kind": "confirmation_design",
                        "test_rows": CONFIRMATION_ROWS,
                        "tasks": CONFIRMATION,
                        "policy": name,
                        "policy_id": policy_id(frozen),
                        "matched_human": MATCHED_HUMAN,
                        "selection": "Earliest eligible public test row in each of Astropy, scikit-learn and SymPy",
                    }
                )
                with tempfile.TemporaryDirectory(prefix="pi-evolution-") as directory, policy("upstream"):
                    isolate_shell(Path(directory), corpus / "task-env", read_only=True)
                    confirmed = await evaluate(
                        "confirmation",
                        CONFIRMATION,
                        {"baseline": {}, "matched_human": MATCHED_HUMAN, name: frozen},
                        cases,
                        corpus,
                        config,
                        str(time.time_ns()),
                    )
                    decision = compare("confirmation", confirmed)[name]
                    print_row(
                        {
                            "kind": "confirmation_decision",
                            "policy": name,
                            "policy_id": policy_id(frozen),
                            "approved_for_new_repositories": decision["passed_gate"],
                        }
                    )
                return
            if args.matched_human:
                print_row(
                    {
                        "kind": "supplemental_design",
                        "holdout": HOLDOUT,
                        "rules": MATCHED_HUMAN,
                        "selection_influence": False,
                    }
                )
                with tempfile.TemporaryDirectory(prefix="pi-evolution-") as directory, policy("upstream"):
                    isolate_shell(Path(directory), corpus / "task-env", read_only=True)
                    await evaluate(
                        "holdout_supplemental",
                        HOLDOUT,
                        {"matched_human": MATCHED_HUMAN},
                        cases,
                        corpus,
                        config,
                        str(time.time_ns()),
                    )
                return
            if args.reuse_generation:
                (generation,) = (
                    row
                    for row in map(json.loads, args.reuse_generation.read_text().splitlines())
                    if row.get("kind") == "generation"
                )
                first, second = parse_candidates(generation["output"])
                print_row(
                    {
                        "kind": "generation",
                        "output": generation["output"],
                        "requests": [],
                        "reused": True,
                    }
                )
            else:
                first, second = await generate(evidence, config)
            arms = {"baseline": {}, "human": HUMAN, "generated_a": first, "generated_b": second}
            with tempfile.TemporaryDirectory(prefix="pi-evolution-") as directory, policy("upstream"):
                isolate_shell(Path(directory), corpus / "task-env", read_only=True)
                run_id = str(time.time_ns())
                checked = await evaluate("validation", VALIDATION, arms, cases, corpus, config, run_id)
                scores = compare("validation", checked)
                # Carry one frozen generated policy forward. Rejected candidates run in shadow, not in the current slot.
                selected = max(
                    ("generated_a", "generated_b"),
                    key=lambda name: (
                        scores[name]["passed_gate"],
                        scores[name]["passes"],
                        -len(scores[name]["regressions"]),
                        scores[name]["mean_symbol_recall_at_5"],
                        -Decimal(scores[name]["usage"]["total_cny_from_reported_usage"]),
                    ),
                )
                accepted = scores[selected]["passed_gate"]
                print_row(
                    {
                        "kind": "selection",
                        "policy": selected,
                        "mode": "admission" if accepted else "shadow",
                        "rules": arms[selected],
                    }
                )
                frozen = {name: arms[name] for name in ("baseline", "human", selected)}
                holdout = await evaluate("holdout", HOLDOUT, frozen, cases, corpus, config, run_id)
                decisions = compare("holdout", holdout)
                print_row(
                    {
                        "kind": "decision",
                        "policy": selected,
                        "validation_accepted": accepted,
                        "holdout_accepted": decisions[selected]["passed_gate"],
                        "promoted": accepted and decisions[selected]["passed_gate"],
                    }
                )
        finally:
            end = await balance(billing, require_funds=False)
            print_row(
                {"kind": "account_delta", "currencies": {k: str(start[k] - end[k]) for k in start.keys() & end.keys()}}
            )


if __name__ == "__main__":
    asyncio.run(main())
