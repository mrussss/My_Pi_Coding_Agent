"""Host-supplied completion checks and their outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from my_agent_core.loop import CancellationToken


@dataclass(frozen=True)
class VerificationResult:
    status: Literal["verified", "verification_failed", "verification_unavailable"]
    evidence: str = ""


class CompletionVerifier(Protocol):
    async def __call__(self, signal: CancellationToken | None) -> VerificationResult: ...
