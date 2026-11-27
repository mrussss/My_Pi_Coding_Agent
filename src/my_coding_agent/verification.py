"""Run a check explicitly supplied by the coding agent's host."""

from my_agent_core.loop import CancellationToken
from my_agent_core.tools import Tool
from my_agent_core.verification import CompletionVerifier, VerificationResult


def command_verifier(bash: Tool, command: str) -> CompletionVerifier:
    if not command.strip():
        raise ValueError("Verification command must not be blank")

    async def verify(signal: CancellationToken | None) -> VerificationResult:
        result = await bash.execute({"command": command, "timeout": 60}, signal=signal)
        if result.ok:
            return VerificationResult("verified")
        exit_code = result.meta.get("exit_code")
        status = (
            "verification_failed" if isinstance(exit_code, int) and 0 < exit_code < 126 else "verification_unavailable"
        )
        output = result.content
        if len(output) > 3000:
            output = f"{output[:800]}\n[... omitted ...]\n{output[-2000:]}"
        return VerificationResult(status, f"Command: {command}\n{output}")

    return verify
