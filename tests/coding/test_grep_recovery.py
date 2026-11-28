from pathlib import Path

import pytest

from my_coding_agent.tools.grep import make_grep_tool
from my_coding_agent.tools.grep_recovery import GrepRecovery, RECOVERY_MARKER, grep_with_recovery

pytestmark = pytest.mark.anyio


def test_recovery_rejects_non_integer_policy_limit():
    with pytest.raises(ValueError, match="Unsupported Grep recovery limit"):
        GrepRecovery("recover", "grouped", 8.0)


async def test_recovery_keeps_schema_scope_and_query_alias(tmp_path: Path):
    (tmp_path / "code.py").write_text("def alpha():\n    pass\ndef beta():\n    pass\n")
    (tmp_path / "ignored.txt").write_text("def alpha():\n")
    native = make_grep_tool(tmp_path)
    patched = grep_with_recovery(native, GrepRecovery("recover", "grouped", 8))

    result = await patched.execute({"query": "def (alpha|beta)", "glob": "*.py", "max_matches": 1})

    assert patched.to_openai_schema() == native.to_openai_schema()
    assert result.content.startswith("No matches found") and RECOVERY_MARKER in result.content
    assert "code.py:1: def alpha():" in result.content
    assert "def beta():" not in result.content
    assert "ignored.txt" not in result.content


@pytest.mark.parametrize(
    "args",
    [
        {"pattern": "left|right"},
        {"pattern": "cat|dog", "literal": True},
        {"pattern": "cat|dog", "regex": False},
        {"pattern": "cat|dog", "regex": True},
        {"pattern": "cat.*|dog"},
        {"pattern": "missing|nothing"},
        {"pattern": "cat|dog", "path": "missing.txt"},
    ],
)
async def test_recovery_preserves_explicit_modes_and_literal_results(tmp_path: Path, args):
    (tmp_path / "code.txt").write_text("left|right\ncat\ndog\n")
    native = make_grep_tool(tmp_path)
    patched = grep_with_recovery(native, GrepRecovery("recover", "grouped", 8))
    assert (await native.execute(args)).content == (await patched.execute(args)).content
