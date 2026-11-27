"""Run a check explicitly supplied by the coding agent's host."""

from collections.abc import Callable, Sequence
from pathlib import Path

from my_agent_core.loop import CancellationToken
from my_agent_core.tools import Tool
from my_agent_core.verification import CompletionVerifier, VerificationResult
from my_coding_agent.tools.base import diagnostic_lines


def command_verifier(
    bash: Tool, command: str, *, running_jobs: Callable[[], Sequence[str]] | None = None
) -> CompletionVerifier:
    if not command.strip():
        raise ValueError("Verification command must not be blank")

    async def verify(signal: CancellationToken | None) -> VerificationResult:
        if running_jobs is not None and (jobs := running_jobs()):
            return VerificationResult(
                "verification_unavailable", f"Managed background jobs are still running: {', '.join(jobs)}."
            )
        result = await bash.execute({"command": command, "timeout": 60}, signal=signal)
        if result.ok:
            return VerificationResult("verified")
        exit_code = result.meta.get("exit_code")
        status = (
            "verification_failed" if isinstance(exit_code, int) and 0 < exit_code < 126 else "verification_unavailable"
        )
        output = result.content
        log_path = result.meta.get("log_path")
        if log_path:
            try:
                with Path(log_path).open(encoding="utf-8", errors="replace") as log:
                    highlights = diagnostic_lines(log)
            except OSError:
                highlights = ""
            if highlights:
                output = f"Diagnostic lines from the check output:\n{highlights}\nFull log: {log_path}"
        if len(output) > 3000:
            output = f"{output[:800]}\n[... omitted ...]\n{output[-2000:]}"
        exit_status = f"\nExit code: {exit_code}" if exit_code is not None else ""
        return VerificationResult(status, f"Command: {command}{exit_status}\n{output}")

    return verify
