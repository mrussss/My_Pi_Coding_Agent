"""Optional Grep observation policy for ambiguous alternation in implicit literal queries."""

from __future__ import annotations

from copy import copy
from dataclasses import dataclass
import re
from typing import Literal

from my_agent_core.tools import Tool, ToolResult

Action = Literal["diagnose", "recover"]
Pattern = Literal["names", "phrases", "grouped"]
RECOVERY_MARKER = "Alternative search evidence (OR of literal terms; not an exact hit):"
DIAGNOSTIC_MARKER = "Search mode: literal. Use regex=true for alternation."
_NAME = r"[a-zA-Z_][a-zA-Z0-9_-]*"
_PHRASE = rf"{_NAME}(?: {_NAME}){{0,2}}"


@dataclass(frozen=True)
class GrepRecovery:
    action: Action
    pattern: Pattern
    limit: Literal[4, 8, 12, 20]

    def __post_init__(self):
        if self.action not in {"diagnose", "recover"} or self.pattern not in {"names", "phrases", "grouped"}:
            raise ValueError("Unsupported Grep recovery policy")
        if type(self.limit) is not int or self.limit not in {4, 8, 12, 20}:
            raise ValueError("Unsupported Grep recovery limit")


def alternatives(pattern: str, style: Pattern) -> tuple[str, ...]:
    """Accept short names or phrases with no regex operators other than OR or one group."""
    if len(pattern) > 240 or "|" not in pattern:
        return ()
    prefix = ""
    if style == "grouped" and (group := re.fullmatch(rf"({_PHRASE} )\(([^()]+)\)", pattern)):
        prefix, pattern = group.groups()
    words = list(dict.fromkeys(part.strip() for part in pattern.split("|")))
    grammar = _NAME if style == "names" else _PHRASE
    if not 2 <= len(words) <= 6 or not all(re.fullmatch(grammar, word) for word in words):
        return ()
    return tuple(prefix + word for word in words)


def grep_with_recovery(native: Tool, policy: GrepRecovery) -> Tool:
    """Keep the native schema and exact result. Optionally append bounded, labeled evidence."""
    adapted = copy(native)

    async def execute(args=None, signal=None, on_update=None, tool_call_id=None, **kwargs):
        arguments = dict(args or {})
        arguments.update(kwargs)
        launch = {"signal": signal, "on_update": on_update, "tool_call_id": tool_call_id}
        result = await native.execute(arguments, **launch)
        if not result.ok or not result.content.startswith("No matches found"):
            return result
        if "regex" in arguments or arguments.get("literal") is not None:
            return result
        pattern = arguments.get("pattern", arguments.get("query", arguments.get("search", "")))
        terms = alternatives(pattern, policy.pattern) if isinstance(pattern, str) else ()
        if not terms:
            return result
        if policy.action == "diagnose":
            return ToolResult(ok=True, data=f"{result.content}\n{DIAGNOSTIC_MARKER}", meta=result.meta)
        limit = arguments.get("limit", arguments.get("max_matches"))
        limit = min(limit, policy.limit) if isinstance(limit, int) and limit > 0 else policy.limit
        retry_args = {
            **arguments,
            "pattern": "|".join(re.escape(term) for term in terms),
            "regex": True,
            "limit": limit,
        }
        for alias in ("query", "search", "max_matches"):
            retry_args.pop(alias, None)
        retry = await native.execute(retry_args, **launch)
        if not retry.ok or retry.content.startswith(("No matches found", "Error:")):
            return result
        observation = retry.serialize()
        if not isinstance(observation, str):
            return result
        if len(observation) > 3200:
            observation = observation[:3200] + "\n[Alternative output truncated]"
        return ToolResult(ok=True, data=f"{result.content}\n{RECOVERY_MARKER}\n{observation}", meta=result.meta)

    adapted.execute = execute
    return adapted
