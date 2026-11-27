"""Summarize request-level DeepSeek Flash usage in CNY using the rate snapshot from the study."""

import argparse
from collections import defaultdict
from decimal import Decimal
import json
from pathlib import Path


# Official direct CNY rate snapshot, 2026-11-27. Reasoning is part of completion_tokens.
OFF_PEAK = tuple(map(Decimal, ("1", "0.02", "4")))
MILLION = Decimal(1_000_000)


def totals(requests, multiplier=1):
    buckets = [0, 0, 0]
    reasoning = 0
    by_kind = defaultdict(Decimal)
    missing = 0
    for row in requests:
        usage = row.get("usage")
        if not usage:
            missing += 1
            continue
        tokens = [usage[k] for k in ("prompt_cache_miss_tokens", "prompt_cache_hit_tokens", "completion_tokens")]
        if sum(tokens[:2]) != usage["prompt_tokens"] or sum(tokens) != usage["total_tokens"]:
            raise ValueError(f"Unexpected DeepSeek usage partition at {row['utc']}")
        details = usage.get("completion_tokens_details") or {}
        request_reasoning = details.get("reasoning_tokens") or 0
        if request_reasoning > tokens[2]:
            raise ValueError("Reasoning tokens exceed completion tokens")
        reasoning += request_reasoning
        by_kind[row["kind"]] += sum(rate * count for rate, count in zip(OFF_PEAK, tokens, strict=True))
        buckets = [acc + count for acc, count in zip(buckets, tokens, strict=True)]
    costs = {kind: cents * multiplier / MILLION for kind, cents in by_kind.items()}
    return {
        "request_count": len(requests),
        "requests_without_usage": missing,
        "uncached_input": buckets[0],
        "cached_input": buckets[1],
        "output": buckets[2],
        "reasoning_subset": reasoning,
        "total_cny_from_reported_usage": str(sum(costs.values(), Decimal(0))),
        "summary_cny_from_reported_usage": str(costs.get("summary", Decimal(0))),
    }


def summarize(rows, multiplier):
    groups = defaultdict(list)
    for row in rows:
        if "requests" in row:
            groups[row["context_policy"]].append(row)
    answer = {}
    for name, trials in groups.items():
        usage = totals([r for t in trials for r in t["requests"]], multiplier)
        success = sum(t.get("resolved") is True for t in trials)
        cost = Decimal(usage["total_cny_from_reported_usage"])
        answer[name] = {
            **usage,
            "replays_or_tasks": len(trials),
            "successes": success if "resolved" in trials[0] else None,
            "cost_per_success_cny": str(cost / success) if success else None,
        }
    return answer


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rows", nargs="+", type=Path, help="JSONL from the economics runner")
    parser.add_argument("--phase", choices=["tasks", "replay"], default="tasks")
    parser.add_argument("--peak", action="store_true", help="use the peak rate if the entire batch was billed at peak")
    args = parser.parse_args()
    rows = [json.loads(line) for path in args.rows for line in path.read_text().splitlines() if line.strip()]
    scope_field = "task_id" if args.phase == "tasks" else "observations"
    rows = [row for row in rows if scope_field in row]
    print(json.dumps(summarize(rows, 2 if args.peak else 1), indent=2))
